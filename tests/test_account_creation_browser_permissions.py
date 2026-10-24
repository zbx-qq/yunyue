"""通知权限的真实离线Chromium及适配器时序测试；不连接用户环境。"""
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import browser_permissions as permissions, profiles, webmail


class NotificationPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        # 使用完整Chromium的新headless模式，headless shell不支持真实通知服务。
        cls.browser = cls.driver.chromium.launch(headless=True, channel='chromium')

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def context(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        self.offline(context)
        return context

    def offline(self, context):
        context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='''
          <h1>Offline</h1><script>window.notificationResult=Notification.requestPermission();</script>'''))

    def seed(self, context, origin, name, setting):
        page = context.pages[0] if context.pages else context.new_page()
        probe = context.new_cdp_session(page)
        context_id = probe.send('Target.getTargetInfo')['targetInfo']['browserContextId']
        probe.detach()
        session = context.browser.new_browser_cdp_session()
        self.addCleanup(lambda: session.detach() if context.browser.is_connected() else None)
        session.send('Browser.setPermission', {'permission': {'name': name}, 'setting': setting,
                                              'origin': origin, 'browserContextId': context_id})

    def test_allows_notifications_on_initial_load_and_new_tabs_for_each_facebook_origin(self):
        context = self.context()
        permissions.allow_facebook_notifications(context)
        self.assertEqual(context.pages, [])  # 只关闭本函数创建的临时空白页。
        for origin in permissions.FACEBOOK_ORIGINS:
            page = context.new_page()
            page.goto(origin)
            self.assertEqual(page.evaluate('Notification.permission'), 'granted')
            self.assertEqual(page.evaluate('window.notificationResult'), 'granted')
            self.assertEqual(page.evaluate("navigator.permissions.query({name:'notifications'}).then(p=>p.state)"), 'granted')

    def test_keeps_ip_tab_cookie_and_other_permissions_and_origins(self):
        context = self.context()
        # 不在初始化时请求未授权通知，种子权限均通过CDP设置，随后测试精确覆盖。
        context.unroute('**/*')
        context.route('**/*', lambda route: route.fulfill(content_type='text/html', body='<h1>Offline IP page</h1>'))
        page = context.new_page()
        page.goto('https://start.adspower.net/')
        context.add_cookies([{'name': 'fixture-cookie', 'value': 'fictional-session', 'url': 'https://www.facebook.com'}])
        self.seed(context, 'https://www.facebook.com', 'geolocation', 'granted')
        self.seed(context, 'https://www.facebook.com', 'camera', 'granted')
        self.seed(context, 'https://other.example.test', 'notifications', 'denied')
        permissions.allow_facebook_notifications(context)
        self.assertEqual(context.pages, [page])
        self.assertEqual(page.url, 'https://start.adspower.net/')
        self.assertEqual(page.get_by_role('heading').inner_text(), 'Offline IP page')
        self.assertTrue(any(c['name'] == 'fixture-cookie' for c in context.cookies()))
        other = context.new_page()
        other.goto('https://www.facebook.com/')
        for name in ('geolocation', 'camera'):
            self.assertEqual(other.evaluate('name=>navigator.permissions.query({name}).then(p=>p.state)', name), 'granted')
        other.goto('https://other.example.test/')
        self.assertEqual(other.evaluate("navigator.permissions.query({name:'notifications'}).then(p=>p.state)"), 'denied')

    def test_applies_only_to_selected_context(self):
        selected, other = self.context(), self.context()
        self.seed(other, 'https://www.facebook.com', 'notifications', 'denied')
        permissions.allow_facebook_notifications(selected)
        page = other.pages[0]
        page.goto('https://www.facebook.com/')
        self.assertEqual(page.evaluate("navigator.permissions.query({name:'notifications'}).then(p=>p.state)"), 'denied')

    def test_existing_denial_is_allowed_and_does_not_depend_on_anchor_tab_lifetime(self):
        context = self.context()
        self.seed(context, 'https://www.facebook.com', 'notifications', 'denied')
        anchor = context.pages[0]
        permissions.allow_facebook_notifications(context)
        anchor.close()
        page = context.new_page()
        page.goto('https://www.facebook.com/')
        self.assertEqual(page.evaluate("navigator.permissions.query({name:'notifications'}).then(p=>p.state)"), 'granted')
        self.assertEqual(page.evaluate('window.notificationResult'), 'granted')

    def test_default_persistent_profile_and_reapplication_keep_working(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self.driver.chromium.launch_persistent_context(directory, headless=True, channel='chromium')
            try:
                self.offline(context)
                permissions.allow_facebook_notifications(context)
                permissions.allow_facebook_notifications(context)
                page = context.pages[0]
                page.goto('https://www.facebook.com/')
                self.assertEqual(page.evaluate('Notification.permission'), 'granted')
                self.assertEqual(page.evaluate('window.notificationResult'), 'granted')
            finally:
                context.close()

    def test_connect_over_cdp_to_isolated_persistent_profile(self):
        # 与业务入口一样通过CDP接入默认持久化上下文，仍只使用临时目录和拦截页面。
        with tempfile.TemporaryDirectory() as directory:
            owner = self.driver.chromium.launch_persistent_context(
                directory, headless=True, channel='chromium', args=['--remote-debugging-port=0'])
            try:
                port = Path(directory, 'DevToolsActivePort').read_text().splitlines()[0]
                browser = self.driver.chromium.connect_over_cdp('http://127.0.0.1:' + port)
                context = browser.contexts[0]
                self.offline(context)
                anchor = context.pages[0]
                permissions.allow_facebook_notifications(context)
                anchor.close()
                for origin in permissions.FACEBOOK_ORIGINS:
                    page = context.new_page()
                    page.goto(origin)
                    self.assertEqual(page.evaluate('Notification.permission'), 'granted')
                    self.assertEqual(page.evaluate('window.notificationResult'), 'granted')
            finally:
                owner.close()

    def test_verified_default_compatibility_with_real_persistent_context(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as directory:
                context = self.driver.chromium.launch_persistent_context(directory, headless=True, channel='chromium')
                try:
                    context.route('**/*', lambda r: r.fulfill(content_type='text/html', body='<h1>Offline</h1>'))
                    anchor = context.pages[0]
                    anchor.goto('https://start.example.test/')
                    self.seed(context, 'https://www.facebook.com', 'geolocation', 'granted')
                    self.seed(context, 'https://www.facebook.com', 'camera', 'granted')
                    self.seed(context, 'https://other.example.test', 'notifications', 'denied')
                    original = permissions.bounded_browser_call
                    calls = []
                    def call(target, method, *args, **kwargs):
                        if method == 'send':
                            calls.append((args[0], args[1] if len(args) > 1 else {}))
                            if args[0] == 'Browser.setPermission' and 'browserContextId' in args[1]:
                                raise PlaywrightError('Failed to find browser context with id fake-rejected-id')
                        result = original(target, method, *args, **kwargs)
                        if legacy and method == 'send' and args[0] == 'Target.getBrowserContexts':
                            result.pop('defaultBrowserContextId', None)
                        return result
                    with patch.object(permissions, 'bounded_browser_call', side_effect=call):
                        permissions.allow_facebook_notifications(context)
                    self.assertEqual(context.pages, [anchor])
                    self.assertEqual(anchor.url, 'https://start.example.test/')
                    self.assertEqual(sum(m == 'Browser.setPermission' for m, _ in calls), 4)
                    self.assertEqual(sum(m == 'Target.createTarget' for m, _ in calls), int(legacy))
                    for origin in permissions.FACEBOOK_ORIGINS:
                        page = context.new_page()
                        page.goto(origin)
                        self.assertEqual(page.evaluate('Notification.permission'), 'granted')
                    page.goto('https://www.facebook.com/')
                    for name in ('geolocation', 'camera'):
                        self.assertEqual(page.evaluate('n=>navigator.permissions.query({name:n}).then(p=>p.state)', name), 'granted')
                    page.goto('https://other.example.test/')
                    self.assertEqual(page.evaluate('Notification.permission'), 'denied')
                finally:
                    context.close()


class NotificationFailureTests(unittest.TestCase):
    def setUp(self):
        self.context, self.page, self.session = MagicMock(), MagicMock(), MagicMock()
        self.page.is_closed.return_value = False
        self.context.pages = [self.page]
        self.context.browser.contexts = [self.context]
        self.calls = []

    def call(self, target, method, *args, **kwargs):
        self.calls.append((method, args, kwargs))
        if method in ('new_cdp_session', 'new_browser_cdp_session'):
            return self.session
        if method == 'send' and args[0] == 'Target.getTargetInfo':
            return {'targetInfo': {'type': 'page', 'browserContextId': 'fake-context'}}

    def test_uses_only_target_context_and_notifications_with_deadlines(self):
        with patch.object(permissions, 'bounded_browser_call', side_effect=self.call):
            permissions.allow_facebook_notifications(self.context)
        settings = [args[1] for method, args, _ in self.calls if method == 'send' and args[0] == 'Browser.setPermission']
        self.assertEqual(settings, [{'permission': {'name': 'notifications'}, 'setting': 'granted',
                                     'origin': o, 'browserContextId': 'fake-context'} for o in permissions.FACEBOOK_ORIGINS])
        self.assertTrue(all(0 < kw['timeout'] <= 5 for _, _, kw in self.calls))
        self.assertEqual(self.calls[-1][0], 'detach')
        self.page.close.assert_not_called()
        self.context.grant_permissions.assert_not_called()
        self.context.clear_permissions.assert_not_called()

    def test_reuses_browser_session_but_reapplies_each_time(self):
        with patch.object(permissions, 'bounded_browser_call', side_effect=self.call):
            permissions.allow_facebook_notifications(self.context)
            permissions.allow_facebook_notifications(self.context)
        self.assertEqual(sum(m == 'new_browser_cdp_session' for m, _, _ in self.calls), 1)
        self.assertEqual(sum(m == 'send' and a[0] == 'Browser.setPermission' for m, a, _ in self.calls), 6)

    def test_missing_or_malformed_context_never_falls_back_to_global_permissions(self):
        for info in (None, {}, {'targetInfo': {'type': 'page'}},
                     {'targetInfo': {'type': 'page', 'browserContextId': ''}},
                     {'targetInfo': {'type': 'worker', 'browserContextId': 'fake'}}):
            self.calls = []
            def call(target, method, *args, **kwargs):
                value = self.call(target, method, *args, **kwargs)
                return info if method == 'send' and args[0] == 'Target.getTargetInfo' else value
            with self.subTest(info=info), patch.object(permissions, 'bounded_browser_call', side_effect=call):
                with self.assertRaises(permissions.NotificationPermissionError):
                    permissions.allow_facebook_notifications(self.context)
            self.assertFalse(any(m == 'send' and a[0] == 'Browser.setPermission' for m, a, _ in self.calls))

    def test_protocol_failure_is_sanitized_without_retry_and_detaches(self):
        def call(target, method, *args, **kwargs):
            value = self.call(target, method, *args, **kwargs)
            if method == 'send' and args[0] == 'Browser.setPermission':
                raise PlaywrightError('fake-sensitive-endpoint')
            return value
        with patch.object(permissions, 'bounded_browser_call', side_effect=call):
            with self.assertRaises(permissions.NotificationPermissionError) as caught:
                permissions.allow_facebook_notifications(self.context)
        self.assertNotIn('fake-sensitive-endpoint', str(caught.exception))
        self.assertEqual(sum(m == 'send' and a[0] == 'Browser.setPermission' for m, a, _ in self.calls), 1)
        self.assertEqual(self.calls[-1][0], 'detach')

    def test_failure_identifies_exact_stage_without_raw_exception_or_retries(self):
        stages = {'new_cdp_session': '连接页面控制会话',
                  'Target.getTargetInfo': '读取页面所属上下文',
                  'new_browser_cdp_session': '连接浏览器级控制会话',
                  **{origin: label for origin, label in zip(permissions.FACEBOOK_ORIGINS,
                     ('允许Facebook www通知', '允许Facebook根域通知', '允许账号中心通知'))}}
        for failure, label in stages.items():
            with self.subTest(stage=failure):
                self.calls = []
                vars(self.context).pop('_yunyue_notification_permissions_session', None)
                def call(target, method, *args, **kwargs):
                    value = self.call(target, method, *args, **kwargs)
                    key = args[1]['origin'] if method == 'send' and args[0] == 'Browser.setPermission' else (
                        args[0] if method == 'send' else method)
                    if key == failure:
                        raise PlaywrightError('fake-sensitive-endpoint: Method not found')
                    return value
                with patch.object(permissions, 'bounded_browser_call', side_effect=call):
                    with self.assertRaises(permissions.NotificationPermissionError) as caught:
                        permissions.allow_facebook_notifications(self.context)
                self.assertIn(label, str(caught.exception))
                self.assertIn('协议方法不受支持', str(caught.exception))
                self.assertNotIn('fake-sensitive-endpoint', str(caught.exception))
                self.assertEqual(sum(m == 'send' and a[0] == 'Browser.setPermission'
                                     and a[1]['origin'] == failure for m, a, _ in self.calls),
                                 1 if failure in permissions.FACEBOOK_ORIGINS else 0)
                self.context.grant_permissions.assert_not_called()
                self.context.clear_permissions.assert_not_called()

    def test_reason_categories_are_fixed_and_do_not_echo_sensitive_details(self):
        for raw, expected in (
                ('Failed to find browser context with id private-value', '浏览器上下文未找到'),
                ('Target page, context or browser has been closed: private-value', '页面或控制会话已关闭'),
                ('Connection closed private-value', '浏览器控制连接已断开'),
                ('Invalid parameters private-value', '协议参数被拒绝'),
                ('Not allowed private-value', '浏览器拒绝此控制操作'),
                ('Unknown private-value', '协议调用失败')):
            self.assertEqual(permissions._failure_reason(PlaywrightError(raw)), expected)
        self.assertEqual(permissions._failure_reason(PlaywrightTimeout('private-value')), '等待超时')

    def compatibility_call(self, target, method, *args, **kwargs):
        value = self.call(target, method, *args, **kwargs)
        if method != 'send':
            return value
        if args[0] == 'Target.getTargetInfo':
            return {'targetInfo': {'type': 'page', 'targetId': 'fake-target', 'browserContextId': 'fake-context'}}
        if args[0] == 'Target.getBrowserContexts':
            return {'browserContextIds': [], 'defaultBrowserContextId': 'fake-context'}
        if args[0] == 'Target.getTargets':
            return {'targetInfos': [{'type': 'page', 'targetId': 'fake-target', 'browserContextId': 'fake-context'}]}
        if args[0] == 'Browser.setPermission' and 'browserContextId' in args[1]:
            raise PlaywrightError('Failed to find browser context with id private-value')
        return value

    def test_only_explicit_context_rejection_allows_verified_default_once(self):
        with patch.object(permissions, 'bounded_browser_call', side_effect=self.compatibility_call):
            permissions.allow_facebook_notifications(self.context)
        params = [a[1] for m, a, _ in self.calls if m == 'send' and a[0] == 'Browser.setPermission']
        self.assertEqual(len(params), 4)
        self.assertEqual(params[0]['browserContextId'], 'fake-context')
        self.assertEqual(params[1:], [{'permission': {'name': 'notifications'}, 'setting': 'granted', 'origin': o}
                                    for o in permissions.FACEBOOK_ORIGINS])
        self.context.grant_permissions.assert_not_called()
        self.context.clear_permissions.assert_not_called()
        self.page.close.assert_not_called()

    def test_default_proof_mismatch_or_ambiguity_never_omits_context(self):
        for change in ('multiple-local', 'created-context', 'default-mismatch', 'missing-anchor', 'mixed-page-context'):
            with self.subTest(change=change):
                self.calls = []
                self.context.browser.contexts = [self.context, MagicMock()] if change == 'multiple-local' else [self.context]
                def call(target, method, *args, **kwargs):
                    value = self.compatibility_call(target, method, *args, **kwargs)
                    if method == 'send' and args[0] == 'Target.getBrowserContexts':
                        if change == 'created-context':
                            value['browserContextIds'] = ['fake-context']
                        if change == 'default-mismatch':
                            value['defaultBrowserContextId'] = 'different-context'
                    if method == 'send' and args[0] == 'Target.getTargets':
                        if change == 'missing-anchor':
                            value['targetInfos'] = []
                        if change == 'mixed-page-context':
                            value['targetInfos'].append({'type': 'page', 'targetId': 'other', 'browserContextId': 'other'})
                    return value
                with patch.object(permissions, 'bounded_browser_call', side_effect=call):
                    with self.assertRaises(permissions.NotificationPermissionError):
                        permissions.allow_facebook_notifications(self.context)
                params = [a[1] for m, a, _ in self.calls if m == 'send' and a[0] == 'Browser.setPermission']
                self.assertEqual(len(params), 1)
                self.assertIn('browserContextId', params[0])

    def test_default_authorization_error_stops_without_a_third_try(self):
        def call(target, method, *args, **kwargs):
            value = self.compatibility_call(target, method, *args, **kwargs)
            if method == 'send' and args[0] == 'Browser.setPermission':
                raise PlaywrightError('Invalid parameters private-value')
            return value
        with patch.object(permissions, 'bounded_browser_call', side_effect=call):
            with self.assertRaises(permissions.NotificationPermissionError) as caught:
                permissions.allow_facebook_notifications(self.context)
        self.assertIn('已核实默认上下文', str(caught.exception))
        self.assertNotIn('private-value', str(caught.exception))
        self.assertEqual(sum(m == 'send' and a[0] == 'Browser.setPermission' for m, a, _ in self.calls), 2)

    def test_legacy_default_probe_is_owned_and_must_match_selected_context(self):
        for change in ('matching', 'wrong-context', 'existing-target-id'):
            with self.subTest(change=change):
                self.calls = []
                def call(target, method, *args, **kwargs):
                    value = self.compatibility_call(target, method, *args, **kwargs)
                    if method != 'send':
                        return value
                    if args[0] == 'Target.getBrowserContexts':
                        value.pop('defaultBrowserContextId')
                    if args[0] == 'Target.createTarget':
                        return {'targetId': 'fake-target' if change == 'existing-target-id' else 'owned-default-probe'}
                    if args[0] == 'Target.getTargetInfo' and len(args) > 1:
                        return {'targetInfo': {'type': 'page', 'targetId': 'owned-default-probe',
                                              'browserContextId': 'other' if change == 'wrong-context' else 'fake-context'}}
                    return value
                with patch.object(permissions, 'bounded_browser_call', side_effect=call):
                    if change == 'matching':
                        permissions.allow_facebook_notifications(self.context)
                    else:
                        with self.assertRaises(permissions.NotificationPermissionError):
                            permissions.allow_facebook_notifications(self.context)
                closed = [a[1]['targetId'] for m, a, _ in self.calls if m == 'send' and a[0] == 'Target.closeTarget']
                self.assertEqual(closed, [] if change == 'existing-target-id' else ['owned-default-probe'])
                params = [a[1] for m, a, _ in self.calls if m == 'send' and a[0] == 'Browser.setPermission']
                self.assertEqual(len(params), 4 if change == 'matching' else 1)

    def test_later_origin_context_error_does_not_restart_in_default_context(self):
        def call(target, method, *args, **kwargs):
            value = self.call(target, method, *args, **kwargs)
            if method == 'send' and args[0] == 'Browser.setPermission' and args[1]['origin'] == permissions.FACEBOOK_ORIGINS[1]:
                raise PlaywrightError('Failed to find browser context')
            return value
        with patch.object(permissions, 'bounded_browser_call', side_effect=call):
            with self.assertRaises(permissions.NotificationPermissionError):
                permissions.allow_facebook_notifications(self.context)
        self.assertFalse(any(m == 'send' and a[0] == 'Target.getBrowserContexts' for m, a, _ in self.calls))


class NotificationEntryTests(unittest.TestCase):
    def test_webmail_invitation_sets_permissions_before_login_and_opening_facebook(self):
        browser, driver, page, client = [MagicMock() for _ in range(4)]
        browser.contexts = [MagicMock()]
        browser.contexts[0].new_page.return_value = page
        driver.chromium.connect_over_cdp.return_value = browser
        events = []
        with patch.object(webmail, 'environment_lock'), patch.object(profiles, 'AdsPowerProfileClient', return_value=client), patch.object(
                webmail, 'sync_playwright') as factory, patch.object(webmail, 'bounded_browser_call',
                side_effect=lambda obj, method, timeout: getattr(obj, method)()), patch.object(
                webmail, 'allow_facebook_notifications', side_effect=lambda context: events.append('allow')) as allow, patch.object(
                webmail, 'login_webmail_page', side_effect=lambda *args: events.append('login') or 'logged_in'), patch.object(
                webmail, 'open_profile_invitation', side_effect=lambda *args, **kwargs: events.append('invite')):
            factory.return_value.__enter__.return_value = driver
            webmail.login_webmail_in_environment('fake-env', {'remark':'example@example.test','email_password':'fake'}, open_invitation=True)
        self.assertEqual(events, ['allow', 'login', 'invite'])
        allow.assert_called_once_with(browser.contexts[0])

    def test_resumed_workflow_cannot_run_before_permissions_are_applied(self):
        browser, driver = MagicMock(), MagicMock()
        browser.contexts = [MagicMock()]
        browser.contexts[0].pages = [SimpleNamespace(url='https://www.facebook.com/')]
        driver.chromium.connect_over_cdp.return_value = browser
        events = []
        with patch.object(webmail, 'environment_lock'), patch.object(profiles, 'AdsPowerProfileClient'), patch.object(
                webmail, 'RegistrationState'), patch.object(webmail, 'AvatarStore'), patch.object(webmail, 'CoverStore'), patch.object(
                webmail, 'Workflow') as workflow, patch.object(webmail, 'sync_playwright') as factory, patch.object(
                webmail, 'allow_facebook_notifications', side_effect=lambda context: events.append('allow')), patch.object(
                webmail, 'ensure_facebook_notifications_ready', side_effect=lambda page: events.append('cleanup')):
            factory.return_value.__enter__.return_value = driver
            workflow.return_value.run.side_effect = lambda *args, **kwargs: events.append('resume') or webmail.WebmailLoginResult('fake-env','resumed')
            webmail.login_webmail_in_environment('fake-env', {'full_name':'Example Surname','remark':'example@example.test','email_password':'fake'}, submit_profile=True)
        self.assertEqual(events, ['allow', 'cleanup', 'resume'])

    def test_existing_notification_cleanup_failure_stops_before_workflow(self):
        browser, driver = MagicMock(), MagicMock()
        browser.contexts = [MagicMock()]
        browser.contexts[0].pages = [SimpleNamespace(url='https://www.facebook.com/')]
        driver.chromium.connect_over_cdp.return_value = browser
        with patch.object(webmail,'environment_lock'), patch.object(profiles,'AdsPowerProfileClient'), patch.object(webmail,'RegistrationState'), patch.object(webmail,'AvatarStore'), patch.object(webmail,'CoverStore'), patch.object(webmail,'Workflow') as workflow, patch.object(webmail,'sync_playwright') as factory, patch.object(webmail,'allow_facebook_notifications'), patch.object(webmail,'ensure_facebook_notifications_ready',side_effect=permissions.NotificationPermissionError('blocked')):
            factory.return_value.__enter__.return_value = driver
            with self.assertRaises(permissions.NotificationPermissionError):
                webmail.login_webmail_in_environment('fake-env',{'full_name':'Example Surname','remark':'example@example.test','email_password':'fake'},submit_profile=True)
            workflow.return_value.run.assert_not_called()

    def test_permission_error_does_not_enter_invitation_or_register_and_cli_reports_it(self):
        config = {'full_name':'Example Surname','remark':'example@example.test','email_password':'fake'}
        for submit in (False, True):
            browser, driver = MagicMock(), MagicMock()
            browser.contexts = [MagicMock()]
            driver.chromium.connect_over_cdp.return_value = browser
            with self.subTest(submit=submit), patch.object(webmail, 'environment_lock'), patch.object(
                    profiles, 'AdsPowerProfileClient'), patch.object(webmail, 'RegistrationState'), patch.object(
                    webmail, 'AvatarStore'), patch.object(webmail, 'CoverStore'), patch.object(webmail, 'Workflow') as workflow, patch.object(
                    webmail, 'sync_playwright') as factory, patch.object(webmail, 'allow_facebook_notifications',
                    side_effect=permissions.NotificationPermissionError('不支持')), patch.object(
                    webmail, 'login_webmail_page') as login, patch.object(webmail, 'open_profile_invitation') as invite:
                factory.return_value.__enter__.return_value = driver
                with self.assertRaises(permissions.NotificationPermissionError):
                    webmail.login_webmail_in_environment('fake-env', config, open_invitation=True, submit_profile=submit)
            login.assert_not_called()
            invite.assert_not_called()
            workflow.return_value.run.assert_not_called()
        output = io.StringIO()
        with patch.object(webmail, 'login_webmail_in_environment', side_effect=permissions.NotificationPermissionError('不支持')), patch('sys.stdout', output):
            self.assertEqual(webmail.main(['--environment-id', 'fake-env', '--open-invitation']), 6)
        self.assertIn('通知权限设置停止', output.getvalue())
        self.assertNotIn('邮箱登录成功', output.getvalue())


if __name__ == '__main__':
    unittest.main()
