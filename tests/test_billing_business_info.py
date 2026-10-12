import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from billing_business_info import (BillingBusinessInfoReview, business_info_targets, read_business_info,
                                   set_business_info, click_business_save, set_business_info_and_save)


FIXTURE = """<!doctype html><div role="dialog">
<h2>Business Info</h2>
<input aria-label="Business name" value="Keep business name">
<label for="random-address-1">Street address 1</label><input id="random-address-1" value="Beach" oninput="edited('street_address_1')">
<label for="random-address-2">Street address 2 (optional)</label><input id="random-address-2" value="Keep second line">
<label for="random-city">City or town</label><input id="random-city" value="Miami" oninput="edited('city')">
<div role="combobox" aria-controls="random-state-list" onclick="showStates()"><span>State</span><span id="selected-state">Florida</span></div>
<div role="listbox" id="random-state-list" aria-hidden="true" style="display:none">
<div role="option" onclick="chooseState(this)">Florida</div><div role="option" onclick="chooseState(this)">New York</div></div>
<label for="random-postal">ZIP code</label><input id="random-postal" type="text" value="33140" oninput="edited('zip_code')">
<button onclick="window.saves++">Save</button></div>
<div hidden role="dialog"><h2>Business Info</h2><label for="wrong-city">City or town</label><input id="wrong-city" value="Hidden"></div>
<div role="listbox" hidden><div role="option">New York</div></div>
<script>
window.saves=0;window.edits=[];window.opened=0;
function edited(field){window.edits.push(field);}
function showStates(){window.opened++;const list=document.getElementById('random-state-list');list.style.display='block';list.setAttribute('aria-hidden','false');}
function chooseState(option){
 document.getElementById('selected-state').innerText=option.innerText;window.edits.push('state');
 option.parentElement.style.display='none';option.parentElement.setAttribute('aria-hidden','true');
 if(window.resetOnState){
  for(const id of ['random-address-1','random-city','random-postal']){
   const input=document.getElementById(id);input.value='';
   const label=document.querySelector('label[for="'+id+'"]');
   input.id=id+'-rerendered';label.htmlFor=input.id;
  }
 }
}
</script>"""


