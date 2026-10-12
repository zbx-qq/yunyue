"""Save 后 Done 的离线测试，不连接真实账户，使用虚构卡信息。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from billing_card_details import (BillingCardDetailsReview, click_card_done, click_card_save,
                                 fill_card_details, fill_card_details_save_and_done)
from test_billing_card_details import FIXTURE


class BillingCardDoneTests(unittest.TestCase):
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
        self.page.evaluate('window.doneClicks=0')
        self.targets = {'name_on_card': 'Example Name', 'card_number': '4' + '1' * 15,
                        'expiry': '12/30', 'cvv': '0' * 3}
        self.expected_saves = self.expected_done = 0

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.saves'), self.expected_saves)
        self.assertEqual(self.page.evaluate('window.doneClicks'), self.expected_done)
        self.page.close()

    def completion_after_save(self, content=None, same_dialog=False):
        content = content or '''<h2>Payment information</h2><div role="button" tabindex="0"
            onclick="window.doneClicks++;this.closest('[role=dialog]').hidden=true"><span>Done</span></div>'''
        self.page.evaluate('''({content,same}) => {
            document.querySelector('[role=dialog] button').onclick=function(){
                window.saves++;
                const original=this.closest('[role=dialog]');
                if(same) original.innerHTML=content;
                else {
                    original.hidden=true;
                    const dialog=document.createElement('div');
                    dialog.setAttribute('role','dialog');dialog.innerHTML=content;
                    document.body.append(dialog);
                }
            };
        }''', {'content': content, 'same': same_dialog})

    def save(self):
        fill_card_details(self.page, self.targets)
        self.expected_saves = 1
        return click_card_save(self.page, self.targets, timeout=2)

    def test_save_then_scoped_done_once_and_exit_still_requires_result_review(self):
        self.completion_after_save()
        self.page.evaluate('''document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.doneClicks+=100">Done</button><button hidden>Done</button>')''')
        self.expected_saves = self.expected_done = 1
        result = fill_card_details_save_and_done(self.page, self.targets, timeout=2)
        self.assertTrue(result['done_clicked'])
        self.assertEqual(result['done_step'], 'done_interface_exited')
        self.assertEqual(result['binding_status'], 'needs_review')
        self.assertNotIn(self.targets['card_number'], str(result))

    def test_done_in_updated_original_dialog_with_old_headings_is_supported(self):
        self.completion_after_save('''<h2>Debit or credit card</h2><h3>Card details</h3>
            <button onclick="window.doneClicks++;this.closest('[role=dialog]').hidden=true">Done</button>''', same_dialog=True)
        submission = self.save()
        self.assertEqual(submission['save_step'], 'card_done_ready')
        self.expected_done = 1
        self.assertTrue(click_card_done(self.page, submission, timeout=2)['done_clicked'])

    def test_done_waits_until_visible_and_enabled(self):
        self.completion_after_save()
        submission = self.save()
        self.page.evaluate('''() => {
            const button=Array.from(document.querySelectorAll('[role=button]')).find(e=>e.innerText.trim()==='Done');
            button.setAttribute('aria-disabled','true');button.hidden=true;
            setTimeout(()=>{button.hidden=false;button.setAttribute('aria-disabled','false')},150);
        }''')
        self.expected_done = 1
        self.assertTrue(click_card_done(self.page, submission, timeout=2)['done_clicked'])

    def test_slow_save_processing_notice_waits_without_resubmission(self):
        fill_card_details(self.page, self.targets)
        self.page.evaluate('''() => {
            document.querySelector('[role=dialog] button').onclick=function(){
                window.saves++;this.disabled=true;
                const original=this.closest('[role=dialog]');
                const notice=document.createElement('div');notice.setAttribute('role','alert');
                notice.textContent="This could take a few minutes. Don't close this screen...";
                original.append(notice);
                setTimeout(()=>{
                    original.hidden=true;
                    const completion=document.createElement('div');completion.setAttribute('role','dialog');
                    completion.innerHTML='<h2>Payment information</h2><button>Done</button>';
                    completion.querySelector('button').onclick=()=>{window.doneClicks++;completion.hidden=true};
                    document.body.append(completion);
                },700);
            };
        }''')
        self.expected_saves = self.expected_done = 1
        submission = click_card_save(self.page, self.targets, timeout=0.3, result_timeout=2)
        self.assertTrue(click_card_done(self.page, submission, timeout=0.3, ready_timeout=2)['done_clicked'])

    def test_done_can_load_after_normal_action_timeout(self):
        self.completion_after_save('<h2>Processing</h2>')
        submission = self.save()
        self.page.evaluate('''() => {
            const completion=Array.from(document.querySelectorAll('[role=dialog]')).find(e=>!e.hidden);
            setTimeout(()=>{
                const button=document.createElement('button');button.textContent='Done';
                button.onclick=()=>{window.doneClicks++;completion.hidden=true};completion.append(button);
            },700);
        }''')
        self.expected_done = 1
        self.assertTrue(click_card_done(self.page, submission, timeout=0.3, ready_timeout=2)['done_clicked'])

    def test_duplicate_new_visible_done_buttons_stop(self):
        self.completion_after_save('<button>Done</button><button>Done</button>')
        submission = self.save()
        with self.assertRaises(BillingCardDetailsReview):
            click_card_done(self.page, submission, timeout=0.2)

    def test_preexisting_unrelated_dialog_done_is_ignored(self):
        self.completion_after_save()
        self.page.evaluate('''document.body.insertAdjacentHTML('beforeend',
            '<div role="dialog"><button onclick="window.doneClicks+=100">Done</button></div>')''')
        submission = self.save()
        self.expected_done = 1
        self.assertTrue(click_card_done(self.page, submission, timeout=2)['done_clicked'])

    def test_missing_done_stops_after_one_save(self):
        self.completion_after_save('<h2>Processing</h2>')
        submission = self.save()
        with self.assertRaises(BillingCardDetailsReview):
            click_card_done(self.page, submission, timeout=0.2)

    def test_disabled_done_stops_without_clicking(self):
        self.completion_after_save('<button disabled>Done</button>')
        submission = self.save()
        with self.assertRaises(BillingCardDetailsReview):
            click_card_done(self.page, submission, timeout=0.2)

    def test_verification_inputs_block_done(self):
        self.completion_after_save('<h2>Security verification</h2><input><button>Done</button>')
        submission = self.save()
        with self.assertRaises(BillingCardDetailsReview):
            click_card_done(self.page, submission, timeout=0.2)

    def test_uncertain_done_exit_never_repeats_click(self):
        self.completion_after_save('<button onclick="window.doneClicks++">Done</button>')
        submission = self.save()
        self.expected_done = 1
        with self.assertRaisesRegex(BillingCardDetailsReview, '不重复点击'):
            click_card_done(self.page, submission, timeout=0.2)

    def test_remounted_done_is_not_considered_exited(self):
        self.completion_after_save('''<button onclick="window.doneClicks++;
            const form=this.closest('[role=dialog]');form.replaceWith(form.cloneNode(true))">Done</button>''')
        submission = self.save()
        self.expected_done = 1
        with self.assertRaises(BillingCardDetailsReview):
            click_card_done(self.page, submission, timeout=0.2)

    def test_unconfirmed_save_never_allows_done(self):
        self.completion_after_save()
        with self.assertRaises(BillingCardDetailsReview):
            click_card_done(self.page, {'save_clicked': False}, timeout=0.2)

    def test_uncertain_save_does_not_proceed_to_done(self):
        self.expected_saves = 1
        with self.assertRaises(BillingCardDetailsReview):
            fill_card_details_save_and_done(self.page, self.targets, timeout=0.2)

    def test_browser_exception_does_not_expose_sensitive_content(self):
        page = Mock()
        page.evaluate.side_effect = PlaywrightError(self.targets['card_number'] + ' ' + self.targets['cvv'])
        with self.assertRaises(BillingCardDetailsReview) as error:
            click_card_done(page, {'save_clicked': True, 'save_step': 'card_form_exited', 'done_marker': 'test'}, timeout=0.2)
        self.assertNotIn(self.targets['card_number'], str(error.exception))
        self.assertIsNone(error.exception.__cause__)


if __name__ == '__main__':
    unittest.main()
