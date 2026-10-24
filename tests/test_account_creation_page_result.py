"""最终主页身份核查：全部网络拦截、虚构姓名和ID，不连接用户浏览器。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeoutError, sync_playwright

from account_creation.page_result import PageCreationReviewRequired, verify_created_page


PAGE_ID = '700000000000001'
OTHER_ID = '700000000000002'


class PageResultTests(unittest.TestCase):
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
        context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body='Offline'))
        self.page = context.new_page()
        self.page.goto('https://www.facebook.com/profile.php?id=' + PAGE_ID)
        self.page.set_content('''
          <div role="button" aria-label="Your profile" aria-haspopup="dialog" aria-expanded="false"
               id="avatar" tabindex="0">Avatar</div>
          <div role="dialog" aria-label="Your profile" id="menu" style="display:none">
            <a role="link" href="/me/" id="identity">Sample Person</a>
            <button aria-label="Switch to Sample Person" id="switch">Sample Person</button>
            <button id="profiles">See all profiles</button><button id="logout">Log out</button>
          </div>
          <div role="navigation" aria-label="Page navigation" id="nav">
            <h1>Manage Page</h1><h2 id="nav-name">Sample Person</h2>
            <a role="link" id="ad" href="/PAGE_ID/ad_center/?ref=offline">Ad Center</a>
          </div>
          <div role="main" aria-label="Page profile content" id="content"><div role="main">
            <div id="header">
              <div><button aria-label="Profile picture actions" id="picture">Picture</button></div>
              <div role="button" id="name">Sample Person</div>
              <a role="link" aria-label="Edit profile" id="edit" href="/profile.php?id=PAGE_ID&amp;sk=about">Edit</a>
            </div>
            <div role="tablist" id="tabs">
              <a role="tab" aria-selected="true" id="all" href="/profile.php?id=PAGE_ID">All</a>
              <a role="tab" aria-selected="false" id="about"
                 href="https://www.facebook.com/profile.php?id=PAGE_ID&amp;sk=about">About</a>
              <a role="tab" aria-selected="false" id="photos" href="/profile.php?id=PAGE_ID&amp;sk=photos">Photos</a>
              <div role="tab" aria-label="More profile sections" aria-selected="false">More</div>
            </div>
            <div><h2>Finish setting up your Page</h2><span>Not started</span><span>Add a bio</span></div>
          </div></div>
          <a href="/profile.php?id=OTHER_ID" id="outside">Sample Person</a>
          <script>
          window.avatarClicks=0;window.otherClicks=0;
          document.getElementById('avatar').onclick=()=>{
            avatarClicks++;document.getElementById('avatar').setAttribute('aria-expanded','true');
            document.getElementById('menu').style.display='block';
          };
          for(const id of ['identity','switch','profiles','logout','picture','name','edit','all','about','photos','ad','outside'])
            document.getElementById(id).onclick=e=>{e.preventDefault();otherClicks++};
          </script>'''.replace('PAGE_ID', PAGE_ID).replace('OTHER_ID', OTHER_ID))

    def verify(self, name='Sample Person', **kwargs):
        return verify_created_page(self.page, name, timeout_ms=220, **kwargs)

    def expand(self):
        self.page.locator('#avatar').evaluate('''e=>{
            e.setAttribute('aria-expanded','true');document.getElementById('menu').style.display='block';
        }''')

    def use_button_edit_and_posts(self):
        self.page.locator('#edit').evaluate('''e=>{
            const b=document.createElement('div');b.id=e.id;b.setAttribute('role','button');
            b.setAttribute('aria-label','Edit profile');b.textContent='Edit';b.onclick=()=>otherClicks++;
            e.replaceWith(b);
        }''')
        self.page.locator('#name').evaluate('''e=>{
            const h=document.createElement('h1');h.id=e.id;h.textContent=e.textContent;e.replaceWith(h);
        }''')
        self.page.locator('#all').evaluate('e=>e.textContent="Posts"')

    def test_button_edit_heading_name_and_posts_are_verified_without_edit_click(self):
        self.use_button_edit_and_posts()
        self.assertEqual(self.verify(expected_page_id=PAGE_ID)['page_id'], PAGE_ID)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [1, 0])

    def test_new_account_menu_numeric_link_verifies_original_page_id(self):
        self.page.locator('#avatar').evaluate('e=>e.setAttribute("aria-label","Account, your profile")')
        self.page.locator('#menu').evaluate('e=>e.setAttribute("aria-label","Account")')
        self.page.locator('#identity').evaluate('(e,id)=>e.href="/profile.php?id="+id',PAGE_ID)
        self.assertEqual(self.verify(expected_page_id=PAGE_ID)['page_id'],PAGE_ID)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'),[1,0])

    def test_new_numeric_menu_link_cannot_substitute_other_page_id(self):
        self.page.locator('#identity').evaluate('(e,id)=>e.href="/profile.php?id="+id',OTHER_ID)
        with self.assertRaises(PageCreationReviewRequired):self.verify(expected_page_id=PAGE_ID)

    def test_posts_with_original_edit_link_is_supported_read_only(self):
        self.page.locator('#all').evaluate('e=>e.textContent="Posts"')
        self.expand()
        with patch.object(Locator, 'click', side_effect=AssertionError('Read only')):
            self.assertEqual(self.verify()['page_id'], PAGE_ID)

    def test_button_edit_and_all_are_also_supported(self):
        self.use_button_edit_and_posts()
        self.page.locator('#all').evaluate('e=>e.textContent="All"')
        self.assertEqual(self.verify()['page_id'], PAGE_ID)

    def test_button_variant_still_rejects_each_conflicting_id(self):
        self.use_button_edit_and_posts()
        for selector in ('#all', '#about', '#photos', '#ad'):
            with self.subTest(selector=selector):
                node = self.page.locator(selector)
                old = node.get_attribute('href')
                node.evaluate('(e,h)=>e.setAttribute("href",h)', old.replace(PAGE_ID, OTHER_ID))
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
                node.evaluate('(e,h)=>e.setAttribute("href",h)', old)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_button_variant_wrong_heading_or_outside_edit_is_rejected(self):
        self.use_button_edit_and_posts()
        self.page.locator('#name').evaluate('e=>e.textContent="Other Person"')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.page.locator('#name').evaluate('e=>e.textContent="Sample Person"')
        self.page.locator('#edit').evaluate('e=>document.getElementById("content").append(e)')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_simultaneous_all_and_posts_or_edit_variants_are_ambiguous(self):
        self.use_button_edit_and_posts()
        self.page.locator('#all').evaluate('e=>{const c=e.cloneNode(true);c.id="copy";c.textContent="All";e.after(c)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#edit').evaluate('''e=>{
            const c=document.createElement('a');c.setAttribute('aria-label','Edit profile');
            c.href='/profile.php?id=700000000000001&sk=about';c.textContent='Edit';e.after(c);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_posts_must_be_selected_root_link(self):
        self.use_button_edit_and_posts()
        self.page.locator('#all').evaluate('e=>e.setAttribute("aria-selected","false")')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.page.locator('#all').evaluate('e=>{e.setAttribute("aria-selected","true");e.href+="&sk=posts"}')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_verified_actual_id_name_url_without_business_actions(self):
        result = self.verify()
        self.assertEqual(result, {'page_creation_status': 'verified', 'page_name': 'Sample Person',
                                  'page_id': PAGE_ID, 'page_url': 'https://www.facebook.com/profile.php?id=' + PAGE_ID})
        self.assertNotIn('outcome', result)
        self.assertNotIn('completed_on', result)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [1, 0])
        self.assertEqual(self.verify(expected_page_id=PAGE_ID), result)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [1, 0])

    def test_existing_expanded_menu_is_entirely_read_only(self):
        self.expand()
        with patch.object(Locator, 'click', side_effect=AssertionError('Read only')):
            self.assertEqual(self.verify()['page_id'], PAGE_ID)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_wrong_names_in_header_sidebar_or_menu_stop(self):
        for selector in ('#name', '#nav-name', '#identity'):
            with self.subTest(selector=selector):
                self.page.locator(selector).evaluate('e=>e.textContent="Other Person"')
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
                self.page.locator(selector).evaluate('e=>e.textContent="Sample Person"')
        self.assertEqual(self.page.evaluate('otherClicks'), 0)

    def test_header_name_cannot_be_replaced_with_outside_same_name(self):
        self.page.locator('#name').evaluate('e=>e.remove()')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_personal_profile_without_manage_page_evidence_stops(self):
        self.page.locator('#nav h1').evaluate('e=>e.textContent="Profile"')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('avatarClicks'), 0)

    def test_expected_page_id_must_match_original_record(self):
        with self.assertRaises(PageCreationReviewRequired):
            self.verify(expected_page_id=OTHER_ID)
        for value in ('', '0', '-1', 'not-an-id', '001', 123):
            with self.subTest(value=value):
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify(expected_page_id=value)
        self.assertEqual(self.page.evaluate('avatarClicks'), 0)

    def test_each_link_must_agree_with_current_id(self):
        for selector in ('#edit', '#all', '#about', '#photos', '#ad'):
            with self.subTest(selector=selector):
                node = self.page.locator(selector)
                old = node.get_attribute('href')
                node.evaluate('(e,h)=>e.setAttribute("href",h)', old.replace(PAGE_ID, OTHER_ID))
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
                node.evaluate('(e,h)=>e.setAttribute("href",h)', old)
        self.assertEqual(self.page.evaluate('avatarClicks'), 0)

    def test_duplicate_blank_non_numeric_ids_or_wrong_origin_are_rejected(self):
        for href in ('/profile.php?id=' + PAGE_ID + '&id=' + PAGE_ID + '&sk=about',
                     '/profile.php?id=&sk=about', '/profile.php?id=abc&sk=about',
                     '/profile.php?id=0&sk=about', '/profile.php?id=001&sk=about',
                     'https://example.invalid/profile.php?id=' + PAGE_ID + '&sk=about',
                     'https://www.facebook.com@evil.invalid/profile.php?id=' + PAGE_ID,
                     'javascript:void(0)', '/profile.php?id=' + PAGE_ID + '&sk=about#other'):
            with self.subTest(href=href):
                self.page.locator('#edit').evaluate('(e,h)=>e.setAttribute("href",h)', href)
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
        self.assertEqual(self.page.evaluate('avatarClicks'), 0)

    def test_wrong_tab_or_edit_section_stops(self):
        self.page.locator('#all').evaluate('e=>e.setAttribute("aria-selected","false")')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.page.locator('#all').evaluate('e=>e.setAttribute("aria-selected","true")')
        for selector in ('#all', '#about', '#edit'):
            node = self.page.locator(selector)
            old = node.get_attribute('href')
            node.evaluate('(e,h)=>e.setAttribute("href",h)', '/profile.php?id=' + PAGE_ID + '&sk=photos')
            with self.assertRaises(PageCreationReviewRequired):
                self.verify()
            node.evaluate('(e,h)=>e.setAttribute("href",h)', old)

    def test_active_creation_wizard_prevents_final_success(self):
        self.page.locator('body').evaluate('''e=>{
          const d=document.createElement('div');d.setAttribute('role','main');
          d.setAttribute('aria-label','Page creation form');d.textContent='Step 5 of 5';e.append(d);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('avatarClicks'), 0)

    def test_hidden_stale_surfaces_and_menu_are_ignored(self):
        self.page.evaluate('''()=>{
          for(const id of ['content','nav','menu']){
            const c=document.getElementById(id).cloneNode(true);c.setAttribute('aria-hidden','true');
            c.style.display='block';document.body.append(c);
          }
        }''')
        self.assertEqual(self.verify()['page_id'], PAGE_ID)

    def test_duplicate_active_content_sidebar_or_tabs_stop(self):
        for selector in ('#content', '#nav', '#all'):
            with self.subTest(selector=selector):
                node = self.page.locator(selector)
                node.evaluate('e=>{const c=e.cloneNode(true);c.id="copy";e.after(c)}')
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
                self.page.locator('#copy').evaluate('e=>e.remove()')

    def test_duplicate_active_menu_or_identity_stops(self):
        self.expand()
        for selector in ('#menu', '#identity'):
            with self.subTest(selector=selector):
                node = self.page.locator(selector)
                node.evaluate('e=>{const c=e.cloneNode(true);c.id="copy";e.after(c)}')
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
                self.page.locator('#copy').evaluate('e=>e.remove()')
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_menu_identity_must_be_me_link_not_matching_plain_text(self):
        self.page.locator('#identity').evaluate('e=>e.setAttribute("href","/profile.php?id=' + OTHER_ID + '")')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('otherClicks'), 0)

    def test_disabled_avatar_stops_before_click(self):
        self.page.locator('#avatar').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_delivered_avatar_timeout_allows_read_only_reconciliation(self):
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered result avatar')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.verify()
        self.assertEqual(self.verify()['page_id'], PAGE_ID)
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [1, 0])

    def test_unconfirmed_avatar_is_not_clicked_again(self):
        self.page.locator('#avatar').evaluate('e=>e.onclick=()=>avatarClicks++')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [1, 0])

    def test_identity_change_while_opening_menu_stops(self):
        self.page.locator('#avatar').evaluate('''e=>{
            const original=e.onclick;e.onclick=()=>{original();
              document.getElementById('ad').setAttribute('href','/700000000000002/ad_center/');};
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [1, 0])

    def test_wrong_origin_or_non_profile_address_stops(self):
        html = self.page.content()
        for url in ('https://example.invalid/', 'https://www.facebook.com/',
                    'https://www.facebook.com/pages/creation/',
                    'https://www.facebook.com/profile.php?id=' + OTHER_ID):
            with self.subTest(url=url):
                self.page.goto(url)
                self.page.set_content(html)
                with self.assertRaises(PageCreationReviewRequired):
                    self.verify()
                self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])

    def test_names_with_regex_characters_are_matched_literally(self):
        for selector in ('#name', '#nav-name', '#identity'):
            self.page.locator(selector).evaluate('e=>e.textContent="Sample (Person)+"')
        self.assertEqual(self.verify('  Sample   (Person)+  ')['page_name'], 'Sample (Person)+')

    def test_expanding_header_scope_to_entire_main_is_rejected(self):
        self.page.locator('#edit').evaluate('e=>document.getElementById("content").append(e)')
        with self.assertRaises(PageCreationReviewRequired):
            self.verify()
        self.assertEqual(self.page.evaluate('[avatarClicks,otherClicks]'), [0, 0])


if __name__ == '__main__':
    unittest.main()
