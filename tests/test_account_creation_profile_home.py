import base64
import io
import json
import tempfile
import unittest
from unittest.mock import ANY, MagicMock, patch

from playwright.sync_api import sync_playwright

from account_creation import profiles, profile_home, registration as reg, webmail


CONFIG = {'full_name': 'Example Surname', 'remark': 'example@example.test', 'email_password': 'fake-password'}


SPAN_PROFILE = '''<main><div id="profile-header">
  <div><div><div role="button" aria-label="Profile picture actions" aria-expanded="false">
    <svg role="img" aria-label="Profile picture actions"></svg>
    <div aria-hidden="true"><div role="button" aria-label="Update profile picture">Camera</div></div>
  </div></div></div>
  <div role="button"><span dir="auto">Example Surname<span></span></span></div>
  <a href="#edit" role="link">Edit profile</a>
</div><section id="feed"></section></main>'''


class ProfileHomePageTests(unittest.TestCase):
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
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='<!doctype html><body>Offline</body>'))
        self.page.goto('https://www.facebook.com/welcome')

    def fixture(self, *, expanded=False, name='Example Surname', href='/me/', duplicate=False,
                destination='/example.surname.123', heading='Example Surname'):
        extra = '<a href="/me/">Other Surname</a>' if duplicate else ''
        self.page.set_content(f'''<!doctype html><body>
        <div role="button" aria-label="Your profile" aria-haspopup="dialog" aria-expanded="{'true' if expanded else 'false'}" tabindex="0">
            <svg role="img" aria-label="Your profile"></svg>
        </div>
        <div id="dynamic-popup" style="display:{'block' if expanded else 'none'}">
            <a href="{href}" role="link"><svg aria-hidden="true"></svg><span>{name}</span></a>{extra}
        </div>
        <a href="/me/" style="display:none">Hidden Surname</a>
        <script>
        window.avatarClicks=0;window.profileClicks=0;
        const button=document.querySelector('[role=button]');
        button.onclick=()=>{{window.avatarClicks++;
            const opened=button.getAttribute('aria-expanded')==='true';
            button.setAttribute('aria-expanded', opened?'false':'true');
            document.querySelector('#dynamic-popup').style.display=opened?'none':'block';}};
        document.querySelectorAll('#dynamic-popup a').forEach(a=>a.onclick=e=>{{
            e.preventDefault();window.profileClicks++;
            history.pushState({{}},'',{json.dumps(destination)});
            document.querySelector('#dynamic-popup').remove();
            const h=document.createElement('h1');h.textContent={json.dumps(heading)};document.body.appendChild(h);
        }});
        </script></body>''')

    def open(self, name='Example Surname'):
        return profile_home.open_own_profile(self.page, name, timeout_ms=350)

    def test_avatar_then_matching_name_opens_profile_and_keeps_page(self):
        self.fixture()
        self.assertEqual(self.open(), 'opened')
        self.assertEqual(self.page.evaluate('[window.avatarClicks,window.profileClicks]'), [1, 1])
        self.assertTrue(self.page.url.endswith('/example.surname.123'))
        self.assertFalse(self.page.is_closed())

    def test_new_account_button_and_shortcuts_numeric_link_open_original_profile_once(self):
        self.fixture(destination='/profile.php?id=700000000000001')
        self.page.get_by_role('button', name='Your profile', exact=True).evaluate('e=>e.setAttribute("aria-label","Account, your profile")')
        self.page.locator('#dynamic-popup').evaluate('''e=>{
            e.style.display='block';e.setAttribute('role','navigation');e.setAttribute('aria-label','Shortcuts');
            e.querySelector('a').href='/profile.php?id=700000000000001';
        }''')
        self.assertEqual(self.open(),'opened')
        self.assertEqual(self.page.evaluate('[window.avatarClicks,window.profileClicks]'),[0,1])

    def test_expanded_menu_is_not_closed_again(self):
        self.fixture(expanded=True)
        self.open()
        self.assertEqual(self.page.evaluate('[window.avatarClicks,window.profileClicks]'), [0, 1])

    def test_name_is_dynamic_and_whitespace_normalized(self):
        self.fixture(name='  Other\u00a0 Surname  ', heading='Other Surname', href='https://www.facebook.com/me/')
        self.assertEqual(self.open('Other Surname'), 'opened')

    def test_wrong_name_does_not_click_profile_link(self):
        self.fixture(name='Other Surname')
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('window.profileClicks'), 0)

    def test_duplicate_visible_profile_entries_stop(self):
        self.fixture(duplicate=True)
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('window.profileClicks'), 0)

    def test_wrong_or_external_link_is_not_clicked(self):
        for href in ('/other-profile/', 'https://other.example.test/me/'):
            with self.subTest(href=href):
                self.fixture(href=href)
                with self.assertRaises(reg.RegistrationReviewRequired):
                    self.open()
                self.assertEqual(self.page.evaluate('window.profileClicks'), 0)

    def test_verification_or_registration_page_is_not_reported_as_opened(self):
        for destination in ('/checkpoint/verify', '/login/', '/chinabusinesses/userprofile/', '/'):
            with self.subTest(destination=destination):
                self.fixture(destination=destination)
                with self.assertRaises(reg.RegistrationReviewRequired):
                    self.open()

    def test_wrong_heading_after_click_requires_review_without_retry(self):
        self.fixture(heading='Other Surname')
        with self.assertRaises(reg.RegistrationReviewRequired) as caught:
            self.open()
        self.assertEqual(self.page.evaluate('window.profileClicks'), 1)
        self.assertNotIn(CONFIG['email_password'], str(caught.exception))

    def test_extra_verification_without_avatar_stops(self):
        self.page.set_content('<h1>Verify your account</h1>')
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.open()

    def test_external_page_with_same_button_is_not_clicked(self):
        self.page.goto('https://other.example.test/')
        self.fixture()
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('window.avatarClicks'), 0)

    def test_span_name_header_after_me_navigation_is_confirmed(self):
        self.fixture(destination='/profile.php?id=12345')
        self.page.locator('#dynamic-popup a').evaluate('''(a, html) => a.addEventListener('click', () => {
            document.querySelector('h1').remove();document.body.insertAdjacentHTML('beforeend', html);
        })''', SPAN_PROFILE)
        self.assertEqual(self.open(), 'opened')
        self.assertEqual(self.page.evaluate('[window.avatarClicks,window.profileClicks]'), [1, 1])
        self.assertEqual(self.page.get_by_role('heading').count(), 0)

    def test_resume_on_span_header_does_not_reopen_menu(self):
        from account_creation.workflow import confirm_profile
        self.page.goto('https://www.facebook.com/profile.php?id=12345')
        self.page.set_content(SPAN_PROFILE)
        operations = MagicMock()
        self.assertEqual(confirm_profile(self.page, CONFIG['full_name'], operations), 'opened')
        operations.open_own_profile.assert_not_called()

    def test_span_header_requires_local_name_edit_link_and_unique_avatar(self):
        self.page.goto('https://www.facebook.com/profile.php?id=12345')
        variants = (
            SPAN_PROFILE.replace('Example Surname', 'Other Surname'),
            SPAN_PROFILE.replace('Edit profile', 'Other action'),
            SPAN_PROFILE.replace('<span dir="auto">', '<span dir="auto" hidden>'),
            SPAN_PROFILE.replace('<section id="feed">', '<section id="feed"><button>Example Surname</button>')
                .replace('<div role="button"><span dir="auto">Example Surname<span></span></span></div>', ''),
            SPAN_PROFILE.replace('</main>', '<button aria-label="Profile picture actions">Duplicate</button></main>'),
            SPAN_PROFILE.replace('<a href="#edit" role="link">Edit profile</a>', '')
                .replace('<section id="feed">', '<section id="feed"><a href="#edit">Edit profile</a>'),
        )
        for html in variants:
            with self.subTest(html=html):
                self.page.set_content(html)
                self.assertFalse(profile_home.profile_is_confirmed(self.page, CONFIG['full_name']))

    def test_span_header_on_login_or_external_page_cannot_confirm_profile(self):
        for url in ('https://www.facebook.com/', 'https://www.facebook.com/checkpoint/verify',
                    'https://www.facebook.com/settings', 'https://other.example.test/profile.php?id=12345'):
            with self.subTest(url=url):
                self.page.goto(url)
                self.page.set_content(SPAN_PROFILE)
                self.assertFalse(profile_home.profile_is_confirmed(self.page, CONFIG['full_name']))


