"""延迟控件、提前就绪及显式等待预算；仅拦截网络的虚构首页。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from account_creation.api_diagnostics import error_diagnostic, ApiDiagnostic
from account_creation.registration import RegistrationReviewRequired
from account_creation.workflow import Workflow


class HomeReadinessTests(unittest.TestCase):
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
        self.page.goto('https://www.facebook.com/')
        self.workflow = Workflow.__new__(Workflow)
        self.workflow.name = 'Example Surname'

    def home(self):
        self.page.set_content('''<main>Offline feed</main><a aria-label="Home" href="/">Home</a>
          <button aria-label="Your profile" aria-expanded="true">Profile</button>
          <a href="/me/">Example Surname</a>''')

    def test_delayed_home_controls_and_identity_are_awaited(self):
        self.home()
        self.page.locator('main').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,60)}')
        self.page.locator('a[href="/me/"]').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,160)}')
        self.workflow._confirm_home(self.page, timeout_ms=800)

    def test_ready_home_has_no_fixed_pause(self):
        self.home()
        with patch.object(self.page, 'wait_for_timeout', side_effect=AssertionError('unexpected fixed pause')):
            self.workflow._confirm_home(self.page, timeout_ms=800)

    def test_short_override_still_stops_missing_control_with_diagnostic(self):
        with self.assertRaises(AssertionError) as caught:
            self.workflow._confirm_home(self.page, timeout_ms=80)
        diagnostic = ApiDiagnostic.decode(error_diagnostic(caught.exception))
        self.assertEqual((diagnostic.stage, diagnostic.reason), ('home_main','ui_timeout'))

    def test_wrong_page_still_rejected_without_waiting_or_clicking(self):
        self.page.goto('https://www.facebook.com/checkpoint/')
        self.home()
        with self.assertRaises(RegistrationReviewRequired):
            self.workflow._confirm_home(self.page, timeout_ms=800)
