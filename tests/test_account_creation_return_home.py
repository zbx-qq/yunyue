import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from playwright.sync_api import Error as PlaywrightError, Locator, sync_playwright

from account_creation import return_home as nav
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic


CENTER = 'https://accountscenter.facebook.com/password_and_security/'
SETTINGS = 'https://www.facebook.com/settings/'


class ReturnHomeTests(unittest.TestCase):
    def test_missing_home_main_keeps_exact_check_in_diagnostic(self):
        self.home_main = False
        with self.assertRaises(nav.ReturnHomeReviewRequired) as caught:
            self.go_home()
        diagnostic = ApiDiagnostic.decode(error_diagnostic(caught.exception))
        self.assertEqual((diagnostic.stage, diagnostic.reason), ('home_main', 'ui_timeout'))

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
        self.context.expose_function('recordAction', lambda action: self.events.append(action))
        self.home_href = '/'
        self.home_target = ''
        self.home_destination = 'https://www.facebook.com/'
        self.settings_heading = 'Settings & privacy'
        self.settings_extra = ''
        self.sidebar_settings = False
        self.home_main = True
        self.home_profile = True
        self.context.route('**/*', self.route)
        self.page = self.context.new_page()
        self.page.goto(CENTER)
        self.page._yunyue_totp_done_clicked = True

    def route(self, route):
        url = route.request.url
        if url.startswith('https://accountscenter.facebook.com/'):
            body = '''<button aria-label="Back to Facebook Settings" id="back">Close center</button>
              <script>document.querySelector('#back').onclick=()=>recordAction('back').then(()=>location.href=
              ''' + json.dumps(SETTINGS) + ''');</script>'''
        elif '/settings' in url:
            content = ('''<div role="navigation" aria-label="Navigation within settings"><h1>Settings &amp; privacy</h1>
              <a href="https://accountscenter.facebook.com/">Accounts Center</a></div>
              <main aria-label="Settings"><h2>Find the setting you need</h2><input aria-label="Settings search input box"></main>'''
              if self.sidebar_settings else '<main><h1>' + self.settings_heading + '</h1></main>')
            body = content + self.settings_extra + '''
              <a aria-label="Home" id="home">Home icon</a><script>
              const home=document.querySelector('#home');
              home.href=''' + json.dumps(self.home_href) + ''';
              home.target=''' + json.dumps(self.home_target) + ''';
              home.onclick=e=>{e.preventDefault();recordAction('home').then(()=>location.href=''' + json.dumps(self.home_destination) + ''');};
              </script>'''
        else:
            body = ('<main>Offline home</main>' if self.home_main else '<section>Offline</section>')
            if self.home_profile:
                body += '<button aria-label="Your profile">Avatar</button>'
            body += '<a aria-label="Home" href="/">Home icon</a><button onclick="recordAction(\'after\')">Continue</button>'
        route.fulfill(status=200, content_type='text/html', body=body)

    def go_home(self, *, settings_page=None):
        return nav.return_to_facebook_home(self.page, settings_page=settings_page, timeout_ms=350)

    def test_returns_settings_then_home_and_stops_without_closing_page(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            target = self.go_home()
        self.assertIs(target, self.page)
        self.assertEqual(self.events, ['back', 'home'])
        self.assertEqual(target.url, 'https://www.facebook.com/')
        self.assertFalse(target.is_closed())
        self.assertEqual(output.getvalue(), '')
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back', 'home'])

    def test_home_allows_absolute_facebook_root_with_query(self):
        self.home_href = 'https://facebook.com/?source=example'
        self.home_destination = 'https://facebook.com/?source=example'
        self.assertTrue(nav._home_url(self.go_home().url))
        self.assertEqual(self.events, ['back', 'home'])

    def test_done_return_can_confirm_sidebar_settings_layout_then_home(self):
        self.sidebar_settings = True
        self.assertEqual(self.go_home().url, 'https://www.facebook.com/')
        self.assertEqual(self.events, ['back', 'home'])

    def test_requires_successful_done_not_just_attempt(self):
        self.page._yunyue_totp_done_clicked = False
        self.page._yunyue_totp_done_attempted = True
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, [])

    def test_wrong_center_origin_or_verification_stops_before_back(self):
        for url in ('https://other.example.test/', 'https://accountscenter.facebook.com/checkpoint/'):
            self.page.goto(url)
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
            self.assertEqual(self.events, [])

    def test_duplicate_disabled_or_still_visible_done_stops_before_back(self):
        for script in ("document.body.appendChild(document.querySelector('button').cloneNode(true))",
                       "document.querySelector('button').disabled=true",
                       "document.body.insertAdjacentHTML('beforeend','<button>Done</button>')"):
            self.page.goto(CENTER)
            self.page.evaluate(script)
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
            self.assertEqual(self.events, [])

    def test_missing_back_is_not_replaced_by_direct_navigation(self):
        self.page.locator('button').evaluate('e=>e.remove()')
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, [])

    def test_wrong_settings_heading_stops_before_home(self):
        self.settings_heading = 'Verify account'
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back'])

    def test_bad_home_href_is_not_clicked(self):
        for href in ('https://other.example.test/', '/example.profile', 'javascript:void(0)',
                     'https://[', 'https://www.facebook.com@other.example.test/'):
            self.page = self.context.new_page()
            self.page.goto(CENTER)
            self.page._yunyue_totp_done_clicked = True
            self.home_href = href
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
            self.assertEqual(self.events[-1], 'back')
        self.assertNotIn('home', self.events)

    def test_new_tab_home_target_stops_before_home(self):
        self.home_target = '_blank'
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back'])

    def test_wrong_home_destination_or_missing_main_profile_stops(self):
        for change in ('destination', 'main', 'profile'):
            self.page = self.context.new_page()
            self.page.goto(CENTER)
            self.page._yunyue_totp_done_clicked = True
            self.home_destination = 'https://www.facebook.com/checkpoint/' if change == 'destination' else 'https://www.facebook.com/'
            self.home_main = change != 'main'
            self.home_profile = change != 'profile'
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
        self.assertEqual(self.events, ['back', 'home'] * 3)

    def test_center_page_self_closes_and_uses_only_known_settings_page(self):
        original = self.page
        original.goto(SETTINGS)
        with original.expect_popup() as opened:
            original.evaluate('url=>window.open(url)', CENTER)
        self.page = opened.value
        self.page.wait_for_load_state()
        self.page._yunyue_totp_done_clicked = True
        self.page.locator('button').evaluate("e=>e.onclick=()=>recordAction('back').then(()=>window.close())")
        original_call = nav.bounded_browser_call
        def control(p, method, *args, **kwargs):
            return getattr(p, method)() if method == 'bring_to_front' else original_call(p, method, *args, **kwargs)
        with patch.object(nav, 'bounded_browser_call', side_effect=control):
            result = self.go_home(settings_page=original)
        self.assertIs(result, original)
        self.assertTrue(self.page.is_closed())
        self.assertFalse(original.is_closed())
        self.assertEqual(self.events, ['back', 'home'])

    def test_closed_center_without_known_settings_does_not_scan_tabs(self):
        original = self.page
        original.goto(SETTINGS)
        with original.expect_popup() as opened:
            original.evaluate('url=>window.open(url)', CENTER)
        self.page = opened.value
        self.page.wait_for_load_state()
        self.page._yunyue_totp_done_clicked = True
        self.page.locator('button').evaluate("e=>e.onclick=()=>recordAction('back').then(()=>window.close())")
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back'])
        self.assertEqual(original.url, SETTINGS)

    def test_delivered_click_timeout_does_not_repeat_or_leak(self):
        original = Locator.click
        def delivered(locator, **options):
            original(locator, **options)
            raise PlaywrightError('fictional secret details')
        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(nav.ReturnHomeReviewRequired) as caught:
                self.go_home()
        self.assertNotIn('secret details', str(caught.exception))
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back'])

    def test_duplicate_home_is_not_clicked(self):
        self.settings_extra = '<a aria-label="Home" href="/">Duplicate</a>'
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back'])

    def test_hidden_back_duplicate_is_ignored(self):
        self.page.locator('button').evaluate('e=>{let c=e.cloneNode(true);c.hidden=true;e.after(c)}')
        self.assertIs(self.go_home(), self.page)
        self.assertEqual(self.events, ['back', 'home'])

    def test_delayed_back_enable_waits_then_returns_home(self):
        self.page.locator('button').evaluate('e=>{e.disabled=true;setTimeout(()=>e.disabled=false,60)}')
        self.assertIs(self.go_home(), self.page)
        self.assertEqual(self.events, ['back', 'home'])

    def test_home_click_delivered_then_timeout_does_not_repeat(self):
        original = Locator.click
        # 目标页面导航后locator会重新解析，用点击前标签记录动作。
        def delivered_home(locator, **options):
            name = locator.get_attribute('aria-label')
            original(locator, **options)
            if name == 'Home':
                raise PlaywrightError('fictional private details')
        with patch.object(Locator, 'click', delivered_home):
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
        with self.assertRaises(nav.ReturnHomeReviewRequired):
            self.go_home()
        self.assertEqual(self.events, ['back', 'home'])

    def test_done_then_x_and_home_without_any_window_resize(self):
        self.page.set_content('''<div role="dialog" aria-modal="true"><button id="done"
          onclick="recordAction('done').then(()=>this.parentElement.remove())">Done</button></div>
          <button aria-label="Back to Facebook Settings" onclick="recordAction('back').then(()=>location.href=
          'https://www.facebook.com/settings/')">×</button>''')
        self.page._yunyue_totp_done_clicked = False
        with patch.object(nav, 'bounded_browser_call', side_effect=AssertionError('no window control after Done')) as control:
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
            control.assert_not_called()
            self.page.locator('#done').click()
            self.page.get_by_role('dialog').wait_for(state='detached')
            self.page._yunyue_totp_done_clicked = True
            self.assertIs(self.go_home(), self.page)
            control.assert_not_called()
        self.assertEqual(self.events, ['done', 'back', 'home'])

    def test_startup_window_size_reveals_x_and_home_keeps_bounds(self):
        from account_creation.profiles import STARTUP_LAUNCH_ARGS
        browser = self.driver.chromium.launch(headless=True, args=list(STARTUP_LAUNCH_ARGS))
        self.addCleanup(browser.close)
        context = browser.new_context(no_viewport=True)
        self.addCleanup(context.close)
        context.route('**/*', self.route)
        context.expose_function('recordAction', lambda action: self.events.append(action))
        self.page = context.new_page()
        self.page.goto(CENTER)
        self.page._yunyue_totp_done_clicked = True
        session = context.new_cdp_session(self.page)
        window_id = session.send('Browser.getWindowForTarget')['windowId']
        before = session.send('Browser.getWindowBounds', {'windowId': window_id})['bounds']
        self.assertEqual((before['width'], before['height']), (1920, 1080))
        self.page.add_style_tag(content='''#back {display:none}
            @media (min-width: 800px) and (min-height: 800px) {#back {display:block}}''')
        self.assertTrue(self.page.locator('#back').is_visible())
        with patch.object(nav, 'bounded_browser_call', side_effect=AssertionError('no window control after Done')) as control:
            self.assertIs(self.go_home(), self.page)
            control.assert_not_called()
        bounds = session.send('Browser.getWindowBounds', {'windowId': window_id})['bounds']
        self.assertEqual((bounds['width'], bounds['height']), (1920, 1080))
        session.detach()
        self.assertEqual(self.events, ['back', 'home'])

    def test_hidden_old_x_does_not_compete_with_active_return_button(self):
        self.page.locator('#back').evaluate('''e=>{const panel=document.createElement('div');
            panel.setAttribute('aria-hidden','true');panel.append(e.cloneNode(true));document.body.append(panel)}''')
        self.assertIs(self.go_home(), self.page)
        self.assertEqual(self.events, ['back', 'home'])

    def test_still_present_done_does_not_click_x(self):
        self.page.set_content('<button>Done</button><button aria-label="Back to Facebook Settings">×</button>')
        with patch.object(nav, 'bounded_browser_call') as control:
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
        control.assert_not_called()
        self.assertEqual(self.events, [])

    def test_hidden_x_stops_without_resizing_or_guessing_another_close(self):
        self.page.locator('#back').evaluate("e=>e.hidden=true")
        self.page.locator('body').evaluate("e=>e.insertAdjacentHTML('beforeend','<button aria-label=Close>Other close</button>')")
        with patch.object(nav, 'bounded_browser_call', side_effect=AssertionError('no window control')) as control:
            with self.assertRaises(nav.ReturnHomeReviewRequired):
                self.go_home()
            control.assert_not_called()
        self.assertEqual(self.events, [])


if __name__ == '__main__':
    unittest.main()
