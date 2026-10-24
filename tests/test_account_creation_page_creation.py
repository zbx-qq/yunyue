"""公共主页入口离线测试；不连接真实环境或使用附件中的账号资料。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from account_creation.page_creation import (
    PageCreationReviewRequired, click_create_page_entry, click_see_all_profiles, open_profile_menu,
    click_get_started, click_public_page_next, select_public_page,
)


class PageCreationMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        context.route('**/*', lambda route: route.fulfill(
            status=200, content_type='text/html', body='<!doctype html><body></body>'))
        self.page = context.new_page()
        self.page.goto('https://www.facebook.com/')
        self.page.set_content('''<main>Offline home</main>
            <div role="button" tabindex="0" aria-label="Your profile"
                 aria-haspopup="dialog" aria-expanded="false">Avatar</div>
            <button id="next">Next step must not be clicked</button>
            <script>
            window.clicks=0;window.nextClicks=0;
            document.querySelector('#next').onclick=()=>nextClicks++;
            document.querySelector('[aria-label="Your profile"]').onclick=e=>{
                clicks++; e.currentTarget.setAttribute('aria-expanded','true');
            };
            </script>''')

    def open(self):
        return open_profile_menu(self.page, timeout_ms=250)

    def test_clicks_once_and_stops_at_expanded_state(self):
        self.assertEqual(self.open(), 'expanded')
        self.assertEqual(self.open(), 'expanded')
        self.assertEqual(self.page.evaluate('[clicks,nextClicks]'), [1, 0])

    def test_new_account_button_opens_once_without_clicking_later_controls(self):
        self.page.get_by_role('button',name='Your profile',exact=True).evaluate(
            'e=>e.setAttribute("aria-label","Account, your profile")')
        self.assertEqual(self.open(),'expanded')
        self.assertEqual(self.open(),'expanded')
        self.assertEqual(self.page.evaluate('[clicks,nextClicks]'),[1,0])

    def test_already_expanded_does_not_collapse_menu(self):
        self.page.get_by_role('button', name='Your profile').evaluate(
            'e=>e.setAttribute("aria-expanded","true")')
        self.assertEqual(self.open(), 'expanded')
        self.assertEqual(self.page.evaluate('clicks'), 0)

    def test_hidden_old_copy_does_not_conflict(self):
        self.page.evaluate('''() => {
            const old=document.createElement('div');old.setAttribute('aria-hidden','true');
            old.innerHTML='<div role="button" aria-label="Your profile">Old</div>';
            document.body.append(old);
        }''')
        self.assertEqual(self.open(), 'expanded')

    def test_wrong_origin_or_path_does_not_click(self):
        for url in ('https://example.invalid/', 'https://www.facebook.com/settings',
                    'https://www.facebook.com/login/', 'http://www.facebook.com/'):
            with self.subTest(url=url):
                self.page.goto(url)
                with self.assertRaises(PageCreationReviewRequired):
                    self.open()

    def test_duplicate_button_does_not_choose_one(self):
        self.page.evaluate('''() => document.body.append(
            document.querySelector('[aria-label="Your profile"]').cloneNode(true))''')
        with self.assertRaises(PageCreationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), 0)

    def test_unknown_state_or_popup_type_does_not_click(self):
        avatar = self.page.get_by_role('button', name='Your profile')
        for attr, value in (('aria-expanded', 'unknown'), ('aria-haspopup', 'menu')):
            with self.subTest(attr=attr):
                avatar.evaluate('(e,p)=>e.setAttribute(...p)', [attr, value])
                with self.assertRaises(PageCreationReviewRequired):
                    self.open()
                avatar.evaluate('(e,p)=>e.setAttribute(...p)', [attr, 'false' if attr == 'aria-expanded' else 'dialog'])
        self.assertEqual(self.page.evaluate('clicks'), 0)

    def test_disabled_or_hidden_button_does_not_click(self):
        avatar = self.page.get_by_role('button', name='Your profile')
        for attr in ('aria-disabled', 'aria-hidden'):
            with self.subTest(attr=attr):
                avatar.evaluate('(e,a)=>e.setAttribute(a,"true")', attr)
                with self.assertRaises(PageCreationReviewRequired):
                    self.open()
                self.page.locator('[aria-label="Your profile"]').evaluate('(e,a)=>e.removeAttribute(a)', attr)
        self.assertEqual(self.page.evaluate('clicks'), 0)

    def test_no_main_does_not_click(self):
        self.page.locator('main').evaluate('e=>e.remove()')
        with self.assertRaises(PageCreationReviewRequired):
            self.open()
        self.assertEqual(self.page.evaluate('clicks'), 0)

    def test_delayed_expansion_waits_without_reclick(self):
        self.page.evaluate('''() => document.querySelector('[aria-label="Your profile"]').onclick=e=>{
            clicks++;const node=e.currentTarget;
            setTimeout(()=>node.setAttribute('aria-expanded','true'),40);
        }''')
        self.assertEqual(self.open(), 'expanded')
        self.assertEqual(self.page.evaluate('clicks'), 1)

    def test_unconfirmed_click_is_not_replayed(self):
        self.page.evaluate('''() => document.querySelector('[aria-label="Your profile"]').onclick=()=>clicks++''')
        for _ in range(2):
            with self.assertRaises(PageCreationReviewRequired):
                self.open()
        self.assertEqual(self.page.evaluate('clicks'), 1)

    def test_click_delivered_then_timeout_can_only_read_expanded_state(self):
        from playwright.sync_api import Locator
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic timeout, no real browser')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.open()
        self.assertEqual(self.open(), 'expanded')
        self.assertEqual(self.page.evaluate('clicks'), 1)

    def profiles_fixture(self, *, name='Test Person'):
        self.open()
        self.page.evaluate('''name => {
            window.profilesClicks=0;
            const menu=document.createElement('div');menu.setAttribute('role','dialog');
            menu.setAttribute('aria-label','Your profile');
            menu.innerHTML='<a href="/me/" role="link"></a>'+
                '<div role="button" tabindex="0" aria-label="See all profiles"><span>See all profiles</span></div>';
            menu.querySelector('a').textContent=name;
            menu.querySelector('[role="button"]').onclick=()=>profilesClicks++;
            document.body.append(menu);
        }''', name)

    def see_all(self, name='Test Person'):
        return click_see_all_profiles(self.page, name, timeout_ms=250)

    def test_profiles_click_is_scoped_to_personal_menu_and_stops(self):
        self.profiles_fixture()
        self.page.evaluate('''() => {
            const outside=document.createElement('button');outside.textContent='See all profiles';
            outside.onclick=()=>nextClicks++;document.body.append(outside);
        }''')
        self.assertEqual(self.see_all(), 'clicked')
        self.assertEqual(self.page.evaluate('[clicks,profilesClicks,nextClicks]'), [1, 1, 0])

    def test_profiles_requires_exact_current_personal_account(self):
        self.profiles_fixture(name='Different Person')
        with self.assertRaises(PageCreationReviewRequired):
            self.see_all()
        self.assertEqual(self.page.evaluate('profilesClicks'), 0)

    def test_profiles_normalizes_name_whitespace_and_case(self):
        self.profiles_fixture(name='  TEST   Person  ')
        self.assertEqual(self.see_all(), 'clicked')

    def test_profiles_missing_name_or_collapsed_menu_does_not_click(self):
        self.profiles_fixture()
        for name in (None, '', ' '):
            with self.subTest(name=name), self.assertRaises(PageCreationReviewRequired):
                self.see_all(name)
        self.page.get_by_role('button', name='Your profile').evaluate(
            'e=>e.setAttribute("aria-expanded","false")')
        with self.assertRaises(PageCreationReviewRequired):
            self.see_all()
        self.assertEqual(self.page.evaluate('profilesClicks'), 0)

    def test_profiles_hidden_old_menu_and_button_are_excluded(self):
        self.profiles_fixture()
        self.page.evaluate('''() => {
            const menu=document.querySelector('[role="dialog"]');
            const old=menu.cloneNode(true);old.setAttribute('aria-hidden','true');document.body.append(old);
            const button=menu.querySelector('[role="button"]').cloneNode(true);
            button.setAttribute('aria-hidden','true');menu.append(button);
        }''')
        self.assertEqual(self.see_all(), 'clicked')
        self.assertEqual(self.page.evaluate('profilesClicks'), 1)

    def test_profiles_duplicate_menu_button_or_identity_stops(self):
        self.profiles_fixture()
        for selector in ('[role="dialog"]', '[role="dialog"] [role="button"]', '[role="dialog"] a'):
            with self.subTest(selector=selector):
                self.page.evaluate('''s => {
                    const node=document.querySelector(s);const copy=node.cloneNode(true);
                    copy.id='duplicate';node.parentNode.append(copy);
                }''', selector)
                with self.assertRaises(PageCreationReviewRequired):
                    self.see_all()
                self.page.locator('#duplicate').evaluate('e=>e.remove()')
        self.assertEqual(self.page.evaluate('profilesClicks'), 0)

    def test_profiles_disabled_or_unrelated_dialog_stops(self):
        self.profiles_fixture()
        button = self.page.get_by_role('button', name='See all profiles')
        button.evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.see_all()
        button.evaluate('e=>e.removeAttribute("aria-disabled")')
        self.page.get_by_role('dialog').evaluate('e=>e.setAttribute("aria-label","Other menu")')
        with self.assertRaises(PageCreationReviewRequired):
            self.see_all()
        self.assertEqual(self.page.evaluate('profilesClicks'), 0)

    def test_profiles_waits_for_button_without_reclicking_avatar(self):
        self.profiles_fixture()
        self.page.get_by_role('button', name='See all profiles').evaluate('''e=>{
            e.hidden=true;setTimeout(()=>e.hidden=false,40);
        }''')
        self.assertEqual(self.see_all(), 'clicked')
        self.assertEqual(self.page.evaluate('[clicks,profilesClicks]'), [1, 1])

    def test_profiles_success_or_timeout_never_replays_click(self):
        from playwright.sync_api import Locator
        self.profiles_fixture()
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered click')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.see_all()
        with self.assertRaises(PageCreationReviewRequired):
            self.see_all()
        self.assertEqual(self.page.evaluate('profilesClicks'), 1)

    def selection_fixture(self, *, name='Test Person'):
        self.profiles_fixture()
        self.see_all()
        self.page.evaluate('''name => {
            document.querySelector('[role="dialog"]').remove();
            window.createClicks=0;window.selectedClicks=0;window.backClicks=0;
            const panel=document.createElement('div');panel.id='selection';
            panel.innerHTML='<div><div role="button" tabindex="0" aria-label="Back to previous menu">Back</div>'+
                '<h2><span>Select profile</span></h2></div><div role="list">'+
                '<div role="listitem"><div role="button" id="selected" tabindex="0">Person</div></div>'+
                '<div role="listitem"><div role="button" id="create" tabindex="0"><span>Create Page</span></div></div>'+
                '</div><div role="list"></div>';
            panel.querySelector('#selected').setAttribute('aria-label', name+', currently selected');
            panel.querySelector('#selected').onclick=()=>selectedClicks++;
            panel.querySelector('#create').onclick=()=>createClicks++;
            panel.querySelector('[aria-label="Back to previous menu"]').onclick=()=>backClicks++;
            document.body.append(panel);
        }''', name)

    def create_entry(self):
        return click_create_page_entry(self.page, 'Test Person', timeout_ms=250)

    def test_create_entry_clicks_button_once_and_stops(self):
        self.selection_fixture()
        self.assertEqual(self.create_entry(), 'clicked')
        self.assertEqual(self.page.evaluate('[createClicks,selectedClicks,backClicks,nextClicks]'), [1, 0, 0, 0])
        with self.assertRaises(PageCreationReviewRequired):
            self.create_entry()
        self.assertEqual(self.page.evaluate('createClicks'), 1)

    def test_create_entry_wrong_selected_person_or_no_name_stops(self):
        self.selection_fixture(name='Different Person')
        with self.assertRaises(PageCreationReviewRequired):
            self.create_entry()
        for name in (None, '', ' '):
            with self.subTest(name=name), self.assertRaises(PageCreationReviewRequired):
                click_create_page_entry(self.page, name, timeout_ms=250)
        self.assertEqual(self.page.evaluate('createClicks'), 0)

    def test_create_entry_accepts_name_case_and_spacing(self):
        self.selection_fixture(name='  TEST   Person')
        self.assertEqual(click_create_page_entry(
            self.page, '  test   person  ', timeout_ms=250), 'clicked')

    def test_create_entry_hidden_old_panel_and_outside_button_are_ignored(self):
        self.selection_fixture()
        self.page.evaluate('''() => {
            const old=document.querySelector('#selection').cloneNode(true);
            old.setAttribute('aria-hidden','true');document.body.append(old);
            const outside=document.createElement('button');outside.textContent='Create Page';
            outside.onclick=()=>nextClicks++;document.body.append(outside);
        }''')
        self.assertEqual(self.create_entry(), 'clicked')
        self.assertEqual(self.page.evaluate('[createClicks,nextClicks]'), [1, 0])

    def test_create_entry_duplicate_title_button_or_selected_account_stops(self):
        self.selection_fixture()
        for selector in ('#selection h2', '#create', '#selected'):
            with self.subTest(selector=selector):
                self.page.evaluate('''s => {
                    const node=document.querySelector(s);const duplicate=node.cloneNode(true);
                    duplicate.id='copy';node.parentNode.append(duplicate);
                }''', selector)
                with self.assertRaises(PageCreationReviewRequired):
                    self.create_entry()
                self.page.locator('#copy').evaluate('e=>e.remove()')
        self.assertEqual(self.page.evaluate('createClicks'), 0)

    def test_create_entry_requires_title_list_and_back_control(self):
        self.selection_fixture()
        for selector in ('#selection h2', '#selection [role="list"]', '[aria-label="Back to previous menu"]'):
            with self.subTest(selector=selector):
                element = self.page.locator(selector).first
                element.evaluate('e=>e.setAttribute("aria-hidden","true")')
                with self.assertRaises(PageCreationReviewRequired):
                    self.create_entry()
                element.evaluate('e=>e.removeAttribute("aria-hidden")')
        self.assertEqual(self.page.evaluate('createClicks'), 0)

    def test_create_entry_disabled_button_stops(self):
        self.selection_fixture()
        self.page.locator('#create').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.create_entry()
        self.assertEqual(self.page.evaluate('createClicks'), 0)

    def test_create_entry_delayed_button_waits_without_previous_clicks(self):
        self.selection_fixture()
        self.page.locator('#create').evaluate('e=>{e.hidden=true;setTimeout(()=>e.hidden=false,40)}')
        self.assertEqual(self.create_entry(), 'clicked')
        self.assertEqual(self.page.evaluate('[clicks,profilesClicks,createClicks]'), [1, 1, 1])

    def test_create_entry_rechecks_person_after_waiting_for_button(self):
        self.selection_fixture()
        self.page.locator('#create').evaluate('''e=>{
            e.hidden=true;setTimeout(()=>{
                document.querySelector('#selected').setAttribute('aria-label','Different Person, currently selected');
                e.hidden=false;
            },40);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.create_entry()
        self.assertEqual(self.page.evaluate('createClicks'), 0)

    def test_create_entry_timeout_after_delivery_does_not_repeat(self):
        from playwright.sync_api import Locator
        self.selection_fixture()
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered entry click')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.create_entry()
        with self.assertRaises(PageCreationReviewRequired):
            self.create_entry()
        self.assertEqual(self.page.evaluate('createClicks'), 1)

    def options_fixture(self):
        self.page.set_content('''<div role="dialog" aria-modal="true" aria-labelledby="title">
            <h2 id="title">Create</h2><button id="close">Close</button>
            <h2>Which option is best for you?</h2>
            <label id="public"><span>Public Page</span>
              <span>Grow as a business, creator or organization.</span>
              <input type="radio" aria-checked="false"></label>
            <label id="upgrade"><span>Upgrade your existing profile</span>
              <input type="radio" aria-checked="false"></label>
            <button id="next">Next</button><button id="compare">Compare options</button></div>
            <script>
            window.publicClicks=0;window.upgradeClicks=0;window.otherClicks=0;
            document.querySelector('#public input').onchange=e=>{
                publicClicks++;e.target.setAttribute('aria-checked',String(e.target.checked));
                const other=document.querySelector('#upgrade input');other.checked=false;
                other.setAttribute('aria-checked','false');
            };
            document.querySelector('#upgrade input').onchange=()=>upgradeClicks++;
            for(const id of ['next','close','compare'])document.getElementById(id).onclick=()=>otherClicks++;
            </script>''')

    def select_public(self):
        return select_public_page(self.page, timeout_ms=250)

    def test_public_page_selects_native_radio_and_stops_before_next(self):
        self.options_fixture()
        self.assertEqual(self.select_public(), 'selected')
        self.assertEqual(self.select_public(), 'selected')
        self.assertEqual(self.page.evaluate('[publicClicks,upgradeClicks,otherClicks]'), [1, 0, 0])

    def test_public_page_already_selected_is_only_read(self):
        self.options_fixture()
        self.page.locator('#public input').evaluate('e=>{e.checked=true;e.setAttribute("aria-checked","true")}')
        self.assertEqual(self.select_public(), 'selected')
        self.assertEqual(self.page.evaluate('publicClicks'), 0)

    def test_public_page_does_not_use_position_or_upgrade(self):
        self.options_fixture()
        self.page.evaluate('''() => {
            const upgrade=document.querySelector('#upgrade');
            document.querySelector('[role="dialog"]').prepend(upgrade);
            const radio=upgrade.querySelector('input');radio.checked=true;radio.setAttribute('aria-checked','true');
        }''')
        self.assertEqual(self.select_public(), 'selected')
        self.assertEqual(self.page.evaluate('[publicClicks,upgradeClicks]'), [1, 0])

    def test_public_page_hidden_old_dialog_is_excluded(self):
        self.options_fixture()
        self.page.evaluate('''() => {
            const old=document.querySelector('[role="dialog"]').cloneNode(true);
            old.setAttribute('aria-hidden','true');document.body.append(old);
        }''')
        self.assertEqual(self.select_public(), 'selected')

    def test_public_page_duplicate_modal_or_radio_stops(self):
        self.options_fixture()
        for selector in ('[role="dialog"]', '#public input'):
            with self.subTest(selector=selector):
                self.page.evaluate('''s=>{const node=document.querySelector(s);const copy=node.cloneNode(true);
                    copy.id='copy';node.parentNode.append(copy)}''', selector)
                with self.assertRaises(PageCreationReviewRequired):
                    self.select_public()
                self.page.locator('#copy').evaluate('e=>e.remove()')
        self.assertEqual(self.page.evaluate('publicClicks'), 0)

    def test_public_page_requires_correct_dialog_question_and_description(self):
        self.options_fixture()
        for selector in ('#title', 'h2:not(#title)', '#public span:nth-child(2)'):
            with self.subTest(selector=selector):
                node = self.page.locator(selector)
                text = node.inner_text()
                node.evaluate('e=>e.textContent="Unknown text"')
                with self.assertRaises(PageCreationReviewRequired):
                    self.select_public()
                node.evaluate('(e,s)=>e.textContent=s', text)
        self.assertEqual(self.page.evaluate('publicClicks'), 0)

    def test_public_page_disabled_or_inconsistent_state_stops(self):
        self.options_fixture()
        radio = self.page.locator('#public input')
        radio.evaluate('e=>e.disabled=true')
        with self.assertRaises(PageCreationReviewRequired):
            self.select_public()
        radio.evaluate('e=>{e.disabled=false;e.setAttribute("aria-checked","true")}')
        with self.assertRaises(PageCreationReviewRequired):
            self.select_public()
        self.assertEqual(self.page.evaluate('publicClicks'), 0)

    def test_public_page_two_selected_options_do_not_pass(self):
        self.options_fixture()
        self.page.locator('input').evaluate_all('''nodes=>nodes.forEach(e=>{
            e.checked=true;e.setAttribute('aria-checked','true')})''')
        with self.assertRaises(PageCreationReviewRequired):
            self.select_public()
        self.assertEqual(self.page.evaluate('publicClicks'), 0)

    def test_public_page_delayed_enable_waits_without_fixed_sleep(self):
        self.options_fixture()
        self.page.locator('#public input').evaluate('e=>{e.disabled=true;setTimeout(()=>e.disabled=false,40)}')
        self.assertEqual(self.select_public(), 'selected')
        self.assertEqual(self.page.evaluate('publicClicks'), 1)

    def test_public_page_check_timeout_does_not_replay(self):
        from playwright.sync_api import Locator
        self.options_fixture()
        with patch.object(Locator, 'check', side_effect=PlaywrightTimeoutError('Synthetic timeout')) as check:
            for _ in range(2):
                with self.assertRaises(PageCreationReviewRequired):
                    self.select_public()
            self.assertEqual(check.call_count, 1)

    def test_public_page_delivered_check_can_be_read_after_timeout(self):
        from playwright.sync_api import Locator
        self.options_fixture()
        original = Locator.check

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered selection')

        with patch.object(Locator, 'check', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.select_public()
        self.assertEqual(self.select_public(), 'selected')
        self.assertEqual(self.page.evaluate('publicClicks'), 1)

    def public_next_fixture(self):
        self.options_fixture()
        self.select_public()
        self.page.evaluate('''() => {
            window.nextClicks=0;
            const button=document.querySelector('#next');
            button.onclick=()=>nextClicks++;
        }''')

    def public_next(self):
        return click_public_page_next(self.page, timeout_ms=250)

    def test_public_next_clicks_once_without_reselecting_or_other_actions(self):
        self.public_next_fixture()
        self.assertEqual(self.public_next(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.public_next()
        self.assertEqual(self.page.evaluate('[publicClicks,upgradeClicks,nextClicks,otherClicks]'), [1, 0, 1, 0])

    def test_public_next_ignores_hidden_disabled_copy_and_outside_next(self):
        self.public_next_fixture()
        self.page.evaluate('''() => {
            const hidden=document.querySelector('#next').cloneNode(true);
            hidden.removeAttribute('id');hidden.setAttribute('aria-hidden','true');hidden.disabled=true;
            document.querySelector('[role="dialog"]').prepend(hidden);
            const outside=document.createElement('button');outside.textContent='Next';
            outside.onclick=()=>otherClicks++;document.body.append(outside);
        }''')
        self.assertEqual(self.public_next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks]'), [1, 0])

    def test_public_next_unselected_or_upgrade_selected_is_not_changed(self):
        self.options_fixture()
        self.page.evaluate('''() => {
            window.nextClicks=0;document.querySelector('#next').onclick=()=>nextClicks++;
        }''')
        for upgrade_selected in (False, True):
            with self.subTest(upgrade_selected=upgrade_selected):
                self.page.locator('#upgrade input').evaluate('''(e,value)=>{
                    e.checked=value;e.setAttribute('aria-checked',String(value))}''', upgrade_selected)
                with self.assertRaises(PageCreationReviewRequired):
                    self.public_next()
        self.assertEqual(self.page.evaluate('[publicClicks,upgradeClicks,nextClicks]'), [0, 0, 0])

    def test_public_next_duplicate_or_disabled_button_stops(self):
        self.public_next_fixture()
        self.page.evaluate('''() => {
            const duplicate=document.querySelector('#next').cloneNode(true);duplicate.id='copy';
            document.querySelector('[role="dialog"]').append(duplicate)}''')
        with self.assertRaises(PageCreationReviewRequired):
            self.public_next()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#next').evaluate('e=>e.disabled=true')
        with self.assertRaises(PageCreationReviewRequired):
            self.public_next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_public_next_waits_for_enable_then_checks_selection_again(self):
        self.public_next_fixture()
        self.page.locator('#next').evaluate('''e=>{e.disabled=true;setTimeout(()=>{
            const radio=document.querySelector('#public input');radio.checked=false;
            radio.setAttribute('aria-checked','false');e.disabled=false},40)}''')
        with self.assertRaises(PageCreationReviewRequired):
            self.public_next()
        self.assertEqual(self.page.evaluate('[publicClicks,nextClicks]'), [1, 0])

    def test_public_next_delayed_enable_does_not_reselect(self):
        self.public_next_fixture()
        self.page.locator('#next').evaluate('e=>{e.disabled=true;setTimeout(()=>e.disabled=false,40)}')
        self.assertEqual(self.public_next(), 'clicked')
        self.assertEqual(self.page.evaluate('[publicClicks,nextClicks]'), [1, 1])

    def test_public_next_does_not_require_local_selection_marker(self):
        self.options_fixture()
        self.page.locator('#public input').evaluate('e=>{e.checked=true;e.setAttribute("aria-checked","true")}')
        self.assertEqual(self.public_next(), 'clicked')
        self.assertEqual(self.page.evaluate('publicClicks'), 0)

    def test_public_next_delivered_then_timeout_does_not_repeat(self):
        from playwright.sync_api import Locator
        self.public_next_fixture()
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered Next')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.public_next()
        with self.assertRaises(PageCreationReviewRequired):
            self.public_next()
        self.assertEqual(self.page.evaluate('nextClicks'), 1)

    def intro_fixture(self):
        self.page.set_content('''<div id="intro" aria-hidden="false"><header>
            <button>Back</button><h2>Create new Page</h2><button>Close</button></header>
            <p>Create a Page to engage new customers and fans</p>
            <p>By selecting Get started you agree to the
              <a href="https://www.facebook.com/policies_center/pages_groups_events">Facebook Page Terms</a>.</p>
            <footer><a id="start" role="link" aria-label="Get started" href="/pages/creation/?ref_type=offline">
              <span>Get started</span></a></footer></div>
            <script>
            window.startClicks=0;window.otherClicks=0;
            document.querySelector('#start').onclick=e=>{e.preventDefault();startClicks++};
            document.querySelectorAll('button').forEach(e=>e.onclick=()=>otherClicks++);
            </script>''')

    def get_started(self):
        return click_get_started(self.page, timeout_ms=250)

    def test_get_started_clicks_link_once_and_stops(self):
        self.intro_fixture()
        self.assertEqual(self.get_started(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        self.assertEqual(self.page.evaluate('[startClicks,otherClicks]'), [1, 0])

    def test_get_started_scopes_link_and_ignores_hidden_old_intro(self):
        self.intro_fixture()
        self.page.evaluate('''() => {
            const old=document.querySelector('#intro').cloneNode(true);
            old.setAttribute('aria-hidden','true');document.body.append(old);
            const outside=document.createElement('a');outside.href='/other';outside.textContent='Get started';
            outside.onclick=e=>{e.preventDefault();otherClicks++};document.body.append(outside);
        }''')
        self.assertEqual(self.get_started(), 'clicked')
        self.assertEqual(self.page.evaluate('[startClicks,otherClicks]'), [1, 0])

    def test_get_started_rejects_wrong_target_or_open_mode(self):
        self.intro_fixture()
        link = self.page.locator('#start')
        for href in ('https://example.invalid/pages/creation/', '/other/', 'javascript:void(0)',
                     'https://www.facebook.com@other.invalid/pages/creation/', 'https://['):
            with self.subTest(href=href):
                link.evaluate('(e,url)=>e.setAttribute("href",url)', href)
                with self.assertRaises(PageCreationReviewRequired):
                    self.get_started()
        link.evaluate('e=>{e.href="/pages/creation/";e.target="_blank"}')
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        self.assertEqual(self.page.evaluate('startClicks'), 0)

    def test_get_started_accepts_same_origin_absolute_dynamic_query(self):
        self.intro_fixture()
        self.page.locator('#start').evaluate('e=>e.href="https://facebook.com/pages/creation/?ref_type=another&example=2"')
        self.assertEqual(self.get_started(), 'clicked')

    def test_get_started_requires_intro_text_and_valid_terms(self):
        self.intro_fixture()
        description = self.page.get_by_text('Create a Page to engage new customers and fans', exact=True)
        description.evaluate('e=>e.hidden=true')
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        description.evaluate('e=>e.hidden=false')
        self.page.get_by_role('link', name='Facebook Page Terms').evaluate('e=>e.href="https://example.invalid/terms"')
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        self.assertEqual(self.page.evaluate('startClicks'), 0)

    def test_get_started_duplicate_intro_or_link_and_disabled_link_stop(self):
        self.intro_fixture()
        for selector in ('#intro', '#start'):
            with self.subTest(selector=selector):
                self.page.evaluate('''s=>{const node=document.querySelector(s);const copy=node.cloneNode(true);
                    copy.id='copy';node.parentNode.append(copy)}''', selector)
                with self.assertRaises(PageCreationReviewRequired):
                    self.get_started()
                self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#start').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        self.assertEqual(self.page.evaluate('startClicks'), 0)

    def test_get_started_waits_for_enable_then_rechecks_link(self):
        self.intro_fixture()
        self.page.locator('#start').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>{
                e.removeAttribute('aria-disabled');e.href='https://example.invalid/pages/creation/';
            },40);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        self.assertEqual(self.page.evaluate('startClicks'), 0)

    def test_get_started_delivered_timeout_does_not_replay(self):
        from playwright.sync_api import Locator
        self.intro_fixture()
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered Get started')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.get_started()
        with self.assertRaises(PageCreationReviewRequired):
            self.get_started()
        self.assertEqual(self.page.evaluate('startClicks'), 1)


if __name__ == '__main__':
    unittest.main()
