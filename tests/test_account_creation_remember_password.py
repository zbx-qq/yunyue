"""Remember Password 的区域、身份、隐藏副本及单次点击保护；网络全部拦截。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, Error as PlaywrightError, sync_playwright

from account_creation import remember_password as remember
from account_creation.registration import RegistrationReviewRequired
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic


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

    def new_shortcuts_fixture(self, *, name='Example Surname', href='/profile.php?id=700000000000001'):
        self.fixture()
        self.page.locator('[aria-label="Your profile"]').evaluate('''e=>{
            e.setAttribute('aria-label','Account, your profile');
            e.innerHTML='<svg role="img" aria-label="Your profile"></svg>';
        }''')
        self.page.locator('#identity').evaluate('e=>e.remove()')
        self.page.evaluate('''({name,href})=>{
            const nav=document.createElement('nav');nav.setAttribute('aria-label','Shortcuts');
            const a=document.createElement('a');a.href=href;a.textContent=name;nav.append(a);document.body.prepend(nav);
        }''', {'name':name,'href':href})

    def test_new_account_button_and_numeric_shortcuts_identity_accept_once(self):
        for waiting in (False, True):
            if waiting:
                self.page = self.context.new_page()
                self.page.goto('https://www.facebook.com/')
            self.new_shortcuts_fixture()
            self.events.clear()
            self.assertEqual(self.accept(wait_for_profile=waiting),'accepted')
            self.assertEqual(self.page.evaluate('actions.ok'),1)
            self.assertEqual(self.events,['attempting','done'])
            self.assertEqual(self.page.get_by_role('button',name='Account, your profile').get_attribute('aria-expanded'),'false')

    def test_new_shortcuts_wrong_duplicate_or_unsafe_identity_never_accepts(self):
        for kind in ('wrong','duplicate','query','target','feed'):
            self.new_shortcuts_fixture(name='Other Person' if kind=='wrong' else 'Example Surname',
                href='/profile.php?id=700000000000001&next=https://example.invalid' if kind=='query' else '/profile.php?id=700000000000001')
            self.events.clear()
            if kind=='duplicate':self.page.locator('nav a').evaluate('e=>e.after(e.cloneNode(true))')
            if kind=='target':self.page.locator('nav a').evaluate('e=>e.target="_blank"')
            if kind=='feed':self.page.locator('nav').evaluate('e=>{e.removeAttribute("aria-label");e.setAttribute("role","main")}')
            with self.assertRaises(RegistrationReviewRequired):self.accept()
            self.assertEqual(self.page.evaluate('actions.ok'),0)
            self.assertEqual(self.events,[])

    def test_new_account_menu_numeric_identity_is_scoped_away_from_feed(self):
        self.fixture()
        self.page.locator('[aria-label="Your profile"]').evaluate('e=>e.setAttribute("aria-label","Account, your profile")')
        self.page.locator('#identity').evaluate('''a=>{
            const menu=document.createElement('div');menu.setAttribute('role','menu');menu.setAttribute('aria-label','Account');
            menu.hidden=true;a.replaceWith(menu);menu.append(a);a.hidden=false;a.href='/profile.php?id=700000000000001';
            const privacy=document.createElement('button');privacy.textContent='Settings & privacy';menu.append(privacy);
            document.querySelector('[aria-label="Account, your profile"]').onclick=function(){
                const opened=this.getAttribute('aria-expanded')==='true';this.setAttribute('aria-expanded',String(!opened));menu.hidden=opened;
            };
            const feed=a.cloneNode(true);feed.id='feed-copy';feed.textContent='Other Person';document.body.append(feed);
        }''')
        self.assertEqual(self.accept(),'accepted')
        self.assertEqual(self.page.evaluate('actions.ok'),1)

    def test_absent_prompt_skips_unrelated_ok_without_identity_menu(self):
        self.page.set_content('<button>OK</button>')
        self.assertEqual(self.accept(), 'absent')
        self.assertEqual(self.events, [])

    def test_hidden_card_ignored(self):
        self.page.locator('#card').evaluate('e=>e.hidden=true')
        self.assertEqual(self.accept(), 'absent')
        self.assertEqual(self.page.evaluate('actions.ok'), 0)

    def test_visible_aria_hidden_prompt_is_not_silently_skipped(self):
        self.page.locator('#card').evaluate('e=>e.setAttribute("aria-hidden","true")')
        with self.assertRaises(RegistrationReviewRequired) as caught:
            self.accept()
        diagnostic = ApiDiagnostic.decode(error_diagnostic(caught.exception))
        self.assertEqual((diagnostic.stage, diagnostic.reason), ('remember_locate', 'ui_obscured'))
        self.assertEqual(self.page.evaluate('actions.ok'), 0)
        self.assertEqual(self.events, [])

    def test_plain_text_title_supported_without_heading_role(self):
        self.page.locator('#card h3').evaluate('e=>e.replaceWith(...e.childNodes)')
        self.assertEqual(self.accept(), 'accepted')
        self.assertEqual(self.page.evaluate('actions.ok'), 1)

    def test_temporarily_obscured_card_waits_until_active(self):
        self.page.locator('#card').evaluate('e=>{e.setAttribute("aria-hidden","true");setTimeout(()=>e.removeAttribute("aria-hidden"),70)}')
        self.assertEqual(self.accept(), 'accepted')
        self.assertEqual(self.page.evaluate('actions.ok'), 1)

    def test_buttons_rendered_after_title_are_awaited_before_accepting(self):
        self.page.locator('#accept').evaluate('e=>{const placeholder=document.createElement("i");e.replaceWith(placeholder);setTimeout(()=>placeholder.replaceWith(e),70)}')
        self.assertEqual(self.accept(), 'accepted')
        self.assertEqual(self.events, ['attempting', 'done'])
        self.assertEqual(self.page.evaluate('actions.ok'), 1)

    def test_ready_card_and_absent_optional_card_have_no_fixed_pause(self):
        with patch.object(self.page, 'wait_for_timeout', side_effect=AssertionError('unexpected fixed pause')):
            self.assertEqual(self.accept(), 'accepted')
            self.assertEqual(self.accept(status='done'), 'absent')

    def test_inactive_replica_does_not_confuse_active_card_or_dismissal(self):
        self.page.locator('#card').evaluate('e=>{const copy=e.cloneNode(true);copy.id="inactive";copy.setAttribute("aria-hidden","true");e.after(copy)}')
        self.assertEqual(self.accept(), 'accepted')
        self.assertEqual(self.page.evaluate('actions.ok'), 1)

    def test_malformed_prompt_has_specific_sanitized_reason(self):
        self.page.locator('#card > div > span').evaluate('e=>e.remove()')
        with self.assertRaises(RegistrationReviewRequired) as caught:
            self.accept()
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason, 'ui_structure')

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
        with self.assertRaises(RegistrationReviewRequired) as caught:
            self.accept()
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).stage, 'remember_accept')
        self.assertEqual(ApiDiagnostic.decode(error_diagnostic(caught.exception)).reason, 'ui_timeout')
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
