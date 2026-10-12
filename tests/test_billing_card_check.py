"""第三种尾号核对：离线浏览器、模拟连接和虚构数据。"""
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from billing_card_check import (CardCheckReview, CardCheckValidation, check_parameters,
                                CardMenuReview, check_card_tail, check_in_environment, payment_url,
                                check_tail_and_open_menu, check_tail_menu_and_default, check_tail_and_submit_default,
                                check_tail_and_close_success, verify_target_default, CardDefaultReview,
                                check_tail_and_verify_default)


FIXTURE = '''<!doctype html>
<section><div role="listitem">Visa ···· 1111</div></section>
<div data-pagelet="BillingHubPaymentMethodsBillableAccountCard">
<div role="tab" aria-label="Ad accounts" aria-selected="true">Ad accounts</div>
<div role="tab" aria-label="Messaging accounts" aria-selected="false">Messaging accounts</div>
<div role="combobox" aria-labelledby="account-name"><div id="account-name">Example (123)</div></div>
<div id="cards"><div role="listitem">Visa ···· 1111</div><span>Expires 7/31</span>
<div role="listitem">Visa ···· 2222</div><span>Expires 4/29</span><span>Default</span></div>
<button>Add payment method</button><button>Save</button><button>Done</button>
</div><script>window.clicks=0;document.addEventListener('click',()=>window.clicks++)</script>'''


class ParameterTests(unittest.TestCase):
    def setUp(self):
        self.payload = dict(code='123', bm_code='456', environment_ids=['env-a'], card_no='4'+'1'*15)

    def test_only_required_fields_are_retained(self):
        result = check_parameters(self.payload | dict(cvv='000', expired_at='01/30', timezone='unused', id=7))
        self.assertEqual(result, dict(asset_id='123', payment_account_id='123', business_id='456',
                                      last4='1111', environment_ids=['env-a'], task_id='7'))
        self.assertNotIn(self.payload['card_no'], str(result))

    def test_last4_alone_needs_no_cvv_expiry_or_business_info(self):
        self.payload.pop('card_no')
        self.assertEqual(check_parameters(self.payload | dict(card_last4='0123'))['last4'], '0123')

    def test_formatted_card_number_is_normalized(self):
        self.payload['card_no'] = '4111 1111-1111 1111'
        self.assertEqual(check_parameters(self.payload)['last4'], '1111')

    def test_invalid_inputs_rejected_without_values(self):
        for changes in (dict(code=False), dict(bm_code='https://bad'), dict(card_no=1234),
                        dict(card_no='1234'), dict(card_last4='9999'), dict(environment_ids=[]),
                        dict(environment_ids=['a','a']), dict(environment_ids=['a\n']),
                        dict(asset_id='999'), dict(business_id='999'), dict(id=False)):
            with self.subTest(fields=list(changes)):
                with self.assertRaises(CardCheckValidation) as failure:
                    check_parameters(self.payload | changes)
                self.assertNotIn(self.payload['card_no'], str(failure.exception))

    def test_url_uses_all_task_account_identifiers(self):
        self.assertEqual(payment_url(check_parameters(self.payload)),
                         'https://business.facebook.com/latest/billing_hub/payment_methods?asset_id=123&payment_account_id=123&business_id=456')

    def test_connector_creates_own_page_without_clicking_or_stopping(self):
        parameters = check_parameters(self.payload)
        stub = ModuleType('automation')
        stub.adspower_get = Mock(return_value={'ws': {'puppeteer': 'ws://127.0.0.1:1/devtools/browser/example'}})
        page = Mock()
        page.goto.return_value.status = 200
        context = Mock()
        context.new_page.return_value = page
        browser = Mock(contexts=[context])
        driver = Mock()
        driver.chromium.connect_over_cdp.return_value = browser
        guard = Mock()
        with patch.dict(sys.modules, {'automation': stub}), patch('playwright.sync_api.sync_playwright') as engine, \
                patch('billing_card_check.check_tail_and_verify_default', return_value=dict(matched=True, status='default_verified')):
            engine.return_value.__enter__.return_value = driver
            self.assertTrue(check_in_environment('env-a', parameters, guard)['matched'])
        self.assertEqual(guard.call_count, 2)
        stub.adspower_get.assert_called_once_with('/api/v1/browser/start', {'user_id':'env-a','ip_tab':0})
        context.new_page.assert_called_once()
        page.goto.assert_called_once_with(payment_url(parameters), wait_until='domcontentloaded', timeout=45000)
        page.click.assert_not_called()
        page.fill.assert_not_called()
        page.close.assert_not_called()
        browser.close.assert_not_called()

    def test_initial_guard_blocks_before_any_api_connection(self):
        stub = ModuleType('automation'); stub.adspower_get = Mock()
        with patch.dict(sys.modules, {'automation':stub}):
            with self.assertRaises(CardCheckReview):
                check_in_environment('env-a', check_parameters(self.payload), Mock(side_effect=CardCheckReview('busy')))
        stub.adspower_get.assert_not_called()


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start(); cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close(); cls.engine.stop()

    def setUp(self):
        self.parameters=check_parameters(dict(code='123',bm_code='456',environment_ids=['env-a'],card_last4='1111'))
        self.page=self.browser.new_page()
        self.page.route('**/*',lambda route:route.fulfill(body='<html></html>'))
        self.page.goto(payment_url(self.parameters)); self.page.set_content(FIXTURE)

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.clicks'),0); self.page.close()

    def run_check(self):
        return check_card_tail(self.page,self.parameters,timeout=0.35,settle_time=0.1)

    def test_matching_non_default_card_with_any_expiry_passes_without_dom_changes(self):
        original=self.page.locator('body').inner_html()
        self.assertTrue(self.run_check()['matched'])
        self.assertEqual(self.page.locator('body').inner_html(),original)

    def test_only_card_in_other_scope_does_not_match(self):
        self.page.locator('#cards [role=listitem]').first.evaluate("e=>e.textContent='Visa ···· 3333'")
        self.assertEqual(self.run_check()['status'],'not_matched')

    def test_duplicate_matching_tails_are_acceptable_for_existence_check(self):
        self.page.locator('#cards [role=listitem]').last.evaluate("e=>e.textContent='Visa ···· 1111'")
        self.assertEqual(self.run_check()['matching_card_count'],2)

    def test_delayed_card_is_detected_before_no_match_timeout(self):
        self.page.locator('#cards [role=listitem]').first.evaluate("e=>{e.textContent='Visa ···· 3333';setTimeout(()=>e.textContent='Visa ···· 1111',180)}")
        self.assertTrue(self.run_check()['matched'])

    def test_busy_list_waits_then_matches(self):
        self.page.locator('#cards').evaluate("e=>{e.setAttribute('aria-busy','true');setTimeout(()=>e.removeAttribute('aria-busy'),150)}")
        self.assertTrue(self.run_check()['matched'])

    def test_known_empty_list_returns_not_matched(self):
        self.page.locator('#cards').evaluate('e=>e.innerHTML="<p>You haven\'t added any payment methods.</p>"')
        self.assertEqual(self.run_check()['status'],'not_matched')

    def test_hidden_matching_card_is_ignored(self):
        self.page.locator('#cards [role=listitem]').first.evaluate('e=>e.hidden=true')
        self.assertFalse(self.run_check()['matched'])

    def test_loading_or_unrecognized_list_never_means_no_match(self):
        for markup in ('', '<div role=progressbar>Loading</div>', '<div role=listitem>Unknown payment entry</div>'):
            with self.subTest(markup=markup):
                self.page.locator('#cards').evaluate('(e,html)=>e.innerHTML=html',markup)
                with self.assertRaises(CardCheckReview):self.run_check()

    def test_wrong_account_tab_url_and_dialog_stop(self):
        for script in ("document.getElementById('account-name').textContent='Other (999)'",
                       "document.querySelector('[role=tab]').setAttribute('aria-selected','false')",
                       "document.body.insertAdjacentHTML('beforeend','<div role=dialog><button>Done</button></div>')",
                       "document.body.insertAdjacentHTML('beforeend','<div data-pagelet=BillingHubPaymentMethodsBillableAccountCard>duplicate</div>')"):
            with self.subTest(script=script):
                self.page.set_content(FIXTURE);self.page.evaluate(script)
                with self.assertRaises(CardCheckReview):self.run_check()
        self.page.goto(payment_url(self.parameters)+'&asset_id=999');self.page.set_content(FIXTURE)
        with self.assertRaises(CardCheckReview):self.run_check()

    def test_browser_exception_contains_no_raw_data(self):
        page=Mock(url=payment_url(self.parameters));page.evaluate.side_effect=PlaywrightError('private page content')
        with self.assertRaises(CardCheckReview) as failure:check_card_tail(page,self.parameters)
        self.assertNotIn('private page content',str(failure.exception));self.assertIsNone(failure.exception.__cause__)