class ProfileHomeFlowTests(unittest.TestCase):
    def run_flow(self, *, error=None, checkpoint_error=False, avatar_status='saved', cover_status='saved', settings_error=None,
                 settings_status='opened', two_factor_error=None, account_error=None, account_status='clicked', password_error=None,
                 password_status='clicked', method_error=None, method_status='clicked', key_error=None, remark_error=None,
                 remark_status='verified', code_error=None, code_status='filled', next_error=None,
                 next_status='clicked', done_error=None, done_status='clicked', home_error=None):
        client, playwright, browser, page, target, state, avatar_store = [MagicMock() for _ in range(7)]
        from account_creation import workflow
        from account_creation.workflow_state import WorkflowState
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # 本组隔离原个人账号链路；新增主页整链路由page_workflow离线浏览器测试覆盖。
        journal_patcher = patch.object(workflow, 'WorkflowState', side_effect=lambda env, identity, **options:
            WorkflowState(env, identity, directory=directory.name, require_page_creation=False))
        journal_patcher.start()
        self.addCleanup(journal_patcher.stop)
        browser_call_patcher = patch.object(workflow, 'bounded_browser_call',
            side_effect=lambda obj, method, timeout: getattr(obj, method)())
        browser_call_patcher.start()
        self.addCleanup(browser_call_patcher.stop)
        state.record = {'status': 'prepared', 'identity': 'a' * 64}
        target.url = 'https://www.facebook.com/example-profile'
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        playwright.chromium.connect_over_cdp.return_value = browser
        state.prepare.return_value = reg.RegistrationData('Example', 'Surname', CONFIG['remark'], CONFIG['email_password'], reg.date(1990, 2, 3))
        if checkpoint_error:
            def save(status):
                if status == 'profile_home_opened':
                    raise reg.RegistrationError('无法保存')
            state.checkpoint.side_effect = save
        events = []
        security_page = MagicMock()
        security_page.url = 'https://accountscenter.facebook.com/password_and_security/'
        self.fake_key = webmail.TotpSetupKey(base64.b32encode(b'fictional setup seed').decode('ascii').rstrip('='))
        def submit(p, data, checkpoint):
            self.assertIs(p, target)
            events.append('submit')
            checkpoint('submitting')
            checkpoint('submitted_needs_review')
            return 'submitted_needs_review'
        def navigate(p, name):
            self.assertIs(p, target)
            self.assertEqual(name, CONFIG['full_name'])
            events.append('profile')
            if error:
                raise error
            return 'opened'
        def upload(p, reservation, store):
            self.assertIs(p, target)
            self.assertIs(store, avatar_store)
            self.assertIs(reservation, avatar_store.reserve.return_value)
            events.append('avatar')
            return avatar_status
        cover_store = MagicMock()
        def cover(p, reservation, store):
            self.assertIs(p, target)
            self.assertIs(store, cover_store)
            self.assertIs(reservation, cover_store.reserve.return_value)
            events.append('cover')
            return cover_status
        def settings(p):
            self.assertIs(p, target)
            events.append('settings')
            if settings_error:
                raise settings_error
            return settings_status
        def two_factor(p, *, before_action=None):
            if before_action:
                before_action()
            self.assertIs(p, target)
            events.append('two_factor')
            if two_factor_error:
                raise two_factor_error
            return security_page
        def select_account(p, full_name, *, before_action=None):
            if before_action:
                before_action()
            self.assertIs(p, security_page)
            self.assertEqual(full_name, CONFIG['full_name'])
            events.append('account')
            if account_error:
                raise account_error
            return account_status
        def confirm_password(p, password, *, before_action=None):
            if before_action:
                before_action()
            self.assertIs(p, security_page)
            self.assertEqual(password, CONFIG['email_password'])
            events.append('password')
            if password_error:
                raise password_error
            return password_status
        def select_method(p, *, before_action=None):
            if before_action:
                before_action()
            self.assertIs(p, security_page)
            events.append('method')
            if method_error:
                raise method_error
            return method_status
        def read_key(p, name):
            self.assertIs(p, security_page)
            self.assertEqual(name, CONFIG['full_name'])
            events.append('key')
            if key_error:
                raise key_error
            return self.fake_key
        def save_remark(environment_id, key, **options):
            self.assertEqual(environment_id, 'example-env')
            self.assertIs(key, self.fake_key)
            before_write = options.pop('before_write', None)
            self.assertEqual(options, {'base_url': profiles.DEFAULT_BASE_URL, 'api_key': None})
            events.append('remark')
            if remark_error:
                raise remark_error
            return remark_status
        def fill_code(p, name, key):
            self.assertIs(p, security_page)
            self.assertEqual(name, CONFIG['full_name'])
            self.assertIs(key, self.fake_key)
            events.append('code')
            if code_error:
                raise code_error
            return code_status
        def click_next(p, name, key, *, before_action=None):
            if before_action:
                before_action()
            self.assertIs(p, security_page)
            self.assertEqual(name, CONFIG['full_name'])
            self.assertIs(key, self.fake_key)
            events.append('next')
            if next_error:
                raise next_error
            return next_status
        def click_done(p, name, *, before_action=None):
            if before_action:
                before_action()
            self.assertIs(p, security_page)
            self.assertEqual(name, CONFIG['full_name'])
            events.append('done')
            if done_error:
                raise done_error
            return done_status
        def return_home(p, *, settings_page):
            self.assertIs(p, security_page)
            self.assertIs(settings_page, target)
            events.append('home')
            if home_error:
                raise home_error
            return target
        code_patcher = patch.object(webmail, 'fill_totp_setup_code', side_effect=fill_code)
        code_mock = code_patcher.start()
        self.addCleanup(code_patcher.stop)
        next_patcher = patch.object(webmail, 'click_totp_code_next', side_effect=click_next)
        next_mock = next_patcher.start()
        self.addCleanup(next_patcher.stop)
        done_patcher = patch.object(webmail, 'click_totp_setup_done', side_effect=click_done)
        done_mock = done_patcher.start()
        self.addCleanup(done_patcher.stop)
        home_patcher = patch.object(webmail, 'return_to_facebook_home', side_effect=return_home)
        home_mock = home_patcher.start()
        self.addCleanup(home_patcher.stop)
        notification_patcher = patch.object(webmail, 'allow_facebook_notifications')
        notification_patcher.start()
        self.addCleanup(notification_patcher.stop)
        for module in (webmail, workflow):
            cleanup_patcher = patch.object(module, 'ensure_facebook_notifications_ready', return_value='ready')
            cleanup_patcher.start()
            self.addCleanup(cleanup_patcher.stop)
        # 此组装配测试全部使用MagicMock页面；入口mock返回即表示账号弹窗就绪。
        # 异步渲染和真实DOM核对由test_account_creation_workflow中的离线浏览器覆盖。
        stage_patcher = patch.object(workflow, 'center_stage',
                                     side_effect=lambda page, name, **kwargs: 'success' if 'next' in events else
                                     ('password' if 'account' in events else 'account'))
        stage_patcher.start()
        self.addCleanup(stage_patcher.stop)
        success_patcher = patch.object(workflow, 'confirm_totp_success')
        success_patcher.start()
        self.addCleanup(success_patcher.stop)
        remember_patcher = patch.object(workflow, 'accept_remember_password', return_value='absent')
        remember_patcher.start()
        self.addCleanup(remember_patcher.stop)
        with patch.object(webmail, 'environment_lock'), patch.object(profiles, 'AdsPowerProfileClient', return_value=client), patch.object(
                webmail, 'sync_playwright') as factory, patch.object(webmail, 'bounded_browser_call',
                side_effect=lambda obj, method, timeout: getattr(obj, method)()), patch.object(
                webmail, 'RegistrationState', return_value=state), patch.object(webmail, 'login_webmail_page', return_value='logged_in'), patch.object(
                webmail, 'open_profile_invitation', return_value=target), patch.object(webmail, 'fill_and_submit_profile', side_effect=submit) as submit_mock, patch.object(
                webmail, 'open_own_profile', side_effect=navigate) as navigate_mock, patch.object(
                webmail, 'AvatarStore', return_value=avatar_store), patch.object(
                webmail, 'upload_and_save_profile_picture', side_effect=upload) as upload_mock, patch.object(
                webmail, 'CoverStore', return_value=cover_store), patch.object(
                webmail, 'upload_and_save_cover', side_effect=cover) as cover_mock, patch.object(
                webmail, 'open_settings_page', side_effect=settings) as settings_mock, patch.object(
                webmail, 'click_two_factor_entry', side_effect=two_factor) as two_factor_mock, patch.object(
                webmail, 'select_two_factor_account', side_effect=select_account) as account_mock, patch.object(
                webmail, 'confirm_two_factor_password', side_effect=confirm_password) as password_mock, patch.object(
                webmail, 'select_authentication_app_method', side_effect=select_method) as method_mock, patch.object(
                webmail, 'read_totp_setup_key', side_effect=read_key) as key_mock, patch.object(
                webmail, 'save_totp_key_to_remark', side_effect=save_remark) as remark_mock:
            factory.return_value.__enter__.return_value = playwright
            try:
                result = webmail.login_webmail_in_environment('example-env', CONFIG, submit_profile=True)
            finally:
                submit_mock.assert_called_once()
                navigate_mock.assert_called_once()
                client.start_environment.assert_called_once_with('example-env')
                client.create_profile.assert_not_called()
                browser.close.assert_not_called()
                expected_events = ['submit', 'profile'] if error or checkpoint_error else ['submit', 'profile', 'avatar']
                if not error and not checkpoint_error and avatar_status == 'saved':
                    expected_events.append('cover')
                    if cover_status == 'saved':
                        expected_events.append('settings')
                        if not settings_error and settings_status == 'opened':
                            expected_events.append('two_factor')
                            if not two_factor_error:
                                expected_events.append('account')
                                if not account_error and account_status == 'clicked':
                                    expected_events.append('password')
                                    if not password_error and password_status == 'clicked':
                                        expected_events.append('method')
                                        if not method_error and method_status == 'clicked':
                                            expected_events.append('key')
                                            if not key_error:
                                                expected_events.append('remark')
                                                if not remark_error and remark_status == 'verified':
                                                    expected_events.append('code')
                                                    if not code_error and code_status == 'filled':
                                                        expected_events.append('next')
                                                        if not next_error and next_status == 'clicked':
                                                            expected_events.append('done')
                                                            if not done_error and done_status == 'clicked':
                                                                expected_events.append('home')
                self.assertEqual(events, expected_events)
                if 'settings' in expected_events:
                    settings_mock.assert_called_once_with(target)
                else:
                    settings_mock.assert_not_called()
                if 'two_factor' in expected_events:
                    two_factor_mock.assert_called_once_with(target, before_action=ANY)
                else:
                    two_factor_mock.assert_not_called()
                if 'account' in expected_events:
                    account_mock.assert_called_once_with(security_page, CONFIG['full_name'], before_action=ANY)
                else:
                    account_mock.assert_not_called()
                if 'password' in expected_events:
                    password_mock.assert_called_once_with(security_page, CONFIG['email_password'], before_action=ANY)
                else:
                    password_mock.assert_not_called()
                if 'method' in expected_events:
                    method_mock.assert_called_once_with(security_page, before_action=ANY)
                else:
                    method_mock.assert_not_called()
                if 'key' in expected_events:
                    key_mock.assert_called_once_with(security_page, CONFIG['full_name'])
                else:
                    key_mock.assert_not_called()
                if 'remark' in expected_events:
                    remark_mock.assert_called_once_with('example-env', self.fake_key, base_url=profiles.DEFAULT_BASE_URL, api_key=None, before_write=ANY)
                else:
                    remark_mock.assert_not_called()
                if 'code' in expected_events:
                    code_mock.assert_called_once_with(security_page, CONFIG['full_name'], self.fake_key)
                else:
                    code_mock.assert_not_called()
                if 'next' in expected_events:
                    next_mock.assert_called_once_with(security_page, CONFIG['full_name'], self.fake_key, before_action=ANY)
                else:
                    next_mock.assert_not_called()
                if 'done' in expected_events:
                    done_mock.assert_called_once_with(security_page, CONFIG['full_name'], before_action=ANY)
                else:
                    done_mock.assert_not_called()
                if 'home' in expected_events:
                    home_mock.assert_called_once_with(security_page, settings_page=target)
                else:
                    home_mock.assert_not_called()
                if error or checkpoint_error:
                    upload_mock.assert_not_called()
                    cover_mock.assert_not_called()
                else:
                    upload_mock.assert_called_once()
                    if avatar_status == 'saved':
                        cover_mock.assert_called_once()
                    else:
                        cover_mock.assert_not_called()
                avatar_store.reserve.assert_called_once_with('example-env')
                self.checkpoints = [call.args[0] for call in state.checkpoint.call_args_list]
        return result

    def test_submit_flow_continues_in_same_page_and_saves_profile_checkpoint(self):
        result = self.run_flow()
        self.assertEqual(result.profile_status, 'opened')
        self.assertEqual(result.avatar_status, 'saved')
        self.assertEqual(result.cover_status, 'saved')
        self.assertEqual(result.settings_status, 'opened')
        self.assertEqual(result.two_factor_status, 'clicked')
        self.assertEqual(result.two_factor_account_status, 'clicked')
        self.assertEqual(result.password_confirmation_status, 'clicked')
        self.assertEqual(result.authentication_method_status, 'clicked')
        self.assertEqual(result.totp_key_status, 'read')
        self.assertEqual(result.remark_status, 'verified')
        self.assertEqual(result.totp_code_status, 'filled')
        self.assertEqual(result.totp_next_status, 'clicked')
        self.assertEqual(result.totp_done_status, 'clicked')
        self.assertEqual(result.facebook_home_status, 'opened')
        self.assertIs(result.totp_setup_key, self.fake_key)
        self.assertNotIn(self.fake_key.reveal(), repr(result))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_navigation_failure_leaves_submission_checkpoint_and_does_not_retry(self):
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow(error=reg.RegistrationReviewRequired('需要核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review'])

    def test_cover_is_not_started_when_avatar_is_only_preview_ready(self):
        with self.assertRaises(webmail.CoverReviewRequired):
            self.run_flow(avatar_status='preview_ready')

    def test_settings_requires_confirmed_cover(self):
        with self.assertRaises(webmail.SettingsNavigationReviewRequired):
            self.run_flow(cover_status='preview_ready')

    def test_settings_failure_preserves_submission_without_repeating(self):
        with self.assertRaises(webmail.SettingsNavigationReviewRequired):
            self.run_flow(settings_error=webmail.SettingsNavigationReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_settings_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.SettingsNavigationReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('设置导航需要核查', output.getvalue())

    def test_two_factor_requires_confirmed_settings(self):
        with self.assertRaises(webmail.TwoFactorNavigationReviewRequired):
            self.run_flow(settings_status='unknown')

    def test_two_factor_failure_does_not_repeat_registration_or_images(self):
        with self.assertRaises(webmail.TwoFactorNavigationReviewRequired):
            self.run_flow(two_factor_error=webmail.TwoFactorNavigationReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_two_factor_clicked_without_claiming_enabled(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', settings_status='opened', two_factor_status='clicked')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('已点击 Two-factor authentication 并停止', output.getvalue())
        self.assertIn('尚未设置或启用 2FA', output.getvalue())
        self.assertNotIn('已进入 Settings 设置页并停止', output.getvalue())

    def test_cli_reports_two_factor_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.TwoFactorNavigationReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('双重验证入口需要核查', output.getvalue())

    def test_account_selection_failure_preserves_submission_and_does_not_repeat(self):
        with self.assertRaises(webmail.TwoFactorAccountReviewRequired):
            self.run_flow(account_error=webmail.TwoFactorAccountReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_account_clicked_without_claiming_enabled(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', two_factor_status='clicked',
                                           two_factor_account_status='clicked')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('已核对并点击当前 Facebook 账号', output.getvalue())
        self.assertIn('尚未设置或启用 2FA', output.getvalue())
        self.assertNotIn('已点击 Two-factor authentication 并停止', output.getvalue())

    def test_cli_reports_account_selection_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.TwoFactorAccountReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('双重验证账号选择需要核查', output.getvalue())

    def test_password_is_not_filled_if_account_not_confirmed_clicked(self):
        with self.assertRaises(webmail.PasswordConfirmationReviewRequired):
            self.run_flow(account_status='unknown')

    def test_password_failure_preserves_previous_checkpoints_without_retry(self):
        with self.assertRaises(webmail.PasswordConfirmationReviewRequired):
            self.run_flow(password_error=webmail.PasswordConfirmationReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_continue_clicked_without_password_or_success_claim(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', two_factor_account_status='clicked',
                                           password_confirmation_status='clicked')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('点击一次 Continue', output.getvalue())
        self.assertIn('复核结果待确认，尚未启用 2FA', output.getvalue())
        self.assertNotIn(CONFIG['email_password'], output.getvalue())
        self.assertNotIn('已核对并点击当前 Facebook 账号', output.getvalue())

    def test_cli_reports_password_confirmation_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.PasswordConfirmationReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('密码复核需要核查', output.getvalue())

    def test_cli_distinguishes_password_not_required_from_password_submitted(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', password_confirmation_status='not_required')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('本次未要求密码复核', output.getvalue())
        self.assertIn('未填写或提交密码', output.getvalue())
        self.assertNotIn('已填写注册密码', output.getvalue())
        self.assertNotIn(CONFIG['email_password'], output.getvalue())

    def test_method_selection_requires_password_continue_clicked(self):
        with self.assertRaises(webmail.AuthenticationMethodReviewRequired):
            self.run_flow(password_status='unknown')

    def test_method_failure_preserves_previous_checkpoints_without_retry(self):
        with self.assertRaises(webmail.AuthenticationMethodReviewRequired):
            self.run_flow(method_error=webmail.AuthenticationMethodReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_method_continue_without_claiming_binding(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', password_confirmation_status='clicked',
                                           authentication_method_status='clicked')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('已确认 Authentication app 并点击一次 Continue', output.getvalue())
        self.assertIn('尚未完成绑定或启用 2FA', output.getvalue())
        self.assertNotIn(CONFIG['email_password'], output.getvalue())
        self.assertNotIn('复核结果待确认', output.getvalue())

    def test_cli_reports_method_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.AuthenticationMethodReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('验证器方式选择需要核查', output.getvalue())

    def test_key_read_requires_method_continue_clicked(self):
        with self.assertRaises(webmail.TotpKeyReviewRequired):
            self.run_flow(method_status='unknown')

    def test_key_read_failure_preserves_checkpoints_without_repeating(self):
        with self.assertRaises(webmail.TotpKeyReviewRequired):
            self.run_flow(key_error=webmail.TotpKeyReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_key_read_without_exposing_key(self):
        output = io.StringIO()
        key = webmail.TotpSetupKey(base64.b32encode(b'another fictional seed').decode('ascii').rstrip('='))
        result = webmail.WebmailLoginResult('example-env', 'logged_in', authentication_method_status='clicked',
                                           totp_key_status='read', totp_setup_key=key)
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('在内存读取设置密钥', output.getvalue())
        self.assertIn('未点击 Enter code', output.getvalue())
        self.assertNotIn(key.reveal(), output.getvalue())

    def test_cli_reports_key_read_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.TotpKeyReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('设置密钥读取需要核查', output.getvalue())

    def test_remark_failure_preserves_checkpoints_without_repeating(self):
        with self.assertRaises(webmail.ProfileRemarkReviewRequired):
            self.run_flow(remark_error=webmail.ProfileRemarkReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_verified_remark_without_key_or_password(self):
        output = io.StringIO()
        key = webmail.TotpSetupKey(base64.b32encode(b'fictional remark key').decode('ascii').rstrip('='))
        result = webmail.WebmailLoginResult('example-env', 'logged_in', totp_key_status='read',
                                           totp_setup_key=key, remark_status='verified')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('追加到当前环境备注并回读核对', output.getvalue())
        self.assertIn('验证码尚未确认填写', output.getvalue())
        self.assertNotIn(key.reveal(), output.getvalue())
        self.assertNotIn(CONFIG['email_password'], output.getvalue())

    def test_cli_reports_remark_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.ProfileRemarkReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('环境备注更新需要核查', output.getvalue())

    def test_code_requires_verified_remark(self):
        with self.assertRaises(webmail.TotpCodeReviewRequired):
            self.run_flow(remark_status='unknown')

    def test_code_failure_preserves_checkpoints_without_repeating_prior_steps(self):
        with self.assertRaises(webmail.TotpCodeReviewRequired):
            self.run_flow(code_error=webmail.TotpCodeReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_filled_without_binding_success_or_secret(self):
        output = io.StringIO()
        key = webmail.TotpSetupKey(base64.b32encode(b'another fictional seed').decode('ascii').rstrip('='))
        result = webmail.WebmailLoginResult('example-env', 'logged_in', totp_setup_key=key,
                                           remark_status='verified', totp_code_status='filled')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('六位验证码已填写并停止', output.getvalue())
        self.assertIn('未点击 Next，尚未完成 2FA 绑定', output.getvalue())
        self.assertNotIn(key.reveal(), output.getvalue())
        self.assertNotIn(CONFIG['email_password'], output.getvalue())

    def test_cli_reports_code_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.TotpCodeReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('验证码填写需要核查', output.getvalue())

    def test_next_requires_confirmed_filled_result(self):
        with self.assertRaises(webmail.TotpNextReviewRequired):
            self.run_flow(code_status='unknown')

    def test_next_failure_preserves_checkpoints_without_repeating(self):
        with self.assertRaises(webmail.TotpNextReviewRequired):
            self.run_flow(next_error=webmail.TotpNextReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_next_clicked_and_stopped_without_success_claim(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', totp_code_status='filled', totp_next_status='clicked')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('单次点击 Next，已停止后续操作', output.getvalue())
        self.assertIn('绑定及启用结果尚待核查', output.getvalue())
        self.assertNotIn('未点击 Next', output.getvalue())

    def test_cli_reports_next_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.TotpNextReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('验证码 Next 点击需要核查', output.getvalue())

    def test_done_requires_confirmed_next_result(self):
        with self.assertRaises(webmail.TotpDoneReviewRequired):
            self.run_flow(next_status='unknown')

    def test_done_failure_preserves_checkpoints_without_repeating_prior_steps(self):
        with self.assertRaises(webmail.TotpDoneReviewRequired):
            self.run_flow(done_error=webmail.TotpDoneReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_done_clicked_and_stopped_without_final_success_claim(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', totp_next_status='clicked', totp_done_status='clicked')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('单次点击 Done，已停止后续操作', output.getvalue())
        self.assertIn('启用结果尚待核查', output.getvalue())

    def test_cli_reports_done_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.TotpDoneReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('Done 点击需要核查', output.getvalue())

    def test_return_home_requires_confirmed_done(self):
        with self.assertRaises(webmail.ReturnHomeReviewRequired):
            self.run_flow(done_status='unknown')

    def test_return_home_failure_preserves_checkpoints_without_repeating(self):
        with self.assertRaises(webmail.ReturnHomeReviewRequired):
            self.run_flow(home_error=webmail.ReturnHomeReviewRequired('需核查'))
        self.assertEqual(self.checkpoints, ['submitting', 'submitted_needs_review', 'profile_home_opened'])

    def test_cli_reports_returned_home_and_preserved_browser(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', totp_done_status='clicked', facebook_home_status='opened')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('确认回到首页并停止', output.getvalue())
        self.assertIn('浏览器保持打开', output.getvalue())
        self.assertNotIn('单次点击 Done，已停止', output.getvalue())

    def test_cli_reports_home_failure_as_review(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', side_effect=webmail.ReturnHomeReviewRequired('需核查')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 6)
        self.assertIn('返回首页需要核查', output.getvalue())

    def test_cli_reports_settings_opened(self):
        output = io.StringIO()
        result = webmail.WebmailLoginResult('example-env', 'logged_in', settings_status='opened')
        with patch.object(webmail, 'registration_identity'), patch.object(
                webmail, 'login_webmail_in_environment', return_value=result), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('已进入 Settings 设置页并停止', output.getvalue())

    def test_post_navigation_save_failure_requires_review_without_repeating(self):
        with self.assertRaises(reg.RegistrationReviewRequired):
            self.run_flow(checkpoint_error=True)

    def test_saved_profile_checkpoint_still_blocks_registration_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            state = reg.RegistrationState('example-env', directory)
            state.prepare(CONFIG)
            with self.assertRaises(reg.RegistrationReviewRequired):
                state.checkpoint('profile_home_opened')
            state.checkpoint('submitting')
            state.checkpoint('submitted_needs_review')
            state.checkpoint('profile_home_opened')
            with self.assertRaises(reg.RegistrationReviewRequired):
                reg.RegistrationState('example-env', directory).prepare(CONFIG)

    def test_cli_reports_profile_opened(self):
        output = io.StringIO()
        with patch.object(webmail, 'registration_identity'), patch.object(webmail, 'login_webmail_in_environment', return_value=webmail.WebmailLoginResult(
                'example-env', 'logged_in', 'opened', 'submitted_needs_review', 'opened')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'example-env', '--submit-profile']), 0)
        self.assertIn('进入个人主页', output.getvalue())
        self.assertNotIn('尚未填写', output.getvalue())


if __name__ == '__main__':
    unittest.main()
