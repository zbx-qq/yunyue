import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from billing_card_details import BillingCardDetailsReview, card_details_targets, fill_card_details, _same_value


FIXTURE = """<!doctype html><div role="dialog">
<h2>Debit or credit card</h2><h3>Card details</h3>
<label for="random-card-name">Name on card</label><input id="random-card-name" type="text" oninput="window.edits.push('name_on_card')">
<label for="random-card-pan">Card number</label><input id="random-card-pan" type="text" inputmode="numeric" oninput="window.edits.push('card_number')">
<label for="random-card-expiry">MM/YY</label><input id="random-card-expiry" type="text" inputmode="numeric" oninput="window.edits.push('expiry')">
<label for="random-card-cvv">CVV</label><input id="random-card-cvv" type="password" inputmode="numeric" oninput="window.edits.push('cvv')">
<button onclick="window.saves++">Save</button></div>
<div role="dialog" hidden><h2>Debit or credit card</h2><h3>Card details</h3>
<label for="hidden-card-pan">Card number</label><input id="hidden-card-pan"></div>
<label for="outside-card-pan">Card number</label><input id="outside-card-pan" value="Keep unrelated field">
<script>window.edits=[];window.saves=0;</script>"""


class BillingCardDetailsTests(unittest.TestCase):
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
        self.targets = {"name_on_card": "Example Name", "card_number": "4" + "1" * 15,
                        "expiry": "12/30", "cvv": "0" * 3}

    def tearDown(self):
        self.assertEqual(self.page.evaluate("window.saves"), 0)
        self.assertEqual(self.page.locator('#outside-card-pan').input_value(), "Keep unrelated field")
        self.page.close()

    def assert_no_sensitive_values(self, value):
        text = str(value)
        self.assertTrue(self.targets['card_number'] not in text, "结果中不得包含卡号")
        self.assertTrue(self.targets['cvv'] not in text, "结果中不得包含 CVV")
        self.assertTrue(self.targets['expiry'] not in text, "结果中不得包含有效期")

    def test_fills_scoped_fields_without_save_or_sensitive_result(self):
        result = fill_card_details(self.page, self.targets)
        self.assertEqual(result['changed'], list(self.targets))
        self.assertTrue(result['matched'])
        self.assertFalse(result['save_clicked'])
        for field, label in (('name_on_card','Name on card'),('card_number','Card number'),('expiry','MM/YY'),('cvv','CVV')):
            actual = self.page.get_by_role('dialog').and_(self.page.locator(':visible')).get_by_label(label, exact=True).input_value()
            self.assertTrue(actual == self.targets[field], "目标输入未正确填写")
        self.assert_no_sensitive_values(result)

    def test_matching_fields_are_not_filled_again(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate("window.edits=[]")
        result = fill_card_details(self.page, self.targets)
        self.assertEqual(result['changed'], [])
        self.assertEqual(self.page.evaluate("window.edits"), [])

    def test_missing_field_stops_before_partial_fill(self):
        with self.assertRaises(BillingCardDetailsReview) as raised:
            fill_card_details(self.page, {'card_number': self.targets['card_number']})
        self.assertEqual(self.page.evaluate('window.edits'), [])
        self.assert_no_sensitive_values(raised.exception)

    def test_numeric_cvv_is_rejected_without_losing_leading_zeros(self):
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, {**self.targets, 'cvv': 0})
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_ambiguous_expiry_format_is_rejected_without_guessing(self):
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, {**self.targets, 'expiry': '30/12'})
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_duplicate_visible_labels_stop(self):
        self.page.evaluate("""document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
            '<label for="another-cvv">CVV</label><input type="password" id="another-cvv">')""")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_readonly_last_field_blocks_all_fills(self):
        self.page.evaluate("document.getElementById('random-card-cvv').readOnly=true")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_ui_card_number_formatting_is_accepted(self):
        self.page.evaluate("""() => {document.getElementById('random-card-pan').oninput=function(){
            window.edits.push('card_number');this.value=this.value.replace(/(.{4})/g,'$1 ').trim();
        };}""")
        spaced = ' '.join(self.targets['card_number'][i:i+4] for i in range(0,16,4))
        result = fill_card_details(self.page, {**self.targets, 'card_number': spaced})
        self.assertTrue(result['matched'])
        self.assert_no_sensitive_values(result)

    def add_zip(self):
        self.page.evaluate("""document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
            `<label for="random-card-zip">ZIP code</label><input id="random-card-zip" required oninput="window.edits.push('zip_code')">`)""")
        self.targets['zip_code'] = '00123'

    def test_nbsp_card_formatting_continues_to_expiry_cvv_and_zip_without_save(self):
        self.add_zip()
        self.page.evaluate(r"""() => {document.getElementById('random-card-pan').oninput=function(){
            window.edits.push('card_number');this.value=this.value.replace(/(.{4})/g,'$1\u00a0').trim();
        };}""")
        result = fill_card_details(self.page, self.targets)
        self.assertEqual(result['changed'], list(self.targets))
        self.assertEqual(self.page.get_by_label('ZIP code', exact=True).input_value(), '00123')
        self.assertEqual(self.page.get_by_label('MM/YY', exact=True).input_value(), self.targets['expiry'])
        self.assertEqual(self.page.get_by_label('CVV', exact=True).input_value(), self.targets['cvv'])
        self.assert_no_sensitive_values(result)

    def test_normalization_does_not_accept_altered_digits_or_nonspace_symbols(self):
        spaced = '\u202f'.join(self.targets['card_number'][i:i+4] for i in range(0,16,4))
        self.assertTrue(_same_value('card_number', spaced, self.targets['card_number']))
        self.assertFalse(_same_value('card_number', spaced+'X', self.targets['card_number']))
        self.assertFalse(_same_value('card_number', '5'+spaced[1:], self.targets['card_number']))

    def test_visible_zip_with_missing_task_data_blocks_all_fills(self):
        self.add_zip()
        self.targets.pop('zip_code')
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_readonly_zip_blocks_all_fills(self):
        self.add_zip()
        self.page.evaluate("document.getElementById('random-card-zip').readOnly=true")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_duplicate_zip_labels_stop_before_any_fill(self):
        self.add_zip()
        self.page.evaluate("""document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
            '<label for="duplicate-zip">ZIP code</label><input id="duplicate-zip">')""")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)
        self.assertEqual(self.page.evaluate('window.edits'), [])

    def test_form_without_zip_is_compatible_with_task_postcode(self):
        self.targets['zip_code'] = '00123'
        result = fill_card_details(self.page, self.targets)
        self.assertTrue(result['matched'])
        self.assertNotIn('zip_code', result['changed'])

    def test_zip_appearing_after_pan_is_filled_and_verified(self):
        self.targets['zip_code'] = '00123'
        self.page.evaluate("""() => {document.getElementById('random-card-pan').oninput=function(){
            window.edits.push('card_number');
            const label=document.createElement('label');label.htmlFor='dynamic-card-zip';label.innerText='ZIP code';
            const input=document.createElement('input');input.id='dynamic-card-zip';input.required=true;
            input.oninput=()=>window.edits.push('zip_code');
            document.querySelector('[role=dialog]').append(label,input);
        };}""")
        result = fill_card_details(self.page, self.targets)
        self.assertIn('zip_code', result['changed'])
        self.assertEqual(self.page.get_by_label('ZIP code', exact=True).input_value(), '00123')

    def test_zip_validation_error_stops_without_save(self):
        self.add_zip()
        self.page.evaluate("document.getElementById('random-card-zip').pattern='[A-Z]+'")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)

    def test_delayed_aria_invalid_blocks_following_step(self):
        self.page.evaluate("""() => {document.getElementById('random-card-cvv').onblur=()=>{
            setTimeout(()=>document.getElementById('random-card-cvv').setAttribute('aria-invalid','true'),100);
        };}""")
        with self.assertRaises(BillingCardDetailsReview) as raised:
            fill_card_details(self.page, self.targets)
        self.assert_no_sensitive_values(raised.exception)

    def test_visible_validation_alert_stops_without_returning_error_text(self):
        self.page.evaluate("""document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
            '<div role="alert">Sensitive validation detail</div>')""")
        with self.assertRaises(BillingCardDetailsReview) as raised:
            fill_card_details(self.page, self.targets)
        self.assertTrue('Sensitive validation detail' not in str(raised.exception))
        self.assert_no_sensitive_values(raised.exception)

    def test_native_validation_error_stops(self):
        self.page.evaluate("document.getElementById('random-card-name').pattern='[A-Z]+'")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)

    def test_final_recheck_detects_previous_field_reset(self):
        self.page.evaluate("""() => {document.getElementById('random-card-cvv').onblur=()=>{
            document.getElementById('random-card-pan').value='';
        };}""")
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details(self.page, self.targets)

    def test_field_mapping_accepts_future_push_schema(self):
        mapping = {'name_on_card':'holder','card_number':'pan','expiry':'valid_until','cvv':'security_code'}
        parameters = {mapping[field]:value for field,value in self.targets.items()}
        result = fill_card_details(self.page, parameters, mapping)
        self.assertTrue(result['matched'])
        self.assertTrue(card_details_targets(parameters,mapping) == self.targets)
        self.assert_no_sensitive_values(result)

    def test_browser_exception_is_redacted_and_context_suppressed(self):
        mock_page = Mock()
        mock_page.evaluate.side_effect = PlaywrightError(self.targets['card_number'] + ' ' + self.targets['cvv'])
        with self.assertRaises(BillingCardDetailsReview) as raised:
            fill_card_details(mock_page, self.targets)
        self.assert_no_sensitive_values(raised.exception)
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)


if __name__ == '__main__':
    unittest.main()
