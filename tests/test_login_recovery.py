import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from account_creation.login_recovery import (
    LoginCredentials,LoginRecoveryRequired,credentials_from_remark,is_login_page,restore_login,
)
from account_creation.totp_setup import TotpSetupKey


EMAIL='fixture@example.invalid'
PASSWORD='fixture-password'
KEY='JBSWY3DPEHPK3PXP'
LOGIN='''<form method="post" action="/login/">
<input name="email" autocomplete="username webauthn"><input name="pass" type="password">
<button type="submit">Log in</button></form>'''
PROFILE='<main><h1>Example Person</h1><button aria-label="Profile picture actions">Photo</button></main>'
OTP='''<h1>Check your authentication app</h1><form method="post" action="/checkpoint/">
<input name="approvals_code" autocomplete="one-time-code"><button>Continue</button></form>'''


class LoginRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver=sync_playwright().start();cls.browser=cls.driver.chromium.launch(headless=True,proxy={'server':'http://127.0.0.1:9'})

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.driver.stop()

    def setUp(self):
        self.directory=TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.context=self.browser.new_context();self.addCleanup(self.context.close)
        self.scenario='success';self.logins=0;self.codes=0;self.authenticated=False
        self.context.route('**/*',self.route)
        self.page=self.context.new_page();self.page.goto('https://www.facebook.com/')

    def route(self,route):
        request=route.request;path=urlsplit(request.url).path
        fulfill=lambda **kwargs:route.fulfill(content_type='text/html',**kwargs)
        if request.method=='POST' and path=='/login/':
            self.logins+=1
            if self.scenario=='wrong_password':
                fulfill(body='<p role="alert">Incorrect password</p>'+LOGIN);return
            if self.scenario=='uncertain':fulfill(body=LOGIN);return
            if self.scenario.startswith('otp'):
                fulfill(body=OTP);return
            self.authenticated=True
            fulfill(body='<main>Welcome</main>',headers={'Set-Cookie':'c_user=123456789; Path=/; Secure; SameSite=Lax'});return
        if request.method=='POST' and path=='/checkpoint/':
            self.codes+=1
            if self.scenario=='otp_wrong':fulfill(body='<p>Invalid code</p>'+OTP);return
            self.authenticated=True
            fulfill(headers={'Set-Cookie':'c_user=123456789; Path=/; Secure; SameSite=Lax'},
                body='<script>location.replace("/home-ready");</script>');return
        if path=='/me/' and self.authenticated:
            fulfill(body=PROFILE if self.scenario!='wrong_identity' else PROFILE.replace('Example Person','Other Person'));return
        fulfill(body='<main>Welcome</main>' if self.authenticated else LOGIN)

    def restore(self,**kwargs):
        return restore_login(self.page,self.context,'fixture-env',EMAIL,PASSWORD,'Example Person',
            directory=self.directory.name,attempt_id=kwargs.pop('attempt_id','fixture-round'),
            timeout_ms=kwargs.pop('timeout_ms',2000),**kwargs)

    def test_logs_in_and_proves_original_profile_without_registration(self):
        self.assertTrue(is_login_page(self.page))
        self.assertIs(self.restore(),self.page)
        self.assertEqual(self.logins,1);self.assertEqual(self.codes,0)
        raw=next(Path(self.directory.name).glob('*.json')).read_text()
        for secret in (EMAIL,PASSWORD,KEY):self.assertNotIn(secret,raw)
        self.assertEqual(json.loads(raw)['stage'],'authenticated')

    def test_rejected_password_is_not_resubmitted_in_same_round(self):
        self.scenario='wrong_password'
        for _ in range(2):
            with self.assertRaises(LoginRecoveryRequired) as error:self.restore()
            self.assertEqual(error.exception.reason,'login_rejected')
        self.assertEqual(self.logins,1)

    def test_unknown_login_result_is_durable_and_only_explicit_new_round_can_retry(self):
        self.scenario='uncertain'
        for _ in range(2):
            with self.assertRaises(LoginRecoveryRequired):self.restore(timeout_ms=100)
        self.assertEqual(self.logins,1)
        with self.assertRaises(LoginRecoveryRequired):self.restore(timeout_ms=100,attempt_id='explicit-new-round')
        self.assertEqual(self.logins,2)

    def test_saved_authenticator_key_completes_login_without_enabling_2fa(self):
        self.scenario='otp'
        self.restore(key_provider=lambda:TotpSetupKey(KEY))
        self.assertEqual((self.logins,self.codes),(1,1))

    def test_missing_or_wrong_2fa_never_resends_code(self):
        for scenario in ['otp','otp_wrong']:
            with self.subTest(scenario=scenario):
                self.scenario=scenario
                provider=None if scenario=='otp' else lambda:TotpSetupKey(KEY)
                with self.assertRaises(LoginRecoveryRequired) as error:self.restore(key_provider=provider)
                self.assertEqual(error.exception.reason,'totp_missing' if scenario=='otp' else 'totp_rejected')
                if scenario=='otp':
                    self.assertEqual(self.codes,0)
                    self.page.goto('https://www.facebook.com/');self.logins=0
                    for p in Path(self.directory.name).glob('*.json'):p.unlink()
        self.assertEqual(self.codes,1)

    def test_foreign_submit_target_and_lost_lease_never_send_login(self):
        self.page.set_content(LOGIN.replace('/login/','https://example.invalid/receive'))
        with self.assertRaises(LoginRecoveryRequired):self.restore()
        self.assertEqual(self.page.locator('[name=pass]').input_value(),'')
        self.page.set_content(LOGIN)
        with self.assertRaises(LoginRecoveryRequired) as error:self.restore(check_lease=lambda:False)
        self.assertEqual(error.exception.reason,'lease_lost');self.assertEqual(self.logins,0)

    def test_logged_in_wrong_name_does_not_confirm_success(self):
        self.scenario='wrong_identity'
        with self.assertRaises(LoginRecoveryRequired) as error:self.restore(timeout_ms=500)
        self.assertEqual(error.exception.reason,'identity_mismatch')

    def test_ad_login_does_not_navigate_to_or_require_personal_profile(self):
        self.scenario='wrong_identity'
        with patch(
                'account_creation.login_recovery.profile_is_confirmed',side_effect=AssertionError('must not check profile')):
            self.assertIs(self.restore(require_profile=False),self.page)
        self.assertNotIn('/me/',self.page.url)
        self.assertEqual(self.logins,1)

    def test_remark_identity_and_enabled_key_are_required(self):
        with self.assertRaises(LoginRecoveryRequired):credentials_from_remark(EMAIL+'|'+PASSWORD,'other@example.invalid')
        self.assertIsNone(credentials_from_remark(EMAIL+'|'+PASSWORD+'|'+KEY+'|',EMAIL).key)
        credentials=credentials_from_remark(EMAIL+'|'+PASSWORD+'|'+KEY+'|',EMAIL,two_factor_enabled=True)
        self.assertEqual(credentials.key.reveal(),KEY)
        self.assertNotIn(PASSWORD,repr(credentials));self.assertNotIn(EMAIL,repr(LoginCredentials(EMAIL,PASSWORD)))


if __name__=='__main__':unittest.main()
