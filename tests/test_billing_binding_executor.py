"""结构化绑卡执行器：模拟连接及本地页面，不使用真实卡或环境。"""
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright
from billing import executor


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.parameters = dict(asset_id='123', payment_account_id='123', business_id='456',
                               card_number='4'+'1'*15, cvv='000', expiry='12/31')

    def run_flow(self, entry='get_started_clicked', failure=None):
        checkpoints = []
        with ExitStack() as stack:
            for name in ('read_selected_profile_name','edit_business_location_and_currency',
                         'edit_business_and_tax_info','set_business_info_and_save',
                         'click_add_payment_method','select_card_payment_method','click_card_payment_next',
                         'select_card_and_next','fill_card_details'):
                stack.enter_context(patch.object(executor,name,return_value='Example Name'))
            stack.enter_context(patch.object(executor,'bind_bank_card_feature_one',return_value=entry))
            stack.enter_context(patch.object(executor,'set_location_and_next',return_value={'matched':True}))
            default = stack.enter_context(patch.object(executor,'set_card_as_default',return_value={
                'default_confirmed':True,'other_defaults_cleared':True}))
            stack.enter_context(patch.object(executor,'click_payment_methods_navigation',return_value='payment_methods_opened'))
            verify = stack.enter_context(patch.object(executor,'verify_added_card',return_value=True))
            def save(*a, **kw):
                kw['before_click']()
                if failure == 'save':
                    raise RuntimeError('private card data')
                return {'save_clicked':True}
            def done(*a, **kw):
                kw['before_click']()
                return dict(done_clicked=True,done_step='done_interface_exited')
            stack.enter_context(patch.object(executor,'click_card_save',side_effect=save))
            stack.enter_context(patch.object(executor,'click_card_done',side_effect=done))
            if failure == 'default': default.return_value = {'default_confirmed':False}
            if failure == 'verify': verify.side_effect = RuntimeError('private page content')
            result = executor.execute_page(Mock(),self.parameters,checkpoints.append)
            return result,checkpoints,default.call_count,verify.call_count

    def test_first_flow_requires_save_done_and_card_verification(self):
        result, stages, default_count, verify_count = self.run_flow()
        self.assertEqual(result,dict(status='binding_verified',flow='first',card_verified=True,default_confirmed=False))
        self.assertEqual(stages,['workflow_started','card_save','card_done','verify_card'])
        self.assertEqual((default_count,verify_count),(0,1))

    def test_second_flow_requires_final_default_verification(self):
        result, stages, default_count, verify_count = self.run_flow('payment_methods_opened')
        self.assertEqual(result,dict(status='binding_verified',flow='second',card_verified=True,default_confirmed=True))
        self.assertEqual(stages,['workflow_started','card_save','card_done','set_default'])
        self.assertEqual((default_count,verify_count),(1,0))

    def test_uncertain_submission_or_final_result_stops(self):
        for entry, failure in (('get_started_clicked','save'),('get_started_clicked','verify'),
                               ('payment_methods_opened','default')):
            with self.subTest(failure=failure):
                result, stages, _, _ = self.run_flow(entry,failure)
                self.assertEqual(result['status'],'needs_review')
                self.assertNotIn('private',str(result))
                if failure == 'save': self.assertNotIn('card_done',stages)

    def test_driver_connection_failure_does_not_execute_page(self):
        with patch.object(executor,'sync_playwright'), \
                patch.object(executor,'adspower_get',side_effect=RuntimeError('private address')), \
                patch.object(executor,'execute_page') as page:
            with self.assertRaises(executor.PreflightError) as error:
                executor.execute_in_environment('offline',self.parameters,Mock(),Mock())
            self.assertNotIn('private',str(error.exception))
            page.assert_not_called()

    def test_busy_guard_prevents_connection(self):
        from billing.card_check_server import EnvironmentBusy
        with patch.object(executor,'adspower_get') as connect:
            with self.assertRaises(EnvironmentBusy):
                executor.execute_in_environment('offline',self.parameters,Mock(side_effect=EnvironmentBusy()),Mock())
            connect.assert_not_called()


class AddedCardPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.html = '''<div data-pagelet="BillingHubPaymentMethodsBillableAccountCard">
        <div role="tab" aria-selected="true">Ad accounts</div><div role="combobox">Example (123)</div>
        <div><div role="listitem">Visa ···· 1111</div><span>Expires 12/31</span>
        <button aria-haspopup="menu" aria-controls="own-menu">More</button></div></div>'''
        self.parameters = dict(asset_id='123',payment_account_id='123',business_id='456',
                               card_number='4'+'1'*15,cvv='000',expiry='12/31')

    def load(self, html):
        self.page.route('**/*',lambda route:route.fulfill(status=200,body=html,content_type='text/html; charset=utf-8'))
        self.page.goto('https://business.facebook.com/latest/billing_hub/payment_methods?asset_id=123&payment_account_id=123&business_id=456')

    def test_account_tail_and_expiry_must_all_match(self):
        self.load(self.html)
        self.assertTrue(executor.verify_added_card(self.page,self.parameters,timeout=.1))
        with self.assertRaises(RuntimeError):
            executor.verify_added_card(self.page,self.parameters | {'expiry':'11/31'},timeout=.1)

    def test_other_account_or_duplicate_card_never_counts_as_success(self):
        for html in (self.html.replace('Example (123)','Example (999)'),
                     self.html.replace('</div></div>', '</div><div><div role="listitem">Visa ···· 1111</div>'
                                       '<span>Expires 12/31</span><button aria-haspopup="menu">More</button></div></div>')):
            self.page.unroute('**/*')
            self.load(html)
            with self.assertRaises(RuntimeError):
                executor.verify_added_card(self.page,self.parameters,timeout=.1)
