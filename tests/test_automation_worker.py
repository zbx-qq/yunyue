import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import automation
from approval_queue import ReviewRequired, RetryableTaskError


class AutomationWorkerTests(unittest.TestCase):
    def setUp(self):
        # 本模块模拟浏览器；实际控制通道超时在真实浏览器回归测试中验证。
        wrapper = patch.object(automation, 'bounded_browser_call',
                               side_effect=lambda target, method, *args, timeout=3, **kwargs:
                               getattr(target, method)(*args, **kwargs))
        wrapper.start()
        self.addCleanup(wrapper.stop)

    def test_default_cleanup_closes_page_and_environment_for_all_outcomes(self):
        self.assertTrue(automation.KEEP_BROWSER_OPEN)
        for result in ('completed','no_match','needs_review'):
            with self.subTest(result=result):
                page,context=MagicMock(),MagicMock()
                context.new_page.return_value=page
                page.goto.return_value.status=200
                page.is_closed.return_value=False
                def connect(playwright,environment,to_close):
                    to_close.add(environment)
                    return MagicMock(),context
                with patch.object(automation,'sync_playwright'),patch.object(automation,'connect_environment',side_effect=connect), \
                     patch.object(automation,'approve_pending_request',return_value=result,
                                  side_effect=ReviewRequired('2FA needs review') if result=='needs_review' else None) as approve, \
                     patch.object(automation,'adspower_get') as stop:
                    task={'id':1,'environment_ids':['test-env'],'bm_code':'123','temp_email':'target@example.test'}
                    if result=='needs_review':
                        with self.assertRaises(ReviewRequired):automation.execute_task(task,MagicMock(),MagicMock())
                    else:automation.execute_task(task,MagicMock(),MagicMock())
                page.close.assert_called_once()
                stop.assert_not_called()
                self.assertEqual(approve.call_args.kwargs['environment_id'],'test-env')

    def test_wrapper_passes_task_email_and_original_business_url(self):
        page, checkpoint, provider = MagicMock(), MagicMock(), MagicMock()
        task = {"id": 1, "bm_code": "123", "temp_email": "target@example.test"}
        with patch.object(automation, "run_approval", return_value="completed") as run:
            self.assertEqual(automation.approve_pending_request(page, checkpoint, task, provider), "completed")
        args = run.call_args.args
        self.assertEqual(args[:4], (page, task, checkpoint, provider))
        self.assertEqual(args[5], "https://business.facebook.com/latest/settings/requests?business_id=123")

    def test_environment_remark_is_selected_by_exact_environment_id(self):
        with patch.object(automation, "adspower_get", return_value={"list": [
            {"user_id": "other-env", "remark": "wrong"},
            {"user_id": "test-env", "remark": "correct"}]}):
            self.assertEqual(automation.get_environment_remark("test-env"), "correct")

    def test_outcome_is_saved_before_page_and_environment_close(self):
        events = []
        page, context = MagicMock(), MagicMock()
        context.new_page.return_value = page
        page.goto.return_value.status = 200
        page.is_closed.return_value = False
        page.close.side_effect = lambda: events.append("page-close")
        def connect(playwright, environment, to_close):
            to_close.add(environment)
            return MagicMock(), context
        with patch.object(automation, "KEEP_BROWSER_OPEN", False), patch.object(automation, "sync_playwright"), patch.object(automation, "connect_environment", side_effect=connect), \
             patch.object(automation, "approve_pending_request", return_value="completed"), \
             patch.object(automation, "adspower_get", side_effect=lambda *_: events.append("environment-close")):
            automation.execute_task({"id": 1, "environment_id": "test-env", "bm_code": "123", "temp_email": "target@example.test"}, lambda: None,
                                    lambda status, remark: events.append("persist-" + status))
        self.assertEqual(events, ["persist-1", "page-close", "environment-close"])

    def test_error_still_closes_owned_environment(self):
        page, context = MagicMock(), MagicMock()
        context.new_page.return_value = page
        page.goto.side_effect = ValueError("page failed")
        page.is_closed.return_value = False
        def connect(playwright, environment, to_close):
            to_close.add(environment)
            return MagicMock(), context
        with patch.object(automation, "KEEP_BROWSER_OPEN", False), patch.object(automation, "sync_playwright"), patch.object(automation, "connect_environment", side_effect=connect), \
             patch.object(automation, "adspower_get") as stop:
            outcome = MagicMock()
            automation.execute_task({"id": 1, "environment_id": "test-env", "bm_code": "123", "temp_email": "target@example.test"}, lambda: None, outcome)
            self.assertEqual(outcome.call_args.args[0], "2")
            self.assertIn("page failed", outcome.call_args.args[1])
        page.close.assert_called_once()
        stop.assert_called_once_with("/api/v1/browser/stop", {"user_id": "test-env"})

    def test_default_policy_closes_task_page_but_keeps_environment(self):
        for result in ("completed", "no_match", "exception"):
            with self.subTest(result=result):
                page, context, saved = MagicMock(), MagicMock(), MagicMock()
                context.new_page.return_value = page
                page.goto.return_value.status = 200
                page.is_closed.return_value = False
                page.url = "https://fixture.invalid/requests"
                def connect(playwright, environment, to_close):
                    to_close.add(environment)
                    return MagicMock(), context
                with patch.object(automation, "KEEP_BROWSER_OPEN", True), patch.object(automation, "sync_playwright"), \
                     patch.object(automation, "connect_environment", side_effect=connect), \
                     patch.object(automation, "approve_pending_request", return_value=result,
                                  side_effect=ValueError("page failed") if result == "exception" else None), \
                     patch.object(automation, "adspower_get") as stop:
                    task = {"id": 1, "environment_id": "test-env", "bm_code": "123", "temp_email": "target@example.test"}
                    automation.execute_task(task, MagicMock(), saved)
                    self.assertEqual(saved.call_args.args[0], "1" if result == "completed" else "2")
                    if result == "exception":
                        self.assertIn("page failed", saved.call_args.args[1])
                page.close.assert_called_once()
                stop.assert_not_called()

    def run_environments(self, behavior):
        opened, remarks = [], []
        outcome, checkpoint = MagicMock(), MagicMock()
        def connect(playwright, environment, to_close):
            opened.append(environment)
            to_close.add(environment)
            page, context = MagicMock(), MagicMock()
            page.env = environment
            page.goto.return_value.status = 200
            page.is_closed.return_value = False
            page.url = "https://fixture.invalid/requests"
            context.new_page.return_value = page
            return MagicMock(), context
        def approve(page, confirming, task, provider, **kwargs):
            provider()
            return behavior(page.env, confirming)
        def remark(environment):
            remarks.append(environment)
            return "fake-remark"
        with patch.object(automation,"sync_playwright"), patch.object(automation,"KEEP_BROWSER_OPEN",True), \
             patch.object(automation,"connect_environment",side_effect=connect), \
             patch.object(automation,"approve_pending_request",side_effect=approve), \
             patch.object(automation,'verify_approval_result',return_value=False), \
             patch.object(automation,"get_environment_remark",side_effect=remark):
            task={"id":1,"environment_ids":["env-1","env-2","env-3"],"bm_code":"123","temp_email":"target@example.test"}
            self.last_opened, self.last_outcome, self.last_checkpoint = opened, outcome, checkpoint
            automation.execute_task(task,checkpoint,outcome)
        return opened,remarks,outcome,checkpoint

    def test_first_success_stops_remaining_environments(self):
        def approve(env,confirm):
            confirm()
            return "completed"
        opened,remarks,outcome,checkpoint=self.run_environments(approve)
        self.assertEqual(opened,["env-1"])
        self.assertEqual(remarks,["env-1"])
        outcome.assert_called_once_with("1","")
        checkpoint.assert_called_once()

    def test_no_match_then_success_uses_each_environments_own_remark(self):
        def approve(env,confirm):
            if env=="env-1": return "no_match"
            confirm()
            return "completed"
        opened,remarks,outcome,_=self.run_environments(approve)
        self.assertEqual(opened,["env-1","env-2"])
        self.assertEqual(remarks,opened)
        outcome.assert_called_once_with("1","")

    def test_all_environments_fail_reports_one_aggregated_failure(self):
        opened,_,outcome,checkpoint=self.run_environments(lambda *_:"no_match")
        self.assertEqual(opened,["env-1","env-2","env-3"])
        outcome.assert_called_once()
        self.assertEqual(outcome.call_args.args[0],"2")
        for env in opened: self.assertIn(env,outcome.call_args.args[1])
        checkpoint.assert_not_called()

    def test_preconfirmation_error_tries_next_environment(self):
        def approve(env,confirm):
            if env=="env-1": raise ValueError("account unavailable")
            confirm()
            return "completed"
        opened,_,outcome,_=self.run_environments(approve)
        self.assertEqual(opened,["env-1","env-2"])
        outcome.assert_called_once_with("1","")

    def test_preconfirmation_review_can_fall_back_to_successful_environment(self):
        def approve(env,confirm):
            if env=="env-1": raise ReviewRequired("2FA UI unsupported")
            confirm()
            return "completed"
        opened,_,outcome,_=self.run_environments(approve)
        self.assertEqual(opened,["env-1","env-2"])
        outcome.assert_called_once_with("1","")

    def test_postconfirmation_uncertainty_never_tries_next_environment(self):
        def approve(env,confirm):
            confirm()
            raise ReviewRequired("approval response uncertain")
        with self.assertRaises(ReviewRequired):
            self.run_environments(approve)
        self.assertEqual(self.last_opened,["env-1","env-1"])
        self.last_outcome.assert_not_called()

    def test_connection_retries_use_fresh_addresses_without_restart_if_recovered(self):
        p=MagicMock()
        browser=MagicMock();browser.contexts=[MagicMock()]
        p.chromium.connect_over_cdp.side_effect=[automation.PlaywrightTimeout('timeout'),browser]
        with patch.object(automation,'adspower_get',side_effect=[{'ws':{'puppeteer':'ws://127.0.0.1:1/old'}},{'ws':{'puppeteer':'ws://127.0.0.1:2/new'}}]) as api, \
             patch.object(automation.time,'sleep'):
            result=automation.connect_environment(p,'env',set())
        self.assertIs(result[0],browser)
        self.assertEqual([call.args[0] for call in p.chromium.connect_over_cdp.call_args_list],['ws://127.0.0.1:1/old','ws://127.0.0.1:2/new'])
        self.assertEqual(api.call_count,2)

    def test_three_cdp_faults_restart_once_and_persist_budget(self):
        p=MagicMock();browser=MagicMock();browser.contexts=[MagicMock()]
        p.chromium.connect_over_cdp.side_effect=[automation.PlaywrightTimeout('timeout')]*3+[browser]
        state={};save=MagicMock()
        token=automation.TASK_RUNTIME.set((state,save))
        try:
            with patch.object(automation,'adspower_get',return_value={'ws':{'puppeteer':'ws://127.0.0.1:1/browser'}}) as api, \
                 patch.object(automation,'wait_control_closed'),patch.object(automation.time,'sleep'):
                automation.connect_environment(p,'env',set())
                self.assertEqual(sum(c.args[0].endswith('/stop') for c in api.call_args_list),1)
                save.assert_called_once()
                self.assertEqual(state['restarted_environments'],['env'])
                p.chromium.connect_over_cdp.side_effect=automation.PlaywrightTimeout('timeout')
                with self.assertRaises(RetryableTaskError):automation.connect_environment(p,'env',set())
                self.assertEqual(sum(c.args[0].endswith('/stop') for c in api.call_args_list),1)
        finally:automation.TASK_RUNTIME.reset(token)

    def test_api_outage_does_not_restart_browser(self):
        with patch.object(automation,'adspower_get',side_effect=automation.requests.Timeout('API timeout')) as api,patch.object(automation.time,'sleep'):
            with self.assertRaises(RetryableTaskError):automation.connect_environment(MagicMock(),'env',set())
        self.assertEqual(api.call_count,3)
        self.assertTrue(all(c.args[0].endswith('/start') for c in api.call_args_list))

    def test_control_authorization_denial_does_not_restart_browser(self):
        p=MagicMock()
        p.chromium.connect_over_cdp.side_effect=automation.PlaywrightError('WebSocket error: Unexpected server response: 403')
        with patch.object(automation,'adspower_get',return_value={'ws':{'puppeteer':'ws://127.0.0.1:1/browser'}}) as api:
            with self.assertRaises(ReviewRequired):automation.connect_environment(p,'env',set())
        api.assert_called_once_with('/api/v1/browser/start',{'user_id':'env','ip_tab':0})

    def test_page_load_retries_close_failed_page_and_keep_successful_page(self):
        context=MagicMock();bad,good=MagicMock(),MagicMock()
        context.new_page.side_effect=[bad,good]
        bad.goto.side_effect=automation.PlaywrightTimeout('navigation timeout')
        good.goto.return_value.status=200
        with patch.object(automation.time,'sleep'):
            page=automation.open_task_page(context,'https://fixture.invalid/requests')
        self.assertIs(page,good)
        bad.close.assert_called_once();good.close.assert_not_called()

    def test_final_submission_error_recovers_readonly_without_second_approval(self):
        page,context=MagicMock(),MagicMock();context.new_page.return_value=page
        page.goto.return_value.status=200;page.is_closed.return_value=False
        def connect(p,env,owned):owned.add(env);return MagicMock(),context
        def approve(page,confirm,*args,**kwargs):confirm();raise ReviewRequired('response lost')
        outcome=MagicMock()
        with patch.object(automation,'sync_playwright'),patch.object(automation,'connect_environment',side_effect=connect), \
             patch.object(automation,'approve_pending_request',side_effect=approve) as submit, \
             patch.object(automation,'verify_approval_result',return_value=True) as verify:
            automation.execute_task({'id':1,'environment_ids':['env','later'],'bm_code':'123','temp_email':'target@example.test'},MagicMock(),outcome)
        submit.assert_called_once();verify.assert_called_once();outcome.assert_called_once_with('1','')

    def test_all_preconfirmation_review_cases_preserve_manual_review(self):
        def approve(*_):
            raise ReviewRequired("2FA requires manual review")
        with self.assertRaises(ReviewRequired):
            self.run_environments(approve)
        self.assertEqual(self.last_opened,["env-1","env-2","env-3"])
        self.last_outcome.assert_not_called()


if __name__ == "__main__":
    unittest.main()
