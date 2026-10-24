import json
import unittest

from playwright.sync_api import sync_playwright

from account_creation import settings_navigation as nav
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic


SIDEBAR_SETTINGS = '''<div role="navigation" aria-label="Navigation within settings">
  <h1>Settings &amp; privacy</h1><input role="combobox" aria-label="Search settings">
  <h2>Settings &amp; privacy</h2>
  <a href="https://accountscenter.facebook.com/?entry_point=app_settings">Accounts Center <span>Password, security, personal details</span></a>
</div><main aria-label="Settings"><h2>Find the setting you need</h2>
  <input aria-label="Settings search input box"><h2>Looking for something else?</h2>
</main>'''

NEW_CARD_SETTINGS = SIDEBAR_SETTINGS.replace(
    '<a href="https://accountscenter.facebook.com/?entry_point=app_settings">',
    '<a aria-label="See more in Accounts Center" href="https://accountscenter.facebook.com/?entry_point=app_settings">')


class SettingsPageTests(unittest.TestCase):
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
        self.page.goto('https://www.facebook.com/example.person')

    def fixture(self, *, expanded=False, href='/settings', target='', destination='/settings',
                heading='Settings & privacy', duplicate=False, main=True):
        extra = '<a role="menuitem" href="/settings">Settings</a>' if duplicate else ''
        self.page.set_content(f'''<!doctype html><body>
        <div role="button" aria-label="Your profile" aria-expanded="{str(expanded).lower()}">Avatar</div>
        <section id="popup" style="display:{'block' if expanded else 'none'}">
          <div role="listitem"><div role="button" id="privacy">Settings &amp; privacy</div></div>
          <a role="menuitem" href="/settings" style="display:none">Settings</a>
          <div id="submenu" hidden><a role="menuitem" href="{href}" target="{target}">Settings</a>{extra}</div>
        </section>
        <script>
        window.clicks=[0,0,0];
        const avatar=document.querySelector('[aria-label="Your profile"]');
        avatar.onclick=()=>{{ clicks[0]++; const state=avatar.getAttribute('aria-expanded')==='true';
          avatar.setAttribute('aria-expanded',String(!state));document.querySelector('#popup').style.display=state?'none':'block'; }};
        document.querySelector('#privacy').onclick=()=>{{clicks[1]++;document.querySelector('#submenu').hidden=false;}};
        document.querySelectorAll('#submenu a').forEach(a=>a.onclick=e=>{{
          e.preventDefault();clicks[2]++; history.pushState({{}},'',{json.dumps(destination)});
          document.querySelector('#popup').remove();
          const content=document.createElement({'"main"' if main else '"section"'});
          const title=document.createElement('h1');title.textContent={json.dumps(heading)};
          content.appendChild(title);document.body.appendChild(content);
        }});
        </script></body>''')

    def open(self):
        return nav.open_settings_page(self.page, timeout_ms=250)

    def test_missing_search_records_specific_layout_reason(self):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content(SIDEBAR_SETTINGS)
        self.page.get_by_role('textbox', name='Settings search input box').evaluate('e=>e.remove()')
        with self.assertRaises(nav.SettingsNavigationReviewRequired) as caught:
            nav._confirm_settings(self.page, 100)
        diagnostic = ApiDiagnostic.decode(error_diagnostic(caught.exception))
        self.assertEqual((diagnostic.stage, diagnostic.reason), ('settings_layout', 'settings_search'))

    def test_menu_sequence_and_page_confirmation(self):
        self.fixture()
        self.assertEqual(self.open(), 'opened')
        self.assertEqual(self.page.evaluate('clicks'), [1, 1, 1])
        self.assertFalse(self.page.is_closed())

    def test_new_account_button_preserves_settings_menu_sequence(self):
        self.fixture()
        self.page.get_by_role('button',name='Your profile',exact=True).evaluate(
            'e=>e.setAttribute("aria-label","Account, your profile")')
        self.assertEqual(self.open(),'opened')
        self.assertEqual(self.page.evaluate('clicks'),[1,1,1])

    def test_missing_navigation_buttons_retry_after_one_scroll_without_reclicking(self):
        for selector in ('[aria-label="Your profile"]', '#privacy', '#submenu a'):
            with self.subTest(selector=selector):
                self.page.goto('https://www.facebook.com/example.person')
                self.fixture()
                self.page.evaluate('''selector=>{
                    const missing=document.querySelector(selector);missing.hidden=true;
                    window.topRetries=0;const original=window.scrollTo.bind(window);
                    window.scrollTo=(...args)=>{topRetries++;original(...args);missing.hidden=false;};
                }''', selector)
                self.assertEqual(nav.open_settings_page(self.page, timeout_ms=500), 'opened')
                self.assertEqual(self.page.evaluate('[topRetries,...clicks]'), [1, 1, 1, 1])

    def test_existing_navigation_buttons_do_not_reset_scroll(self):
        self.fixture()
        self.page.evaluate('() => {window.topRetries=0;window.scrollTo=()=>topRetries++;}')
        self.assertEqual(self.open(), 'opened')
        self.assertEqual(self.page.evaluate('topRetries'), 0)

    def test_still_missing_privacy_button_stops_after_one_scroll_and_no_reclick(self):
        self.fixture()
        self.page.locator('#privacy').evaluate('e=>e.hidden=true')
        self.page.evaluate('() => {window.topRetries=0;window.scrollTo=()=>topRetries++;}')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('[topRetries,...clicks]'), [1, 1, 0, 0])

    def test_already_expanded_menu_skips_avatar(self):
        self.fixture(expanded=True)
        self.open()
        self.assertEqual(self.page.evaluate('clicks'), [0, 1, 1])

    def test_absolute_link_and_query_and_settings_heading(self):
        self.fixture(href='https://www.facebook.com/settings/?tab=example',
                     destination='/settings/?tab=example', heading='Settings')
        self.assertEqual(self.open(), 'opened')

    def test_external_or_wrong_link_is_never_clicked(self):
        for href in ('https://other.example.test/settings', '/settings/other', 'javascript:void(0)', 'https://[',
                     'https://www.facebook.com@other.example.test/settings'):
            with self.subTest(href=href):
                self.fixture(href=href)
                with self.assertRaises(nav.SettingsNavigationReviewRequired):
                    self.open()
                self.assertEqual(self.page.evaluate('clicks[2]'), 0)

    def test_popup_target_not_clicked(self):
        self.fixture(target='_blank')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks[2]'), 0)

    def test_multiple_visible_settings_entries_stop(self):
        self.fixture(duplicate=True)
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks[2]'), 0)

    def test_url_alone_does_not_confirm_settings(self):
        self.fixture(heading='Verify your account')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), [1, 1, 1])

    def test_heading_outside_main_does_not_confirm_settings(self):
        self.fixture(main=False)
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()

    def test_redirect_to_checkpoint_does_not_succeed_or_retry(self):
        self.fixture(destination='/checkpoint/verify')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), [1, 1, 1])

    def test_external_page_is_not_clicked(self):
        self.page.goto('https://other.example.test/')
        self.fixture()
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), [0, 0, 0])

    def test_verification_page_is_not_clicked(self):
        self.page.goto('https://www.facebook.com/checkpoint/verify')
        self.fixture()
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), [0, 0, 0])

    def test_unclear_expansion_state_stops(self):
        self.fixture()
        self.page.get_by_role('button', name='Your profile').evaluate('e=>e.removeAttribute("aria-expanded")')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), [0, 0, 0])

    def test_already_confirmed_settings_does_not_reopen_menu(self):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content('<main><h1>Settings</h1></main>')
        self.assertEqual(self.open(), 'opened')

    def test_menu_navigation_does_not_modify_settings(self):
        self.fixture()
        self.open()
        self.page.locator('main').evaluate('e=>e.innerHTML+=`<button onclick="window.changed=true">Change password</button>`')
        self.assertEqual(self.open(), 'opened')
        self.assertIsNone(self.page.evaluate('window.changed'))

    def test_sidebar_title_and_named_main_confirm_new_layout(self):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content(SIDEBAR_SETTINGS)
        self.assertEqual(self.open(), 'opened')
        self.assertEqual(self.page.get_by_role('main').get_by_role('heading', name='Settings & privacy').count(), 0)

    def test_sidebar_card_with_see_more_accessible_name_confirms_settings(self):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content(NEW_CARD_SETTINGS)
        self.assertEqual(self.page.get_by_role('link', name='Accounts Center', exact=True).count(), 0)
        self.assertEqual(self.open(), 'opened')

    def test_new_card_still_requires_exact_name_safe_url_and_unique_active_entry(self):
        self.page.goto('https://www.facebook.com/settings')
        for html in (
            NEW_CARD_SETTINGS.replace('See more in Accounts Center', 'See more in Accounts Center elsewhere'),
            NEW_CARD_SETTINGS.replace('https://accountscenter.facebook.com/', 'https://other.example.test/'),
            NEW_CARD_SETTINGS.replace('https://accountscenter.facebook.com/', 'https://accountscenter.facebook.com/other'),
            NEW_CARD_SETTINGS.replace('</a>', '</a><a href="https://accountscenter.facebook.com/">Accounts Center</a>'),
            NEW_CARD_SETTINGS.replace('<a aria-label=', '<a aria-hidden="true" aria-label='),
        ):
            with self.subTest(html=html):
                self.page.set_content(html)
                with self.assertRaises(nav.SettingsNavigationReviewRequired):
                    self.open()

    def test_hidden_legacy_card_is_not_treated_as_second_active_entry(self):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content(NEW_CARD_SETTINGS.replace('</a>', '</a><div aria-hidden="true"><a href="https://other.example.test/">Accounts Center</a></div>'))
        self.assertEqual(self.open(), 'opened')

    def test_menu_navigation_can_land_on_sidebar_layout(self):
        self.fixture()
        self.page.locator('#submenu a').evaluate('''(a, html)=>a.addEventListener('click',()=>{
          document.querySelector('main').remove();document.body.insertAdjacentHTML('beforeend',html);
        })''', SIDEBAR_SETTINGS)
        self.assertEqual(self.open(), 'opened')
        self.assertEqual(self.page.evaluate('clicks'), [1, 1, 1])

    def test_sidebar_layout_requires_all_known_landmarks(self):
        self.page.goto('https://www.facebook.com/settings')
        for html in (
            SIDEBAR_SETTINGS.replace('aria-label="Settings"', 'aria-label="Other page"'),
            SIDEBAR_SETTINGS.replace('Navigation within settings', 'Other navigation'),
            SIDEBAR_SETTINGS.replace('Find the setting you need', 'Some other heading'),
            SIDEBAR_SETTINGS.replace('Settings search input box', 'Other search'),
            SIDEBAR_SETTINGS.replace('https://accountscenter.facebook.com/', 'https://other.example.test/'),
            SIDEBAR_SETTINGS.replace('<h1>', '<h3>').replace('</h1>', '</h3>'),
            SIDEBAR_SETTINGS + '<nav aria-label="Navigation within settings"><h1>Settings &amp; privacy</h1></nav>',
        ):
            with self.subTest(html=html):
                self.page.set_content(html)
                with self.assertRaises(nav.SettingsNavigationReviewRequired):
                    self.open()

    def test_delayed_sidebar_layout_is_awaited(self):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content('<main aria-label="Settings"></main>')
        self.page.evaluate('(html)=>setTimeout(()=>document.body.innerHTML=html,80)', SIDEBAR_SETTINGS)
        self.assertEqual(nav.open_settings_page(self.page, timeout_ms=650), 'opened')

    def account_fixture(self, *, name='Example Surname', expanded=False):
        self.page.goto('https://www.facebook.com/settings')
        self.page.set_content(SIDEBAR_SETTINGS + f'''
          <button aria-label="Your profile" aria-expanded="{str(expanded).lower()}">Avatar</button>
          <div id="profile-popup" style="display:{'block' if expanded else 'none'}"><a href="/me/">{name}</a></div>
          <script>window.menuClicks=0;window.meClicks=0;
            const avatar=document.querySelector('[aria-label="Your profile"]');
            avatar.onclick=()=>{{menuClicks++;const state=avatar.getAttribute('aria-expanded')==='true';
              avatar.setAttribute('aria-expanded',String(!state));document.querySelector('#profile-popup').style.display=state?'none':'block';}};
            document.querySelector('a[href="/me/"]').onclick=e=>{{e.preventDefault();meClicks++;}};
          </script>''')

    def test_resume_verifies_account_and_closes_menu_without_me_navigation(self):
        self.account_fixture()
        nav._confirm_settings_account(self.page, 'Example Surname', timeout_ms=250)
        self.assertEqual(self.page.evaluate('[menuClicks,meClicks]'), [2, 0])
        self.assertTrue(nav._settings_url(self.page.url))
        self.assertEqual(self.page.get_by_role('button', name='Your profile').get_attribute('aria-expanded'), 'false')

    def test_resume_new_card_still_verifies_current_account(self):
        self.account_fixture()
        self.page.locator('a[href^="https://accountscenter.facebook.com/"]').evaluate(
            "e=>e.setAttribute('aria-label','See more in Accounts Center')")
        nav._confirm_settings_account(self.page, 'Example Surname', timeout_ms=250)
        self.assertEqual(self.page.evaluate('[menuClicks,meClicks]'), [2, 0])

    def test_expanded_resume_menu_only_closes_after_verification(self):
        self.account_fixture(expanded=True)
        nav._confirm_settings_account(self.page, 'Example Surname', timeout_ms=250)
        self.assertEqual(self.page.evaluate('[menuClicks,meClicks]'), [1, 0])

    def test_resume_wrong_or_duplicate_account_does_not_navigate(self):
        self.account_fixture(name='Other Surname')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            nav._confirm_settings_account(self.page, 'Example Surname', timeout_ms=250)
        self.assertEqual(self.page.evaluate('meClicks'), 0)
        self.account_fixture(expanded=True)
        self.page.locator('#profile-popup').evaluate('e=>e.appendChild(e.firstElementChild.cloneNode(true))')
        with self.assertRaises(nav.SettingsNavigationReviewRequired):
            nav._confirm_settings_account(self.page, 'Example Surname', timeout_ms=250)
        self.assertEqual(self.page.evaluate('meClicks'), 0)


if __name__ == '__main__':
    unittest.main()
