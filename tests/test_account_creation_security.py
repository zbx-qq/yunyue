import base64
import html
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import security_navigation as nav
from account_creation import totp_setup


class SecurityNavigationTests(unittest.TestCase):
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
        self.events = []
        self.context.expose_binding('record', lambda source, event: self.events.append(event))
        self.context.route('**/*', self.route)
        self.page = self.context.new_page()
        self.options = {}

    def route(self, route):
        opts = self.options
        url = urlsplit(route.request.url)
        if url.hostname == 'www.facebook.com':
            href = html.escape(opts.get('center_href', 'https://accountscenter.facebook.com/?entry_point=app_settings'), quote=True)
            target = '_blank' if opts.get('popup') else '_self'
            duplicate = '<a href="https://accountscenter.facebook.com/">Accounts Center</a>' if opts.get('duplicate_center') else ''
            onclick = "record('center')"
            label = (' aria-label="' + html.escape(opts['center_label'], quote=True) + '"'
                     if opts.get('center_label') else '')
            if opts.get('delayed_popup'):
                onclick += ";event.preventDefault();setTimeout(()=>window.open(this.href,'_blank'),75)"
            body = f'''<main><h1>Settings</h1>
            <a role="link"{label} href="{href}" target="{target}" onclick="{onclick}"><span>Accounts Center</span>
            <span>Password, security, personal details, connected experiences, ad preferences, verification</span></a>{duplicate}
            <a href="https://other.example.test/" style="display:none">Accounts Center</a></main>'''
        elif url.hostname == 'accountscenter.facebook.com' and url.path.rstrip('/') == '':
            href = html.escape(opts.get('security_href', '/password_and_security/'), quote=True)
            duplicate = '<a href="/password_and_security/">Password and security</a>' if opts.get('duplicate_security') else ''
            body = f'''<div role="tab"><a role="link" href="{href}" onclick="record('security')">Password and security</a></div>{duplicate}'''
        elif url.hostname == 'accountscenter.facebook.com' and url.path.rstrip('/') == '/password_and_security':
            if opts.get('redirect'):
                route.fulfill(status=302, headers={'location': opts['redirect']})
                return
            duplicate = '<button aria-label="Two-factor authentication">Duplicate</button>' if opts.get('duplicate_two_factor') else ''
            disabled = 'aria-disabled="true"' if opts.get('disabled') else ''
            body = f'''<div role="listitem"><div role="button" tabindex="0" aria-label="Two-factor authentication" {disabled}
                onclick="record('twofactor');this.remove();document.querySelector('#next').hidden=false;">
                <div aria-hidden="true">Two-factor authentication</div></div></div>{duplicate}
                <button aria-label="Two-factor authentication" style="display:none">Hidden</button>
                <section id="next" hidden><h1>Choose an account</h1>
                <button onclick="record('selected')">Example Person</button>
                <button onclick="record('continued')">Continue</button>
                <button onclick="record('enabled')">Turn on</button></section>'''
            if opts.get('account_dialog'):
                body += '''<script>document.querySelector('#next').innerHTML=`
                  <div role="dialog" aria-modal="true" aria-labelledby="dynamic-two-factor-title">
                    <h2 id="dynamic-two-factor-title">Two factor</h2><h2>Two-factor authentication</h2>
                    <p>Choose an account to set up two-factor authentication.</p>
                    <div role="button" tabindex="0" onclick="record('account');this.closest('[role=dialog]').remove()">
                      <div role="img" aria-label="Profile picture, Example Surname"></div>
                      <div>Example Surname</div><div>Facebook</div>
                    </div>
                  </div>`;</script>'''
            if opts.get('password_dialog'):
                body += '''<script>document.querySelector('[role=dialog] [role=button]').onclick=()=>{
                  record('account');document.querySelector('[role=dialog]').innerHTML=`
                    <label for="reauth-password">Password</label><input id="reauth-password" type="password" aria-invalid="false">
                    <div role="button" tabindex="0" onclick="window.submittedPassword=document.querySelector('input').value;record('password');this.closest('[role=dialog]').innerHTML='Unknown following page'">Continue</div>`;
                };</script>'''
            if opts.get('method_dialog'):
                body += '''<script>
                  const accountButton=document.querySelector('[role=dialog] [role=button]');
                  const selectAccount=accountButton.onclick;
                  accountButton.onclick=()=>{
                    selectAccount();
                    document.querySelector('[role=dialog] [role=button]').onclick=()=>{
                      window.submittedPassword=document.querySelector('input').value;record('password');
                      document.querySelector('[role=dialog]').innerHTML=`
                        <label>Authentication app<input type="radio" aria-label="Authentication app" name="twoFactorMethod" value="TOTP" aria-checked="true" checked></label>
                        <div role="button" tabindex="0" onclick="record('method');this.closest('[role=dialog]').innerHTML='Unknown following page'">Continue</div>`;
                    };
                  };
                </script>'''
        else:
            body = '<h1>Verify your account</h1>'
        route.fulfill(status=200, content_type='text/html', body='<!doctype html><body>' + body + '</body>')

    def start(self, **options):
        self.options = options
        self.page.goto('https://www.facebook.com/settings')

    def click(self):
        return nav.click_two_factor_entry(self.page, timeout_ms=500)

    def test_same_page_sequence_stops_after_single_two_factor_click(self):
        self.start()
        result = self.click()
        self.assertIs(result, self.page)
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])
        self.assertTrue(result.get_by_role('heading', name='Choose an account').is_visible())
        self.assertFalse(result.is_closed())

    def test_see_more_card_enters_center_in_same_page_or_popup(self):
        for popup in (False, True):
            with self.subTest(popup=popup):
                self.events.clear()
                self.page._yunyue_two_factor_entry_clicked = False
                self.start(center_label='See more in Accounts Center', popup=popup)
                result = self.click()
                self.assertEqual(self.events, ['center', 'security', 'twofactor'])
                self.assertEqual(result is self.page, not popup)

    def test_see_more_card_does_not_allow_ambiguous_or_unknown_name_or_wrong_destination(self):
        for options in (
            {'duplicate_center': True},
            {'center_label': 'See more in Accounts Center elsewhere'},
            {'center_href': 'https://other.example.test/'},
            {'center_href': 'https://accountscenter.facebook.com/other'},
            {'center_href': 'http://accountscenter.facebook.com/'},
        ):
            with self.subTest(options=options):
                self.start(**({'center_label': 'See more in Accounts Center'} | options))
                with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
                    self.click()
                self.assertEqual(self.events, [])

    def test_hidden_old_card_does_not_block_new_card(self):
        self.start(center_label='See more in Accounts Center')
        self.page.locator('main').evaluate('''e=>e.insertAdjacentHTML('beforeend',
            '<div aria-hidden="true"><a href="https://other.example.test/">Accounts Center</a></div>')''')
        self.click()
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])

    def test_popup_page_is_used_and_original_page_kept(self):
        self.start(popup=True)
        result = self.click()
        self.assertIsNot(result, self.page)
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])
        self.assertTrue(self.page.url.endswith('/settings'))
        self.assertFalse(self.page.is_closed())
        self.assertEqual(len(self.context.pages), 2)

    def test_delayed_popup_is_used(self):
        self.start(delayed_popup=True)
        result = self.click()
        self.assertIsNot(result, self.page)
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])

    def test_popup_entry_continues_to_matching_account_in_same_popup(self):
        self.start(popup=True, account_dialog=True)
        target = self.click()
        self.assertEqual(nav.select_two_factor_account(target, 'Example Surname', timeout_ms=500), 'clicked')
        self.assertEqual(self.events, ['center', 'security', 'twofactor', 'account'])
        self.assertIsNot(target, self.page)
        self.assertFalse(target.is_closed())

    def test_popup_account_selection_continues_to_single_password_confirmation(self):
        self.start(popup=True, account_dialog=True, password_dialog=True)
        target = self.click()
        nav.select_two_factor_account(target, 'Example Surname', timeout_ms=500)
        self.assertEqual(nav.confirm_two_factor_password(target, 'fake-registration-password', timeout_ms=500), 'clicked')
        self.assertEqual(self.events, ['center', 'security', 'twofactor', 'account', 'password'])
        self.assertEqual(target.evaluate('submittedPassword'), 'fake-registration-password')
        self.assertFalse(target.is_closed())

    def test_popup_password_confirmation_continues_to_totp_method_once(self):
        self.start(popup=True, account_dialog=True, password_dialog=True, method_dialog=True)
        target = self.click()
        nav.select_two_factor_account(target, 'Example Surname', timeout_ms=500)
        nav.confirm_two_factor_password(target, 'fake-registration-password', timeout_ms=500)
        self.assertEqual(nav.select_authentication_app_method(target, timeout_ms=500), 'clicked')
        self.assertEqual(self.events, ['center', 'security', 'twofactor', 'account', 'password', 'method'])
        self.assertIsNot(target, self.page)
        self.assertFalse(target.is_closed())

    def test_popup_method_continue_can_read_own_setup_key_without_clicking_next(self):
        self.start(popup=True, account_dialog=True, password_dialog=True, method_dialog=True)
        target = self.click()
        nav.select_two_factor_account(target, 'Example Surname', timeout_ms=500)
        nav.confirm_two_factor_password(target, 'fake-registration-password', timeout_ms=500)
        fake_key = base64.b32encode(b'fictional integration seed').decode('ascii').rstrip('=')
        markup = f'''<div>Example Surname • Facebook</div><h2>Instructions for setup</h2>
          <div><div><div><span>{fake_key}</span></div>
          <div><span><div role="button" tabindex="0" onclick="record('copy')">Copy key</div></span></div></div></div>
          <div role="button" tabindex="0" onclick="record('enter')">Enter code</div>'''
        target.get_by_role('button', name='Continue', exact=True).evaluate('''(button, markup)=>{
          button.onclick=()=>{record('method');button.closest('[role=dialog]').innerHTML=markup};
        }''', markup)
        nav.select_authentication_app_method(target, timeout_ms=500)
        key = totp_setup.read_totp_setup_key(target, 'Example Surname', timeout_ms=500)
        self.assertEqual(key.reveal(), fake_key)
        self.assertNotIn(fake_key, repr(key))
        self.assertEqual(self.events, ['center', 'security', 'twofactor', 'account', 'password', 'method'])
        self.assertFalse(target.is_closed())

    def test_duplicate_center_is_not_clicked(self):
        self.start(duplicate_center=True)
        with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
            self.click()
        self.assertEqual(self.events, [])

    def test_wrong_or_malformed_center_link_is_not_clicked(self):
        for href in ('https://other.example.test/', 'http://accountscenter.facebook.com/',
                     'https://accountscenter.facebook.com@other.example.test/',
                     'https://accountscenter.facebook.com/login/', 'https://['):
            with self.subTest(href=href):
                self.start(center_href=href)
                with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
                    self.click()
                self.assertEqual(self.events, [])

    def test_duplicate_security_entry_is_not_clicked(self):
        self.start(duplicate_security=True)
        with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
            self.click()
        self.assertEqual(self.events, ['center'])

    def test_wrong_security_link_is_not_clicked(self):
        for href in ('https://other.example.test/password_and_security/', '/personal_details/', 'https://['):
            with self.subTest(href=href):
                self.events.clear()
                self.start(security_href=href)
                with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
                    self.click()
                self.assertEqual(self.events, ['center'])

    def test_absolute_security_link_with_query_supported(self):
        self.start(security_href='https://accountscenter.facebook.com/password_and_security/?entry=example')
        self.click()
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])

    def test_duplicate_two_factor_does_not_click(self):
        self.start(duplicate_two_factor=True)
        with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
            self.click()
        self.assertEqual(self.events, ['center', 'security'])

    def test_disabled_two_factor_does_not_click(self):
        self.start(disabled=True)
        with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
            self.click()
        self.assertEqual(self.events, ['center', 'security'])

    def test_redirect_does_not_continue(self):
        for destination in ('https://other.example.test/password_and_security/',
                            'https://accountscenter.facebook.com/checkpoint/'):
            with self.subTest(destination=destination):
                self.events.clear()
                self.start(redirect=destination)
                with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
                    self.click()
                self.assertEqual(self.events, ['center', 'security'])

    def test_wrong_start_page_is_not_clicked(self):
        self.start()
        self.page.goto('https://www.facebook.com/checkpoint/')
        with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
            self.click()
        self.assertEqual(self.events, [])

    def test_click_sent_then_timeout_does_not_retry(self):
        self.start()
        original_click = Locator.click
        def click(locator, **kwargs):
            is_two_factor = locator.get_attribute('aria-label') == 'Two-factor authentication'
            original_click(locator, **kwargs)
            if is_two_factor:
                raise PlaywrightTimeout('fake secret control error')
        with patch.object(Locator, 'click', new=click):
            with self.assertRaises(nav.TwoFactorNavigationReviewRequired) as caught:
                self.click()
        self.assertNotIn('fake secret', str(caught.exception))
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])
        with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
            self.click()
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])

    def test_duplicate_call_does_not_repeat_click(self):
        self.start(popup=True)
        target = self.click()
        for page in (self.page, target):
            with self.assertRaises(nav.TwoFactorNavigationReviewRequired):
                nav.click_two_factor_entry(page, timeout_ms=500)
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])

    def test_post_click_page_requires_no_further_dom(self):
        self.start()
        target = self.click()
        target.set_content('<div>Unknown next step</div>')
        self.assertEqual(self.events, ['center', 'security', 'twofactor'])


if __name__ == '__main__':
    unittest.main()
