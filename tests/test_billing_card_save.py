"""最终 Save 的离线测试：只点一次，无法确认结果时停止，使用虚构卡信息。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from billing_card_details import (BillingCardDetailsReview, fill_card_details,
                                 click_card_save, fill_card_details_and_save)
from test_billing_card_details import FIXTURE


class BillingCardSaveTests(unittest.TestCase):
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
        self.page.route('**/*', lambda route: route.abort())
        self.page.set_content(FIXTURE)
        self.targets = {'name_on_card': 'Example Name', 'card_number': '4'+'1'*15,
                        'expiry': '12/30', 'cvv': '0'*3}
        self.expected_saves = 0

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.saves'), self.expected_saves)
        self.page.close()

    def exit_on_save(self):
        self.page.evaluate("""() => {document.querySelector('[role=dialog] button').onclick=function(){
            window.saves++;this.closest('[role=dialog]').hidden=true;
            document.body.insertAdjacentHTML('beforeend','<div role="dialog">Security verification</div>');
        };}""")

    def test_complete_fill_then_one_scoped_save_reports_submission_pending_review(self):
        self.exit_on_save()
        self.page.evaluate("""document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.saves+=100">Save</button><button hidden>Save</button>')""")
        result = fill_card_details_and_save(self.page, self.targets, timeout=2)
        self.expected_saves = 1
        self.assertTrue(result['save_clicked'])
        self.assertEqual(result['save_step'], 'card_form_exited')
        self.assertEqual(result['binding_status'], 'needs_review')
        self.assertNotIn(self.targets['card_number'], str(result))

    def test_mismatched_field_blocks_save(self):
        fill_card_details(self.page, self.targets)
        self.page.get_by_label('MM/YY', exact=True).fill('')
        with self.assertRaises(BillingCardDetailsReview):
            click_card_save(self.page, self.targets, timeout=0.3)

    def test_validation_error_before_save_blocks_click(self):
        fill_card_details(self.page, self.targets)
        self.page.get_by_label('CVV', exact=True).evaluate("e=>e.setAttribute('aria-invalid','true')")
        with self.assertRaises(BillingCardDetailsReview):
            click_card_save(self.page, self.targets, timeout=0.3)

    def test_duplicate_visible_save_buttons_block_submission(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate("document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend','<button>Save</button>')")
        with self.assertRaises(BillingCardDetailsReview):
            click_card_save(self.page, self.targets, timeout=0.3)

    def test_save_waits_until_enabled_and_clicks_once(self):
        fill_card_details(self.page, self.targets)
        self.exit_on_save()
        self.page.evaluate("""() => {const button=document.querySelector('[role=dialog] button');
            button.disabled=true;setTimeout(()=>button.disabled=false,150);}""")
        click_card_save(self.page, self.targets, timeout=2)
        self.expected_saves = 1

    def test_disabled_save_is_not_clicked(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate("document.querySelector('[role=dialog] button').setAttribute('aria-disabled','true')")
        with self.assertRaises(BillingCardDetailsReview):
            click_card_save(self.page, self.targets, timeout=0.2)

    def test_fields_are_rechecked_while_waiting_for_save(self):
        fill_card_details(self.page, self.targets)
        self.exit_on_save()
        self.page.evaluate("""() => {const button=document.querySelector('[role=dialog] button');
            button.disabled=true;setTimeout(()=>{document.getElementById('random-card-expiry').value='';button.disabled=false},100);}""")
        with self.assertRaises(BillingCardDetailsReview):
            click_card_save(self.page, self.targets, timeout=2)

    def test_uncertain_save_result_never_repeats_click(self):
        fill_card_details(self.page, self.targets)
        self.expected_saves = 1
        with self.assertRaisesRegex(BillingCardDetailsReview, '不重复点击'):
            click_card_save(self.page, self.targets, timeout=0.2)

    def test_extended_processing_wait_still_stops_at_its_limit_without_retry(self):
        fill_card_details(self.page, self.targets)
        self.expected_saves = 1
        with self.assertRaisesRegex(BillingCardDetailsReview, '不重复点击'):
            click_card_save(self.page, self.targets, timeout=2, result_timeout=0.2)

    def test_error_during_extended_processing_stops_without_resubmission(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate('''() => {
            document.querySelector('[role=dialog] button').onclick=function(){
                window.saves++;this.disabled=true;
                const root=this.closest('[role=dialog]');
                setTimeout(()=>root.insertAdjacentHTML('beforeend','<div role="alert">Private server error</div>'),500);
            };
        }''')
        self.expected_saves = 1
        with self.assertRaisesRegex(BillingCardDetailsReview, '校验错误') as result:
            click_card_save(self.page, self.targets, timeout=0.3, result_timeout=2)
        self.assertNotIn('Private server error', str(result.exception))

    def test_post_save_error_is_redacted_and_never_retried(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate("""() => {document.querySelector('[role=dialog] button').onclick=function(){
            window.saves++;document.getElementById('random-card-cvv').setAttribute('aria-invalid','true');
            this.closest('[role=dialog]').insertAdjacentHTML('beforeend','<div role="alert">Private error details</div>');
        };}""")
        self.expected_saves = 1
        with self.assertRaises(BillingCardDetailsReview) as result:
            click_card_save(self.page, self.targets, timeout=2)
        self.assertNotIn('Private error details', str(result.exception))
        self.assertNotIn(self.targets['card_number'], str(result.exception))

    def test_remounted_card_form_is_not_considered_submitted_successfully(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate("""() => {document.querySelector('[role=dialog] button').onclick=function(){
            window.saves++;const form=this.closest('[role=dialog]');const replacement=form.cloneNode(true);
            form.replaceWith(replacement);
        };}""")
        self.expected_saves = 1
        with self.assertRaises(BillingCardDetailsReview):
            click_card_save(self.page, self.targets, timeout=0.2)

    def test_browser_error_does_not_expose_card_data(self):
        page = Mock()
        page.evaluate.side_effect = PlaywrightError(self.targets['card_number']+' '+self.targets['cvv'])
        with self.assertRaises(BillingCardDetailsReview) as result:
            click_card_save(page, self.targets, timeout=0.2)
        self.assertNotIn(self.targets['card_number'], str(result.exception))
        self.assertIsNone(result.exception.__cause__)


if __name__ == '__main__':
    unittest.main()
