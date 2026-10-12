"""账单入口分支的离线浏览器测试，所有导航均由本地 HTML 响应。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from test_billing_push_payload import binding


ENTRY_HTML = '''<!doctype html><h1>Billing &amp; payments</h1>
<div role="listitem"><a id="payment-nav" role="link" aria-labelledby="dynamic-label"
 href="https://business.facebook.com/latest/billing_hub/payment_methods?business_id=456&amp;asset_id=123&amp;placement=BILLING_HUB&amp;payment_account_id=123">Icon</a>
 <div id="dynamic-label">Payment methods</div></div>
<h2>Payment methods</h2><a hidden href="https://example.com">Payment methods</a>
<button hidden>Get started</button><script>window.startedClicks=0;window.navClicks=0;</script>'''
STARTED_HTML = '''<button onclick="window.startedClicks++;this.hidden=true;
 document.body.insertAdjacentHTML('beforeend','<div role=dialog>Add payment information</div>')">Get started</button>'''


class BillingEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.parameters = {'asset_id': '123', 'payment_account_id': '123', 'business_id': '456'}
        self.navigations = []
        self.expected_navigations = 0
        self.page.on('request', lambda request: self.navigations.append(request.url)
                     if '/payment_methods' in request.url else None)
        self.page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html',
                        body='<h1>Payment methods</h1>' if '/payment_methods' in route.request.url else ENTRY_HTML))
        self.page.goto(binding.build_billing_url(self.parameters))

    def tearDown(self):
        self.assertEqual(len(self.navigations), self.expected_navigations)
        if self.page.evaluate('typeof window.addClicks === "number"'):
            self.assertEqual(self.page.evaluate('window.addClicks'), self.expected_adds)
        self.page.close()

    def run_entry(self, timeout=2):
        return binding.bind_bank_card_feature_one(self.page, self.parameters, timeout=timeout, absence_wait=0.15)

    def test_get_started_has_priority_over_navigation(self):
        self.page.evaluate('(html)=>document.body.insertAdjacentHTML("beforeend",html)', STARTED_HTML)
        self.assertEqual(self.run_entry(), 'get_started_clicked')
        self.assertEqual(self.page.evaluate('window.startedClicks'), 1)

    def test_missing_get_started_clicks_labelled_task_navigation_once(self):
        self.expected_navigations = 1
        self.assertEqual(self.run_entry(), 'payment_methods_opened')
        self.assertTrue(binding.payment_methods_url_matches(self.page.url, self.parameters))

    def test_explicit_second_navigation_ignores_visible_get_started(self):
        self.page.evaluate('(html)=>document.body.insertAdjacentHTML("beforeend",html)', STARTED_HTML)
        self.expected_navigations = 1
        self.assertEqual(binding.click_payment_methods_navigation(self.page, self.parameters,
                         timeout=2, check_get_started=False), 'payment_methods_opened')
        self.assertTrue(binding.payment_methods_url_matches(self.page.url, self.parameters))

    def test_late_get_started_is_waited_for_before_using_fallback(self):
        self.page.evaluate('(html)=>{setTimeout(()=>document.body.insertAdjacentHTML("beforeend",html),100)}', STARTED_HTML)
        self.assertEqual(self.run_entry(), 'get_started_clicked')
        self.assertEqual(self.page.evaluate('window.startedClicks'), 1)

    def test_visible_disabled_get_started_never_falls_back(self):
        self.page.evaluate('document.body.insertAdjacentHTML("beforeend", "<button disabled>Get started</button>")')
        with self.assertRaises(binding.BindingStepUncertain):
            self.run_entry(timeout=0.3)

    def test_duplicate_visible_get_started_stops(self):
        self.page.evaluate('(html)=>document.body.insertAdjacentHTML("beforeend",html+html)', STARTED_HTML)
        with self.assertRaises(binding.BindingStepUncertain):
            self.run_entry()
        self.assertEqual(self.page.evaluate('window.startedClicks'), 0)

    def test_wrong_account_host_or_duplicate_id_link_is_never_clicked(self):
        original = self.page.locator('#payment-nav').get_attribute('href')
        for href in (original.replace('asset_id=123', 'asset_id=999'),
                     original.replace('business_id=456', 'business_id=999'),
                     original.replace('payment_account_id=123', 'payment_account_id=999'),
                     original.replace('business.facebook.com', 'example.com'),
                     original + '&asset_id=999'):
            with self.subTest(href=href):
                self.page.locator('#payment-nav').evaluate('(e,href)=>e.href=href', href)
                with self.assertRaises(binding.BindingStepUncertain):
                    self.run_entry()

    def test_duplicate_matching_navigation_stops(self):
        self.page.evaluate('document.querySelector("#payment-nav").after(document.querySelector("#payment-nav").cloneNode(true))')
        with self.assertRaises(binding.BindingStepUncertain):
            self.run_entry()

    def test_disabled_navigation_stops(self):
        self.page.locator('#payment-nav').evaluate('e=>e.setAttribute("aria-disabled","true")')
        with self.assertRaises(binding.BindingStepUncertain):
            self.run_entry()

    def test_visible_dialog_blocks_fallback_navigation(self):
        self.page.evaluate('document.body.insertAdjacentHTML("beforeend", "<div role=dialog>Security verification</div>")')
        with self.assertRaises(binding.BindingStepUncertain):
            self.run_entry()

    def test_uncertain_navigation_does_not_repeat_click(self):
        self.page.evaluate('''() => {document.querySelector('#payment-nav').onclick=e=>{
            e.preventDefault();window.navClicks++;
        };}''')
        with self.assertRaisesRegex(binding.BindingStepUncertain, '不重复点击'):
            self.run_entry(timeout=0.3)
        self.assertEqual(self.page.evaluate('window.navClicks'), 1)

    def test_wrong_starting_account_stops_before_interaction(self):
        with self.assertRaises(binding.BindingStepUncertain):
            binding.bind_bank_card_feature_one(self.page, {**self.parameters, 'asset_id': '999'}, timeout=0.3, absence_wait=0.1)

    def test_non_navigation_payment_methods_heading_is_not_clicked(self):
        self.page.locator('#payment-nav').evaluate('e=>e.remove()')
        with self.assertRaises(binding.BindingStepUncertain):
            self.run_entry()

    def prepare_add_method(self, title='Add payment information'):
        self.expected_navigations = 1
        self.expected_adds = 0
        self.page.goto('https://business.facebook.com/latest/billing_hub/payment_methods?asset_id=123&business_id=456&payment_account_id=123')
        self.page.set_content('''<!doctype html><h1>Payment methods</h1>
            <div role="button" tabindex="0" id="add-method"><span>Add payment method</span></div>
            <button hidden>Add payment method</button><script>window.addClicks=0;</script>''')
        self.page.evaluate('''title=>{document.querySelector('#add-method').onclick=()=>{
            window.addClicks++;
            const dialog=document.createElement('div');dialog.setAttribute('role','dialog');
            const heading=document.createElement('h2');heading.textContent=title;
            dialog.append(heading);document.body.append(dialog);
        };}''', title)

    def test_add_method_clicks_role_button_once_and_confirms_dialog(self):
        self.prepare_add_method()
        self.expected_adds = 1
        self.assertEqual(binding.click_add_payment_method(self.page, self.parameters, timeout=1),
                         'add_payment_method_dialog_opened')
        self.assertTrue(self.page.get_by_role('dialog').is_visible())

    def test_add_method_supports_add_payment_method_dialog_title(self):
        self.prepare_add_method(title='Add payment method')
        self.expected_adds = 1
        self.assertEqual(binding.click_add_payment_method(self.page, self.parameters, timeout=1),
                         'add_payment_method_dialog_opened')

    def test_add_method_waits_for_visible_enabled_button(self):
        self.prepare_add_method()
        self.page.evaluate('''() => {
            const button=document.querySelector('#add-method');button.hidden=true;button.setAttribute('aria-disabled','true');
            setTimeout(()=>{button.hidden=false;button.setAttribute('aria-disabled','false')},150);
        }''')
        self.expected_adds = 1
        binding.click_add_payment_method(self.page, self.parameters, timeout=1)

    def test_duplicate_visible_add_buttons_stop_before_click(self):
        self.prepare_add_method()
        self.page.evaluate('document.body.insertAdjacentHTML("beforeend","<button>Add payment method</button>")')
        with self.assertRaises(binding.BindingStepUncertain):
            binding.click_add_payment_method(self.page, self.parameters, timeout=0.2)

    def test_missing_or_disabled_add_button_is_not_clicked(self):
        for attribute in ('hidden', 'aria-disabled', 'aria-busy'):
            with self.subTest(attribute=attribute):
                self.prepare_add_method()
                self.page.locator('#add-method').evaluate('(e,name)=>e.setAttribute(name,"true")', attribute)
                with self.assertRaises(binding.BindingStepUncertain):
                    binding.click_add_payment_method(self.page, self.parameters, timeout=0.2)
                self.assertEqual(self.page.evaluate('window.addClicks'), 0)
                # 每个子案例单独导航一次。
                self.expected_navigations = len(self.navigations)

    def test_add_method_existing_dialog_blocks_click(self):
        self.prepare_add_method()
        self.page.evaluate('document.body.insertAdjacentHTML("beforeend","<div role=dialog>Security verification</div>")')
        with self.assertRaises(binding.BindingStepUncertain):
            binding.click_add_payment_method(self.page, self.parameters, timeout=0.2)

    def test_add_method_wrong_account_is_not_clicked(self):
        self.prepare_add_method()
        with self.assertRaises(binding.BindingStepUncertain):
            binding.click_add_payment_method(self.page, {**self.parameters, 'business_id': '999'}, timeout=0.2)

    def test_add_method_no_dialog_never_repeats_click(self):
        self.prepare_add_method()
        self.page.evaluate('() => {document.querySelector("#add-method").onclick=()=>window.addClicks++;}')
        self.expected_adds = 1
        with self.assertRaisesRegex(binding.BindingStepUncertain, '不重复点击'):
            binding.click_add_payment_method(self.page, self.parameters, timeout=0.2)

    def test_add_method_unrelated_dialog_does_not_confirm_success(self):
        self.prepare_add_method(title='Security verification')
        self.expected_adds = 1
        with self.assertRaises(binding.BindingStepUncertain):
            binding.click_add_payment_method(self.page, self.parameters, timeout=0.2)

    def test_add_method_ambiguous_or_error_dialog_stops_after_one_click(self):
        for extra in ('<div role="dialog"><h2>Add payment method</h2></div>',
                      '<div role="alert">Private failure details</div>'):
            with self.subTest(extra=extra):
                self.prepare_add_method()
                self.page.evaluate('''extra=>{
                    const button=document.querySelector('#add-method'), original=button.onclick;
                    button.onclick=()=>{original();
                        const target=extra.includes('role="alert"')?document.querySelector('[role=dialog]'):document.body;
                        target.insertAdjacentHTML('beforeend',extra);
                    };
                }''', extra)
                self.expected_adds = 1
                with self.assertRaises(binding.BindingStepUncertain) as error:
                    binding.click_add_payment_method(self.page, self.parameters, timeout=0.2)
                self.assertNotIn('Private failure details', str(error.exception))
                self.assertEqual(self.page.evaluate('window.addClicks'), 1)
                self.expected_navigations = len(self.navigations)


if __name__ == '__main__':
    unittest.main()
