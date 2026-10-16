import html
import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import security_navigation as nav


class TwoFactorAccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='Offline'))
        self.page = self.context.new_page()
        self.page.goto('https://accountscenter.facebook.com/password_and_security/two_factor/')

    def fixture(self, rows=None, *, title='Two factor', explanation=True, modal=True):
        if rows is None:
            rows = [('Example Surname', 'Facebook')]
        buttons = []
        for index, (name, platform) in enumerate(rows):
            buttons.append(f'''<div role="button" tabindex="0" data-row="{index}"
                onclick="actions.push({index});document.querySelector('#dialog').remove();document.querySelector('#next').hidden=false;">
                <div><div role="img" aria-label="Profile picture, {html.escape(name, quote=True)}"></div></div>
                <div><div><div>{html.escape(name)}</div></div><div>{html.escape(platform)}</div></div>
                </div>''')
        self.page.set_content(f'''<!doctype html><body><script>window.actions=[];window.nextActions=0;</script>
          <div role="button" onclick="actions.push('outside')"><div>Example Surname</div><div>Facebook</div></div>
          <div role="dialog" aria-modal="{str(modal).lower()}" aria-labelledby="dynamic-dialog-heading" id="dialog">
            <h2 id="dynamic-dialog-heading">{html.escape(title)}</h2>
            <div role="button" aria-label="Close" onclick="actions.push('close')">X</div>
            <div><h2>Two-factor authentication</h2>
            <span>{'Choose an account to set up two-factor authentication.' if explanation else 'Choose an account for another task.'}</span></div>
            <div>{''.join(buttons)}</div>
          </div>
          <section hidden id="next"><h1>Unknown next step</h1>
            <button onclick="nextActions++">Continue</button><button onclick="nextActions++">Turn on</button>
          </section></body>''')

    def select(self, full_name='Example Surname'):
        return nav.select_two_factor_account(self.page, full_name, timeout_ms=300)

    def actions(self):
        return self.page.evaluate('actions')

    def test_only_matching_row_clicked_and_next_page_left_untouched(self):
        self.fixture()
        self.assertEqual(self.select(), 'clicked')
        self.assertEqual(self.actions(), [0])
        self.assertTrue(self.page.get_by_role('heading', name='Unknown next step').is_visible())
        self.assertEqual(self.page.evaluate('nextActions'), 0)
        self.assertFalse(self.page.is_closed())

    def test_multiple_accounts_selects_correct_name_and_facebook(self):
        self.fixture([('Other Surname', 'Facebook'), ('Example Surname', 'Instagram'), ('Example Surname', 'Facebook')])
        self.select()
        self.assertEqual(self.actions(), [2])

    def test_dynamic_name_and_whitespace_case_normalization(self):
        self.fixture([('  Other\u00a0Surname  ', 'Facebook')])
        self.select('other surname')
        self.assertEqual(self.actions(), [0])

    def test_wrong_name_or_platform_does_not_click(self):
        for row in [('Other Surname', 'Facebook'), ('Example Surname', 'Instagram'), ('Example Surname Jr', 'Facebook')]:
            with self.subTest(row=row):
                self.fixture([row])
                with self.assertRaises(nav.TwoFactorAccountReviewRequired) as caught:
                    self.select()
                self.assertEqual(self.actions(), [])
                self.assertNotIn('Example Surname', str(caught.exception))

    def test_duplicate_matching_accounts_stop(self):
        self.fixture([('Example Surname', 'Facebook')] * 2)
        with self.assertRaises(nav.TwoFactorAccountReviewRequired):
            self.select()
        self.assertEqual(self.actions(), [])

    def test_hidden_matching_row_is_ignored(self):
        self.fixture([('Example Surname', 'Facebook')] * 2)
        self.page.locator('[data-row="0"]').evaluate('e=>e.hidden=true')
        self.select()
        self.assertEqual(self.actions(), [1])

    def test_hidden_name_or_platform_does_not_identify_account(self):
        for text in ('Example Surname', 'Facebook'):
            with self.subTest(text=text):
                self.fixture()
                row = self.page.locator('[data-row="0"]')
                row.get_by_text(text, exact=True).evaluate('e=>e.hidden=true')
                with self.assertRaises(nav.TwoFactorAccountReviewRequired):
                    self.select()
                self.assertEqual(self.actions(), [])

    def test_disabled_matching_account_is_not_clicked(self):
        self.fixture()
        self.page.locator('[data-row="0"]').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(nav.TwoFactorAccountReviewRequired):
            self.select()
        self.assertEqual(self.actions(), [])

    def test_wrong_dialog_title_or_explanation_or_modal_stops(self):
        for options in ({'title': 'Other dialog'}, {'explanation': False}, {'modal': False}):
            with self.subTest(options=options):
                self.fixture(**options)
                with self.assertRaises(nav.TwoFactorAccountReviewRequired):
                    self.select()
                self.assertEqual(self.actions(), [])

    def test_duplicate_visible_dialogs_stop(self):
        self.fixture()
        self.page.locator('#dialog').evaluate('e=>document.body.appendChild(e.cloneNode(true))')
        with self.assertRaises(nav.TwoFactorAccountReviewRequired):
            self.select()
        self.assertEqual(self.actions(), [])

    def test_wrong_origin_or_verification_page_stops(self):
        for url in ('https://other.example.test/', 'https://www.facebook.com/settings',
                    'https://accountscenter.facebook.com/checkpoint/verify'):
            with self.subTest(url=url):
                self.page.goto(url)
                self.fixture()
                with self.assertRaises(nav.TwoFactorAccountReviewRequired):
                    self.select()
                self.assertEqual(self.actions(), [])

    def test_delayed_dialog_waits_then_selects(self):
        self.fixture()
        self.page.locator('#dialog').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,60)}')
        self.select()
        self.assertEqual(self.actions(), [0])

    def test_missing_config_name_does_not_click(self):
        self.fixture()
        for name in ('', '  ', None):
            with self.subTest(name=name), self.assertRaises(nav.TwoFactorAccountReviewRequired):
                self.select(name)
        self.assertEqual(self.actions(), [])

    def test_click_delivered_then_timeout_does_not_retry(self):
        self.fixture()
        original_click = Locator.click
        def click(locator, **kwargs):
            original_click(locator, **kwargs)
            raise PlaywrightTimeout('fake sensitive browser error')
        with patch.object(Locator, 'click', new=click):
            with self.assertRaises(nav.TwoFactorAccountReviewRequired) as caught:
                self.select()
        self.assertNotIn('fake sensitive', str(caught.exception))
        self.assertEqual(self.actions(), [0])
        with self.assertRaises(nav.TwoFactorAccountReviewRequired):
            self.select()
        self.assertEqual(self.actions(), [0])

    def test_successful_click_cannot_be_repeated_on_same_page(self):
        self.fixture()
        self.select()
        self.fixture()
        with self.assertRaises(nav.TwoFactorAccountReviewRequired):
            self.select()
        self.assertEqual(self.actions(), [])


if __name__ == '__main__':
    unittest.main()
