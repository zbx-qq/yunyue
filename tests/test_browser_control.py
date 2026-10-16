import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import unittest

from playwright.sync_api import JSHandle, Page, TimeoutError as PlaywrightTimeout, sync_playwright

from shared.browser_control import bounded_browser_call
from account_creation import webmail


class BrowserControlTests(unittest.TestCase):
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

    def test_new_page_returns_sync_page_and_supports_next_control_call(self):
        page = bounded_browser_call(self.context, 'new_page', timeout=2)
        self.assertIsInstance(page, Page)
        self.assertIs(page, self.context.pages[0])
        self.assertIsNone(bounded_browser_call(page, 'bring_to_front', timeout=2))
        page.set_content('<h1>Offline test</h1>')
        self.assertEqual(page.get_by_role('heading').inner_text(), 'Offline test')

    def test_json_values_remain_compatible_for_frame_evaluate(self):
        page = self.context.new_page()
        data = {'items': [False, 0, None, {'example': 'value'}]}
        self.assertEqual(bounded_browser_call(page.main_frame, 'evaluate', 'value=>value', data), data)

    def test_js_handle_result_is_mapped_to_sync_api(self):
        page = self.context.new_page()
        handle = bounded_browser_call(page.main_frame, 'evaluate_handle', '()=>({example: 7})')
        self.assertIsInstance(handle, JSHandle)
        self.assertEqual(handle.json_value(), {'example': 7})
        handle.dispose()

    def test_close_still_returns_none(self):
        page = self.context.new_page()
        self.assertIsNone(bounded_browser_call(page, 'close', timeout=2))
        self.assertTrue(page.is_closed())

    def test_timeout_cancels_once_and_preserves_sanitized_error(self):
        page = self.context.new_page()
        cancelled = []
        async def stalled():
            try:
                await asyncio.sleep(60)
            finally:
                cancelled.append(True)
        with patch.object(page._impl_obj, 'bring_to_front', new=AsyncMock(side_effect=stalled)) as method:
            with self.assertRaisesRegex(PlaywrightTimeout, '浏览器控制操作超过等待期限'):
                bounded_browser_call(page, 'bring_to_front', timeout=0.03)
            method.assert_awaited_once()
        self.assertEqual(cancelled, [True])
        self.assertFalse(page.is_closed())

    def test_webmail_existing_environment_uses_real_sync_page_without_mocking_helper(self):
        ip_page = self.context.new_page()
        ip_page.goto('https://start.adspower.net/')
        ip_page.set_content('<h1>Offline IP information page</h1>')
        config = {'remark': 'example@example.test', 'email_password': 'fictional-password'}
        client = MagicMock()
        client.start_environment.return_value = 'ws://127.0.0.1/fake-endpoint'
        manager = MagicMock()
        manager.__enter__.return_value = self.driver
        def login(page, credentials):
            self.assertIsInstance(page, Page)
            self.assertIsNot(page, ip_page)
            page.set_content('<h1>Offline mailbox</h1>')
            return 'logged_in'
        with patch.object(webmail, 'environment_lock'), patch.object(
                webmail.profiles, 'AdsPowerProfileClient', return_value=client), patch.object(
                webmail, 'sync_playwright', return_value=manager), patch.object(
                self.driver.chromium, 'connect_over_cdp', return_value=self.browser), patch.object(
                webmail, 'login_webmail_page', side_effect=login) as mailbox:
            result = webmail.login_webmail_in_environment('fake-environment', config)
        self.assertEqual(result.status, 'logged_in')
        mailbox.assert_called_once()
        client.start_environment.assert_called_once_with('fake-environment')
        client.create_profile.assert_not_called()
        self.assertEqual(len(self.context.pages), 2)
        self.assertEqual(ip_page.url, 'https://start.adspower.net/')
        self.assertEqual(ip_page.get_by_role('heading').inner_text(), 'Offline IP information page')
        self.assertFalse(self.context.pages[0].is_closed())


if __name__ == '__main__':
    unittest.main()