class BillingBusinessInfoTests(unittest.TestCase):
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
        self.page.route("**/*", lambda route: route.abort())
        self.page.set_content(FIXTURE)
        self.expected_saves = 0
        self.targets = {"street_address_1": "123 Example Road", "city": "Example City",
                        "state": "New York", "zip_code": "00123"}

    def tearDown(self):
        self.assertEqual(self.page.evaluate("window.saves"), self.expected_saves)
        self.assertEqual(self.page.get_by_label("Business name", exact=True).input_value(), "Keep business name")
        self.assertEqual(self.page.get_by_label("Street address 2 (optional)", exact=True).input_value(), "Keep second line")
        self.page.close()

    def test_reads_only_four_scoped_controls_with_dynamic_labels(self):
        fields = read_business_info(self.page)["fields"]
        self.assertEqual(set(fields), set(self.targets))
        self.assertEqual(fields["city"]["value"], "Miami")

    def test_fills_all_targets_and_preserves_leading_zero(self):
        result = set_business_info(self.page, self.targets)
        self.assertTrue(result["matched"])
        self.assertEqual(result["current"], self.targets)
        self.assertEqual(result["changed"], ["state", "street_address_1", "city", "zip_code"])

    def test_equal_values_do_not_fill_or_open_dropdown(self):
        targets = {"street_address_1": "Beach", "city": "Miami", "state": "Florida", "zip_code": "33140"}
        result = set_business_info(self.page, targets)
        self.assertEqual(result["changed"], [])
        self.assertEqual(self.page.evaluate("window.edits"), [])
        self.assertEqual(self.page.evaluate("window.opened"), 0)

    def test_only_changes_different_zip_code(self):
        targets = {"street_address_1": "Beach", "city": "Miami", "state": "Florida", "zip_code": "00123"}
        result = set_business_info(self.page, targets)
        self.assertEqual(result["changed"], ["zip_code"])
        self.assertEqual(self.page.evaluate("window.edits"), ["zip_code"])

    def test_missing_target_stops_before_partial_changes(self):
        with self.assertRaises(BillingBusinessInfoReview):
            set_business_info(self.page, {"city": "Example City"})
        self.assertEqual(self.page.evaluate("window.edits"), [])
        self.assertEqual(self.page.evaluate("window.opened"), 0)

    def test_integer_zip_code_rejected_without_guessing_zero(self):
        with self.assertRaises(BillingBusinessInfoReview):
            set_business_info(self.page, {**self.targets, "zip_code": 123})
        self.assertEqual(self.page.evaluate("window.opened"), 0)

    def test_missing_state_option_stops_without_filling_address(self):
        with self.assertRaises(BillingBusinessInfoReview):
            set_business_info(self.page, {**self.targets, "state": "Unknown State"})
        self.assertEqual(self.page.evaluate("window.edits"), [])

    def test_duplicate_state_option_stops_without_choosing(self):
        self.page.evaluate("""document.getElementById('random-state-list').insertAdjacentHTML(
            'beforeend','<div role="option">New York</div>')""")
        with self.assertRaises(BillingBusinessInfoReview):
            set_business_info(self.page, self.targets)
        self.assertEqual(self.page.evaluate("window.edits"), [])

    def test_readonly_field_stops_before_state_change(self):
        self.page.evaluate("document.getElementById('random-postal').readOnly=true")
        with self.assertRaises(BillingBusinessInfoReview):
            set_business_info(self.page, self.targets)
        self.assertEqual(self.page.evaluate("window.edits"), [])
        self.assertEqual(self.page.evaluate("window.opened"), 0)

    def test_state_change_rechecks_reset_inputs_and_dynamic_ids(self):
        for field, label in (("street_address_1", "Street address 1"), ("city", "City or town"), ("zip_code", "ZIP code")):
            self.page.get_by_label(label, exact=True).and_(self.page.locator(":visible")).fill(self.targets[field])
        self.page.evaluate("window.resetOnState=true;window.edits=[]")
        result = set_business_info(self.page, self.targets)
        self.assertEqual(result["current"], self.targets)
        self.assertEqual(result["changed"], ["state", "street_address_1", "city", "zip_code"])

    def test_final_mismatch_blocks_following_steps(self):
        self.page.evaluate("""() => {document.getElementById('random-postal').oninput=()=>{
            window.edits.push('zip_code');document.getElementById('random-address-1').value='Reverted address';};}""")
        with self.assertRaises(BillingBusinessInfoReview):
            set_business_info(self.page, self.targets)

    def test_field_mapping_and_explicit_state_alias(self):
        parameters = {"line1": self.targets["street_address_1"], "town": self.targets["city"],
                      "province": "NY", "postal": "00123"}
        mapping = {"street_address_1": "line1", "city": "town", "state": "province", "zip_code": "postal"}
        result = set_business_info(self.page, parameters, mapping, {"NY": "New York"})
        self.assertEqual(result["current"], self.targets)
        self.assertEqual(business_info_targets(parameters, mapping, {"NY": "New York"}), self.targets)

    def prepare_save_transition(self):
        self.page.evaluate("""() => {
            document.querySelector('button').onclick=()=>{
                window.saves++;
                document.querySelector('[role=dialog]').hidden=true;
                document.body.insertAdjacentHTML('beforeend',
                    '<div role="dialog"><h2>Add payment information</h2><div>Business and tax info</div></div>');
            };
        }""")

    def test_fill_then_save_uses_scoped_button_and_returns_to_overview(self):
        self.prepare_save_transition()
        self.page.evaluate("""document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.saves+=100">Save</button><button hidden>Save</button>')""")
        result = set_business_info_and_save(self.page, self.targets)
        self.expected_saves = 1
        self.assertEqual(result["current"], self.targets)
        self.assertEqual(result["save_step"], "business_save_returned_to_overview")

    def test_save_waits_until_button_enabled(self):
        self.prepare_save_transition()
        set_business_info(self.page, self.targets)
        self.page.evaluate("""() => {const button=document.querySelector('button');button.disabled=true;
            setTimeout(()=>button.disabled=false,150);}""")
        click_business_save(self.page, self.targets, timeout=2)
        self.expected_saves = 1

    def test_save_rechecks_values_while_waiting_for_button(self):
        set_business_info(self.page, self.targets)
        self.page.evaluate("""() => {document.querySelector('button').disabled=true;
            setTimeout(()=>document.getElementById('random-postal').value='Changed ZIP',100);}""")
        with self.assertRaises(BillingBusinessInfoReview):
            click_business_save(self.page, self.targets, timeout=2)

    def test_mismatched_values_block_save(self):
        with self.assertRaises(BillingBusinessInfoReview):
            click_business_save(self.page, self.targets)

    def test_duplicate_visible_save_buttons_block_click(self):
        set_business_info(self.page, self.targets)
        self.page.evaluate("document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend','<button>Save</button>')")
        with self.assertRaises(BillingBusinessInfoReview):
            click_business_save(self.page, self.targets)

    def test_disabled_save_stops_without_click(self):
        set_business_info(self.page, self.targets)
        self.page.evaluate("document.querySelector('button').setAttribute('aria-disabled','true')")
        with self.assertRaises(BillingBusinessInfoReview):
            click_business_save(self.page, self.targets, timeout=0.2)

    def test_uncertain_save_result_does_not_repeat_click(self):
        set_business_info(self.page, self.targets)
        self.expected_saves = 1
        with self.assertRaises(BillingBusinessInfoReview):
            click_business_save(self.page, self.targets, timeout=0.2)

    def test_disappearing_editor_alone_does_not_confirm_save(self):
        set_business_info(self.page, self.targets)
        self.page.evaluate("""() => {document.querySelector('button').onclick=()=>{
            window.saves++;document.querySelector('[role=dialog]').hidden=true;};}""")
        self.expected_saves = 1
        with self.assertRaises(BillingBusinessInfoReview):
            click_business_save(self.page, self.targets, timeout=0.2)


if __name__ == "__main__":
    unittest.main()
