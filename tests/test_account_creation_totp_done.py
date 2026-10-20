import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from playwright.sync_api import Error as PlaywrightError, Locator, sync_playwright

from account_creation import totp_done as done


DESCRIPTION = "We'll ask for a code from this authentication app to confirm it's you when logging in from an unrecognized device."


class TotpDonePageTests(unittest.TestCase):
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
        self.page._yunyue_totp_next_clicked = True
        self.fixture()

    def fixture(self, *, account='Example Surname • Facebook', title='Two-factor authentication is on', extra=''):
        self.page.set_content('''<script>window.actions={done:0,outside:0,after:0};</script>
          <button onclick="actions.outside++">Done</button>
          <div role="dialog" aria-modal="true" id="completion">
            <div>''' + account + '''</div><h2>''' + title + '''</h2>
            <p>''' + DESCRIPTION + '''</p>
            <div role="button" tabindex="0" id="done" onclick="actions.done++">Done</div>
            ''' + extra + '''</div>''')

    def click(self, full_name='Example Surname'):
        return done.click_totp_setup_done(self.page, full_name, timeout_ms=300)

    def test_clicks_scoped_done_once_and_stops_after_modal_closes(self):
        self.page.locator('#done').evaluate('''e=>e.onclick=()=>{
          actions.done++; document.querySelector('#completion').remove();
          document.body.insertAdjacentHTML('beforeend','<button onclick="actions.after++">Continue</button>');
        }''')
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(self.click(), 'clicked')
        self.assertEqual(self.page.evaluate('actions'), {'done': 1, 'outside': 0, 'after': 0})
        self.assertEqual(output.getvalue(), '')
        with self.assertRaises(done.TotpDoneReviewRequired):
            self.click()
        self.assertEqual(self.page.evaluate('actions.done'), 1)

    def test_requires_confirmed_next_not_just_attempt(self):
        self.page._yunyue_totp_next_clicked = False
        self.page._yunyue_totp_next_attempted = True
        with self.assertRaises(done.TotpDoneReviewRequired):
            self.click()
        self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_wrong_name_platform_or_hidden_account_is_not_clicked(self):
        for account in ('Other Surname • Facebook', 'Example Surname • Instagram',
                        '<span hidden>Example Surname • Facebook</span>'):
            with self.subTest(account=account):
                self.fixture(account=account)
                with self.assertRaises(done.TotpDoneReviewRequired):
                    self.click()
                self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_normalizes_account_whitespace_and_case(self):
        self.fixture(account=' other\u00a0Surname · Facebook ')
        self.assertEqual(self.click('OTHER Surname'), 'clicked')

    def test_success_note_and_retained_old_panels_allow_only_active_done(self):
        self.fixture(extra='''<p>We may turn off two-factor authentication if we think someone else turned it on.</p>
            <div aria-hidden="true"><span>Example Surname • Facebook</span><h2>Instructions for setup</h2>
              <input aria-label="Enter code" aria-invalid="true"><button>Next</button>
              <button aria-label="Close" onclick="actions.after++">×</button><button>Done</button></div>
            <button aria-label="Close" onclick="actions.after++">×</button>''')
        self.assertEqual(self.click(), 'clicked')
        self.assertEqual(self.page.evaluate('actions'), {'done': 1, 'outside': 0, 'after': 0})

    def test_requires_success_heading_and_description(self):
        self.fixture(title='Another window')
        with self.assertRaises(done.TotpDoneReviewRequired) as caught:
            self.click()
        self.assertEqual(caught.exception.diagnostic.reason, 'modal_not_unique')
        self.fixture()
        self.page.locator('#completion p').evaluate('e=>e.textContent="Other description"')
        with self.assertRaises(done.TotpDoneReviewRequired) as caught:
            self.click()
        self.assertEqual(caught.exception.diagnostic.reason, 'success_copy')
        self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_duplicate_modal_or_nonmodal_is_not_clicked(self):
        self.page.locator('#completion').evaluate('e=>e.removeAttribute("aria-modal")')
        with self.assertRaises(done.TotpDoneReviewRequired):
            self.click()
        self.fixture()
        self.page.locator('#completion').evaluate('e=>document.body.appendChild(e.cloneNode(true))')
        with self.assertRaises(done.TotpDoneReviewRequired):
            self.click()
        self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_duplicate_hidden_or_disabled_done(self):
        for change in ('duplicate', 'hidden', 'disabled'):
            self.fixture()
            if change == 'duplicate':
                self.page.locator('#done').evaluate('e=>e.after(e.cloneNode(true))')
            elif change == 'hidden':
                self.page.locator('#done').evaluate('e=>e.hidden=true')
            else:
                self.page.locator('#done').evaluate('e=>e.setAttribute("aria-disabled","true")')
            with self.assertRaises(done.TotpDoneReviewRequired) as caught:
                self.click()
            self.assertEqual(caught.exception.diagnostic.reason, 'done_not_ready')
            self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_hidden_duplicate_is_ignored(self):
        self.page.locator('#done').evaluate('e=>{let c=e.cloneNode(true);c.hidden=true;e.after(c)}')
        self.assertEqual(self.click(), 'clicked')
        self.assertEqual(self.page.evaluate('actions.done'), 1)

    def test_previous_input_or_next_controls_prevent_done(self):
        for extra in ('<label>Enter code<input maxlength="6"></label>', '<input type="password">',
                      '<input aria-invalid="true">', '<button>Next</button>', '<button>Copy key</button>'):
            self.fixture(extra=extra)
            with self.assertRaises(done.TotpDoneReviewRequired) as caught:
                self.click()
            self.assertEqual(caught.exception.diagnostic.reason, 'prior_controls')
            self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_delayed_completion_waits_without_touching_other_done(self):
        self.page.locator('#completion').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,60)}')
        self.assertEqual(self.click(), 'clicked')
        self.assertEqual(self.page.evaluate('actions'), {'done': 1, 'outside': 0, 'after': 0})

    def test_wrong_origin_or_verification_path_is_not_clicked(self):
        for url in ('https://other.example.test/', 'https://accountscenter.facebook.com/checkpoint/'):
            self.page.goto(url)
            self.fixture()
            with self.assertRaises(done.TotpDoneReviewRequired):
                self.click()
            self.assertEqual(self.page.evaluate('actions.done'), 0)

    def test_delivered_click_timeout_is_sanitized_and_never_retried(self):
        original = Locator.click
        def delivered(locator, **options):
            original(locator, **options)
            raise PlaywrightError('fictional sensitive details')
        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(done.TotpDoneReviewRequired) as caught:
                self.click()
        self.assertNotIn('sensitive details', str(caught.exception))
        with self.assertRaises(done.TotpDoneReviewRequired):
            self.click()
        self.assertEqual(self.page.evaluate('actions.done'), 1)

    def test_done_then_return_settings_and_home_stops_on_same_page(self):
        from account_creation.return_home import return_to_facebook_home
        visited = []
        def facebook(route):
            visited.append(route.request.url)
            body = ('<main><h1>Settings</h1></main><a aria-label="Home" href="/">Home</a>'
                    if '/settings' in route.request.url else
                    '<main>Offline home</main><a aria-label="Home" href="/">Home</a><button aria-label="Your profile">Avatar</button>')
            route.fulfill(status=200, content_type='text/html', body=body)
        self.context.route('https://www.facebook.com/**', facebook)
        self.page.locator('#done').evaluate('''e=>e.onclick=()=>{
          actions.done++; document.querySelector('#completion').remove();
          const back=document.createElement('button');back.setAttribute('aria-label','Back to Facebook Settings');
          back.textContent='Close';back.onclick=()=>location.href='https://www.facebook.com/settings/';document.body.appendChild(back);
        }''')
        self.assertEqual(self.click(), 'clicked')
        # 页外的干扰Done已完成其定位测试，此处移除它模拟真实无弹窗页面。
        self.page.get_by_role('button', name='Done', exact=True).evaluate('e=>e.remove()')
        self.assertIs(return_to_facebook_home(self.page, settings_page=self.page, timeout_ms=400), self.page)
        self.assertEqual(visited, ['https://www.facebook.com/settings/', 'https://www.facebook.com/'])
        self.assertFalse(self.page.is_closed())


if __name__ == '__main__':
    unittest.main()
