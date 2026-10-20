import io
import html
import json
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import requests
from playwright.sync_api import Error as PlaywrightError, sync_playwright

from account_creation import profiles, webmail
from shared.environment_lock import EnvironmentInUse


CONFIG = {"remark": "example@example.test", "email_password": "fake-mail-password"}
LOGIN_HTML = """<!doctype html><html><body>
<form id="login-form" action="/?_task=login" method="post">
<input type="hidden" name="_token" value="fixture-generated-token">
<input id="rcmloginuser" name="_user" type="email" required>
<input id="rcmloginpwd" name="_pass" type="password" required>
<button id="rcmloginsubmit" type="submit">登录</button></form><div id="message"></div>
<script>window.submits=0; document.querySelector('form').onsubmit=e=>{
e.preventDefault(); window.submits++; const data=new FormData(e.target);
window.submitted={email:data.get('_user'),password:data.get('_pass'),token:data.get('_token')};
RESPONSE
};</script></body></html>"""
SUCCESS_JS = """window.rcmail={env:{task:'mail',username:window.submitted.email}};
history.pushState({},'', '/?_task=mail'); document.body.className='task-mail';
document.body.innerHTML='<div id="mailboxlist"></div><table id="messagelist"></table>';"""


class WebmailPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.html = LOGIN_HTML.replace('RESPONSE', SUCCESS_JS)
        # 所有网页请求拦截为本地 HTML，绝不访问真实邮箱或 AdsPower。
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=self.html))
        self.credentials = webmail.credentials_from_config(CONFIG)

    def test_login_uses_given_selectors_once_and_preserves_dynamic_token(self):
        result = webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
        self.assertEqual(result, 'logged_in')
        self.assertEqual(self.page.evaluate('window.submits'), 1)
        self.assertEqual(self.page.evaluate('window.submitted'), {
            'email': 'example@example.test', 'password': 'fake-mail-password', 'token': 'fixture-generated-token'})
        self.assertFalse(self.page.is_closed())

    def test_rejected_login_is_not_reported_as_success_or_retried(self):
        self.html = LOGIN_HTML.replace('RESPONSE', "document.querySelector('#message').innerHTML='<div class=error>fake-mail-password</div>';")
        with self.assertRaises(webmail.WebmailLoginError) as caught:
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
        self.assertIn('被拒绝', str(caught.exception))
        self.assertNotIn('fake-mail-password', str(caught.exception))
        self.assertEqual(self.page.evaluate('window.submits'), 1)

    def test_no_mailbox_marker_is_not_success(self):
        self.html = LOGIN_HTML.replace('RESPONSE', "history.pushState({},'', '/?_task=mail');document.body.innerHTML='Loading';")
        with self.assertRaises(webmail.WebmailLoginError) as caught:
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=300)
        self.assertIn('超时', str(caught.exception))
        self.assertEqual(self.page.evaluate('window.submits'), 1)

    def test_existing_matching_mailbox_is_not_submitted_again(self):
        self.html = "<body class=task-mail><div id=mailboxlist></div><script>window.rcmail={env:{task:'mail',username:'example@example.test'}};</script></body>"
        self.assertEqual(webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000), 'already_logged_in')

    def test_existing_unknown_or_other_account_stops(self):
        for account in ('other@example.test', ''):
            self.html = f"<body class=task-mail><div id=mailboxlist></div><script>window.rcmail={{env:{{task:'mail',username:'{account}'}}}};</script></body>"
            with self.subTest(account=account), self.assertRaises(webmail.WebmailLoginError):
                webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)

    def existing_mailbox(self, *, account='example@example.test', env_account=None, hidden=False, extra=''):
        # 账号区按Roundcube官方Elastic模板构造，全部内容虚构且所有网络被拦截。
        self.html = ('<body class="task-mail"><div id="layout-sidebar"' + (' style="display:none"' if hidden else '')
                     + '><div class="header"><span class="header-title username">' + html.escape(account)
                     + '</span></div><div id="mailboxlist"></div></div><table id="messagelist"></table>'
                     + extra + '<script>window.submits=0;window.clicks=0;document.addEventListener("click",()=>clicks++);'
                     + 'window.rcmail={env:' + json.dumps({'task': 'mail', **({'username': env_account} if env_account is not None else {})})
                     + '};</script></body>')

    def test_existing_matching_header_skips_login_without_clearing_session(self):
        self.existing_mailbox()
        self.context.add_cookies([{'name': 'fixture-session', 'value': 'fake-session-value', 'url': webmail.WEBMAIL_URL}])
        self.assertEqual(webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000), 'already_logged_in')
        self.assertEqual(self.page.evaluate('[window.submits,window.clicks]'), [0, 0])
        self.assertTrue(any(c['name'] == 'fixture-session' and c['value'] == 'fake-session-value'
                            for c in self.context.cookies()))

    def test_narrow_layout_hidden_account_header_still_identifies_session(self):
        self.existing_mailbox(hidden=True)
        self.assertEqual(webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000), 'already_logged_in')
        self.assertFalse(self.page.locator('#layout-sidebar').is_visible())

    def test_header_and_environment_normalize_case_and_surrounding_space(self):
        self.existing_mailbox(account=' \nEXAMPLE@example.test\u00a0', env_account=' example@EXAMPLE.test ')
        self.assertEqual(webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000), 'already_logged_in')

    def test_other_header_stops_without_click_or_exposing_credentials(self):
        self.existing_mailbox(account='other@example.test')
        with self.assertRaisesRegex(webmail.WebmailLoginError, '不一致') as caught:
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
        self.assertEqual(self.page.evaluate('window.clicks'), 0)
        self.assertNotIn(CONFIG['email_password'], str(caught.exception))
        self.assertNotIn('other@example.test', str(caught.exception))

    def test_conflicting_header_and_environment_stop_even_if_one_matches(self):
        for header, env in (('example@example.test', 'other@example.test'), ('other@example.test', 'example@example.test')):
            self.existing_mailbox(account=header, env_account=env)
            with self.assertRaisesRegex(webmail.WebmailLoginError, '冲突'):
                webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
            self.assertEqual(self.page.evaluate('window.clicks'), 0)

    def test_missing_account_is_reported_separately(self):
        self.existing_mailbox(account='')
        with self.assertRaisesRegex(webmail.WebmailLoginError, '未能读取当前账号标识'):
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)

    def test_email_in_message_sender_body_or_unscoped_username_is_not_identity(self):
        self.html = ('<body class="task-mail"><div id="mailboxlist"></div><table id="messagelist">'
                     '<tr><td>example@example.test</td></tr></table><div class="username">example@example.test</div>'
                     '<div id="messagebody"><div id="layout-sidebar"><div class="header">'
                     '<span class="username">example@example.test</span></div></div></div></body>')
        with self.assertRaisesRegex(webmail.WebmailLoginError, '未能读取当前账号标识'):
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)

    def test_conflicting_duplicate_headers_stop(self):
        self.existing_mailbox()
        self.html = self.html.replace('</span></div>', '</span><span class="username">other@example.test</span></div>', 1)
        with self.assertRaisesRegex(webmail.WebmailLoginError, '冲突'):
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)

    def test_new_login_conflicting_header_is_not_accepted(self):
        self.html = LOGIN_HTML.replace('RESPONSE', SUCCESS_JS + '''document.body.insertAdjacentHTML('afterbegin',
          '<div id="layout-sidebar"><div class="header"><span class="username">other@example.test</span></div></div>');''')
        with self.assertRaisesRegex(webmail.WebmailLoginError, '冲突'):
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
        self.assertEqual(self.page.evaluate('window.submits'), 1)

    def test_external_form_action_is_rejected_before_filling(self):
        self.html = LOGIN_HTML.replace('action="/?_task=login"', 'action="https://other.example.test/login"').replace('RESPONSE', SUCCESS_JS)
        with self.assertRaises(webmail.WebmailLoginError):
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
        self.assertEqual(self.page.locator('#rcmloginpwd').input_value(), '')
        self.assertEqual(self.page.evaluate('window.submits'), 0)

    def test_login_result_for_other_account_is_rejected(self):
        self.html = LOGIN_HTML.replace('RESPONSE', SUCCESS_JS + "window.rcmail.env.username='other@example.test';")
        with self.assertRaises(webmail.WebmailLoginError) as caught:
            webmail.login_webmail_page(self.page, self.credentials, timeout_ms=1000)
        self.assertIn('不一致', str(caught.exception))


