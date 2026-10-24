"""主页已创建后的设置向导，仅用虚构页面及完全离线浏览器。"""
import unittest
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeoutError, sync_playwright

from account_creation.page_creation import (
    PageCreationReviewRequired, click_audience_setup_next, click_contact_setup_next,
    click_customize_setup_next, click_notification_setup_done, click_whatsapp_setup_skip,
)


class PageContactSetupTests(unittest.TestCase):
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
          <span id="step">Step 1 of 5</span><h1>Finish setting up your Page</h1>
          <span id="success">Success! You've created <span id="identity">Test Person</span>. Now add more details to help people connect with you.</span>
          <div role="form" aria-label="Pages"><div role="heading">Contact</div>
            <label>Website<input id="website" type="text"></label>
            <button id="country" aria-label="Country code, US+1">Country code</button>
            <label>Phone number<input id="phone" type="text"></label>
            <label>Email<input id="email" type="text"></label>
            <div role="heading">Location</div><label>Address<input id="address" type="text"></label>
            <label>City/town<input role="combobox" aria-label="City/town" id="city" type="search"></label>
            <label>ZIP code<input id="zip" type="text"></label><div role="heading">Hours</div>
            <input type="radio" name="hours" aria-label="No hours available" aria-checked="false">
            <input type="radio" name="hours" aria-label="Always open" aria-checked="false">
            <input type="radio" name="hours" aria-label="Open at selected hours" aria-checked="false">
          </div><button id="previous">Previous</button><div role="button" tabindex="0" aria-label="Next" id="next">Next</div>
        </div><main>Preview <button id="outside">Next</button></main>
        <script>
        window.nextClicks=0;window.otherClicks=0;window.writes=0;
        document.querySelector('#next').onclick=()=>nextClicks++;
        for(const id of ['country','previous','outside'])document.getElementById(id).onclick=()=>otherClicks++;
        document.querySelectorAll('input').forEach(e=>{
            e.oninput=()=>writes++;e.onchange=()=>writes++;
        });
        </script>''')

    def next(self):
        return click_contact_setup_next(self.page, 'Test Person', timeout_ms=250)

    def test_skips_empty_details_and_clicks_only_local_next_once(self):
        self.assertEqual(self.next(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,writes]'), [1, 0, 0])

    def test_wrong_step_or_page_name_or_missing_success_stops(self):
        for selector, value in (('#step', 'Step 2 of 5'), ('#identity', 'Other Person'), ('#success', 'Please create a Page')):
            with self.subTest(selector=selector):
                node = self.page.locator(selector)
                before = node.inner_html()
                node.evaluate('(e,s)=>e.textContent=s', value)
                with self.assertRaises(PageCreationReviewRequired):
                    self.next()
                node.evaluate('(e,s)=>e.innerHTML=s', before)
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_existing_optional_fields_are_preserved_without_blocking_next(self):
        for selector in ('#website', '#phone', '#email', '#address', '#city', '#zip'):
            self.page.locator(selector).evaluate('e=>e.value="Offline existing value"')
        self.assertEqual(self.next(), 'clicked')
        for selector in ('#website', '#phone', '#email', '#address', '#city', '#zip'):
            self.assertEqual(self.page.locator(selector).input_value(), 'Offline existing value')
        self.assertEqual(self.page.evaluate('[nextClicks,writes]'), [1, 0])

    def test_existing_hours_default_is_preserved_without_selection(self):
        self.page.get_by_role('radio', name='No hours available', exact=True).evaluate('''e=>{
            e.checked=true;e.setAttribute('aria-checked','true');
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertTrue(self.page.get_by_role('radio', name='No hours available', exact=True).is_checked())
        self.assertEqual(self.page.evaluate('[writes,otherClicks]'), [0, 0])

    def test_hidden_old_main_and_hidden_next_are_ignored(self):
        self.page.evaluate('''() => {
            const old=document.querySelector('[aria-label="Page creation form"]').cloneNode(true);
            old.setAttribute('aria-hidden','true');document.body.append(old);
            const next=document.querySelector('#next').cloneNode(true);next.removeAttribute('id');
            next.setAttribute('aria-hidden','true');document.querySelector('#next').before(next);
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('nextClicks'), 1)

    def test_duplicate_next_or_disabled_next_stops(self):
        self.page.locator('#next').evaluate('''e=>{const copy=e.cloneNode(true);copy.id='copy';e.after(copy)}''')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#next').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_delayed_next_enable_does_not_touch_fields(self):
        self.page.locator('#next').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>e.removeAttribute('aria-disabled'),40);
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,writes]'), [1, 0])

    def test_hours_description_or_missing_optional_fields_does_not_block_next(self):
        self.page.get_by_role('heading', name='Hours', exact=True).evaluate('''e=>{
            const hint=document.createElement('span');hint.textContent=' Let people know your hours';e.append(hint);
        }''')
        with patch.object(Locator, 'input_value', side_effect=AssertionError('Do not inspect optional fields')), \
                patch.object(Locator, 'is_checked', side_effect=AssertionError('Do not inspect hours')):
            self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,writes,otherClicks]'), [1, 0, 0])

    def test_missing_optional_details_form_still_uses_step_and_unique_next(self):
        self.page.get_by_role('form', name='Pages', exact=True).evaluate('e=>e.remove()')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('nextClicks'), 1)

    def test_waiting_autofilled_contact_is_left_unchanged(self):
        self.page.locator('#next').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>{
                document.querySelector('#email').value='offline@example.invalid';
                e.removeAttribute('aria-disabled');
            },40);
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.locator('#email').input_value(), 'offline@example.invalid')
        self.assertEqual(self.page.evaluate('nextClicks'), 1)

    def test_delivered_next_timeout_is_not_replayed(self):
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered setup Next')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.next()
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 1)

    def test_wrong_origin_stops(self):
        self.page.goto('https://example.invalid/')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()


    def add_created_toast(self, *, close_delay=0, stays=False, hidden=False):
        self.page.evaluate("""({delay,stays,hidden})=>{
            window.toastCloses=0;window.order=[];
            const toast=document.createElement('div');toast.id='created-toast';toast.setAttribute('role','alert');
            toast.style.cssText='position:fixed;left:0;bottom:0;width:360px;height:110px;z-index:9999;background:#222;color:white';
            if(hidden)toast.style.display='none';
            toast.innerHTML='<span>Test Person was created. Now you can add images or go to your Page to add more details.</span><button id="toast-close" aria-label="Close">×</button>';
            document.body.append(toast);
            document.querySelector('#next').style.cssText='position:fixed;left:20px;bottom:20px';
            document.querySelector('#next').onclick=()=>{order.push('next');nextClicks++;};
            document.querySelector('#toast-close').onclick=()=>{
                toastCloses++;order.push('close');
                if(!stays)setTimeout(()=>{toast.remove();order.push('hidden');},delay);
            };
        }""", {'delay':close_delay,'stays':stays,'hidden':hidden})

    def test_created_toast_disappears_before_next(self):
        self.add_created_toast(close_delay=40)
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks,otherClicks,writes]'), [1,1,0,0])
        self.assertEqual(self.page.evaluate('order'), ['close','hidden','next'])

    def test_hidden_created_toast_is_not_clicked(self):
        self.add_created_toast(hidden=True)
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks]'), [0,1])

    def test_created_toast_stays_visible_stops_without_repeating_close(self):
        self.add_created_toast(stays=True)
        for _ in range(2):
            with self.assertRaisesRegex(PageCreationReviewRequired, '提示条未能关闭或未确认消失') as raised:
                self.next()
            self.assertEqual(raised.exception.diagnostic.stage, 'page_created_toast')
            self.assertEqual(raised.exception.diagnostic.reason, 'ui_obscured')
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks]'), [1,0])

    def test_created_toast_cannot_use_unrelated_page_close(self):
        self.add_created_toast()
        self.page.locator('#toast-close').evaluate('e=>e.remove()')
        self.page.locator('body').evaluate("e=>{const b=document.createElement('button');b.textContent='Close';b.onclick=()=>otherClicks++;e.append(b);}")
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks,otherClicks]'), [0,0,0])

    def test_duplicate_created_toasts_or_close_buttons_stop(self):
        self.add_created_toast()
        self.page.locator('#created-toast').evaluate('e=>{const c=e.cloneNode(true);c.id="copy";c.style.left="400px";e.after(c)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#toast-close').evaluate('e=>{const c=e.cloneNode(true);c.id="copy";e.after(c)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks]'), [0,0])

    def test_toast_appearing_while_next_disabled_is_closed(self):
        self.add_created_toast(hidden=True)
        self.page.locator('#next').evaluate("e=>{e.setAttribute('aria-disabled','true');setTimeout(()=>{document.querySelector('#created-toast').style.display='block';e.removeAttribute('aria-disabled');},40);}")
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks]'), [1,1])

    def test_delivered_toast_close_timeout_only_checks_disappearance(self):
        self.add_created_toast(close_delay=30)
        original=Locator.click
        def delivered(locator, *args, **kwargs):
            control_id=locator.get_attribute('id')
            original(locator, *args, **kwargs)
            if control_id == 'toast-close':
                raise PlaywrightTimeoutError('Synthetic delivered toast close')
        with patch.object(Locator, 'click', delivered):
            self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks]'), [1,1])

    def test_step_changed_during_toast_dismissal_prevents_next(self):
        self.add_created_toast()
        self.page.locator('#toast-close').evaluate("e=>e.onclick=()=>{toastCloses++;document.querySelector('#created-toast').remove();document.querySelector('#step').textContent='Step 2 of 5';}")
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[toastCloses,nextClicks]'), [1,0])


class PageCustomizeSetupTests(unittest.TestCase):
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
        self.page.set_content('''<div role="main" aria-label="Page creation form" id="setup">
            <span id="step">Step 2 of 5</span><h1>Customize your Page</h1>
            <div role="form" aria-label="Pages">
              <input id="avatar" type="file" accept="image/*,image/heif,image/heic" style="display:none">
              <div role="button" id="avatar-button" tabindex="0">Add profile picture <span>or drag and drop</span></div>
              <input id="cover" type="file" accept="image/*,image/heif,image/heic" style="display:none">
              <div role="button" id="cover-button" tabindex="0">Add cover photo <span>or drag and drop</span></div>
              <div role="button" aria-label="Add action button" id="action" tabindex="0">Action Button</div>
            </div><button id="previous">Previous</button>
            <div role="button" tabindex="0" aria-label="Next" id="next">Next</div>
          </div><main>Preview <button id="outside">Next</button></main>
          <script>
          window.nextClicks=0;window.otherClicks=0;window.fileChanges=0;
          document.querySelector('#next').onclick=()=>nextClicks++;
          for(const id of ['avatar-button','cover-button','action','previous','outside']){
              document.getElementById(id).onclick=()=>otherClicks++;
          }
          document.querySelectorAll('input').forEach(e=>e.onchange=()=>fileChanges++);
          </script>''')

    def next(self):
        return click_customize_setup_next(self.page, timeout_ms=250)

    def test_next_skips_all_upload_and_action_controls(self):
        self.assertEqual(self.next(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,fileChanges]'), [1, 0, 0])

    def test_wrong_step_stops(self):
        self.page.locator('#step').evaluate('e=>e.textContent="Step 3 of 5"')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_action_button_label_and_optional_markers_do_not_block(self):
        self.page.locator('#action').evaluate('e=>e.setAttribute("aria-label","Action Button")')
        self.page.locator('h1').evaluate('e=>e.textContent="Other heading"')
        self.page.locator('#cover-button').evaluate('e=>e.textContent="Edit cover photo"')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,fileChanges]'), [1, 0, 0])

    def test_hidden_old_step_and_next_are_ignored(self):
        self.page.evaluate('''() => {
            const old=document.querySelector('#setup').cloneNode(true);old.setAttribute('aria-hidden','true');
            document.body.append(old);const next=document.querySelector('#next').cloneNode(true);
            next.removeAttribute('id');next.setAttribute('aria-hidden','true');
            document.querySelector('#next').before(next);
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks]'), [1, 0])

    def test_duplicate_next_or_disabled_next_stops(self):
        self.page.locator('#next').evaluate('e=>{const copy=e.cloneNode(true);copy.id="copy";e.after(copy)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#next').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_existing_file_is_not_cleared_or_uploaded(self):
        self.page.locator('#avatar').evaluate('''e=>{
            const data=new DataTransfer();data.items.add(new File(['offline'],'offline.png',{type:'image/png'}));
            e.files=data.files;
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.locator('#avatar').evaluate('e=>e.files.length'), 1)
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,fileChanges]'), [1, 0, 0])

    def test_next_does_not_inspect_optional_files(self):
        with patch.object(Locator, 'evaluate_all', side_effect=AssertionError('Optional file inspection forbidden')):
            with patch.object(Locator, 'set_input_files', side_effect=AssertionError('Upload forbidden')):
                self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,fileChanges]'), [1, 0, 0])

    def test_missing_optional_form_does_not_block_next(self):
        self.page.get_by_role('form', name='Pages', exact=True).evaluate('e=>e.remove()')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,fileChanges]'), [1, 0, 0])

    def test_delayed_next_enable_does_not_call_upload_api(self):
        self.page.locator('#next').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>e.removeAttribute('aria-disabled'),40);
        }''')
        with patch.object(Locator, 'set_input_files', side_effect=AssertionError('Upload forbidden')):
            self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,fileChanges]'), [1, 0, 0])

    def test_delivered_next_timeout_does_not_replay(self):
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered customize Next')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.next()
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 1)

    def test_wrong_origin_stops(self):
        self.page.goto('https://example.invalid/')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()


