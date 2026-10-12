"""实际推送字段和手动入口的离线测试，使用虚构卡数据。"""

import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from contextlib import closing

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from billing_push_payload import push_to_binding_parameters, binding_environment_id
from billing_location import BillingLocationReview, location_targets, timezone_offset
from billing_business_info import business_info_targets
from billing_card_details import card_details_targets

stub = types.ModuleType("shared.adspower")
stub.connect_environment = Mock(side_effect=AssertionError("禁止连接真实环境"))
spec = importlib.util.spec_from_file_location("offline_push_binding", PROJECT / "billing/binding.py")
binding = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"shared.adspower": stub}):
    spec.loader.exec_module(binding)
spec = importlib.util.spec_from_file_location("offline_manual_binding", PROJECT / "billing/manual.py")
manual = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"billing.binding": binding}):
    spec.loader.exec_module(manual)


class PushPayloadTests(unittest.TestCase):
    def setUp(self):
        # 手动入口关闭日志是进程级设置；不能影响其他测试的日志断言。
        disabled = manual.logging.root.manager.disable
        self.addCleanup(manual.logging.disable, disabled)
        # 现有兼容测试走旧存储分支；不把本机真实卡数据传给测试流程。
        test_config = {
            key: value for key, value in manual.TEST_PUSH.items()
            if key not in ("card_no", "cvv", "expired_at")
        }
        # 使用独立的虚构账户和环境；离线测试不能依赖本机运行配置。
        test_config.update(code="123", bm_code="456", environment_ids=["test-env"])
        config_patch = patch.object(manual, "TEST_PUSH", test_config)
        config_patch.start()
        self.addCleanup(config_patch.stop)
        for entry in (binding, manual):
            log_patch = patch.object(entry, "enable_file_logging", return_value=Path("offline-test.log"))
            log_patch.start()
            self.addCleanup(log_patch.stop)
        self.payload = {"timezone": "GMT -3:00", "currency_name": "USD", "card_no": "4" + "1" * 15,
                        "cvv": "0" * 3, "expired_at": "12/30", "code": "123", "business_id": "456",
                        "business_country_code": "US", "business_street": "Example street",
                        "business_city": "Example city", "business_state": "FL", "business_zip": "00123"}

    def test_maps_all_fields_and_preserves_sensitive_text_and_zip(self):
        result = push_to_binding_parameters(self.payload)
        self.assertEqual(location_targets(result), {"country": "United States of America", "currency": "US Dollars", "timezone": "GMT -3:00"})
        self.assertEqual(business_info_targets(result), {"street_address_1": "Example street", "city": "Example city", "state": "Florida", "zip_code": "00123"})
        self.assertEqual(card_details_targets(result, require_name=False), {"card_number": self.payload["card_no"], "expiry": "12/30", "cvv": "0" * 3, "zip_code": "00123"})
        self.assertNotIn("asset_id", self.payload)

    def test_ignores_injected_profile_name(self):
        result = push_to_binding_parameters({**self.payload, "name_on_card": "Incorrect Name"})
        self.assertNotIn("name_on_card", result)

    def test_country_currency_are_fixed_even_when_push_differs_or_omits_them(self):
        for fields in ({}, {"business_country_code": "CA", "currency_name": "CAD"},
                       {"business_country_code": None, "currency_name": 123}):
            with self.subTest(fields=fields):
                payload = {k: v for k, v in self.payload.items()
                           if k not in ("business_country_code", "currency_name")}
                result = push_to_binding_parameters({**payload, **fields})
                self.assertEqual(result["country"], "United States of America")
                self.assertEqual(result["currency"], "US Dollars")
                self.assertEqual(result["state"], "Florida")

    def test_code_builds_all_three_query_parameters(self):
        result = push_to_binding_parameters(self.payload)
        self.assertEqual(parse_qs(urlsplit(binding.build_billing_url(result)).query),
                         {"asset_id": ["123"], "payment_account_id": ["123"], "business_id": ["456"]})
        self.assertTrue(binding.billing_page_matches(Mock(url=binding.build_billing_url(result)), result))
        self.assertFalse(binding.billing_page_matches(Mock(url=binding.build_billing_url(result).replace("payment_account_id=123", "payment_account_id=999")), result))

    def test_old_url_parameters_still_work(self):
        self.assertNotIn("payment_account_id", parse_qs(urlsplit(binding.build_billing_url({"asset_id": "123", "business_id": "456"})).query))

    def test_no_business_id_is_inferred(self):
        self.payload.pop("business_id")
        with self.assertRaises(ValueError):
            binding.build_billing_url(push_to_binding_parameters(self.payload))
        self.assertEqual(push_to_binding_parameters(self.payload, business_id="789")["business_id"], "789")

    def test_new_bm_code_and_environment_array_are_mapped(self):
        payload = {**self.payload, "environment_ids": ["test-environment"]}
        payload["bm_code"] = payload.pop("business_id")
        result = push_to_binding_parameters(payload)
        self.assertEqual(result["business_id"], "456")
        self.assertEqual(result["environment_ids"], ["test-environment"])
        self.assertEqual(binding_environment_id(payload), "test-environment")
        result["environment_ids"].append("other")
        self.assertEqual(payload["environment_ids"], ["test-environment"])

    def test_conflicting_business_aliases_are_rejected(self):
        with self.assertRaises(BillingLocationReview):
            push_to_binding_parameters({**self.payload, "bm_code": "789"})
        with self.assertRaises(BillingLocationReview):
            push_to_binding_parameters(self.payload, business_id="789")

    def test_invalid_environment_array_is_rejected(self):
        for ids in ([], "test-environment", [None], [""], ["same", "same"]):
            with self.subTest(ids=ids), self.assertRaises(BillingLocationReview):
                push_to_binding_parameters({**self.payload, "environment_ids": ids})

    def test_multiple_environments_require_explicit_independent_test_selection(self):
        payload = {"environment_ids": ["first", "second"]}
        with self.assertRaises(BillingLocationReview):
            binding_environment_id(payload)
        self.assertEqual(binding_environment_id(payload, "second"), "second")

    def test_push_cli_uses_environment_from_payload(self):
        payload = {**self.payload, "environment_ids": ["test-environment"]}
        payload["bm_code"] = payload.pop("business_id")
        with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                patch.object(sys, "stdout", io.StringIO()), \
                patch.object(binding, "open_billing_pages", return_value=0) as run:
            self.assertEqual(binding.main(["--push-data-stdin", "--save-card"]), 0)
        self.assertEqual(run.call_args.args[0], "test-environment")
        self.assertEqual(run.call_args.args[2]["business_id"], "456")
        self.assertTrue(run.call_args.kwargs["save_card"])

    def test_offsets_normalize_spacing_and_unicode_sign(self):
        self.assertEqual(timezone_offset("GMT -3:00"), -180)
        self.assertEqual(timezone_offset("GMT−03:00"), -180)
        self.assertEqual(timezone_offset("City, America (GMT-03:00)", embedded=True), -180)
        self.assertIsNone(timezone_offset("GMT-15:00"))
        self.assertIsNone(timezone_offset("GMT-03:99"))

    def test_specific_timezone_must_match_push_offset(self):
        result = push_to_binding_parameters(self.payload, timezone_name="Example City, America (GMT-03:00)")
        self.assertNotIn("timezone_offset_mode", result)
        self.assertEqual(location_targets(result)["timezone"], "Example City, America (GMT-03:00)")
        with self.assertRaises(BillingLocationReview):
            push_to_binding_parameters(self.payload, timezone_name="Other City (GMT-05:00)")

    def test_cvv_number_does_not_guess_missing_zero(self):
        result = push_to_binding_parameters({**self.payload, "cvv": 9})
        with self.assertRaises(BillingLocationReview):
            card_details_targets(result, require_name=False)

    def test_push_stdin_cli_maps_fields_without_printing_card(self):
        with patch.object(sys, "stdin", io.StringIO(json.dumps(self.payload))), \
                patch.object(binding, "open_billing_pages", return_value=0) as run, \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(binding.main(["--push-data-stdin"]), 0)
            self.assertNotIn(self.payload["card_no"], output.getvalue())
        self.assertEqual(run.call_args.args[2]["card_number"], self.payload["card_no"])

    def test_manual_entry_never_connects_when_encrypted_data_is_missing(self):
        with patch.object(sys, "stdin", io.StringIO()), patch.object(sys, "stdout", io.StringIO()), \
                patch.object(manual, "ensure_environment_available"), \
                patch.object(manual, "load_test_card_data", side_effect=manual.TestCardDataError("数据不可用")), \
                patch.object(manual, "open_billing_pages") as run:
            self.assertEqual(manual.main([]), 1)
            run.assert_not_called()

    def test_local_card_config_overrides_old_storage_and_never_logs_values(self):
        local_card = {key: self.payload[key] for key in ("card_no", "cvv", "expired_at")}
        with patch.object(manual, "TEST_PUSH", {**manual.TEST_PUSH, **local_card}), \
                patch.object(manual, "load_test_card_data") as old_storage, \
                patch.object(manual, "ensure_environment_available"), \
                patch.object(manual, "open_billing_pages", return_value=0) as run, \
                patch.object(manual.logging, "disable"), \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(manual.main([]), 0)
        old_storage.assert_not_called()
        parameters = run.call_args.args[2]
        self.assertEqual(parameters["card_number"], local_card["card_no"])
        self.assertEqual(parameters["cvv"], local_card["cvv"])
        self.assertEqual(parameters["expiry"], local_card["expired_at"])
        for value in local_card.values():
            self.assertNotIn(value, output.getvalue())

    def test_incomplete_local_card_config_stops_without_storage_fallback(self):
        local_card = {key: self.payload[key] for key in ("card_no", "cvv", "expired_at")}
        for invalid in ({"card_no": local_card["card_no"]},
                        {**local_card, "cvv": ""}, {**local_card, "cvv": 0}):
            with self.subTest(invalid_fields=list(invalid)), \
                    patch.object(manual, "TEST_PUSH", {**manual.TEST_PUSH, **invalid}), \
                    patch.object(manual, "load_test_card_data") as old_storage, \
                    patch.object(manual, "ensure_environment_available"), \
                    patch.object(manual, "open_billing_pages") as run, \
                    patch.object(sys, "stdout", io.StringIO()):
                self.assertEqual(manual.main([]), 1)
                old_storage.assert_not_called()
                run.assert_not_called()

    def test_third_entry_uses_local_tail_and_explicit_tail_override(self):
        import run_bank_card_check as third
        local_card = {key: self.payload[key] for key in ("card_no", "cvv", "expired_at")}
        for arguments, expected_tail in (([], local_card["card_no"][-4:]),
                                         (["--last4", "2222"], "2222")):
            with self.subTest(arguments=arguments), \
                    patch.dict(sys.modules, {"billing.manual": manual}), \
                    patch.object(manual, "TEST_PUSH", {**manual.TEST_PUSH, **local_card}), \
                    patch.object(manual, "load_test_card_data") as old_storage, \
                    patch.object(third, "enable_file_logging", return_value=Path("offline-test.log")), \
                    patch.object(third, "print") as output, \
                    patch.object(third, "check_in_environment", return_value={"matched": True}) as run:
                self.assertEqual(third.main(arguments), 0)
                old_storage.assert_not_called()
                parameters = run.call_args.args[1]
                self.assertEqual(parameters["last4"], expected_tail)
                self.assertTrue(set(local_card).isdisjoint(parameters))
                for value in local_card.values():
                    self.assertNotIn(value, str(output.call_args_list))

    def test_manual_entry_checks_queue_and_enables_final_save(self):
        with patch.object(sys, "stdin", io.StringIO()), patch.object(sys, "stdout", io.StringIO()) as output, \
                patch.object(manual, "ensure_environment_available") as guard, \
                patch.object(manual, "load_test_card_data", return_value={"card_no": self.payload["card_no"], "cvv": self.payload["cvv"], "expired_at": "12/30"}), \
                patch.object(manual, "open_billing_pages", return_value=0) as run, \
                patch.object(manual.logging, "disable"):
            self.assertEqual(manual.main([]), 0)
            self.assertEqual(guard.call_count, 2)
            self.assertEqual(guard.call_args.args[0], manual.TEST_PUSH['environment_ids'][0])
            self.assertEqual(run.call_args.kwargs, {"action": "bind-flow", "save_card": True, "entry_mode": "auto"})
            self.assertNotIn(self.payload["card_no"], output.getvalue())
            self.assertEqual(run.call_args.args[2]["asset_id"], manual.TEST_PUSH["code"])
            self.assertEqual(run.call_args.args[2]["card_number"], self.payload["card_no"])
            self.assertEqual(run.call_args.args[2]["cvv"], self.payload["cvv"])

    def test_legacy_manual_second_flag_cannot_force_second_entry(self):
        with patch.object(sys, "stdout", io.StringIO()) as output, \
                patch.object(manual, "ensure_environment_available"), \
                patch.object(manual, "load_test_card_data", return_value={"card_no": self.payload["card_no"], "cvv": self.payload["cvv"], "expired_at": "12/30"}), \
                patch.object(manual, "open_billing_pages", return_value=0) as run, \
                patch.object(manual.logging, "disable"):
            self.assertEqual(manual.main(["--flow", "second"]), 0)
        self.assertEqual(run.call_args.kwargs, {"action": "bind-flow", "save_card": True, "entry_mode": "auto"})
        self.assertIn("开始自动识别入口测试", output.getvalue())
        self.assertIn("旧 --flow second 参数已忽略", output.getvalue())

    def test_save_enabled_browser_flow_uses_save_and_done_sequence(self):
        parameters = push_to_binding_parameters(self.payload)
        page = Mock(url=binding.build_billing_url(parameters))
        page.is_closed.return_value = False
        page.goto.return_value.status = 200
        context = Mock(pages=[page])
        with patch.object(binding, "sync_playwright"), \
                patch.object(binding, "connect_environment", return_value=(Mock(), context)), \
                patch.object(binding, "read_selected_profile_name", return_value="Example Name"), \
                patch.object(binding, "bind_bank_card_feature_one"), \
                patch.object(binding, "edit_business_location_and_currency"), \
                patch.object(binding, "set_location_and_next", return_value={"matched": True, "changed": []}), \
                patch.object(binding, "edit_business_and_tax_info"), \
                patch.object(binding, "set_business_info_and_save", return_value={"changed": []}), \
                patch.object(binding, "select_card_and_next", return_value={"clicked": False}), \
                patch.object(binding, "fill_card_details_save_and_done", return_value={"changed": [], "done_clicked": True}) as submit, \
                patch.object(binding, "set_card_as_default") as set_default, \
                patch.object(binding, "fill_card_details") as fill_only, \
                patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(binding.open_billing_pages("offline", "1", parameters, save_card=True), 0)
        submit.assert_called_once()
        set_default.assert_not_called()
        fill_only.assert_not_called()
        self.assertEqual(submit.call_args.args[1]["name_on_card"], "Example Name")
        self.assertNotIn("name_on_card", parameters)

    def test_payment_methods_branch_fills_card_after_next_without_save(self):
        parameters = push_to_binding_parameters(self.payload)
        page = Mock(url=binding.build_billing_url(parameters))
        page.is_closed.return_value = False
        page.goto.return_value.status = 200
        steps = []
        with patch.object(binding, "sync_playwright"), \
                patch.object(binding, "connect_environment", return_value=(Mock(), Mock(pages=[page]))), \
                patch.object(binding, "read_selected_profile_name", return_value="Example Name"), \
                patch.object(binding, "bind_bank_card_feature_one", return_value="payment_methods_opened"), \
                patch.object(binding, "click_add_payment_method", side_effect=lambda *args: steps.append("add-method") or "add_payment_method_dialog_opened") as add_method, \
                patch.object(binding, "select_card_payment_method", side_effect=lambda *args: steps.append("select-card") or {"selected": True, "clicked": False}) as select_card, \
                patch.object(binding, "click_card_payment_next", side_effect=lambda *args: steps.append("card-next") or "payment_method_overview_exited") as click_next, \
                patch.object(binding, "edit_business_location_and_currency") as location_edit, \
                patch.object(binding, "edit_business_and_tax_info") as tax_edit, \
                patch.object(binding, "select_card_and_next") as card_next, \
                patch.object(binding, "fill_card_details", side_effect=lambda *args: steps.append("fill-card") or {"matched": True, "changed": []}) as fill_card, \
                patch.object(binding, "click_card_save") as save_once, \
                patch.object(binding, "click_card_done") as done_once, \
                patch.object(binding, "set_card_as_default") as set_default, \
                patch.object(binding, "fill_card_details_save_and_done") as submit, \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(binding.open_billing_pages("offline", "1", parameters, save_card=False), 0)
        for operation in (location_edit, tax_edit, card_next, save_once, done_once, set_default, submit):
            operation.assert_not_called()
        add_method.assert_called_once()
        select_card.assert_called_once_with(page)
        click_next.assert_called_once_with(page)
        fill_card.assert_called_once()
        filled_parameters = fill_card.call_args.args[1]
        self.assertEqual(filled_parameters['name_on_card'], 'Example Name')
        for field in ('card_number', 'expiry', 'cvv'):
            self.assertEqual(filled_parameters[field], parameters[field])
        self.assertNotIn('name_on_card', parameters)
        self.assertEqual(steps, ["add-method", "select-card", "card-next", "fill-card"])
        self.assertIn("未点击银行卡 Save", output.getvalue())
        self.assertNotIn(self.payload['card_no'], output.getvalue())

    def test_automatic_payment_methods_entry_runs_save_then_done(self):
        parameters = push_to_binding_parameters(self.payload)
        page = Mock(url=binding.build_billing_url(parameters))
        page.is_closed.return_value = False
        page.goto.return_value.status = 200
        submission = {"save_clicked": True, "save_step": "card_done_ready", "done_marker": "current-submission", "binding_status": "needs_review"}
        steps = []
        with patch.object(binding, "sync_playwright"), \
                patch.object(binding, "connect_environment", return_value=(Mock(), Mock(pages=[page]))), \
                patch.object(binding, "read_selected_profile_name", return_value="Example Name"), \
                patch.object(binding, "bind_bank_card_feature_one", return_value="payment_methods_opened") as auto_entry, \
                patch.object(binding, "click_payment_methods_navigation") as navigate, \
                patch.object(binding, "click_add_payment_method"), \
                patch.object(binding, "select_card_payment_method", return_value={"selected": True, "clicked": False}), \
                patch.object(binding, "click_card_payment_next"), \
                patch.object(binding, "fill_card_details", return_value={"matched": True, "changed": []}) as fill_card, \
                patch.object(binding, "click_card_save", side_effect=lambda *args, **kwargs: steps.append("save") or submission) as save_once, \
                patch.object(binding, "click_card_done", side_effect=lambda *args, **kwargs: steps.append("done") or {"done_clicked": True, "binding_status": "needs_review"}) as done_once, \
                patch.object(binding, "set_card_as_default", side_effect=lambda *args, **kwargs: steps.append("default") or {"default_clicked": True, "confirmation_clicked": True, "default_done_clicked": True, "default_confirmed": True, "other_defaults_cleared": True}) as set_default, \
                patch.object(binding, "fill_card_details_save_and_done") as submit, \
                patch.object(binding, "edit_business_location_and_currency") as location_edit, \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(binding.open_billing_pages("offline", "1", parameters, save_card=True), 0)
        self.assertIn("换卡成功", output.getvalue())
        self.assertNotIn(self.payload['card_no'], output.getvalue())
        auto_entry.assert_called_once_with(page, parameters | {"name_on_card": "Example Name"})
        location_edit.assert_not_called()
        submit.assert_not_called()
        navigate.assert_not_called()
        fill_card.assert_called_once()
        save_once.assert_called_once_with(page, fill_card.call_args.args[1], result_timeout=120)
        done_once.assert_called_once_with(page, submission, ready_timeout=120)
        set_default.assert_called_once_with(page, fill_card.call_args.args[1], loading_timeout=120)
        self.assertEqual(steps, ["save", "done", "default"])

    def test_queue_check_is_read_only_and_blocks_only_active_same_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tasks.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE approval_tasks (status TEXT, payload TEXT)")
                db.execute("INSERT INTO approval_tasks VALUES (?,?)", ("success", json.dumps({"environment_id": "target"})))
                db.execute("INSERT INTO approval_tasks VALUES (?,?)", ("needs_review", json.dumps({"environment_id": "target"})))
                db.execute("INSERT INTO approval_tasks VALUES (?,?)", ("processing", json.dumps({"environment_ids": ["other"]})))
                db.commit()
            before = path.read_bytes()
            manual.ensure_environment_available("target", path)
            self.assertEqual(path.read_bytes(), before)
            with self.assertRaises(BillingLocationReview):
                manual.ensure_environment_available("other", path)

    def test_second_save_uncertainty_stops_without_retry_or_done(self):
        parameters = push_to_binding_parameters(self.payload)
        page = Mock(url=binding.build_billing_url(parameters))
        page.is_closed.return_value = False
        page.goto.return_value.status = 200
        with patch.object(binding, "sync_playwright"), \
                patch.object(binding, "connect_environment", return_value=(Mock(), Mock(pages=[page]))), \
                patch.object(binding, "read_selected_profile_name", return_value="Example Name"), \
                patch.object(binding, "click_payment_methods_navigation", return_value="payment_methods_opened"), \
                patch.object(binding, "click_add_payment_method"), \
                patch.object(binding, "select_card_payment_method", return_value={"selected": True, "clicked": False}), \
                patch.object(binding, "click_card_payment_next"), \
                patch.object(binding, "fill_card_details", return_value={"matched": True, "changed": []}), \
                patch.object(binding, "click_card_save", side_effect=BillingLocationReview("Save 已尝试提交，结果待核查")) as save_once, \
                patch.object(binding, "click_card_done") as done_once, \
                patch.object(binding, "fill_card_details_save_and_done") as save_and_done, \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(binding.open_billing_pages("offline", "1", parameters, save_card=True, entry_mode="second"), 1)
        save_once.assert_called_once()
        done_once.assert_not_called()
        save_and_done.assert_not_called()
        self.assertIn("结果待核查", output.getvalue())
        self.assertNotIn(self.payload['card_no'], output.getvalue())

    def test_second_done_uncertainty_does_not_resubmit_save_or_retry_done(self):
        parameters = push_to_binding_parameters(self.payload)
        page = Mock(url=binding.build_billing_url(parameters))
        page.is_closed.return_value = False
        page.goto.return_value.status = 200
        submission = {"save_clicked": True, "save_step": "card_done_ready", "done_marker": "current-submission"}
        with patch.object(binding, "sync_playwright"), \
                patch.object(binding, "connect_environment", return_value=(Mock(), Mock(pages=[page]))), \
                patch.object(binding, "read_selected_profile_name", return_value="Example Name"), \
                patch.object(binding, "click_payment_methods_navigation", return_value="payment_methods_opened"), \
                patch.object(binding, "click_add_payment_method"), \
                patch.object(binding, "select_card_payment_method", return_value={"selected": True, "clicked": False}), \
                patch.object(binding, "click_card_payment_next"), \
                patch.object(binding, "fill_card_details", return_value={"matched": True, "changed": []}), \
                patch.object(binding, "click_card_save", return_value=submission) as save_once, \
                patch.object(binding, "click_card_done", side_effect=BillingLocationReview("Done 已尝试点击，结果待核查")) as done_once, \
                patch.object(binding, "fill_card_details_save_and_done") as first_flow, \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(binding.open_billing_pages("offline", "1", parameters, save_card=True, entry_mode="second"), 1)
        save_once.assert_called_once()
        done_once.assert_called_once_with(page, submission, ready_timeout=120)
        first_flow.assert_not_called()
        self.assertIn("结果待核查", output.getvalue())

    def test_second_default_uncertainty_does_not_resubmit_card_or_retry_steps(self):
        parameters = push_to_binding_parameters(self.payload)
        page = Mock(url=binding.build_billing_url(parameters))
        page.is_closed.return_value = False
        page.goto.return_value.status = 200
        submission = {"save_clicked": True, "save_step": "card_done_ready", "done_marker": "current-submission"}
        with patch.object(binding, "sync_playwright"), \
                patch.object(binding, "connect_environment", return_value=(Mock(), Mock(pages=[page]))), \
                patch.object(binding, "read_selected_profile_name", return_value="Example Name"), \
                patch.object(binding, "bind_bank_card_feature_one", return_value="payment_methods_opened"), \
                patch.object(binding, "click_add_payment_method"), \
                patch.object(binding, "select_card_payment_method", return_value={"selected": True, "clicked": False}), \
                patch.object(binding, "click_card_payment_next"), \
                patch.object(binding, "fill_card_details", return_value={"matched": True, "changed": []}), \
                patch.object(binding, "click_card_save", return_value=submission) as save_once, \
                patch.object(binding, "click_card_done", return_value={"done_clicked": True}) as done_once, \
                patch.object(binding, "set_card_as_default", side_effect=BillingLocationReview("默认状态未确认，停止待核查")) as set_default, \
                patch.object(sys, "stdout", io.StringIO()) as output:
            self.assertEqual(binding.open_billing_pages("offline", "1", parameters, save_card=True), 1)
        save_once.assert_called_once()
        done_once.assert_called_once_with(page, submission, ready_timeout=120)
        set_default.assert_called_once()
        self.assertIn("待核查", output.getvalue())


if __name__ == "__main__":
    unittest.main()