class WebmailAdapterTests(unittest.TestCase):
    def setUp(self):
        from contextlib import nullcontext
        slot = patch.object(profiles.AdsPowerProfileClient, 'api_slot', side_effect=nullcontext)
        slot.start()
        self.addCleanup(slot.stop)

    def test_invalid_credentials_never_open_environment(self):
        with patch.object(profiles.AdsPowerProfileClient, 'start_environment') as start:
            for config in ({}, {**CONFIG, 'remark': 'email|password'}, {**CONFIG, 'email_password': ''}):
                with self.subTest(config=config), self.assertRaises(profiles.ProfileValidationError):
                    webmail.login_webmail_in_environment('example-env', config)
        start.assert_not_called()

    def test_credentials_do_not_depend_on_proxy_or_group(self):
        self.assertEqual(webmail.credentials_from_config(CONFIG).password, 'fake-mail-password')
        self.assertNotIn('fake-mail-password', repr(webmail.credentials_from_config(CONFIG)))

    def test_lock_is_acquired_before_opening_and_page_is_retained(self):
        events = []
        @contextmanager
        def lock(env):
            events.append('lock:' + env)
            yield
            events.append('unlock')
        client, playwright, browser, page = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        client.start_environment.side_effect = lambda env: events.append('start:' + env) or 'ws://127.0.0.1:1234/'
        playwright.chromium.connect_over_cdp.return_value = browser
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        with patch.object(webmail, 'environment_lock', side_effect=lock), patch.object(
                profiles, 'AdsPowerProfileClient', return_value=client), patch.object(
                webmail, 'sync_playwright') as factory, patch.object(
                webmail, 'bounded_browser_call', side_effect=lambda target, method, timeout: getattr(target, method)()), patch.object(
                webmail, 'login_webmail_page', return_value='logged_in') as login:
            factory.return_value.__enter__.return_value = playwright
            result = webmail.login_webmail_in_environment('example-env', CONFIG)
        self.assertEqual(events, ['lock:example-env', 'start:example-env', 'unlock'])
        self.assertEqual(result.environment_id, 'example-env')
        login.assert_called_once()
        client.start_environment.assert_called_once_with('example-env')
        client.create_profile.assert_not_called()
        browser.close.assert_not_called()
        page.close.assert_not_called()

    def test_busy_environment_is_not_opened(self):
        with patch.object(webmail, 'environment_lock', side_effect=EnvironmentInUse('occupied')), patch.object(
                profiles.AdsPowerProfileClient, 'start_environment') as start:
            with self.assertRaises(webmail.WebmailEnvironmentBusy) as caught:
                webmail.login_webmail_in_environment('example-env', CONFIG)
        start.assert_not_called()
        from account_creation.batch import _safe_reason
        self.assertEqual(_safe_reason(caught.exception), 'busy')

    def test_control_connection_failures_have_fixed_diagnostics_before_any_business(self):
        from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic
        from account_creation.batch import _safe_reason
        failures = (
            (webmail.PlaywrightTimeout('Timeout <ws connected> ws://127.0.0.1:1234/fake-secret'), 'cdp_initialize_timeout'),
            (webmail.PlaywrightTimeout('Timeout ws://127.0.0.1:1234/fake-secret'), 'cdp_connect_timeout'),
            (webmail.PlaywrightError('fake-secret'), 'cdp_connection_failed'),
        )
        for error, reason in failures:
            with self.subTest(reason=reason):
                client, playwright = MagicMock(), MagicMock()
                client.start_environment.return_value = 'ws://127.0.0.1:1234/fake-secret'
                playwright.chromium.connect_over_cdp.side_effect = error
                with patch.object(webmail, 'environment_lock'), patch.object(
                        profiles, 'AdsPowerProfileClient', return_value=client), patch.object(
                        webmail, 'sync_playwright') as factory, patch.object(
                        webmail, 'allow_facebook_notifications') as permissions, patch.object(
                        webmail, 'login_webmail_page') as login, patch.object(webmail, 'Workflow') as workflow:
                    factory.return_value.__enter__.return_value = playwright
                    with self.assertRaises(webmail.BrowserConnectionError) as caught:
                        webmail.login_webmail_in_environment('example-env', CONFIG)
                self.assertIsInstance(caught.exception, webmail.WebmailLoginError)
                self.assertEqual(_safe_reason(caught.exception), 'browser_control')
                self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason, reason)
                self.assertNotIn('fake-secret', str(caught.exception) + error_diagnostic(caught.exception))
                login.assert_not_called()
                permissions.assert_not_called()
                workflow.assert_not_called()
                playwright.chromium.connect_over_cdp.assert_called_once()
                client.create_profile.assert_not_called()

    def test_empty_browser_context_has_own_diagnostic_and_does_not_login(self):
        from account_creation.api_diagnostics import error_diagnostic, ApiDiagnostic
        client, playwright, browser = MagicMock(), MagicMock(), MagicMock()
        browser.contexts = []
        playwright.chromium.connect_over_cdp.return_value = browser
        with patch.object(webmail, 'environment_lock'), patch.object(
                profiles, 'AdsPowerProfileClient', return_value=client), patch.object(
                webmail, 'sync_playwright') as factory, patch.object(webmail, 'login_webmail_page') as login:
            factory.return_value.__enter__.return_value = playwright
            with self.assertRaises(webmail.BrowserConnectionError) as caught:
                webmail.login_webmail_in_environment('example-env', CONFIG)
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason, 'context_missing')
        login.assert_not_called()
        browser.close.assert_not_called()

    def test_cli_reports_result_without_credentials(self):
        output = io.StringIO()
        with patch.object(webmail, 'login_webmail_in_environment', return_value=webmail.WebmailLoginResult(
                'example-env', 'logged_in')) as login, patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env']), 0)
        login.assert_called_once()
        self.assertIn('邮箱登录成功', output.getvalue())
        self.assertNotIn('fake-mail-password', output.getvalue())

    def test_start_api_opens_only_exact_environment_and_does_not_create(self):
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {'code': 0, 'data': {'ws': {'puppeteer': 'ws://127.0.0.1:1234/'}}}
        with patch('account_creation.profiles.requests.Session', return_value=session), patch(
                'account_creation.profiles.requests.post') as post:
            result = profiles.AdsPowerProfileClient(api_key='').start_environment('example-env')
        self.assertEqual(result, 'ws://127.0.0.1:1234/')
        self.assertFalse(session.trust_env)
        session.get.assert_called_once()
        params = session.get.call_args.kwargs['params']
        self.assertEqual({k: v for k, v in params.items() if k != 'launch_args'},
                         {'user_id': 'example-env', 'ip_tab': 1, 'headless': 0})
        import json
        self.assertEqual(json.loads(params['launch_args']), ['--window-size=1920,1080'])
        from urllib.parse import parse_qs, urlsplit
        encoded = requests.Request('GET', 'http://localhost:50325/api/v1/browser/start', params=params).prepare()
        query = parse_qs(urlsplit(encoded.url).query)
        self.assertEqual(json.loads(query['launch_args'][0]), ['--window-size=1920,1080'])
        post.assert_not_called()

    def test_start_api_error_is_fixed_and_not_retried(self):
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.side_effect = requests.Timeout('fake-mail-password')
        with patch('account_creation.profiles.requests.Session', return_value=session):
            with self.assertRaises(profiles.EnvironmentOpenError) as caught:
                profiles.AdsPowerProfileClient(api_key='').start_environment('example-env')
        self.assertNotIn('fake-mail-password', str(caught.exception))
        session.get.assert_called_once()

    def test_start_api_invalid_response_or_missing_control_address_stops(self):
        for body in ([], {'code': False}, {'code': -1, 'msg': 'fake-mail-password'},
                     {'code': 0}, {'code': 0, 'data': {'ws': {'puppeteer': 'invalid'}}}):
            session = MagicMock()
            session.__enter__.return_value = session
            session.get.return_value.status_code = 200
            session.get.return_value.json.return_value = body
            with self.subTest(body=body), patch('account_creation.profiles.requests.Session', return_value=session):
                with self.assertRaises(profiles.EnvironmentOpenError) as caught:
                    profiles.AdsPowerProfileClient(api_key='').start_environment('example-env')
            self.assertNotIn('fake-mail-password', str(caught.exception))
            session.get.assert_called_once()

    def test_cli_combined_flow_uses_newly_returned_id(self):
        output = io.StringIO()
        with patch.object(webmail, 'credentials_from_config'), patch.object(
                profiles, 'create_profile_from_config', return_value=profiles.CreatedProfile('new-example-env')) as create, patch.object(
                webmail, 'login_webmail_in_environment', return_value=webmail.WebmailLoginResult(
                    'new-example-env', 'logged_in')) as login, patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--create-and-login']), 0)
        create.assert_called_once()
        login.assert_called_once_with('new-example-env', base_url=profiles.DEFAULT_BASE_URL)
        self.assertIn('environment_id=new-example-env', output.getvalue())

    def test_cli_combined_flow_validates_email_before_creating(self):
        with patch.object(profiles, 'PROFILE_CONFIG', {}), patch.object(
                profiles, 'create_profile_from_config') as create, patch('sys.stdout', io.StringIO()):
            self.assertEqual(webmail.main(['--create-and-login']), 2)
        create.assert_not_called()

    def test_cli_login_failure_preserves_created_id_and_does_not_create_again(self):
        output = io.StringIO()
        with patch.object(webmail, 'credentials_from_config'), patch.object(
                profiles, 'create_profile_from_config', return_value=profiles.CreatedProfile('new-example-env')) as create, patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.WebmailLoginError('登录失败')), patch(
                'sys.stdout', output):
            self.assertEqual(webmail.main(['--create-and-login']), 1)
        create.assert_called_once()
        self.assertIn('environment_id=new-example-env', output.getvalue())

    def test_cli_uncertain_creation_never_opens_or_logs_in(self):
        with patch.object(webmail, 'credentials_from_config'), patch.object(
                profiles, 'create_profile_from_config', side_effect=profiles.ProfileCreationUncertain('待核查')) as create, patch.object(
                webmail, 'login_webmail_in_environment') as login, patch('sys.stdout', io.StringIO()):
            self.assertEqual(webmail.main(['--create-and-login']), 3)
        create.assert_called_once()
        login.assert_not_called()


if __name__ == '__main__':
    unittest.main()
