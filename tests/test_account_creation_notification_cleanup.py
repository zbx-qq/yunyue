"""通知原生门禁使用假UIA；网页遮罩使用完全离线Chromium，不接触用户窗口。"""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import sync_playwright

from account_creation import browser_permissions as gate
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic
from account_creation.notification_native import NativeNotificationGuard, NativeNotificationError


class NativeGuardTests(unittest.TestCase):
    def fixture(self, *, name='www.facebook.com wants to: Show notifications', web=False):
        self.allow, self.block, self.window, self.prompt = [MagicMock() for _ in range(4)]
        self.window.element_info.runtime_id = [1]
        self.window.element_info.control_type = 'Window'
        self.window.element_info.process_id = 123
        self.prompt.element_info.name = name
        self.prompt.element_info.runtime_id = [2]
        self.prompt.element_info.control_type = 'Pane'
        self.prompt.element_info.process_id = 123
        self.prompt.is_visible.return_value = True
        parent = self.window
        if web:
            parent = MagicMock()
            parent.element_info.control_type = 'Document'
        self.prompt.parent.return_value = parent
        for button, label in ((self.allow,'Allow'),(self.block,'Block')):
            button.element_info.name = label
            button.is_visible.return_value = True
            button.is_enabled.return_value = True
        self.allow.element_info.runtime_id = [3]
        self.block.element_info.runtime_id = [4]
        self.prompt.descendants.return_value = [self.allow,self.block]
        self.window.descendants.return_value = [self.prompt]
        self.desktop = MagicMock()
        self.desktop.windows.return_value = [self.window]
        self.guard = NativeNotificationGuard(123,desktop=self.desktop)

    def test_exact_browser_process_and_native_allow_only(self):
        self.fixture()
        prompt = self.guard.snapshot()[0]
        self.guard.allow(prompt)
        self.desktop.windows.assert_called_with(process=123,class_name='Chrome_WidgetWin_1',visible_only=True)
        self.allow.invoke.assert_called_once()
        self.block.invoke.assert_not_called()

    def test_wrong_host_or_permission_never_invoked(self):
        for name in ('evil.example wants to: Show notifications', 'www.facebook.com wants to: Use your camera'):
            self.fixture(name=name)
            with self.assertRaises(NativeNotificationError): self.guard.snapshot()
            self.allow.invoke.assert_not_called()

    def test_fake_webpage_permission_controls_ignored(self):
        self.fixture(web=True)
        self.assertEqual(self.guard.snapshot(), [])
        self.allow.invoke.assert_not_called()

    def test_ambiguous_or_uninspectable_native_state_stops(self):
        self.fixture()
        self.desktop.windows.return_value = []
        with self.assertRaises(NativeNotificationError): self.guard.snapshot()

    def test_missing_or_duplicate_buttons_stops(self):
        self.fixture()
        self.prompt.descendants.return_value = [self.allow,self.allow,self.block]
        with self.assertRaises(NativeNotificationError): self.guard.snapshot()
        self.allow.invoke.assert_not_called()

    def test_process_mismatch_stops(self):
        self.fixture()
        self.prompt.element_info.process_id = 999
        with self.assertRaises(NativeNotificationError): self.guard.snapshot()

    def test_revalidation_prevents_stale_invoke(self):
        self.fixture()
        prompt = self.guard.snapshot()[0]
        self.window.descendants.return_value = []
        with self.assertRaises(NativeNotificationError): self.guard.allow(prompt)
        self.allow.invoke.assert_not_called()

    def test_container_only_with_notification_text_is_recognized(self):
        self.fixture(name='www.facebook.com wants to')
        text = MagicMock()
        text.element_info.name = 'Show notifications'
        self.prompt.descendants.side_effect = lambda **kwargs: [self.allow,self.block] if kwargs else [self.allow,self.block,text]
        self.assertEqual(len(self.guard.snapshot()),1)

    def test_container_with_unknown_permission_stops_instead_of_claiming_clear(self):
        self.fixture(name='www.facebook.com wants to')
        with self.assertRaises(NativeNotificationError): self.guard.snapshot()

    def test_outer_and_inner_duplicate_provider_nodes_share_one_allow(self):
        self.fixture()
        outer = MagicMock()
        outer.element_info.name = 'www.facebook.com wants to: Show notifications'
        outer.element_info.process_id = 123
        outer.element_info.runtime_id = [8]
        outer.element_info.control_type = 'Pane'
        outer.parent.return_value = self.window
        outer.is_visible.return_value = True
        outer.descendants.return_value = [self.allow,self.block]
        self.window.descendants.return_value = [outer,self.prompt]
        self.assertEqual(len(self.guard.snapshot()),1)

    def test_missing_control_identity_prevents_native_invoke(self):
        self.fixture()
        self.allow.element_info.runtime_id = None
        with self.assertRaises(NativeNotificationError):self.guard.snapshot()
        self.allow.invoke.assert_not_called()


class NotificationCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True,channel='chromium')

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route('**/*',lambda route:route.fulfill(content_type='text/html',body='<main>Offline</main>'))
        self.context.grant_permissions(['notifications'],origin='https://www.facebook.com')
        self.page = self.context.new_page()
        self.page.goto('https://www.facebook.com/')
        self.native = MagicMock()
        self.native.snapshot.return_value = []

    def overlay(self, *, dismiss=True, restore=True, text=gate.NOTIFICATION_COPY):
        self.page.set_content('''<script>window.closes=0</script><main aria-hidden="true">Offline profile</main>
          <section id="mask" style="position:fixed;inset:0;background:white;z-index:100">
          <div role="alertdialog" aria-modal="true" aria-label="Push notifications request">
          <p></p><button>Close</button></div></section>''')
        self.page.locator('p').evaluate('(e,t)=>e.textContent=t',text)
        self.page.locator('button').evaluate('''(e,options)=>e.onclick=()=>{
            closes++;
            if(options.restore)document.querySelector('main').removeAttribute('aria-hidden');
            if(options.dismiss)document.querySelector('#mask').remove();
        }''',{'dismiss':dismiss,'restore':restore})

    def run_gate(self, **kwargs):
        return gate.ensure_facebook_notifications_ready(self.page,native=self.native,timeout_ms=300,**kwargs)

    def test_both_native_and_mask_must_clear_before_ready(self):
        self.overlay()
        self.native.snapshot.side_effect = [[('native','allow')],[],[]]
        self.assertEqual(self.run_gate(),'ready')
        self.native.allow.assert_called_once_with(('native','allow'))
        self.assertEqual(self.page.evaluate('closes'),1)
        self.assertEqual(self.page.locator('#mask').count(),0)
        self.assertIsNone(self.page.locator('main').get_attribute('aria-hidden'))

    def test_native_request_still_present_never_closes_web_mask(self):
        self.overlay()
        self.native.snapshot.return_value = [('native','allow')]
        with self.assertRaises(gate.NotificationPermissionError) as caught:self.run_gate()
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason,'notification_native_pending')
        self.native.allow.assert_called_once()
        self.assertEqual(self.page.evaluate('closes'),0)

    def test_mask_close_result_unknown_not_repeated(self):
        self.overlay(dismiss=False,restore=False)
        with self.assertRaises(gate.NotificationPermissionError) as caught:self.run_gate()
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason,'notification_overlay_pending')
        self.assertEqual(self.page.evaluate('closes'),1)

    def test_removed_mask_with_stale_hidden_main_still_stops(self):
        self.overlay(restore=False)
        with self.assertRaises(gate.NotificationPermissionError):self.run_gate()
        self.assertEqual(self.page.evaluate('closes'),1)

    def test_wrong_copy_or_duplicate_mask_not_clicked(self):
        for duplicate in (False,True):
            self.overlay(text=gate.NOTIFICATION_COPY if duplicate else 'Unrelated account operation')
            if duplicate:self.page.locator('#mask').evaluate('e=>e.after(e.cloneNode(true))')
            with self.assertRaises(gate.NotificationPermissionError):self.run_gate()
            self.assertEqual(self.page.evaluate('closes'),0)

    def test_unrelated_close_button_and_dialog_are_untouched(self):
        self.page.set_content('<div role="dialog" aria-modal="true"><button onclick="window.bad=true">Close</button></div>')
        self.assertEqual(self.run_gate(),'ready')
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_denied_permission_does_not_close_mask_or_continue(self):
        self.context.clear_permissions()
        self.context.grant_permissions([],origin='https://www.facebook.com')
        self.overlay()
        with self.assertRaises(gate.NotificationPermissionError) as caught:self.run_gate()
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason,'notification_not_granted')
        self.assertEqual(self.page.evaluate('closes'),0)

    def test_native_inspection_failure_is_sanitized_and_does_not_continue(self):
        self.native.snapshot.side_effect = NativeNotificationError('notification_native_unavailable')
        with self.assertRaises(gate.NotificationPermissionError) as caught:self.run_gate()
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason,'notification_native_unavailable')

    def test_external_origin_never_invokes_native_control(self):
        self.page.goto('https://external.example.test/')
        with self.assertRaises(gate.NotificationPermissionError):self.run_gate()
        self.native.snapshot.assert_not_called()

    def test_delayed_native_clear_waits_without_reinvoking(self):
        self.overlay()
        self.native.snapshot.side_effect = [[('native','allow')],[('native','allow')],[],[]]
        self.assertEqual(self.run_gate(),'ready')
        self.native.allow.assert_called_once()

    def test_delayed_close_button_is_awaited_then_clicked_once(self):
        self.overlay()
        self.page.locator('button').evaluate('e=>{e.disabled=true;setTimeout(()=>e.disabled=false,60)}')
        self.assertEqual(self.run_gate(),'ready')
        self.assertEqual(self.page.evaluate('closes'),1)

    def test_clear_mask_with_another_overlay_still_blocking_stops(self):
        self.overlay()
        self.page.locator('button').evaluate('''e=>e.onclick=()=>{
            closes++;document.querySelector('main').removeAttribute('aria-hidden');
            document.querySelector('#mask').remove();
            document.body.insertAdjacentHTML('beforeend','<aside style="position:fixed;inset:0;z-index:100">Other overlay</aside>');
        }''')
        with self.assertRaises(gate.NotificationPermissionError):self.run_gate()
        self.assertEqual(self.page.evaluate('closes'),1)

    def test_native_request_reappearing_in_final_check_is_not_ignored(self):
        self.native.snapshot.side_effect = [[],[('native','allow')],[('native','allow')],[('native','allow')]] + [[('native','allow')]]*20
        with self.assertRaises(gate.NotificationPermissionError):self.run_gate()
        self.native.allow.assert_called_once()

    def test_workflow_never_handles_remember_password_before_gate(self):
        from account_creation import workflow
        runner = workflow.Workflow.__new__(workflow.Workflow)
        with patch.object(workflow,'ensure_facebook_notifications_ready',side_effect=gate.NotificationPermissionError('blocked')), patch.object(workflow,'accept_remember_password') as accept:
            with self.assertRaises(gate.NotificationPermissionError): runner._remember_password(self.page)
            accept.assert_not_called()

    def test_native_binding_uses_only_browser_pid_and_caches_guard(self):
        context = MagicMock()
        context.browser.contexts = [context]
        context._yunyue_notification_permissions_session = MagicMock()
        with patch.object(gate,'bounded_browser_call',return_value={'processInfo':[{'type':'renderer','id':999},{'type':'browser','id':123.0}]}), patch.object(gate,'NativeNotificationGuard',return_value=self.native) as create:
            self.assertIs(gate._native_guard(context),self.native)
            self.assertIs(gate._native_guard(context),self.native)
            create.assert_called_once_with(123)

    def test_multiple_browser_pids_fail_without_constructing_native_control(self):
        context = MagicMock()
        context.browser.contexts = [context]
        context._yunyue_notification_permissions_session = MagicMock()
        with patch.object(gate,'bounded_browser_call',return_value={'processInfo':[{'type':'browser','id':123},{'type':'browser','id':456}]}), patch.object(gate,'NativeNotificationGuard') as create:
            with self.assertRaises(NativeNotificationError):gate._native_guard(context)
            create.assert_not_called()
