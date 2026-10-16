import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import security_navigation as nav


class AuthenticationMethodTests(unittest.TestCase):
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

    def fixture(self, *, selected=True, enable_on_selection=False):
        self.page.set_content(f'''<!doctype html><body>
          <script>window.changes=0;window.appClicks=0;window.continues=0;window.otherClicks=0;window.nextClicks=0;</script>
          <button onclick="otherClicks++">Continue</button>
          <div role="dialog" aria-modal="true" id="method-window">
            <h2>Choose your security method</h2>
            <label id="app-label" tabindex="-1"><div aria-label="Authentication app">
              <div aria-hidden="true"><div id="dynamic-app-label"><div>Authentication app</div>
              <div>Get a code from an app, such as Duo Mobile or Google Authenticator.</div><span>Recommended</span></div></div>
              <input aria-labelledby="dynamic-app-label" aria-checked="{str(selected).lower()}" type="radio"
                value="TOTP" name="twoFactorMethod" {'checked' if selected else ''} onclick="appClicks++">
            </div></label>
            <label>Text message<input type="radio" name="twoFactorMethod" value="SMS" {'checked' if not selected else ''}></label>
            <div role="button" tabindex="0" id="continue" aria-disabled="{str(enable_on_selection).lower()}"
              onclick="continues++;window.submittedMethod=document.querySelector('input[name=twoFactorMethod]:checked').value;
              document.querySelector('#method-window').remove();document.querySelector('#next').hidden=false;"><span>Continue</span></div>
            <button style="display:none">Continue</button>
          </div>
          <section id="next" hidden><h1>Unknown following page</h1><button onclick="nextClicks++">Continue</button></section>
          <script>document.querySelectorAll('input[type=radio]').forEach(e=>e.onchange=()=>{{
            changes++;document.querySelectorAll('input[type=radio]').forEach(r=>r.setAttribute('aria-checked',String(r.checked)));
            if ({str(enable_on_selection).lower()}) document.querySelector('#continue').setAttribute('aria-disabled','false');
          }});</script></body>''')

    def choose(self):
        return nav.select_authentication_app_method(self.page, timeout_ms=300)

    def counts(self):
        return self.page.evaluate('[changes,appClicks,continues,otherClicks,nextClicks]')

    def test_already_selected_app_not_clicked_again_and_continue_once(self):
        self.fixture()
        self.assertEqual(self.choose(), 'clicked')
        self.assertEqual(self.counts(), [0, 0, 1, 0, 0])
        self.assertEqual(self.page.evaluate('submittedMethod'), 'TOTP')
        self.assertTrue(self.page.get_by_role('heading', name='Unknown following page').is_visible())
        self.assertFalse(self.page.is_closed())

    def test_sms_selected_checks_app_once_before_enabled_continue(self):
        self.fixture(selected=False, enable_on_selection=True)
        self.choose()
        self.assertEqual(self.counts(), [1, 1, 1, 0, 0])
        self.assertEqual(self.page.evaluate('submittedMethod'), 'TOTP')

    def test_dynamic_aria_label_id_supported_even_inside_aria_hidden_description(self):
        self.fixture()
        self.page.locator('#dynamic-app-label').evaluate('e=>{e.id="other-label-id";document.querySelector("input[value=TOTP]").setAttribute("aria-labelledby",e.id)}')
        self.choose()
        self.assertEqual(self.counts(), [0, 0, 1, 0, 0])

    def test_wrong_radio_type_group_or_value_does_not_continue(self):
        for attribute, value in (('type', 'checkbox'), ('name', 'anotherGroup'), ('value', 'SMS')):
            with self.subTest(attribute=attribute):
                self.fixture()
                self.page.locator('input[value=TOTP]').evaluate('(e,p)=>e.setAttribute(p[0],p[1])', [attribute, value])
                with self.assertRaises(nav.AuthenticationMethodReviewRequired):
                    self.choose()
                self.assertEqual(self.counts(), [0, 0, 0, 0, 0])

    def test_totp_value_without_correct_app_name_is_not_selected(self):
        self.fixture(selected=False)
        self.page.locator('#dynamic-app-label').evaluate('e=>e.textContent="Other security method"')
        with self.assertRaises(nav.AuthenticationMethodReviewRequired):
            self.choose()
        self.assertEqual(self.counts(), [0, 0, 0, 0, 0])

    def test_duplicate_visible_app_choices_stop(self):
        self.fixture()
        self.page.locator('#app-label').evaluate('e=>e.parentNode.appendChild(e.cloneNode(true))')
        with self.assertRaises(nav.AuthenticationMethodReviewRequired):
            self.choose()
        self.assertEqual(self.page.evaluate('continues'), 0)

    def test_hidden_app_copy_is_ignored(self):
        self.fixture()
        self.page.locator('#app-label').evaluate('e=>{const copy=e.cloneNode(true);copy.hidden=true;copy.querySelector("input").checked=false;e.parentNode.appendChild(copy)}')
        self.choose()
        self.assertEqual(self.page.evaluate('continues'), 1)

    def test_duplicate_continue_stops_before_switching_method(self):
        self.fixture(selected=False)
        self.page.locator('#continue').evaluate('e=>e.parentNode.appendChild(e.cloneNode(true))')
        with self.assertRaises(nav.AuthenticationMethodReviewRequired):
            self.choose()
        self.assertEqual(self.counts(), [0, 0, 0, 0, 0])

    def test_disabled_app_or_continue_is_not_submitted(self):
        for selector, attribute in (('input[value=TOTP]', 'disabled'), ('#continue', 'aria-disabled')):
            with self.subTest(selector=selector):
                self.fixture()
                self.page.locator(selector).evaluate('(e,a)=>e.setAttribute(a,"true")', attribute)
                with self.assertRaises(nav.AuthenticationMethodReviewRequired):
                    self.choose()
                self.assertEqual(self.counts(), [0, 0, 0, 0, 0])

    def test_wrong_origin_or_non_modal_window_stops(self):
        for url in ('https://other.example.test/', 'https://www.facebook.com/settings',
                    'https://accountscenter.facebook.com/checkpoint/'):
            with self.subTest(url=url):
                self.page.goto(url)
                self.fixture()
                with self.assertRaises(nav.AuthenticationMethodReviewRequired):
                    self.choose()
                self.assertEqual(self.counts(), [0, 0, 0, 0, 0])
        self.page.goto('https://accountscenter.facebook.com/password_and_security/')
        self.fixture()
        self.page.locator('#method-window').evaluate('e=>e.removeAttribute("aria-modal")')
        with self.assertRaises(nav.AuthenticationMethodReviewRequired):
            self.choose()
        self.assertEqual(self.counts(), [0, 0, 0, 0, 0])

    def test_inconsistent_aria_or_two_checked_groups_stop(self):
        for inconsistent_aria in (True, False):
            with self.subTest(inconsistent_aria=inconsistent_aria):
                self.fixture()
                if inconsistent_aria:
                    self.page.locator('input[value=TOTP]').evaluate('e=>e.setAttribute("aria-checked","false")')
                else:
                    self.page.locator('#method-window').evaluate('e=>e.insertAdjacentHTML("beforeend",`<form><input type="radio" name="twoFactorMethod" value="SMS" checked></form>`)')
                with self.assertRaises(nav.AuthenticationMethodReviewRequired):
                    self.choose()
                self.assertEqual(self.page.evaluate('continues'), 0)

    def test_method_window_with_password_prompt_is_not_submitted(self):
        self.fixture(selected=False)
        self.page.locator('#method-window').evaluate('e=>e.insertAdjacentHTML("beforeend",`<label>Password<input type="password"></label>`)')
        with self.assertRaises(nav.AuthenticationMethodReviewRequired):
            self.choose()
        self.assertEqual(self.counts(), [0, 0, 0, 0, 0])

    def test_delayed_window_waits_then_continues(self):
        self.fixture()
        self.page.locator('#method-window').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,50)}')
        self.choose()
        self.assertEqual(self.counts(), [0, 0, 1, 0, 0])

    def test_continue_sent_then_timeout_does_not_retry(self):
        self.fixture()
        original_click = Locator.click
        def click(locator, **kwargs):
            original_click(locator, **kwargs)
            raise PlaywrightTimeout('fake private page content')
        with patch.object(Locator, 'click', new=click):
            with self.assertRaises(nav.AuthenticationMethodReviewRequired) as caught:
                self.choose()
        self.assertNotIn('fake private', str(caught.exception))
        self.assertEqual(self.page.evaluate('continues'), 1)
        with self.assertRaises(nav.AuthenticationMethodReviewRequired):
            self.choose()
        self.assertEqual(self.page.evaluate('continues'), 1)


if __name__ == '__main__':
    unittest.main()
