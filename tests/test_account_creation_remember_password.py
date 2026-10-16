"""Remember Password 的区域、身份、隐藏副本及单次点击保护；网络全部拦截。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, Error as PlaywrightError, sync_playwright

from account_creation import remember_password as remember
from account_creation.registration import RegistrationReviewRequired


CARD = '''<section id="card"><div><h3><span>Remember Password</span></h3>
  <span>Next time you log in on this browser, just click your profile picture instead of typing a password.</span></div>
  <button aria-label="Close" onclick="actions.close++">Close</button>
  <div><button id="accept" aria-label="OK" onclick="actions.ok++;document.querySelector('#card').remove()">OK</button>
    <div aria-hidden="true"><button aria-label="Not Now" aria-disabled="true">Not Now</button></div></div>
  <div><div aria-hidden="true"><button aria-label="OK" aria-disabled="true">OK</button></div>
    <button aria-label="Not Now" onclick="actions.notNow++">Not Now</button></div></section>'''


class RememberPasswordPageTests(unittest.TestCase):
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
        self.events = []
        self.fixture()

    def fixture(self, name='Example Surname'):
        self.page.set_content('''<script>window.actions={ok:0,outside:0,notNow:0,close:0,profile:0};</script>
          <button aria-label="Your profile" aria-expanded="false" onclick="const opened=this.getAttribute('aria-expanded')==='true';
            this.setAttribute('aria-expanded',String(!opened));document.querySelector('#identity').hidden=opened">Profile</button>
          <a id="identity" href="/me/" hidden onclick="actions.profile++">''' + name + '''</a>
          <button onclick="actions.outside++">OK</button><main>''' + CARD + '''</main>''')

    def accept(self, **kwargs):
        return remember.accept_remember_password(self.page, 'Example Surname',
                                                  checkpoint=self.events.append, timeout_ms=200, **kwargs)

    def test_only_scoped_ok_clicked_and_checkpointed_before_action(self):
        def checkpoint(status):
            self.events.append(status)
            self.assertEqual(self.page.evaluate('actions.ok'), 0 if status == 'attempting' else 1)
        self.assertEqual(remember.accept_remember_password(self.page, 'Example Surname',
                         checkpoint=checkpoint, timeout_ms=200), 'accepted')
        self.assertEqual(self.events, ['attempting', 'done'])
        self.assertEqual(self.page.evaluate('actions'), {'ok': 1, 'outside': 0, 'notNow': 0, 'close': 0, 'profile': 0})
        self.assertEqual(self.page.get_by_role('button', name='Your profile').get_attribute('aria-expanded'), 'false')
        self.assertEqual(self.accept(status='done'), 'absent')

    def test_absent_prompt_skips_unrelated_ok_without_identity_menu(self):
        self.page.set_content('<button>OK</button>')
        self.assertEqual(self.accept(), 'absent')
        self.assertEqual(self.events, [])

    def test_hidden_card_ignored(self):
        for attr in ('hidden', 'aria-hidden'):
            self.fixture()
            self.page.locator('#card').evaluate('(e,a)=>e.setAttribute(a,"true")', attr)
            self.assertEqual(self.accept(), 'absent')
            self.assertEqual(self.page.evaluate('actions.ok'), 0)

    def test_missing_description_or_local_buttons_does_not_use_outside_controls(self):
        for selector in ('#card > div > span', '#card [aria-label="Not Now"]', '#card [aria-label="Close"]'):
            with self.subTest(selector=selector):
                self.fixture()
                self.page.locator(selector).evaluate_all('es=>es.forEach(e=>e.remove())')
                with self.assertRaises(RegistrationReviewRequired):
                    self.accept()
                self.assertEqual(self.page.evaluate('actions.ok'), 0)

    def test_duplicate_card_or_active_ok_stops(self):
        for duplicate in ('card', 'accept'):
            with self.subTest(duplicate=duplicate):
                self.fixture()
                self.page.locator('#' + duplicate).evaluate('e=>e.after(e.cloneNode(true))')
                with self.assertRaises(RegistrationReviewRequired):
                    self.accept()
                self.assertEqual(self.events, [])

    def test_disabled_ok_is_not_clicked(self):
        self.page.locator('#accept').evaluate('e=>e.disabled=true')
        with self.assertRaises(RegistrationReviewRequired):
            self.accept()
        self.assertEqual(self.events, [])

    def test_wrong_or_duplicate_identity_not_accepted(self):
        for change in ('wrong', 'duplicate'):
            self.fixture('Other Surname' if change == 'wrong' else 'Example Surname')
            if change == 'duplicate':
                self.page.locator('#identity').evaluate('e=>{const copy=e.cloneNode(true);copy.hidden=false;e.after(copy)}')
            with self.assertRaises(RegistrationReviewRequired):
                self.accept()
            self.assertEqual(self.page.evaluate('actions.ok'), 0)

    def test_external_login_or_challenge_page_not_clicked(self):
        for url in ('https://example.test/', 'https://www.facebook.com/login/', 'https://www.facebook.com/checkpoint/'):
            self.page.goto(url)
            self.fixture()
            with self.assertRaises(RegistrationReviewRequired):
                self.accept()
            self.assertEqual(self.events, [])

    def test_already_open_identity_menu_and_normalized_name(self):
        self.fixture('  EXAMPLE\u00a0 Surname  ')
        self.page.get_by_role('button', name='Your profile').click()
        self.assertEqual(self.accept(), 'accepted')

    def test_durable_attempt_or_done_never_reclicks_existing_card(self):
        for status in ('attempting', 'done'):
            with self.assertRaises(RegistrationReviewRequired):
                self.accept(status=status)
            self.assertEqual(self.page.evaluate('actions.ok'), 0)
        self.assertEqual(self.events, [])

    def test_checkpoint_failure_prevents_click(self):
        def fail(_):
            raise RegistrationReviewRequired('offline checkpoint failure')
        with self.assertRaises(RegistrationReviewRequired):
            remember.accept_remember_password(self.page, 'Example Surname', checkpoint=fail, timeout_ms=200)
        self.assertEqual(self.page.evaluate('actions.ok'), 0)

    def test_click_delivery_timeout_keeps_attempt_and_never_repeats(self):
        original = Locator.click
        def click(locator, *args, **kwargs):
            accepting = locator.get_attribute('id') == 'accept'
            result = original(locator, *args, **kwargs)
            if accepting:
                raise PlaywrightError('offline delivery timeout')
            return result
        with patch.object(Locator, 'click', click), self.assertRaises(RegistrationReviewRequired):
            self.accept()
        self.assertEqual(self.events, ['attempting'])
        self.assertEqual(self.page.evaluate('actions.ok'), 1)
        self.assertEqual(self.accept(status='attempting'), 'absent')

    def test_prompt_not_dismissed_stops_after_one_click(self):
        self.page.locator('#accept').evaluate('e=>e.onclick=()=>actions.ok++')
        with self.assertRaises(RegistrationReviewRequired):
            self.accept()
        with self.assertRaises(RegistrationReviewRequired):
            self.accept()
        self.assertEqual(self.events, ['attempting'])
        self.assertEqual(self.page.evaluate('actions.ok'), 1)


if __name__ == '__main__':
    unittest.main()
