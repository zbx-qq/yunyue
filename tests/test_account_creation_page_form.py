"""公共主页资料和提交边界：仅虚构HTML、离线浏览器、内存检查点。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeoutError, sync_playwright

from account_creation.page_creation import (
    PageCreationReviewRequired, prepare_page_creation_form, submit_page_creation, _creation_form,
)


class PageCreationFormTests(unittest.TestCase):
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
        self.page.goto('https://www.facebook.com/pages/creation/?ref_type=offline')
        self.page.set_content('''<div role="main" aria-label="Page creation form">
            <h1>Create a Page</h1><div role="form" aria-label="Pages">
              <label>Page name (required)<input id="name" type="text" required></label>
              <div role="presentation" id="category-area">
                <label><span>Category (required)</span><div><span id="selected"></span>
                  <input id="category" type="search" role="combobox"
                  aria-label="Category (required)" aria-expanded="false"></div></label></div>
              <label>Bio (optional)<textarea id="bio"></textarea></label>
            </div><div role="button" aria-label="Create Page" id="submit" tabindex="0"
              aria-disabled="true">Create Page</div></div>
            <main><h2>Desktop Preview</h2><label>Page name (required)<input id="preview"></label>
              <button id="outside">Create Page</button></main>
            <ul role="listbox" aria-label="10 suggested searches" id="suggestions" hidden>
              <li role="option" id="near">Brand Consultant</li><li role="option" id="brand">Brand</li></ul>
            <script>
            window.events=[];window.brandClicks=0;window.nearClicks=0;window.submitClicks=0;window.outsideClicks=0;
            window.removeClicks=0;
            const name=document.querySelector('#name'), category=document.querySelector('#category');
            const list=document.querySelector('#suggestions'), submit=document.querySelector('#submit');
            category.oninput=()=>{
                category.setAttribute('aria-expanded','true');category.setAttribute('aria-controls','suggestions');
                list.hidden=false;
            };
            document.querySelector('#brand').onclick=()=>{
                brandClicks++;document.querySelector('#selected').innerHTML=
                    '<span role="list" aria-label="Selected values"><div role="listitem"><span><div>'+
                    '<div aria-hidden="true"><span>Brand</span></div>'+
                    '<div role="button" tabindex="0" aria-label="Remove  Brand "><svg width="16" height="16" aria-hidden="true"></svg></div>'+
                    '</div></span></div></span>';
                document.querySelector('[aria-label="Remove  Brand "]').onclick=e=>{
                    e.preventDefault();removeClicks++;
                };
                category.value='';category.setAttribute('aria-expanded','false');list.hidden=true;
                submit.setAttribute('aria-disabled',String(!name.value));
            };
            document.querySelector('#near').onclick=()=>nearClicks++;
            submit.onclick=()=>{events.push('click');submitClicks++};
            document.querySelector('#outside').onclick=()=>outsideClicks++;
            </script>''')

    def prepare(self, **kwargs):
        return prepare_page_creation_form(self.page, 'Test Person', status='prepared', timeout_ms=250, **kwargs)

    def checkpoint(self, status):
        self.page.evaluate('(s)=>events.push(s)', status)

    def submit(self, *, status='prepared', checkpoint=None, trace=None):
        return submit_page_creation(self.page, 'Test Person', status=status,
                                    checkpoint=checkpoint or self.checkpoint, timeout_ms=250, trace=trace)

    def new_form_labels(self):
        # 只替换已收到HTML确认的四处；Brand仍用原离线fixture，不代表新版结构已验证。
        self.page.evaluate('''()=>{
            const name=document.querySelector('#name');
            name.closest('label').firstChild.textContent='Page name';name.removeAttribute('required');
            document.querySelector('#category-area label>span').textContent='Search category';
            document.querySelector('#category').setAttribute('aria-label','Search category');
            document.querySelector('#bio').closest('label').remove();
            const submit=document.querySelector('#submit');
            submit.setAttribute('aria-label','Create a Page');submit.textContent='Create a Page';
        }''')

    def test_new_labels_and_absent_bio_are_recognized_without_any_click(self):
        self.new_form_labels()
        _,name,category,bio,_=_creation_form(self.page,250)
        self.assertEqual(name.get_attribute('id'),'name')
        self.assertEqual(category.get_attribute('aria-label'),'Search category')
        self.assertIsNone(bio)
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'),[0,0])

    def test_new_labels_keep_original_brand_checks_and_submit_checkpoint(self):
        self.new_form_labels()
        self.assertEqual(self.prepare(),'ready')
        self.assertEqual(self.submit(),'submitted_needs_review')
        self.assertEqual(self.page.evaluate('events'),['submitting','click'])
        self.assertEqual(self.page.evaluate('[brandClicks,nearClicks,submitClicks,outsideClicks]'),[1,0,1,0])

    def test_old_form_still_requires_bio_field(self):
        self.page.locator('#bio').evaluate('e=>e.closest("label").remove()')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'),[0,0])

    def test_new_form_unknown_textarea_does_not_get_ignored(self):
        self.new_form_labels()
        self.page.get_by_role('form',name='Pages').evaluate('''e=>{
            const label=document.createElement('label');label.textContent='Other content';
            label.append(document.createElement('textarea'));e.append(label);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'),[0,0])

    def test_mixed_old_and_new_submit_buttons_remain_ambiguous(self):
        self.new_form_labels()
        self.prepare()
        self.page.locator('#submit').evaluate('''e=>{
            const copy=e.cloneNode(true);copy.setAttribute('aria-label','Create Page');
            copy.textContent='Create Page';e.after(copy);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'),[])

    def test_new_form_typed_brand_is_still_insufficient_for_submit(self):
        self.new_form_labels()
        self.page.locator('#name').fill('Test Person')
        self.page.locator('#category').fill('Brand')
        self.page.locator('#submit').evaluate('e=>e.setAttribute("aria-disabled","false")')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'),[])

    def new_name_valid_status(self):
        self.page.locator('#name').evaluate('''e=>{
            const status=document.createElement('span');status.textContent='Input Page name is valid.';
            e.closest('label').append(status);e.setAttribute('aria-describedby','offline-valid');
            status.id='offline-valid';
        }''')

    def test_new_name_validation_after_fill_does_not_block_brand_click(self):
        self.new_form_labels()
        self.page.locator('#name').evaluate('''e=>e.oninput=()=>{
            if(!document.getElementById('offline-valid')){
                const status=document.createElement('span');status.id='offline-valid';
                status.textContent='Input Page name is valid.';e.closest('label').append(status);
                e.setAttribute('aria-describedby',status.id);
            }
        }''')
        self.assertEqual(self.prepare(),'ready')
        self.assertEqual(self.submit(),'submitted_needs_review')
        self.assertEqual(self.page.evaluate('[brandClicks,nearClicks,submitClicks]'),[1,0,1])

    def test_new_validated_name_and_typed_brand_echo_resume_exact_selection(self):
        self.new_form_labels()
        self.page.locator('#name').fill('Test Person')
        self.new_name_valid_status()
        self.page.locator('#category').fill('Brand')
        self.page.locator('#category').evaluate('''e=>{
            const echo=document.createElement('span');echo.setAttribute('aria-hidden','true');
            echo.textContent=e.value;e.before(echo);
        }''')
        self.assertEqual(self.prepare(),'ready')
        self.assertEqual(self.prepare(),'ready')
        self.assertEqual(self.page.evaluate('[brandClicks,nearClicks,submitClicks]'),[1,0,0])

    def test_new_unknown_or_invalid_name_validation_still_stops(self):
        self.new_form_labels()
        for text in ('Input Page name is invalid.','Input Other name is valid.',
                     'Input Page name is valid. Extra field'):
            with self.subTest(text=text):
                self.page.locator('#name').evaluate('''(e,text)=>{
                    e.closest('label').querySelectorAll('span').forEach(s=>s.remove());
                    const s=document.createElement('span');s.textContent=text;e.closest('label').append(s);
                }''',text)
                with self.assertRaises(PageCreationReviewRequired):
                    self.prepare()
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'),[0,0])

    def test_new_echo_cannot_hide_other_existing_content(self):
        self.new_form_labels()
        self.page.locator('#category').fill('Brand')
        self.page.locator('#category').evaluate('''e=>{
            const echo=document.createElement('span');echo.setAttribute('aria-hidden','true');
            echo.textContent=e.value;e.before(echo);
            const other=document.createElement('span');other.textContent='Other category';e.after(other);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'),[0,0])

    def test_new_typed_echo_cannot_bypass_corrupt_selected_list(self):
        self.new_form_labels()
        self.page.locator('#category').fill('Brand')
        self.page.locator('#selected').evaluate('''e=>e.innerHTML=
            '<span role="list" aria-label="Selected values"><div role="listitem">'+
            '<span aria-hidden="true">Brand</span></div></span>' ''')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'),[0,0])

    def test_submit_log_identifies_precheck_failure_before_click(self):
        self.prepare()
        self.page.locator('#name').evaluate('e=>e.value="Other Person"')
        events = []
        with self.assertRaises(PageCreationReviewRequired) as raised:
            self.submit(trace=events.append)
        self.assertEqual(events, ['precheck_started', 'precheck_failed'])
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_precheck')
        self.assertEqual(self.page.evaluate('submitClicks'), 0)

    def test_submit_log_separates_final_recheck_after_checkpoint(self):
        self.prepare()
        events = []
        def checkpoint(status):
            self.checkpoint(status)
            self.page.locator('#name').evaluate('e=>e.value="Other Person"')
        with self.assertRaises(PageCreationReviewRequired) as raised:
            self.submit(checkpoint=checkpoint, trace=events.append)
        self.assertEqual(events, ['precheck_started','precheck_passed','checkpoint_started',
                                  'checkpoint_saved','recheck_started','recheck_failed'])
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_recheck')
        self.assertEqual(self.page.evaluate('submitClicks'), 0)

    def test_submit_log_checkpoint_failure_never_calls_click(self):
        self.prepare()
        events = []
        def checkpoint(status):
            raise OSError('fixture-private-secret')
        with self.assertRaises(PageCreationReviewRequired) as raised:
            self.submit(checkpoint=checkpoint, trace=events.append)
        self.assertEqual(events, ['precheck_started','precheck_passed','checkpoint_started','checkpoint_failed'])
        self.assertEqual(raised.exception.diagnostic.reason, 'page_submit_checkpoint')
        self.assertNotIn('fixture-private', str(raised.exception))
        self.assertEqual(self.page.evaluate('submitClicks'), 0)

    def test_fill_exact_brand_option_and_readback_without_submit(self):
        self.assertEqual(self.prepare(), 'ready')
        self.assertEqual(self.page.locator('#name').input_value(), 'Test Person')
        self.assertEqual(self.page.locator('#preview').input_value(), '')
        self.assertEqual(self.page.evaluate('[brandClicks,nearClicks,submitClicks,outsideClicks]'), [1, 0, 0, 0])

    def test_ready_form_is_not_refilled_or_reselected(self):
        self.prepare()
        self.assertEqual(self.prepare(), 'ready')
        self.assertEqual(self.page.evaluate('brandClicks'), 1)

    def test_name_validation_added_after_fill_allows_brand_and_submit_rechecks(self):
        self.page.locator('#name').evaluate('''e=>e.oninput=()=>{
            const status=document.createElement('span');
            status.textContent='Input Page name (required) is valid.';
            e.closest('label').append(status);
        }''')
        self.assertEqual(self.prepare(), 'ready')
        self.assertEqual(self.page.evaluate('[brandClicks,nearClicks,submitClicks,outsideClicks]'), [1, 0, 0, 0])
        self.assertEqual(self.page.locator('#preview').input_value(), '')
        self.assertEqual(self.submit(), 'submitted_needs_review')
        self.assertEqual(self.page.evaluate('events'), ['submitting', 'click'])

    def test_existing_valid_name_and_typed_brand_resume_without_refilling_name(self):
        self.page.locator('#name').evaluate('''e=>{
            e.value='Test Person'; window.nameInputs=0;e.oninput=()=>nameInputs++;
            const status=document.createElement('span');
            status.textContent='Input Page name (required) is valid.';
            e.closest('label').append(status);
        }''')
        self.page.locator('#category').fill('Brand')
        self.assertEqual(self.prepare(), 'ready')
        self.assertEqual(self.page.evaluate('[nameInputs,brandClicks,nearClicks,submitClicks]'), [0, 1, 0, 0])

    def test_unknown_name_validation_text_is_rejected_before_filling(self):
        for text in ('Input Page name (required) is invalid.',
                     'Input Other name (required) is valid.',
                     'Input Page name (required) is valid. Extra field'):
            with self.subTest(text=text):
                self.page.locator('#name').evaluate('''(e,text)=>{
                    e.closest('label').querySelector('span')?.remove();
                    const status=document.createElement('span'); status.textContent=text;
                    e.closest('label').append(status);
                }''', text)
                with self.assertRaises(PageCreationReviewRequired):
                    self.prepare()
        self.assertEqual(self.page.locator('#name').input_value(), '')
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'), [0, 0])

    def test_plain_and_validated_duplicate_name_fields_are_ambiguous(self):
        self.page.locator('#name').evaluate('''e=>{
            const copy=e.closest('label').cloneNode(true);
            copy.querySelector('input').id='duplicate-name';
            const status=document.createElement('span');
            status.textContent='Input Page name (required) is valid.';
            copy.append(status);e.closest('label').after(copy);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.locator('#name').input_value(), '')
        self.assertEqual(self.page.locator('#duplicate-name').input_value(), '')
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'), [0, 0])

    def test_changed_name_label_before_submit_never_saves_checkpoint_or_clicks(self):
        self.prepare()
        self.page.locator('#name').evaluate('''e=>{
            const status=document.createElement('span');status.textContent='Unknown validation';
            e.closest('label').append(status);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])
        self.assertEqual(self.page.evaluate('submitClicks'), 0)

    def test_submit_checkpoint_precedes_click_and_no_double_submit(self):
        self.prepare()
        self.assertEqual(self.submit(), 'submitted_needs_review')
        self.assertEqual(self.page.evaluate('events'), ['submitting', 'click'])
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('submitClicks'), 1)

    def test_nonprepared_status_blocks_fill_and_submit_after_restart(self):
        for status in ('submitting', 'submitted_needs_review', 'created', None, 'unknown'):
            with self.subTest(status=status):
                with self.assertRaises(PageCreationReviewRequired):
                    prepare_page_creation_form(self.page, 'Test Person', status=status, timeout_ms=250)
                with self.assertRaises(PageCreationReviewRequired):
                    self.submit(status=status)
        self.assertEqual(self.page.locator('#name').input_value(), '')
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'), [0, 0])

    def test_missing_checkpoint_cannot_submit(self):
        self.prepare()
        with self.assertRaises(PageCreationReviewRequired):
            submit_page_creation(self.page, 'Test Person', status='prepared', checkpoint=None, timeout_ms=250)
        self.assertEqual(self.page.evaluate('submitClicks'), 0)

    def test_checkpoint_failure_prevents_click_and_replay(self):
        self.prepare()

        def fail(_):
            raise OSError('Synthetic checkpoint failure')

        with self.assertRaises(PageCreationReviewRequired):
            self.submit(checkpoint=fail)
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('submitClicks'), 0)

    def test_delivered_submit_timeout_does_not_replay(self):
        self.prepare()
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered creation')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.submit()
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('events'), ['submitting', 'click'])

    def test_other_name_or_nonempty_bio_is_not_overwritten(self):
        for selector, value in (('#name', 'Other Person'), ('#bio', 'Existing bio')):
            with self.subTest(selector=selector):
                self.page.locator(selector).fill(value)
                with self.assertRaises(PageCreationReviewRequired):
                    self.prepare()
                self.assertEqual(self.page.locator(selector).input_value(), value)
                self.page.locator(selector).fill('')
        self.assertEqual(self.page.evaluate('brandClicks'), 0)

    def test_typed_brand_alone_never_permits_submit(self):
        self.page.locator('#name').fill('Test Person')
        self.page.locator('#category').fill('Brand')
        self.page.locator('#submit').evaluate('e=>e.setAttribute("aria-disabled","false")')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])

    def test_missing_or_duplicate_exact_option_is_not_guessed(self):
        for expression in (
                "document.querySelector('#brand').textContent='Branding'",
                "document.querySelector('#brand').after(document.querySelector('#brand').cloneNode(true))"):
            with self.subTest(expression=expression):
                context = self.page.context
                # 新建离线页面复用当前虚构模板，避免上次失败留下选项状态。
                other = context.new_page()
                self.addCleanup(other.close)
                other.goto('https://www.facebook.com/pages/creation/')
                other.set_content(self.page.content())
                other.evaluate('() => {' + expression + '}')
                with self.assertRaises(PageCreationReviewRequired):
                    prepare_page_creation_form(other, 'Test Person', status='prepared', timeout_ms=250)
                self.assertEqual(other.evaluate('submitClicks'), 0)

    def test_option_click_without_selected_chip_stops(self):
        self.page.locator('#brand').evaluate('''e=>e.onclick=()=>{
            brandClicks++;document.querySelector('#category').value='';
            document.querySelector('#category').setAttribute('aria-expanded','false');
            document.querySelector('#suggestions').hidden=true;
            document.querySelector('#submit').setAttribute('aria-disabled','false');
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('[brandClicks,submitClicks]'), [1, 0])

    def test_wrong_dropdown_association_is_not_clicked(self):
        self.page.locator('#category').evaluate('''e=>{
            const original=e.oninput;e.oninput=()=>{original();e.setAttribute('aria-controls','other-list')};
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('brandClicks'), 0)

    def test_hidden_option_copy_is_ignored(self):
        self.page.locator('#brand').evaluate('''e=>{
            const old=e.cloneNode(true);old.setAttribute('aria-hidden','true');e.after(old);
        }''')
        self.assertEqual(self.prepare(), 'ready')

    def test_other_selected_category_is_not_overwritten(self):
        self.page.locator('#selected').evaluate('e=>e.textContent="Other category"')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.evaluate('brandClicks'), 0)

    def test_extra_selected_category_does_not_pass(self):
        self.prepare()
        self.page.get_by_role('list', name='Selected values').evaluate('''e=>{
            const other=document.createElement('div');other.setAttribute('role','listitem');
            other.textContent='Other category';e.append(other);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])

    def test_invalid_fields_or_duplicate_submit_button_stops(self):
        self.prepare()
        self.page.locator('#name').evaluate('e=>e.setAttribute("aria-invalid","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.page.locator('#name').evaluate('e=>e.removeAttribute("aria-invalid")')
        self.page.locator('#submit').evaluate('e=>e.after(e.cloneNode(true))')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])

    def test_data_change_during_button_wait_stops_before_checkpoint(self):
        self.prepare()
        self.page.locator('#submit').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>{
                document.querySelector('#name').value='Other Person';e.setAttribute('aria-disabled','false');
            },40);
        }''')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])

    def test_checkpoint_then_data_change_does_not_click(self):
        self.prepare()

        def checkpoint(status):
            self.checkpoint(status)
            self.page.locator('#name').fill('Other Person')

        with self.assertRaises(PageCreationReviewRequired):
            self.submit(checkpoint=checkpoint)
        self.assertEqual(self.page.evaluate('events'), ['submitting'])

    def test_wrong_creation_path_does_not_fill(self):
        self.page.evaluate('history.replaceState({},"","/settings")')
        with self.assertRaises(PageCreationReviewRequired):
            self.prepare()
        self.assertEqual(self.page.locator('#name').input_value(), '')

    def test_actual_selected_values_shape_accepts_visual_aria_hidden_brand(self):
        self.prepare()
        self.assertEqual(self.page.locator('#selected [aria-hidden="true"] span').inner_text(), 'Brand')
        self.assertEqual(self.prepare(), 'ready')
        self.assertEqual(self.page.evaluate('[brandClicks,removeClicks,submitClicks]'), [1, 0, 0])

    def test_plain_brand_text_without_selected_values_does_not_pass(self):
        self.prepare()
        self.page.locator('#selected').evaluate('e=>e.textContent="Brand"')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])

    def test_selected_values_requires_exact_remove_brand_identity(self):
        self.prepare()
        remove = self.page.get_by_role('button', name='Remove Brand', exact=True)
        remove.evaluate('e=>e.setAttribute("aria-label","Remove Branding")')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('[removeClicks,submitClicks]'), [0, 0])

    def test_duplicate_selected_item_or_remove_control_stops(self):
        self.prepare()
        for selector in ('#selected [role="listitem"]', '#selected [role="button"]'):
            with self.subTest(selector=selector):
                self.page.evaluate('''s=>{const node=document.querySelector(s);const copy=node.cloneNode(true);
                    copy.id='copy';node.parentNode.append(copy)}''', selector)
                with self.assertRaises(PageCreationReviewRequired):
                    self.submit()
                self.page.locator('#copy').evaluate('e=>e.remove()')
        self.assertEqual(self.page.evaluate('events'), [])

    def test_hidden_selected_list_or_hidden_remove_control_does_not_pass(self):
        self.prepare()
        for selector in ('#selected [role="list"]', '#selected [role="button"]'):
            with self.subTest(selector=selector):
                self.page.locator(selector).evaluate('e=>e.setAttribute("aria-hidden","true")')
                with self.assertRaises(PageCreationReviewRequired):
                    self.submit()
                self.page.locator(selector).evaluate('e=>e.removeAttribute("aria-hidden")')
        self.assertEqual(self.page.evaluate('events'), [])

    def test_brand_display_text_must_be_css_visible_inside_selected_item(self):
        self.prepare()
        self.page.locator('#selected [aria-hidden="true"] span').evaluate('e=>e.hidden=true')
        with self.assertRaises(PageCreationReviewRequired):
            self.submit()
        self.assertEqual(self.page.evaluate('events'), [])

    def test_status_announcements_outside_selected_item_do_not_change_category(self):
        self.prepare()
        self.page.locator('#category-area').evaluate('''e=>{
            const status=document.createElement('div');status.setAttribute('role','status');
            status.textContent='Brand added';e.prepend(status);
            const valid=document.createElement('span');valid.textContent='Input Category (required) is valid.';
            e.append(valid);
        }''')
        self.assertEqual(self.prepare(), 'ready')
        self.assertEqual(self.page.evaluate('[brandClicks,removeClicks,submitClicks]'), [1, 0, 0])


if __name__ == '__main__':
    unittest.main()
