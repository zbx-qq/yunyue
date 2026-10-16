import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import security_navigation as nav


FAKE_PASSWORD = 'fake-registration-password!'


class PasswordConfirmationTests(unittest.TestCase):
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

    def fixture(self, *, field_type='password', modal=True, form_action=None, enable_on_input=False):
        form_start = '<form action="' + form_action + '">' if form_action else ''
        form_end = '</form>' if form_action else ''
        self.page.set_content(f'''<!doctype html><body>
          <script>window.clicks=0;window.otherClicks=0;window.nextClicks=0;window.submittedValue=null;</script>
          <div role="button" onclick="otherClicks++">Continue</div>
          <div role="dialog" aria-modal="{str(modal).lower()}" aria-labelledby="confirmation-heading" id="confirmation">
            <h2 id="confirmation-heading">Confirm your password</h2>{form_start}
            <div><input id="dynamic-password-id" type="{field_type}" aria-invalid="false" value="">
            <label for="dynamic-password-id">Password</label></div>
            <div role="button" tabindex="0" id="continue" aria-disabled="{str(enable_on_input).lower()}"
                 onclick="clicks++;submittedValue=document.querySelector('#dynamic-password-id').value;
                 document.querySelector('#confirmation').remove();document.querySelector('#next').hidden=false;">
                 <div role="none"><span><span>Continue</span></span></div></div>
            <div role="button" style="display:none">Continue</div>{form_end}
          </div>
          <section hidden id="next"><h1>Next page supplied later</h1>
            <button onclick="nextClicks++">Continue</button><button onclick="nextClicks++">Turn on</button>
          </section>
          <script>if ({str(enable_on_input).lower()}) document.querySelector('#dynamic-password-id').oninput=
            ()=>document.querySelector('#continue').setAttribute('aria-disabled','false');</script></body>''')

    def confirm(self, password=FAKE_PASSWORD):
        return nav.confirm_two_factor_password(self.page, password, timeout_ms=300)

    def assert_untouched(self):
        self.assertEqual(self.page.evaluate('[clicks,otherClicks,nextClicks]'), [0, 0, 0])

    def test_fills_original_password_clicks_scoped_continue_once_and_stops(self):
        self.fixture(enable_on_input=True)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(self.confirm(), 'clicked')
        self.assertEqual(self.page.evaluate('[clicks,otherClicks,nextClicks]'), [1, 0, 0])
        self.assertEqual(self.page.evaluate('submittedValue'), FAKE_PASSWORD)
        self.assertNotIn(FAKE_PASSWORD, output.getvalue())
        self.assertTrue(self.page.get_by_role('heading', name='Next page supplied later').is_visible())
        self.assertFalse(self.page.is_closed())

    def test_password_label_works_after_id_changes(self):
        self.fixture()
        self.page.locator('input').evaluate('e=>{e.id="other-dynamic-id";document.querySelector("label").htmlFor=e.id}')
        self.page.locator('#continue').evaluate('e=>e.onclick=()=>{window.clicks++;window.submittedValue=document.querySelector("input").value}')
        self.confirm()
        self.assertEqual(self.page.evaluate('submittedValue'), FAKE_PASSWORD)
        self.assertEqual(self.page.evaluate('clicks'), 1)

    def test_wrong_origin_or_verification_page_never_fills(self):
        for url in ('https://other.example.test/', 'http://accountscenter.facebook.com/',
                    'https://www.facebook.com/settings', 'https://accountscenter.facebook.com/checkpoint/'):
            with self.subTest(url=url):
                self.page.goto(url)
                self.fixture()
                with self.assertRaises(nav.PasswordConfirmationReviewRequired):
                    self.confirm()
                self.assertEqual(self.page.locator('input').input_value(), '')
                self.assert_untouched()

    def test_missing_or_non_modal_window_is_not_filled(self):
        for attribute in ('aria-modal', 'role'):
            with self.subTest(attribute=attribute):
                self.fixture()
                self.page.locator('#confirmation').evaluate('(e,a)=>e.removeAttribute(a)', attribute)
                with self.assertRaises(nav.PasswordConfirmationReviewRequired):
                    self.confirm()
                self.assertEqual(self.page.locator('input').input_value(), '')
                self.assert_untouched()

    def test_duplicate_visible_password_windows_stop_before_fill(self):
        self.fixture()
        self.page.locator('#confirmation').evaluate('''e=>{
            const clone=e.cloneNode(true);clone.id='second-confirmation';
            clone.querySelector('input').id='second-password';clone.querySelector('label').htmlFor='second-password';
            document.body.appendChild(clone);
        }''')
        with self.assertRaises(nav.PasswordConfirmationReviewRequired):
            self.confirm()
        self.assertEqual(self.page.locator('input').evaluate_all('es=>es.map(e=>e.value)'), ['', ''])
        self.assert_untouched()

    def test_wrong_type_or_readonly_or_disabled_input_never_filled(self):
        for attribute, value in (('type', 'text'), ('readonly', ''), ('disabled', '')):
            with self.subTest(attribute=attribute):
                self.fixture()
                self.page.locator('input').evaluate('(e,a)=>e.setAttribute(a[0],a[1])', [attribute, value])
                with self.assertRaises(nav.PasswordConfirmationReviewRequired):
                    self.confirm()
                self.assertEqual(self.page.locator('input').input_value(), '')
                self.assert_untouched()

    def test_duplicate_continue_buttons_stop_before_fill(self):
        self.fixture()
        self.page.locator('#continue').evaluate('e=>e.parentNode.appendChild(e.cloneNode(true))')
        with self.assertRaises(nav.PasswordConfirmationReviewRequired):
            self.confirm()
        self.assertEqual(self.page.locator('input').input_value(), '')
        self.assert_untouched()

    def test_disabled_continue_is_not_clicked(self):
        self.fixture()
        self.page.locator('#continue').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(nav.PasswordConfirmationReviewRequired):
            self.confirm()
        self.assert_untouched()

    def test_invalid_or_modified_value_is_not_submitted(self):
        for handler in ('this.value="changed"', 'this.setAttribute("aria-invalid","true")', 'this.setCustomValidity("invalid")'):
            with self.subTest(handler=handler):
                self.fixture()
                self.page.locator('input').evaluate('(e,code)=>e.setAttribute("oninput",code)', handler)
                with self.assertRaises(nav.PasswordConfirmationReviewRequired):
                    self.confirm()
                self.assert_untouched()

    def test_external_form_target_is_not_filled(self):
        self.fixture(form_action='https://other.example.test/receive')
        with self.assertRaises(nav.PasswordConfirmationReviewRequired):
            self.confirm()
        self.assertEqual(self.page.locator('input').input_value(), '')
        self.assert_untouched()

    def test_empty_password_rejected_without_fill(self):
        self.fixture()
        for password in ('', '   ', None):
            with self.subTest(password=password), self.assertRaises(nav.PasswordConfirmationReviewRequired):
                self.confirm(password)
        self.assertEqual(self.page.locator('input').input_value(), '')
        self.assert_untouched()

    def test_late_password_window_is_waited_for(self):
        self.fixture()
        self.page.locator('#confirmation').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,50)}')
        self.confirm()
        self.assertEqual(self.page.evaluate('clicks'), 1)

    def test_click_delivered_then_timeout_never_retries_or_leaks_password(self):
        self.fixture()
        original_click = Locator.click
        def click(locator, **kwargs):
            original_click(locator, **kwargs)
            raise PlaywrightTimeout('fake browser error containing ' + FAKE_PASSWORD)
        with patch.object(Locator, 'click', new=click):
            with self.assertRaises(nav.PasswordConfirmationReviewRequired) as caught:
                self.confirm()
        self.assertNotIn(FAKE_PASSWORD, str(caught.exception))
        self.assertEqual(self.page.evaluate('clicks'), 1)
        with self.assertRaises(nav.PasswordConfirmationReviewRequired):
            self.confirm()
        self.assertEqual(self.page.evaluate('clicks'), 1)

    def test_same_page_cannot_submit_again_after_success(self):
        self.fixture()
        self.confirm()
        self.fixture()
        with self.assertRaises(nav.PasswordConfirmationReviewRequired):
            self.confirm()
        self.assertEqual(self.page.locator('input').input_value(), '')
        self.assert_untouched()


if __name__ == '__main__':
    unittest.main()