class PageWhatsAppSetupTests(unittest.TestCase):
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
        self.page.set_content('''<div role="main" aria-label="Page creation form" id="setup">
            <span id="step">Step 3 of 5</span><h1>Connect WhatsApp to your Page</h1>
            <div role="form" aria-label="Pages">
              <button id="country" aria-label="Country code, US+1">Country code</button>
              <label>WhatsApp number<input id="number" type="text"></label>
              <div role="button" aria-label="Get code" aria-disabled="true" id="code" tabindex="0">Get code</div>
            </div><button id="previous">Previous</button>
            <div role="button" tabindex="0" aria-label="Skip" id="skip">Skip</div>
          </div><main>Preview <button id="outside">Skip</button></main>
          <script>
          window.skipClicks=0;window.otherClicks=0;window.writes=0;
          document.querySelector('#skip').onclick=()=>skipClicks++;
          for(const id of ['country','code','previous','outside'])document.getElementById(id).onclick=()=>otherClicks++;
          document.querySelector('#number').oninput=()=>writes++;
          </script>''')

    def skip(self):
        return click_whatsapp_setup_skip(self.page, timeout_ms=250)

    def test_skip_clicks_once_without_phone_write_or_code_request(self):
        self.assertEqual(self.skip(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.skip()
        self.assertEqual(self.page.evaluate('[skipClicks,otherClicks,writes]'), [1, 0, 0])

    def test_wrong_step_stops(self):
        self.page.locator('#step').evaluate('e=>e.textContent="Step 4 of 5"')
        with self.assertRaises(PageCreationReviewRequired):
            self.skip()
        self.assertEqual(self.page.evaluate('skipClicks'), 0)

    def test_existing_phone_is_not_cleared_or_submitted(self):
        self.page.locator('#number').evaluate('e=>e.value="5550000000"')
        self.assertEqual(self.skip(), 'clicked')
        self.assertEqual(self.page.locator('#number').input_value(), '5550000000')
        self.assertEqual(self.page.evaluate('[skipClicks,otherClicks,writes]'), [1, 0, 0])

    def test_enabled_get_code_does_not_block_or_get_clicked(self):
        self.page.locator('#code').evaluate('e=>e.removeAttribute("aria-disabled")')
        self.assertEqual(self.skip(), 'clicked')
        self.assertEqual(self.page.evaluate('[skipClicks,otherClicks,writes]'), [1, 0, 0])

    def test_hidden_old_step_and_hidden_skip_are_ignored(self):
        self.page.evaluate('''() => {
            const old=document.querySelector('#setup').cloneNode(true);old.setAttribute('aria-hidden','true');
            document.body.append(old);const copy=document.querySelector('#skip').cloneNode(true);
            copy.removeAttribute('id');copy.setAttribute('aria-hidden','true');
            document.querySelector('#skip').before(copy);
        }''')
        self.assertEqual(self.skip(), 'clicked')
        self.assertEqual(self.page.evaluate('[skipClicks,otherClicks]'), [1, 0])

    def test_duplicate_or_disabled_skip_stops(self):
        self.page.locator('#skip').evaluate('e=>{const copy=e.cloneNode(true);copy.id="copy";e.after(copy)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.skip()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#skip').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.skip()
        self.assertEqual(self.page.evaluate('skipClicks'), 0)

    def test_delayed_skip_enable_does_not_touch_binding_controls(self):
        self.page.locator('#skip').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>e.removeAttribute('aria-disabled'),40);
        }''')
        self.assertEqual(self.skip(), 'clicked')
        self.assertEqual(self.page.evaluate('[skipClicks,otherClicks,writes]'), [1, 0, 0])

    def test_optional_form_and_heading_are_not_required(self):
        self.page.get_by_role('form', name='Pages', exact=True).evaluate('e=>e.remove()')
        self.page.locator('h1').evaluate('e=>e.textContent="Updated title"')
        self.assertEqual(self.skip(), 'clicked')
        self.assertEqual(self.page.evaluate('[skipClicks,otherClicks,writes]'), [1, 0, 0])

    def test_delivered_skip_timeout_does_not_repeat(self):
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered WhatsApp Skip')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.skip()
        with self.assertRaises(PageCreationReviewRequired):
            self.skip()
        self.assertEqual(self.page.evaluate('skipClicks'), 1)

    def test_wrong_origin_stops(self):
        self.page.goto('https://example.invalid/')
        with self.assertRaises(PageCreationReviewRequired):
            self.skip()


class PageAudienceSetupTests(unittest.TestCase):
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
        self.page.set_content('''<div role="main" aria-label="Page creation form" id="setup">
            <span id="step">Step 4 of 5</span><h1>Build your Page audience</h1>
            <div id="intro">Grow <span>Sample Person</span> by inviting your friends to connect with it.</div>
            <div role="form" aria-label="Pages" id="fields">
              <h2>Add friends later to help grow your Page</h2>
              <span>To invite friends to connect with <span>Sample Person</span>, you first need to add them
              to your Profile <span>Sample Person</span>. Give it a try after you finish setting up your Page.</span>
              <a href="/help/offline" role="link" aria-label="Learn more about growing your Page" id="learn">Learn more</a>
            </div><button id="previous">Previous</button>
            <div role="button" tabindex="0" aria-label="Next" id="next">Next</div>
          </div><main>Preview <button id="outside">Next</button><button id="invite">Invite friends</button></main>
          <script>
          window.nextClicks=0;window.otherClicks=0;window.writes=0;
          document.querySelector('#next').onclick=()=>nextClicks++;
          for(const id of ['previous','learn','outside','invite'])document.getElementById(id).onclick=e=>{
              e.preventDefault();otherClicks++;
          };
          document.addEventListener('input',()=>writes++);
          </script>''')

    def next(self, name='Sample Person'):
        return click_audience_setup_next(self.page, name, timeout_ms=250)

    def test_next_only_once_without_invites_or_other_actions(self):
        self.assertEqual(self.next(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,writes]'), [1, 0, 0])

    def test_wrong_step_stops(self):
        self.page.locator('#step').evaluate('e=>e.textContent="Step 5 of 5"')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks]'), [0, 0])

    def test_optional_intro_heading_and_friends_form_are_not_required(self):
        self.page.locator('#intro').evaluate('e=>e.remove()')
        self.page.locator('#fields').evaluate('e=>e.remove()')
        self.page.locator('h1').evaluate('e=>e.textContent="Updated title"')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks,writes]'), [1, 0, 0])

    def test_normalized_name_and_regex_characters_are_literal(self):
        self.page.locator('#intro span').evaluate('e=>e.textContent="Sample (Person)+"')
        self.assertEqual(self.next('  Sample   (Person)+  '), 'clicked')

    def test_hidden_old_step_and_hidden_next_are_ignored(self):
        self.page.evaluate('''() => {
            const old=document.querySelector('#setup').cloneNode(true);old.setAttribute('aria-hidden','true');
            document.body.append(old);const copy=document.querySelector('#next').cloneNode(true);
            copy.removeAttribute('id');copy.setAttribute('aria-hidden','true');
            document.querySelector('#next').before(copy);
        }''')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks]'), [1, 0])

    def test_duplicate_main_or_next_stops(self):
        self.page.locator('#setup').evaluate('e=>{const c=e.cloneNode(true);c.id="copy";e.after(c)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#next').evaluate('e=>{const c=e.cloneNode(true);c.id="copy";e.after(c)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_disabled_next_stops_and_delayed_enable_can_continue(self):
        self.page.locator('#next').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)
        self.page.locator('#next').evaluate('e=>setTimeout(()=>e.removeAttribute("aria-disabled"),40)')
        self.assertEqual(self.next(), 'clicked')
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks]'), [1, 0])

    def test_stage_changed_after_initial_check_stops(self):
        from account_creation import page_creation
        original = page_creation._audience_setup_main
        changed = False

        def after_initial_check(*args, **kwargs):
            nonlocal changed
            main = original(*args, **kwargs)
            if not changed:
                changed = True
                self.page.locator('#step').evaluate('e=>e.textContent="Step 5 of 5"')
            return main

        with patch.object(page_creation, '_audience_setup_main', after_initial_check):
            with self.assertRaises(PageCreationReviewRequired):
                self.next()
        self.assertEqual(self.page.evaluate('nextClicks'), 0)

    def test_delivered_next_timeout_does_not_repeat(self):
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered audience Next')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.next()
        with self.assertRaises(PageCreationReviewRequired):
            self.next()
        self.assertEqual(self.page.evaluate('[nextClicks,otherClicks]'), [1, 0])

    def test_wrong_origin_stops(self):
        self.page.goto('https://example.invalid/')
        with self.assertRaises(PageCreationReviewRequired):
            self.next()


class PageNotificationSetupTests(unittest.TestCase):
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
        self.page.set_content('''<div role="main" aria-label="Page creation form" id="setup">
            <span id="step">Step 5 of 5</span><h1>Stay informed about your Page</h1>
            <div id="intro">Turn on these features to help make the most of <span>Sample Person</span>.
              You can change them anytime in Settings.</div>
            <div role="form" aria-label="Pages" id="fields">
              <span>Page notifications on your profile</span>
              <a href="/help/offline" role="link" id="learn">Learn how to switch</a>
              <input type="checkbox" role="switch" id="notifications" checked aria-checked="true"
                     aria-label="Stay informed about your Page with notifications">
              <span>Marketing &amp; promotional emails about your Page</span>
              <input type="checkbox" role="switch" id="marketing" checked aria-checked="true"
                     aria-label="Get marketing and promotional emails about your page">
            </div><button id="previous">Previous</button>
            <div role="button" tabindex="0" aria-label="Done" id="done">Done</div>
          </div><main>Preview <button id="outside">Done</button></main>
          <script>
          window.doneClicks=0;window.otherClicks=0;window.changes=0;
          document.querySelector('#done').onclick=()=>doneClicks++;
          for(const id of ['previous','learn','outside'])document.getElementById(id).onclick=e=>{
              e.preventDefault();otherClicks++;
          };
          for(const id of ['notifications','marketing']){
              document.getElementById(id).onclick=()=>otherClicks++;
              document.getElementById(id).onchange=()=>changes++;
          }
          </script>''')

    def done(self, name='Sample Person'):
        return click_notification_setup_done(self.page, name, timeout_ms=250)

    def test_done_only_once_preserves_both_enabled_defaults(self):
        self.assertEqual(self.done(), 'clicked')
        with self.assertRaises(PageCreationReviewRequired):
            self.done()
        self.assertTrue(self.page.locator('#notifications').is_checked())
        self.assertTrue(self.page.locator('#marketing').is_checked())
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_different_initial_defaults_are_preserved_without_switch_api(self):
        self.page.locator('#marketing').evaluate('e=>{e.checked=false;e.setAttribute("aria-checked","false")}')
        with patch.object(Locator, 'check', side_effect=AssertionError('No switch changes')), \
                patch.object(Locator, 'uncheck', side_effect=AssertionError('No switch changes')), \
                patch.object(Locator, 'set_checked', side_effect=AssertionError('No switch changes')):
            self.assertEqual(self.done(), 'clicked')
        self.assertTrue(self.page.locator('#notifications').is_checked())
        self.assertFalse(self.page.locator('#marketing').is_checked())
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_wrong_step_stops(self):
        self.page.locator('#step').evaluate('e=>e.textContent="Step 4 of 5"')
        with self.assertRaises(PageCreationReviewRequired):
            self.done()
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [0, 0, 0])

    def test_normalized_name_and_regex_characters_are_literal(self):
        self.page.locator('#intro span').evaluate('e=>e.textContent="Sample (Person)+"')
        self.assertEqual(self.done('  Sample   (Person)+  '), 'clicked')

    def test_switch_aria_does_not_block_or_get_modified(self):
        self.page.locator('#notifications').evaluate('e=>e.removeAttribute("aria-checked")')
        self.assertEqual(self.done(), 'clicked')
        self.assertTrue(self.page.locator('#notifications').is_checked())
        self.assertIsNone(self.page.locator('#notifications').get_attribute('aria-checked'))
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_optional_form_intro_and_heading_are_not_required(self):
        self.page.locator('#fields').evaluate('e=>e.remove()')
        self.page.locator('#intro').evaluate('e=>e.remove()')
        self.page.locator('h1').evaluate('e=>e.textContent="Updated title"')
        self.assertEqual(self.done(), 'clicked')
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_non_native_switch_is_not_inspected_or_changed(self):
        self.page.locator('#marketing').evaluate("e=>{const c=document.createElement('div');for(const a of e.attributes)c.setAttribute(a.name,a.value);c.textContent='Marketing';e.replaceWith(c);}")
        self.assertEqual(self.done(), 'clicked')
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_hidden_old_step_and_hidden_done_are_ignored(self):
        self.page.evaluate('''() => {
            const old=document.querySelector('#setup').cloneNode(true);old.setAttribute('aria-hidden','true');
            document.body.append(old);const c=document.querySelector('#done').cloneNode(true);
            c.removeAttribute('id');c.setAttribute('aria-hidden','true');document.querySelector('#done').before(c);
        }''')
        self.assertEqual(self.done(), 'clicked')
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_duplicate_or_disabled_done_stops(self):
        self.page.locator('#done').evaluate('e=>{const c=e.cloneNode(true);c.id="copy";e.after(c)}')
        with self.assertRaises(PageCreationReviewRequired):
            self.done()
        self.page.locator('#copy').evaluate('e=>e.remove()')
        self.page.locator('#done').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(PageCreationReviewRequired):
            self.done()
        self.assertEqual(self.page.evaluate('doneClicks'), 0)

    def test_delayed_done_enable_does_not_change_defaults(self):
        self.page.locator('#done').evaluate('''e=>{
            e.setAttribute('aria-disabled','true');setTimeout(()=>e.removeAttribute('aria-disabled'),40);
        }''')
        self.assertEqual(self.done(), 'clicked')
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_defaults_changed_while_waiting_are_preserved(self):
        self.page.locator('#done').evaluate("e=>{e.setAttribute('aria-disabled','true');setTimeout(()=>{const m=document.querySelector('#marketing');m.checked=false;m.setAttribute('aria-checked','false');e.removeAttribute('aria-disabled');},40);}")
        self.assertEqual(self.done(), 'clicked')
        self.assertFalse(self.page.locator('#marketing').is_checked())
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_delivered_done_timeout_does_not_repeat(self):
        original = Locator.click

        def delivered(locator, *args, **kwargs):
            original(locator, *args, **kwargs)
            raise PlaywrightTimeoutError('Synthetic delivered notification Done')

        with patch.object(Locator, 'click', delivered):
            with self.assertRaises(PageCreationReviewRequired):
                self.done()
        with self.assertRaises(PageCreationReviewRequired):
            self.done()
        self.assertEqual(self.page.evaluate('[doneClicks,otherClicks,changes]'), [1, 0, 0])

    def test_wrong_origin_stops(self):
        self.page.goto('https://example.invalid/')
        with self.assertRaises(PageCreationReviewRequired):
            self.done()


if __name__ == '__main__':
    unittest.main()