MENU_FIXTURE = '''<!doctype html>
<section><div role=listitem>Visa ···· 1111</div><button aria-haspopup=menu onclick="window.wrongClicks++">Other area more</button></section>
<div data-pagelet="BillingHubPaymentMethodsBillableAccountCard">
<div role=tab aria-label="Ad accounts" aria-selected=true>Ad accounts</div>
<div role=combobox aria-label="Example (123)">Example (123)</div>
<div id=cards>
<div id=target><div><div role=listitem>Visa ···· 1111</div><span>Expires 7/31</span></div>
<button id=more aria-haspopup=menu aria-controls=target-menu aria-expanded=false><svg><path d="ellipsis"></path></svg></button></div>
<div id=other><div role=listitem>Visa ···· 2222</div><span>Default</span><span>Expires 4/29</span>
<button aria-haspopup=menu aria-controls=other-menu onclick="window.wrongClicks++">Other card more</button></div>
</div></div>
<div id=target-menu role=menu hidden><div role=menuitem onclick="window.itemClicks++">Set as default</div>
<div role=menuitem onclick="window.itemClicks++">Remove</div></div>
<script>window.moreClicks=window.wrongClicks=window.itemClicks=0;
document.getElementById('more').onclick=function(){window.moreClicks++;this.setAttribute('aria-expanded','true');document.getElementById('target-menu').hidden=false};</script>'''


class CardMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start();cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.engine.stop()

    def setUp(self):
        self.parameters=check_parameters(dict(code='123',bm_code='456',environment_ids=['env-a'],card_last4='1111'))
        self.page=self.browser.new_page();self.page.route('**/*',lambda route:route.fulfill(body='<html></html>'))
        self.page.goto(payment_url(self.parameters));self.page.set_content(MENU_FIXTURE)
        self.expected_clicks=0

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks'),self.expected_clicks)
        self.assertEqual(self.page.evaluate('window.wrongClicks'),0)
        self.assertEqual(self.page.evaluate('window.itemClicks'),0)
        self.page.close()

    def run_menu(self, callback=None):
        return check_tail_and_open_menu(self.page,self.parameters,timeout=0.4,before_menu_click=callback)

    def assert_review(self, attempted=False):
        with self.assertRaises(CardMenuReview) as failure:self.run_menu()
        self.assertEqual(failure.exception.click_attempted,attempted)

    def test_clicks_only_target_more_once_and_leaves_menu_open(self):
        self.expected_clicks=1
        recorded=[]
        result=self.run_menu(lambda:recorded.append(self.page.evaluate('window.moreClicks')))
        self.assertEqual(recorded,[0])
        self.assertEqual(result['status'],'menu_opened')
        self.assertTrue(result['menu_opened']);self.assertTrue(result['matched'])
        self.assertTrue(self.page.locator('#target-menu').is_visible())

    def test_duplicate_matching_tails_stop_without_clicking(self):
        self.page.locator('#other [role=listitem]').evaluate("e=>e.textContent='Visa ···· 1111'")
        self.assert_review()

    def test_duplicate_buttons_in_target_card_stop(self):
        self.page.locator('#target').evaluate("e=>e.insertAdjacentHTML('beforeend','<button aria-haspopup=menu aria-controls=other-menu>More</button>')")
        self.assert_review()

    def test_missing_menu_reference_stops(self):
        self.page.locator('#more').evaluate("e=>e.removeAttribute('aria-controls')")
        self.assert_review()

    def test_disabled_button_stops_without_click(self):
        self.page.locator('#more').evaluate('e=>e.disabled=true')
        self.assert_review()

    def test_button_waits_until_enabled(self):
        self.page.locator('#more').evaluate('e=>{e.disabled=true;setTimeout(()=>e.disabled=false,120)}')
        self.expected_clicks=1;self.assertTrue(self.run_menu()['menu_opened'])

    def test_menu_waits_for_delayed_loading(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;setTimeout(()=>document.getElementById('target-menu').hidden=false,120)}")
        self.expected_clicks=1;self.assertTrue(self.run_menu()['menu_opened'])

    def test_expanded_attribute_alone_is_not_menu_open(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;e.setAttribute('aria-expanded','true')}")
        self.expected_clicks=1;self.assert_review(True)

    def test_wrong_menu_cannot_replace_controlled_menu(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;document.body.insertAdjacentHTML('beforeend','<div id=other-menu role=menu><div role=menuitem>Remove</div></div>')}")
        self.expected_clicks=1;self.assert_review(True)

    def test_preexisting_menu_is_not_reused_or_toggled(self):
        self.page.locator('#target-menu').evaluate('e=>e.hidden=false')
        self.assert_review()

    def test_menu_without_visible_items_is_not_ready(self):
        self.page.locator('#target-menu').evaluate('e=>e.innerHTML="Loading"')
        self.expected_clicks=1;self.assert_review(True)

    def test_duplicate_menu_ids_stop_after_one_click(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;const menu=document.getElementById('target-menu');menu.hidden=false;menu.after(menu.cloneNode(true))}")
        self.expected_clicks=1;self.assert_review(True)

    def test_account_change_after_click_stops_without_repeat(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;document.querySelector('[role=combobox]').setAttribute('aria-label','Other (999)');document.getElementById('target-menu').hidden=false}")
        self.expected_clicks=1;self.assert_review(True)

    def test_menu_association_change_after_click_stops(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;e.setAttribute('aria-controls','other-menu');document.getElementById('target-menu').hidden=false}")
        self.expected_clicks=1;self.assert_review(True)

    def test_late_duplicate_tail_after_click_stops(self):
        self.page.locator('#more').evaluate("e=>e.onclick=()=>{window.moreClicks++;document.querySelector('#other [role=listitem]').textContent='Visa ···· 1111';document.getElementById('target-menu').hidden=false}")
        self.expected_clicks=1;self.assert_review(True)

    def test_menu_click_exception_is_not_retried(self):
        real_locator=self.page.locator
        button=Mock();button.count.return_value=1;button.is_enabled.return_value=True
        button.get_attribute.return_value=None;button.click.side_effect=PlaywrightError('private browser data')
        def locate(selector):
            if selector.startswith('[data-billing-check-more='):
                wrapped=Mock();wrapped.and_.return_value=button;return wrapped
            return real_locator(selector)
        with patch.object(self.page,'locator',side_effect=locate):
            with self.assertRaises(CardMenuReview) as failure:self.run_menu()
        self.assertTrue(failure.exception.click_attempted)
        self.assertNotIn('private browser data',str(failure.exception))
        button.click.assert_called_once()


class CardDefaultMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start();cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.engine.stop()

    def setUp(self):
        self.parameters=check_parameters(dict(code='123',bm_code='456',environment_ids=['env-a'],card_last4='1111'))
        self.page=self.browser.new_page();self.page.route('**/*',lambda route:route.fulfill(body='<html></html>'))
        self.page.goto(payment_url(self.parameters));self.page.set_content(MENU_FIXTURE)
        self.page.evaluate('''()=>{
            window.defaultClicks=window.confirmClicks=0;
            window.showConfirm=()=>{
                const popup=document.createElement('div');popup.id='confirmation';popup.setAttribute('role','dialog');
                popup.innerHTML='<h2>Update payment method</h2><button aria-label="Close">Close</button><p>Set Visa ···· 1111 as your default</p><button id="confirm-default" onclick="window.confirmClicks++">Set as default</button>';
                document.body.append(popup);
            };
            const action=document.querySelector('#target-menu [role=menuitem]');
            action.id='menu-action';action.setAttribute('aria-labelledby','dynamic-action-label');
            action.innerHTML='<span id="dynamic-action-label">Set as default</span>';
            action.onclick=()=>{window.defaultClicks++;document.getElementById('target-menu').hidden=true;window.showConfirm()};
        }''')
        self.expected_more=1;self.expected_default=0

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks'),self.expected_more)
        self.assertEqual(self.page.evaluate('window.defaultClicks'),self.expected_default)
        self.assertEqual(self.page.evaluate('window.itemClicks+window.wrongClicks+window.confirmClicks'),0)
        self.page.close()

    def run_step(self, before_default=None):
        return check_tail_menu_and_default(self.page,self.parameters,timeout=0.45,before_default_click=before_default)

    def assert_stops(self, attempted=False):
        with self.assertRaises(CardMenuReview) as failure:self.run_step()
        self.assertTrue(failure.exception.click_attempted)
        self.assertEqual(failure.exception.default_click_attempted,attempted)

    def change_confirmation(self, script):
        self.page.evaluate('''body=>{const original=window.showConfirm;window.showConfirm=()=>{
            original();new Function('popup',body)(document.getElementById('confirmation'));
        }}''',script)

    def test_dynamic_label_menu_action_clicked_once_then_confirmation_preserved(self):
        self.expected_default=1;recorded=[]
        result=self.run_step(lambda:recorded.append(self.page.evaluate('window.defaultClicks')))
        self.assertEqual(recorded,[0]);self.assertEqual(result['status'],'default_confirmation_ready')
        self.assertTrue(result['confirmation_ready']);self.assertFalse(result['default_confirmed'])
        self.assertTrue(self.page.locator('#confirmation').is_visible())

    def test_unrelated_set_default_is_not_clicked(self):
        self.page.locator('#more').evaluate('''e=>e.onclick=()=>{window.moreClicks++;document.getElementById('target-menu').hidden=false;
            document.body.insertAdjacentHTML('beforeend','<div role=menuitem onclick="window.wrongClicks++">Set as default</div>')}
        ''')
        self.expected_default=1;self.assertTrue(self.run_step()['confirmation_ready'])

    def test_duplicate_action_in_controlled_menu_stops(self):
        self.page.locator('#target-menu').evaluate("e=>e.insertAdjacentHTML('beforeend','<div role=menuitem>Set as default</div>')")
        self.assert_stops()

    def test_missing_action_stops_without_clicking_edit_or_remove(self):
        self.page.locator('#dynamic-action-label').evaluate("e=>e.textContent='Edit'")
        self.assert_stops()

    def test_disabled_action_is_not_clicked(self):
        self.page.locator('#menu-action').evaluate("e=>e.setAttribute('aria-disabled','true')")
        self.assert_stops()

    def test_action_waits_until_enabled(self):
        self.page.locator('#more').evaluate('''e=>e.onclick=()=>{window.moreClicks++;document.getElementById('target-menu').hidden=false;
            const action=document.getElementById('menu-action');action.setAttribute('aria-disabled','true');setTimeout(()=>action.removeAttribute('aria-disabled'),120)}''')
        self.expected_default=1;self.assertTrue(self.run_step()['confirmation_ready'])

    def test_confirmation_can_load_later(self):
        self.page.locator('#menu-action').evaluate("e=>e.onclick=()=>{window.defaultClicks++;document.getElementById('target-menu').hidden=true;setTimeout(window.showConfirm,120)}")
        self.expected_default=1;self.assertTrue(self.run_step()['confirmation_ready'])

    def test_wrong_confirmation_card_stops_without_confirming(self):
        self.change_confirmation("popup.querySelector('p').textContent='Set Visa ···· 9999 as your default'")
        self.expected_default=1;self.assert_stops(True)

    def test_duplicate_confirmation_stops(self):
        self.change_confirmation('popup.after(popup.cloneNode(true))')
        self.expected_default=1;self.assert_stops(True)

    def test_known_confirmation_without_dialog_role_is_supported(self):
        self.change_confirmation("popup.removeAttribute('role')")
        self.expected_default=1;self.assertTrue(self.run_step()['confirmation_ready'])

    def test_disabled_confirmation_button_is_left_untouched(self):
        self.change_confirmation("popup.querySelector('#confirm-default').disabled=true")
        self.expected_default=1;self.assertTrue(self.run_step()['confirmation_ready'])

    def test_missing_confirmation_never_repeats_menu_action(self):
        self.page.locator('#menu-action').evaluate('e=>e.onclick=()=>window.defaultClicks++')
        self.expected_default=1;self.assert_stops(True)

    def test_verification_input_is_preserved_without_filling_or_confirming(self):
        self.change_confirmation("popup.insertAdjacentHTML('beforeend','<input aria-label=Code>')")
        self.expected_default=1;self.assert_stops(True)
        self.assertEqual(self.page.locator('input').input_value(),'')

    def test_confirmation_error_is_redacted_and_not_retried(self):
        self.change_confirmation("popup.insertAdjacentHTML('beforeend','<div role=alert>Private error</div>')")
        self.expected_default=1;self.assert_stops(True)

    def test_action_click_exception_is_not_retried(self):
        real_locator=self.page.locator
        action=Mock();action.count.return_value=1;action.is_enabled.return_value=True
        action.get_attribute.return_value=None;action.click.side_effect=PlaywrightError('private browser content')
        def locate(selector):
            if selector.startswith('[data-billing-default-action='):
                wrapped=Mock();wrapped.and_.return_value=action;return wrapped
            return real_locator(selector)
        with patch.object(self.page,'locator',side_effect=locate):
            with self.assertRaises(CardMenuReview) as failure:self.run_step()
        self.assertTrue(failure.exception.default_click_attempted)
        self.assertNotIn('private browser content',str(failure.exception));action.click.assert_called_once()


class CardConfirmationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start();cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.engine.stop()

    def setUp(self):
        CardDefaultMenuTests.setUp(self)
        self.expected_default=1;self.expected_confirm=0
        self.page.evaluate('''()=>{
            window.doneClicks=0;
            window.showSuccess=()=>{
                const popup=document.createElement('div');popup.id='success';popup.setAttribute('role','dialog');
                popup.innerHTML='<span data-surface="/bizweb:billing_hub/wizard:make_primary"><h2>Visa ···· 1111 is now your default</h2><button onclick="window.doneClicks++">Done</button></span>';
                document.body.append(popup);
            };
        }''')
        self.change_confirmation('''popup.querySelector('#confirm-default').onclick=()=>{
            window.confirmClicks++;popup.hidden=true;window.showSuccess();
        }''')

    change_confirmation=CardDefaultMenuTests.change_confirmation

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks'),1)
        self.assertEqual(self.page.evaluate('window.defaultClicks'),self.expected_default)
        self.assertEqual(self.page.evaluate('window.confirmClicks'),self.expected_confirm)
        self.assertEqual(self.page.evaluate('window.itemClicks+window.wrongClicks+window.doneClicks'),0)
        self.page.close()

    def run_step(self,callback=None):
        return check_tail_and_submit_default(self.page,self.parameters,timeout=0.45,
                                             before_confirmation_click=callback)

    def assert_stops(self,attempted=False):
        with self.assertRaises(CardMenuReview) as failure:self.run_step()
        self.assertEqual(failure.exception.confirmation_click_attempted,attempted)
        return failure.exception

    def test_full_flow_submits_once_and_preserves_success_done_without_default_check(self):
        self.expected_confirm=1;recorded=[]
        result=self.run_step(lambda:recorded.append(self.page.evaluate('window.confirmClicks')))
        self.assertEqual(recorded,[0]);self.assertEqual(result['status'],'default_success_ready')
        self.assertTrue(result['confirmation_clicked']);self.assertTrue(result['default_success_ready'])
        self.assertFalse(result['done_clicked']);self.assertFalse(result['default_confirmed'])
        self.assertTrue(self.page.locator('#success').is_visible())
        self.assertEqual(self.page.locator('#other').inner_text().count('Default'),1)

    def test_actual_span_inside_role_button_and_no_dialog_role_are_supported(self):
        self.change_confirmation('''popup.removeAttribute('role');
            const old=popup.querySelector('#confirm-default'),button=document.createElement('div');
            button.id=old.id;button.setAttribute('role','button');button.tabIndex=0;
            button.innerHTML='<span>Set as default</span>';button.onclick=old.onclick;old.replaceWith(button);
        ''')
        self.expected_confirm=1;self.assertTrue(self.run_step()['default_success_ready'])

    def test_unrelated_set_default_button_is_untouched(self):
        self.page.evaluate('''()=>document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.wrongClicks++">Set as default</button>')''')
        self.expected_confirm=1;self.run_step()

    def test_disabled_confirm_stops_without_submission(self):
        self.change_confirmation("popup.querySelector('#confirm-default').disabled=true")
        self.assert_stops()

    def test_disabled_confirm_waits_until_enabled(self):
        self.change_confirmation("const b=popup.querySelector('#confirm-default');b.disabled=true;setTimeout(()=>b.disabled=false,120)")
        self.expected_confirm=1;self.run_step()

    def test_busy_confirm_is_not_clicked(self):
        self.change_confirmation("popup.querySelector('#confirm-default').setAttribute('aria-busy','true')")
        self.assert_stops()

    def test_confirmation_tail_changed_while_waiting_stops(self):
        self.change_confirmation('''popup.querySelector('#confirm-default').disabled=true;
            setTimeout(()=>{popup.querySelector('p').textContent='Set Visa ···· 9999 as your default';popup.querySelector('#confirm-default').disabled=false},120)''')
        self.assert_stops()

    def test_duplicate_confirmation_buttons_stop(self):
        self.change_confirmation("popup.insertAdjacentHTML('beforeend','<button>Set as default</button>')")
        self.assert_stops()

    def test_persistence_failure_before_click_stops_without_submitting(self):
        callback=Mock(side_effect=RuntimeError('private persistence error'))
        with self.assertRaises(CardMenuReview) as failure:self.run_step(callback)
        self.assertFalse(failure.exception.confirmation_click_attempted)
        self.assertNotIn('private persistence error',str(failure.exception));callback.assert_called_once()

    def test_slow_success_waits_without_repeating_confirmation(self):
        self.change_confirmation('''popup.querySelector('#confirm-default').onclick=()=>{
            window.confirmClicks++;setTimeout(()=>{popup.hidden=true;window.showSuccess()},120)
        }''')
        self.expected_confirm=1;self.run_step()

    def test_success_reuses_confirmation_dom_and_button_without_clicking_done(self):
        self.change_confirmation('''popup.setAttribute('data-surface','/bizweb:billing_hub/wizard:make_primary');
            popup.querySelector('#confirm-default').onclick=function(){window.confirmClicks++;
                popup.querySelector('h2').textContent='Visa ···· 1111 is now your default';popup.querySelector('p').remove();
                this.textContent='Done';this.onclick=()=>window.doneClicks++;
            }''')
        self.expected_confirm=1;self.run_step()

    def test_wrong_success_tail_stops_after_submission(self):
        self.page.evaluate('''()=>{const original=window.showSuccess;window.showSuccess=()=>{
            original();document.querySelector('#success h2').textContent='Visa ···· 9999 is now your default'
        }}''')
        self.expected_confirm=1;self.assert_stops(True)

    def test_duplicate_success_dialogs_stop_after_submission(self):
        self.page.evaluate('''()=>{const original=window.showSuccess;window.showSuccess=()=>{
            original();const popup=document.getElementById('success');popup.after(popup.cloneNode(true))
        }}''')
        self.expected_confirm=1;self.assert_stops(True)

    def test_server_error_after_submit_is_redacted_and_never_retried(self):
        self.change_confirmation('''popup.querySelector('#confirm-default').onclick=()=>{
            window.confirmClicks++;popup.insertAdjacentHTML('beforeend','<div role=alert>Private failure</div>')
        }''')
        self.expected_confirm=1;self.assertNotIn('Private failure',str(self.assert_stops(True)))

    def test_verification_after_submit_is_preserved_without_filling(self):
        self.change_confirmation('''popup.querySelector('#confirm-default').onclick=()=>{
            window.confirmClicks++;popup.insertAdjacentHTML('beforeend','<input aria-label=Code>')
        }''')
        self.expected_confirm=1;self.assert_stops(True)
        self.assertEqual(self.page.locator('input').input_value(),'')

    def test_loading_timeout_never_repeats_submit(self):
        self.change_confirmation("popup.querySelector('#confirm-default').onclick=()=>window.confirmClicks++")
        self.expected_confirm=1;self.assert_stops(True)

    def test_popup_disappearance_alone_is_not_success(self):
        self.change_confirmation("popup.querySelector('#confirm-default').onclick=()=>{window.confirmClicks++;popup.remove()}")
        self.expected_confirm=1;self.assert_stops(True)

    def test_page_account_change_after_submit_stops(self):
        self.change_confirmation('''popup.querySelector('#confirm-default').onclick=()=>{
            window.confirmClicks++;history.replaceState({},'',location.href.replace('asset_id=123','asset_id=999'))
        }''')
        self.expected_confirm=1;self.assert_stops(True)

    def test_browser_click_exception_is_redacted_and_not_retried(self):
        real_locator=self.page.locator
        button=Mock();button.count.return_value=1;button.is_enabled.return_value=True
        button.get_attribute.return_value=None;button.click.side_effect=PlaywrightError('private browser error')
        def locate(selector):
            if selector.startswith('[data-billing-default-confirm='):
                wrapped=Mock();wrapped.and_.return_value=button;return wrapped
            return real_locator(selector)
        with patch.object(self.page,'locator',side_effect=locate):
            failure=self.assert_stops(True)
        self.assertNotIn('private browser error',str(failure));button.click.assert_called_once()


class CardDoneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start();cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.engine.stop()

    def setUp(self):
        CardConfirmationTests.setUp(self)
        self.expected_confirm=1;self.expected_done=0
        self.change_success("popup.querySelector('button').onclick=()=>{window.doneClicks++;popup.remove()}")

    change_confirmation=CardDefaultMenuTests.change_confirmation

    def change_success(self,script):
        self.page.evaluate('''body=>{const original=window.showSuccess;window.showSuccess=()=>{
            original();new Function('popup',body)(document.getElementById('success'));
        }}''',script)

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks'),1)
        self.assertEqual(self.page.evaluate('window.defaultClicks'),1)
        self.assertEqual(self.page.evaluate('window.confirmClicks'),self.expected_confirm)
        self.assertEqual(self.page.evaluate('window.doneClicks'),self.expected_done)
        self.assertEqual(self.page.evaluate('window.itemClicks+window.wrongClicks'),0)
        self.page.close()

    def run_step(self,callback=None):
        return check_tail_and_close_success(self.page,self.parameters,timeout=0.45,before_done_click=callback)

    def assert_stops(self,attempted=False):
        with self.assertRaises(CardMenuReview) as failure:self.run_step()
        self.assertTrue(failure.exception.confirmation_click_attempted)
        self.assertEqual(failure.exception.done_click_attempted,attempted)
        return failure.exception

    def test_full_flow_clicks_done_once_and_closes_without_default_verification(self):
        self.expected_done=1;recorded=[]
        result=self.run_step(lambda:recorded.append(self.page.evaluate('window.doneClicks')))
        self.assertEqual(recorded,[0]);self.assertEqual(result['status'],'default_done_closed')
        self.assertTrue(result['done_clicked']);self.assertTrue(result['success_closed'])
        self.assertFalse(result['default_confirmed'])
        self.assertEqual(self.page.locator('#success').count(),0)
        # 旧卡标记仍在，证明本步骤没有提前加入最终默认状态核查。
        self.assertIn('Default',self.page.locator('#other').inner_text())

    def test_user_span_button_in_display_contents_surface_without_dialog_role(self):
        self.change_success('''popup.removeAttribute('role');const surface=popup.querySelector('[data-surface]');
            surface.style.display='contents';const old=surface.querySelector('button'),button=document.createElement('div');
            button.setAttribute('role','button');button.tabIndex=0;button.innerHTML='<span>Done</span>';
            button.onclick=old.onclick;old.replaceWith(button);
        ''')
        self.expected_done=1;self.assertTrue(self.run_step()['success_closed'])

    def test_unrelated_page_done_is_untouched(self):
        self.page.evaluate('''()=>document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.wrongClicks++">Done</button>')''')
        self.expected_done=1;self.run_step()

    def test_disabled_done_is_not_clicked(self):
        self.change_success("popup.querySelector('button').disabled=true")
        self.assert_stops()

    def test_done_waits_until_enabled(self):
        self.change_success("const b=popup.querySelector('button');b.disabled=true;setTimeout(()=>b.disabled=false,120)")
        self.expected_done=1;self.run_step()

    def test_busy_done_is_not_clicked(self):
        self.change_success("popup.querySelector('button').setAttribute('aria-busy','true')")
        self.assert_stops()

    def test_tail_changes_while_waiting_stops_before_done(self):
        self.change_success('''popup.querySelector('button').disabled=true;setTimeout(()=>{
            popup.querySelector('h2').textContent='Visa ···· 9999 is now your default';popup.querySelector('button').disabled=false
        },120)''')
        self.assert_stops()

    def test_duplicate_done_buttons_stop_before_click(self):
        self.change_success("popup.querySelector('[data-surface]').insertAdjacentHTML('beforeend','<button>Done</button>')")
        self.assert_stops()

    def test_persistence_failure_prevents_done_click(self):
        callback=Mock(side_effect=RuntimeError('private persistence failure'))
        with self.assertRaises(CardMenuReview) as failure:self.run_step(callback)
        self.assertFalse(failure.exception.done_click_attempted)
        self.assertNotIn('private persistence failure',str(failure.exception));callback.assert_called_once()

    def test_slow_close_does_not_repeat_done(self):
        self.change_success("popup.querySelector('button').onclick=()=>{window.doneClicks++;setTimeout(()=>popup.remove(),120)}")
        self.expected_done=1;self.run_step()

    def test_hidden_success_surface_is_closed(self):
        self.change_success("popup.querySelector('button').onclick=()=>{window.doneClicks++;popup.hidden=true}")
        self.expected_done=1;self.assertTrue(self.run_step()['success_closed'])

    def test_done_timeout_never_repeats_click(self):
        self.change_success("popup.querySelector('button').onclick=()=>window.doneClicks++")
        self.expected_done=1;self.assert_stops(True)

    def test_blank_visible_dialog_is_not_closed(self):
        self.change_success("popup.querySelector('button').onclick=()=>{window.doneClicks++;popup.innerHTML='<p>Loading</p>'}")
        self.expected_done=1;self.assert_stops(True)

    def test_visible_surface_without_dialog_role_is_not_closed(self):
        self.change_success('''popup.removeAttribute('role');popup.querySelector('[data-surface]').style.display='contents';
            popup.querySelector('button').onclick=()=>{window.doneClicks++;
                popup.querySelector('[data-surface]').innerHTML='<div>Loading</div>'}
        ''')
        self.expected_done=1;self.assert_stops(True)

    def test_new_dialog_after_done_is_not_treated_as_closed(self):
        self.change_success('''popup.querySelector('button').onclick=()=>{window.doneClicks++;popup.remove();
            document.body.insertAdjacentHTML('beforeend','<div role=dialog><input aria-label=Code></div>')}
        ''')
        self.expected_done=1;self.assert_stops(True)
        self.assertEqual(self.page.locator('input').input_value(),'')

    def test_page_account_change_after_done_stops(self):
        self.change_success('''popup.querySelector('button').onclick=()=>{window.doneClicks++;popup.remove();
            history.replaceState({},'',location.href.replace('asset_id=123','asset_id=999'))}
        ''')
        self.expected_done=1;self.assert_stops(True)

    def test_done_browser_exception_is_redacted_and_not_retried(self):
        real_locator=self.page.locator
        button=Mock();button.count.return_value=1;button.is_enabled.return_value=True
        button.get_attribute.return_value=None;button.click.side_effect=PlaywrightError('private browser content')
        def locate(selector):
            if selector.startswith('[data-billing-default-done='):
                wrapped=Mock();wrapped.and_.return_value=button;return wrapped
            return real_locator(selector)
        with patch.object(self.page,'locator',side_effect=locate):failure=self.assert_stops(True)
        self.assertNotIn('private browser content',str(failure));button.click.assert_called_once()


class CardDefaultVerifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start();cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.engine.stop()

    def setUp(self):
        self.parameters=check_parameters(dict(code='123',bm_code='456',environment_ids=['env-a'],card_last4='1111'))
        self.page=self.browser.new_page();self.page.route('**/*',lambda route:route.fulfill(body='<html></html>'))
        self.page.goto(payment_url(self.parameters));self.page.set_content(MENU_FIXTURE)
        self.prior=dict(status='default_done_closed',matched=True,success_closed=True,done_clicked=True,
                       done_click_attempted=True,confirmation_clicked=True)

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks+window.itemClicks+window.wrongClicks'),0)
        self.page.close()

    def set_target_default(self):
        self.page.evaluate('''()=>{document.querySelector('#other span').remove();
            document.getElementById('target').insertAdjacentHTML('beforeend','<span id=target-default><span>Default</span></span>')}''')

    def run_verify(self):return verify_target_default(self.page,self.parameters,self.prior,timeout=0.45)

    def assert_review(self):
        with self.assertRaises(CardDefaultReview) as failure:self.run_verify()
        self.assertTrue(failure.exception.done_click_attempted)
        return failure.exception

    def test_unique_target_default_and_old_marker_removed_pass_without_clicks(self):
        self.set_target_default();result=self.run_verify()
        self.assertEqual(result['status'],'default_verified');self.assertTrue(result['default_confirmed'])
        self.assertTrue(result['target_is_default']);self.assertEqual(result['default_count'],1)
        self.assertEqual(result['other_default_count'],0)

    def test_expiry_is_irrelevant_and_need_not_exist(self):
        self.set_target_default();self.page.locator('#target span').first.evaluate('e=>e.remove()')
        self.assertTrue(self.run_verify()['default_confirmed'])

    def test_global_and_business_scope_default_do_not_count(self):
        self.set_target_default()
        self.page.evaluate("()=>document.body.insertAdjacentHTML('beforeend','<section><span>Default</span><div role=listitem>Visa ···· 1111</div></section>')")
        self.assertTrue(self.run_verify()['default_confirmed'])

    def test_hidden_old_default_is_ignored(self):
        self.page.locator('#other span').first.evaluate("e=>e.hidden=true")
        self.page.locator('#target').evaluate("e=>e.insertAdjacentHTML('beforeend','<span>Default</span>')")
        self.assertTrue(self.run_verify()['default_confirmed'])

    def test_other_card_default_still_visible_is_not_success(self):
        self.page.locator('#target').evaluate("e=>e.insertAdjacentHTML('beforeend','<span>Default</span>')")
        self.assert_review()

    def test_old_default_disappears_later_without_repeating_setting(self):
        self.page.locator('#target').evaluate("e=>e.insertAdjacentHTML('beforeend','<span>Default</span>')")
        self.page.evaluate("()=>setTimeout(()=>document.querySelector('#other span').remove(),120)")
        self.assertTrue(self.run_verify()['default_confirmed'])

    def test_default_only_on_other_card_never_passes(self):self.assert_review()

    def test_target_default_missing_with_no_default_never_passes(self):
        self.page.locator('#other span').first.evaluate('e=>e.remove()');self.assert_review()

    def test_target_duplicate_tail_stops_even_if_one_is_default(self):
        self.set_target_default();self.page.locator('#other [role=listitem]').evaluate("e=>e.textContent='Visa ···· 1111'")
        self.assert_review()

    def test_two_default_badges_on_target_stop(self):
        self.set_target_default();self.page.locator('#target').evaluate("e=>e.insertAdjacentHTML('beforeend','<span>Default</span>')")
        self.assert_review()

    def test_unrecognized_card_does_not_prove_other_defaults_absent(self):
        self.set_target_default();self.page.locator('#other [role=listitem]').evaluate("e=>e.textContent='Loading card'")
        self.assert_review()

    def test_loading_list_waits_then_verifies(self):
        self.set_target_default();self.page.locator('#cards').evaluate("e=>{e.setAttribute('aria-busy','true');setTimeout(()=>e.removeAttribute('aria-busy'),120)}")
        self.assertTrue(self.run_verify()['default_confirmed'])

    def test_persistent_loading_never_passes(self):
        self.set_target_default();self.page.locator('#cards').evaluate("e=>e.setAttribute('aria-busy','true')")
        self.assert_review()

    def test_wrong_selected_account_never_passes(self):
        self.set_target_default();self.page.locator('[role=combobox]').evaluate("e=>e.setAttribute('aria-label','Wrong (999)')")
        self.assert_review()

    def test_wrong_tab_never_passes(self):
        self.set_target_default();self.page.locator('[role=tab]').evaluate("e=>e.setAttribute('aria-selected','false')")
        self.assert_review()

    def test_wrong_url_never_passes(self):
        self.set_target_default();self.page.evaluate("()=>history.replaceState({},'',location.href.replace('asset_id=123','asset_id=999'))")
        self.assert_review()

    def test_dialog_never_passes(self):
        self.set_target_default();self.page.evaluate("()=>document.body.insertAdjacentHTML('beforeend','<div role=dialog>Verification</div>')")
        self.assert_review()

    def test_residual_success_without_dialog_role_never_passes(self):
        self.set_target_default();self.page.evaluate('''()=>document.body.insertAdjacentHTML('beforeend',
            '<div data-surface="/bizweb:billing_hub/wizard:make_primary"><h2>Visa ···· 1111 is now your default</h2><button>Done</button></div>')''')
        self.assert_review()

    def test_browser_failure_is_redacted(self):
        with patch.object(self.page,'evaluate',side_effect=PlaywrightError('private browser content')):
            failure=self.assert_review()
        self.assertNotIn('private browser content',str(failure))

    def test_not_matched_coordinator_does_not_start_verification(self):
        with patch('billing_card_check.check_tail_and_close_success',return_value=dict(matched=False,status='not_matched')), \
                patch('billing_card_check.verify_target_default') as verifier:
            self.assertFalse(check_tail_and_verify_default(self.page,self.parameters)['matched'])
            verifier.assert_not_called()


class CardDefaultFullFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine=sync_playwright().start();cls.browser=cls.engine.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.engine.stop()

    def setUp(self):CardDoneTests.setUp(self)
    change_success=CardDoneTests.change_success
    change_confirmation=CardDefaultMenuTests.change_confirmation

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks'),1)
        self.assertEqual(self.page.evaluate('window.defaultClicks'),1)
        self.assertEqual(self.page.evaluate('window.confirmClicks'),1)
        self.assertEqual(self.page.evaluate('window.doneClicks'),1)
        self.assertEqual(self.page.evaluate('window.wrongClicks+window.itemClicks'),0)
        self.page.close()

    def test_entire_flow_waits_for_final_markers_and_clicks_each_once(self):
        self.change_success('''popup.querySelector('button').onclick=()=>{window.doneClicks++;popup.remove();
            setTimeout(()=>{document.querySelector('#other span').remove();
                document.getElementById('target').insertAdjacentHTML('beforeend','<span>Default</span>')},120)}''')
        result=check_tail_and_verify_default(self.page,self.parameters,timeout=0.45)
        self.assertEqual(result['status'],'default_verified');self.assertTrue(result['default_confirmed'])

    def test_final_marker_failure_never_repeats_prior_browser_steps(self):
        with self.assertRaises(CardDefaultReview):check_tail_and_verify_default(self.page,self.parameters,timeout=0.45)


if __name__=='__main__':unittest.main()
