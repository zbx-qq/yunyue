"""企业和税务 Edit 的离线浏览器测试，不连接 AdsPower 或生产队列。"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
stub = types.ModuleType("shared.adspower")
stub.connect_environment = Mock(side_effect=AssertionError("禁止连接真实环境"))
spec = importlib.util.spec_from_file_location("offline_binding_steps", PROJECT / "billing" / "binding.py")
binding = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"shared.adspower": stub}):
    spec.loader.exec_module(binding)


FIXTURE = """<!doctype html><div role="dialog" id="summary">
<h2>Add payment information</h2>
<div><div><span>Business location and currency</span></div>
<div role="button" tabindex="0" onclick="window.otherClicks++">Edit</div></div>
<div id="tax-region"><div><div><span>Business and tax info</span></div><div>Example address</div></div>
<div role="button" tabindex="0" id="tax-edit" onclick="openTax()"><div><span>Edit</span></div></div>
<button hidden onclick="window.otherClicks++">Edit</button></div>
<div>Add payment method</div><button onclick="window.nextClicks++">Next</button></div>
<div role="dialog" hidden><h2>Add payment information</h2><div>Business and tax info</div><button>Edit</button></div>
<script>
window.taxClicks=0;window.otherClicks=0;window.nextClicks=0;
function openTax(){window.taxClicks++;document.getElementById('summary').hidden=true;
document.body.insertAdjacentHTML('beforeend','<div role="dialog">Business information editor</div>');}
</script>"""


class BillingTaxInfoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.page.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=FIXTURE))
        self.parameters = {"asset_id": "123", "business_id": "456"}
        self.page.goto(binding.build_billing_url(self.parameters))
        self.expected_tax_clicks = 0

    def tearDown(self):
        self.assertEqual(self.page.evaluate("window.taxClicks"), self.expected_tax_clicks)
        self.assertEqual(self.page.evaluate("window.otherClicks"), 0)
        self.assertEqual(self.page.evaluate("window.nextClicks"), 0)
        stub.connect_environment.assert_not_called()
        self.page.close()

    def test_clicks_only_tax_edit_and_ignores_hidden_duplicates(self):
        result = binding.edit_business_and_tax_info(self.page, self.parameters)
        self.expected_tax_clicks = 1
        self.assertEqual(result, "business_tax_edit_clicked")
        self.assertTrue(self.page.get_by_text("Business information editor", exact=True).is_visible())

    def test_direct_location_editor_does_not_wait_for_overview_or_click(self):
        self.page.evaluate("""() => {
            document.getElementById('summary').hidden=true;
            document.body.insertAdjacentHTML('beforeend', '<div role="dialog"><h2>Select location and currency</h2><span>Country/region</span><h3>Set time zone</h3><button onclick="window.nextClicks++">Next</button></div>');
        }""")
        self.assertEqual(binding.edit_business_location_and_currency(self.page, self.parameters), "location_editor_already_open")

    def test_duplicate_direct_location_editors_stop(self):
        self.page.evaluate("""() => {
            document.getElementById('summary').hidden=true;
            for(let i=0;i<2;i++) document.body.insertAdjacentHTML('beforeend', '<div role="dialog"><h2>Select location and currency</h2><span>Country/region</span><h3>Set time zone</h3></div>');
        }""")
        with self.assertRaises(binding.BindingStepUncertain):
            binding.edit_business_location_and_currency(self.page, self.parameters)

    def test_missing_tax_edit_never_falls_back_to_location_edit(self):
        self.page.evaluate("document.getElementById('tax-edit').remove();document.querySelector('#tax-region button').remove()")
        with self.assertRaises(binding.BindingStepUncertain):
            binding.edit_business_and_tax_info(self.page, self.parameters)

    def test_duplicate_visible_tax_edits_stop(self):
        self.page.evaluate("document.getElementById('tax-region').insertAdjacentHTML('beforeend','<button>Edit</button>')")
        with self.assertRaises(binding.BindingStepUncertain):
            binding.edit_business_and_tax_info(self.page, self.parameters)

    def test_wrong_account_stops_before_edit(self):
        with self.assertRaises(binding.BindingStepUncertain):
            binding.edit_business_and_tax_info(self.page, {"asset_id": "999", "business_id": "456"})

    def test_disabled_tax_edit_stops_without_click(self):
        self.page.evaluate("document.getElementById('tax-edit').setAttribute('aria-disabled','true')")
        with self.assertRaises(binding.BindingStepUncertain):
            binding.edit_business_and_tax_info(self.page, self.parameters, timeout=0.2)

    def test_uncertain_click_result_does_not_repeat(self):
        self.page.evaluate("() => {document.getElementById('tax-edit').onclick=()=>window.taxClicks++;}")
        self.expected_tax_clicks = 1
        with self.assertRaises(binding.BindingStepUncertain):
            binding.edit_business_and_tax_info(self.page, self.parameters, timeout=0.2)

    def test_default_flow_runs_tax_edit_after_location_next(self):
        calls = []
        parameters = {**self.parameters, "country": "Canada", "currency": "Canadian Dollars",
                      "timezone": "Toronto, America (GMT-05:00)", "street_address_1": "Example street",
                      "city": "Example city", "state": "Ontario", "zip_code": "A1A 1A1",
                      "card_number": "4" + "1" * 15,
                      "expiry": "12/30", "cvv": "0" * 3}
        context = Mock()
        context.pages = [self.page]
        connection = Mock(return_value=(Mock(), context))
        with patch.object(binding, "connect_environment", connection), \
                patch.object(binding, "sync_playwright") as runtime, \
                patch.object(binding, "read_selected_profile_name", side_effect=lambda *args: calls.append("read-profile-name") or "Example Profile"), \
                patch.object(binding, "bind_bank_card_feature_one", side_effect=lambda *args: calls.append("get-started")), \
                patch.object(binding, "edit_business_location_and_currency", side_effect=lambda *args: calls.append("location-edit")), \
                patch.object(binding, "set_location_and_next", side_effect=lambda *args: calls.append("location-next") or
                             {"matched": True, "changed": []}), \
                patch.object(binding, "set_business_info_and_save", side_effect=lambda *args: calls.append("fill-and-save-business") or
                             {"matched": True, "changed": [], "save_step": "business_save_returned_to_overview"}), \
                patch.object(binding, "select_card_and_next", side_effect=lambda *args: calls.append("select-card-and-next") or
                             {"selected": True, "clicked": False, "next_step": "payment_method_overview_exited"}), \
                patch.object(binding, "fill_card_details", side_effect=lambda *args: calls.append("fill-card") or
                             {"matched": True, "changed": [], "save_clicked": False}) as fill_card:
            result = binding.open_billing_pages("offline-test", "1", parameters)
        self.expected_tax_clicks = 1
        self.assertEqual(result, 0)
        self.assertEqual(calls, ["read-profile-name", "get-started", "location-edit", "location-next", "fill-and-save-business", "select-card-and-next", "fill-card"])
        self.assertEqual(fill_card.call_args.args[1]['name_on_card'], 'Example Profile')
        self.assertNotIn('name_on_card', parameters)


if __name__ == "__main__":
    unittest.main()
