"""默认卡设置的离线页面测试；不访问真实账户，不使用真实卡片。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from billing_card_default import BillingCardDefaultReview, set_card_as_default


FIXTURE = '''<!doctype html>
<section><div role="listitem">Visa ···· 1111</div><span>Expires 4/29</span>
<button aria-haspopup="menu" onclick="window.wrongClicks++">More options</button></section>
<div data-pagelet="BillingHubPaymentMethodsBillableAccountCard">
  <div role="tab" aria-label="Ad accounts" aria-selected="true">Ad accounts</div>
  <div role="combobox" aria-labelledby="random-account-label"><div id="random-account-label">Example account (123)</div></div>
  <div id="grid">
    <div id="old-card"><div><div role="listitem"><span>Visa ···· 2222</span></div>
      <span class="default"><div>Default</div><div hidden role="status">Default</div></span><span>Expires 7/31</span></div>
      <button aria-haspopup="menu" aria-controls="old-menu" onclick="window.wrongClicks++"><svg></svg>More options</button>
    </div>
    <div id="new-card"><div><div role="listitem"><span>Visa ···· 1111</span></div><span>Expires 4/29</span></div>
      <div><button id="more" aria-haspopup="menu" aria-controls="random-menu" aria-expanded="false"><span hidden>More options</span><svg></svg></button></div>
    </div>
  </div>
</div>
<div id="random-menu" role="menu" hidden>
  <div id="set-default" role="menuitem" tabindex="0" aria-labelledby="dynamic-action-label"><span id="dynamic-action-label">Set as default</span></div>
  <div role="menuitem" onclick="window.wrongClicks++">Remove</div>
</div>
<script>
window.moreClicks=window.defaultClicks=window.confirmationClicks=window.defaultDoneClicks=window.wrongClicks=0;
window.confirmDefault=()=>{
  document.querySelectorAll('#grid .default').forEach(e=>e.remove());
  document.querySelector('#new-card>div').insertAdjacentHTML('beforeend','<span class="default">Default</span>');
  document.getElementById('random-menu').hidden=true;
};
document.getElementById('more').onclick=function(){
  window.moreClicks++;this.setAttribute('aria-expanded','true');document.getElementById('random-menu').hidden=false;
};
window.showConfirmation=()=>{
  document.getElementById('random-menu').hidden=true;
  const popup=document.createElement('div');popup.id='confirmation';popup.setAttribute('role','dialog');
  popup.innerHTML='<h2>Update payment method</h2><button aria-label="Close">Close</button><p>Set Visa ···· 1111 as your default</p><button id="confirm-default">Set as default</button>';
  popup.querySelector('#confirm-default').onclick=()=>{window.confirmationClicks++;popup.hidden=true;window.showSuccess()};
  document.body.append(popup);
};
window.showSuccess=()=>{
  const popup=document.createElement('span');popup.id='default-success';
  popup.style.display='contents';popup.setAttribute('data-surface','/bizweb:billing_hub/wizard:make_primary');
  popup.innerHTML='<div data-pagelet="BillingWebWizardWrapper"><button aria-label="Close">Close</button><svg title="Success"><title>Success</title></svg><span id="success-title">Visa ···· 1111 is now your default</span><p>Your Visa ···· 1111 will be charged first.</p><div role="button" tabindex="0" id="default-done"><span>Done</span></div></div>';
  popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;window.confirmDefault()};
  document.body.append(popup);
};
document.getElementById('set-default').onclick=()=>{window.defaultClicks++;window.showConfirmation()};
</script>'''


class BillingCardDefaultTests(unittest.TestCase):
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
        self.page.route('**/*', lambda route: route.fulfill(body='<html></html>'))
        self.url = 'https://business.facebook.com/latest/billing_hub/payment_methods?asset_id=123&business_id=456&payment_account_id=123'
        self.page.goto(self.url)
        self.page.set_content(FIXTURE)
        self.parameters = {'asset_id': '123', 'business_id': '456', 'payment_account_id': '123',
                           'card_number': '4'+'1'*15, 'expiry': '04/29', 'cvv': '0'*3}
        self.expected_more = self.expected_default = 0
        self.expected_confirmation = 0
        self.expected_done = 0
        self.expected_old_cards = 1

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.moreClicks'), self.expected_more)
        self.assertEqual(self.page.evaluate('window.defaultClicks'), self.expected_default)
        self.assertEqual(self.page.evaluate('window.confirmationClicks'), self.expected_confirmation)
        self.assertEqual(self.page.evaluate('window.defaultDoneClicks'), self.expected_done)
        self.assertEqual(self.page.evaluate('window.wrongClicks'), 0)
        self.assertEqual(self.page.locator('#old-card').count(), self.expected_old_cards)
        self.page.close()

    def run_default(self):
        return set_card_as_default(self.page, self.parameters, timeout=0.5, loading_timeout=0.5)

    def assert_stops(self):
        with self.assertRaises(BillingCardDefaultReview) as failure:
            self.run_default()
        for field in ('card_number', 'expiry', 'cvv'):
            self.assertNotIn(self.parameters[field], str(failure.exception))
        self.assertIsNone(failure.exception.__cause__)

    def test_scoped_tail_expiry_confirmation_done_and_default_markers_confirm_success(self):
        self.expected_more = self.expected_default = 1
        self.expected_confirmation = 1
        self.expected_done = 1
        result = self.run_default()
        self.assertTrue(result['matching_card_confirmed'])
        self.assertTrue(result['default_confirmed'])
        self.assertTrue(result['default_done_clicked'])
        self.assertTrue(result['other_defaults_cleared'])
        self.assertTrue(result['default_clicked'])
        self.assertTrue(result['confirmation_clicked'])
        self.assertEqual(result['confirmation_step'], 'dialog_exited')
        self.assertEqual(result['binding_status'], 'success')
        self.assertEqual(self.page.locator('#old-card .default').count(), 0)
        for field in ('card_number', 'expiry', 'cvv'):
            self.assertNotIn(self.parameters[field], str(result))

    def test_already_default_skips_menu_and_action(self):
        self.page.evaluate('window.confirmDefault()')
        result = self.run_default()
        self.assertTrue(result['default_confirmed'])
        self.assertFalse(result['default_done_clicked'])
        self.assertTrue(result['already_default'])
        self.assertFalse(result['default_clicked'])
        self.assertFalse(result['menu_clicked'])

    def test_same_tail_with_different_expiry_selects_only_correct_card(self):
        self.page.locator('#old-card [role=listitem] span').evaluate("e=>e.textContent='Visa ···· 1111'")
        self.expected_more = self.expected_default = 1
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def test_duplicate_tail_and_expiry_stops_without_click(self):
        self.page.locator('#old-card [role=listitem] span').evaluate("e=>e.textContent='Visa ···· 1111'")
        self.page.locator('#old-card span').last.evaluate("e=>e.textContent='Expires 04/29'")
        self.assert_stops()

    def test_wrong_expiry_stops_without_click(self):
        self.parameters['expiry'] = '05/29'
        self.assert_stops()

    def test_wrong_tail_stops_without_click(self):
        self.parameters['card_number'] = '4'+'3'*15
        self.assert_stops()

    def test_wrong_task_url_stops_without_click(self):
        self.parameters['business_id'] = '999'
        self.assert_stops()

    def test_duplicate_account_query_stops_without_click(self):
        self.page.goto(self.url+'&asset_id=999')
        self.page.set_content(FIXTURE)
        self.assert_stops()

    def test_wrong_selected_account_stops_without_click(self):
        self.page.locator('#random-account-label').evaluate("e=>e.textContent='Other account (999)'")
        self.assert_stops()

    def test_wrong_asset_tab_stops_without_click(self):
        self.page.get_by_role('tab', name='Ad accounts').evaluate("e=>e.setAttribute('aria-selected','false')")
        self.assert_stops()

    def test_duplicate_account_scopes_stop_without_click(self):
        self.page.evaluate("() => {const root=document.querySelector('[data-pagelet]');root.after(root.cloneNode(true))}")
        self.expected_old_cards = 2
        self.assert_stops()

    def test_disabled_more_stops_without_click(self):
        self.page.locator('#more').evaluate("e=>e.disabled=true")
        self.assert_stops()

    def test_missing_controlled_menu_reference_stops_without_click(self):
        self.page.locator('#more').evaluate("e=>e.removeAttribute('aria-controls')")
        self.assert_stops()

    def test_preexisting_menu_stops_without_click(self):
        self.page.evaluate("document.getElementById('random-menu').hidden=false")
        self.assert_stops()

    def test_unrelated_visible_menuitem_is_not_selected(self):
        self.page.locator('#more').evaluate('''e=>e.onclick=function(){
            window.moreClicks++;document.getElementById('random-menu').hidden=false;
            document.body.insertAdjacentHTML('beforeend','<div role="menuitem" onclick="window.wrongClicks++">Set as default</div>');
        }''')
        self.expected_more = self.expected_default = 1
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def test_duplicate_action_in_controlled_menu_stops_after_one_menu_click(self):
        self.page.locator('#random-menu').evaluate("e=>e.insertAdjacentHTML('beforeend','<div role=menuitem>Set as default</div>')")
        self.expected_more = 1
        self.assert_stops()

    def test_disabled_action_stops_after_one_menu_click(self):
        self.page.locator('#set-default').evaluate("e=>e.setAttribute('aria-disabled','true')")
        self.expected_more = 1
        self.assert_stops()

    def test_menu_for_other_card_cannot_replace_controlled_menu(self):
        self.page.locator('#more').evaluate('''e=>e.onclick=function(){
            window.moreClicks++;
            document.body.insertAdjacentHTML('beforeend','<div role="menu"><div role="menuitem" onclick="window.wrongClicks++">Set as default</div></div>');
        }''')
        self.expected_more = 1
        self.assert_stops()

    def test_account_change_after_menu_open_stops_without_setting_default(self):
        self.page.locator('#more').evaluate('''e=>e.onclick=function(){
            window.moreClicks++;document.getElementById('random-menu').hidden=false;
            document.getElementById('random-account-label').textContent='Other account (999)';
        }''')
        self.expected_more = 1
        self.assert_stops()

    def test_missing_confirmation_never_repeats_menu_action(self):
        self.page.locator('#set-default').evaluate('e=>e.onclick=()=>window.defaultClicks++')
        self.expected_more = self.expected_default = 1
        self.assert_stops()

    def test_unknown_confirmation_dialog_stops_after_one_menu_action(self):
        self.page.locator('#set-default').evaluate('''e=>e.onclick=()=>{
            window.defaultClicks++;document.body.insertAdjacentHTML('beforeend','<div role="dialog"><button>Confirm</button></div>');
        }''')
        self.expected_more = self.expected_default = 1
        self.assert_stops()

    def test_default_markers_cannot_replace_required_confirmation(self):
        self.page.locator('#set-default').evaluate('''e=>e.onclick=()=>{
            window.defaultClicks++;document.querySelector('#new-card>div').insertAdjacentHTML('beforeend','<span class="default">Default</span>');
        }''')
        self.expected_more = self.expected_default = 1
        self.assert_stops()

    def test_card_menu_and_confirmation_can_load_asynchronously(self):
        self.page.locator('#new-card').evaluate('''e=>{
            e.hidden=true;setTimeout(()=>e.hidden=false,100);
            document.getElementById('more').onclick=()=>{
                window.moreClicks++;setTimeout(()=>document.getElementById('random-menu').hidden=false,100);
            };
            document.getElementById('set-default').onclick=()=>{
                window.defaultClicks++;setTimeout(window.showConfirmation,100);
            };
        }''')
        self.expected_more = self.expected_default = 1
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def setup_confirmation_change(self, body):
        self.page.locator('#set-default').evaluate('''(e,body)=>e.onclick=()=>{
            window.defaultClicks++;window.showConfirmation();
            const popup=document.getElementById('confirmation');
            new Function('popup',body)(popup);
        }''', body)
        self.expected_more = self.expected_default = 1

    def test_wrong_confirmation_tail_blocks_final_click(self):
        self.setup_confirmation_change("popup.querySelector('p').textContent='Set Visa ···· 9999 as your default'")
        self.assert_stops()

    def test_duplicate_confirmation_buttons_block_final_click(self):
        self.setup_confirmation_change("popup.insertAdjacentHTML('beforeend','<button>Set as default</button>')")
        self.assert_stops()

    def test_duplicate_visible_confirmation_dialogs_block_final_click(self):
        self.setup_confirmation_change('popup.after(popup.cloneNode(true))')
        self.assert_stops()

    def test_disabled_confirmation_button_is_not_clicked(self):
        self.setup_confirmation_change("popup.querySelector('#confirm-default').disabled=true")
        self.assert_stops()

    def test_confirmation_button_waits_until_enabled(self):
        self.setup_confirmation_change("const button=popup.querySelector('#confirm-default');button.disabled=true;setTimeout(()=>button.disabled=false,100)")
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def test_confirmation_card_text_can_load_after_title(self):
        self.setup_confirmation_change("const label=popup.querySelector('p');label.textContent='';setTimeout(()=>label.textContent='Set Visa ···· 1111 as your default',100)")
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def test_known_confirmation_without_dialog_role_is_supported(self):
        self.setup_confirmation_change("popup.removeAttribute('role')")
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def test_hidden_wrong_confirmation_is_ignored(self):
        self.setup_confirmation_change("const hidden=popup.cloneNode(true);hidden.hidden=true;hidden.querySelector('p').textContent='Set Visa ···· 9999 as your default';popup.after(hidden)")
        self.expected_confirmation = 1
        self.expected_done = 1
        self.assertTrue(self.run_default()['confirmation_clicked'])

    def test_confirmation_exit_timeout_never_repeats_click(self):
        self.setup_confirmation_change("popup.querySelector('#confirm-default').onclick=()=>window.confirmationClicks++")
        self.expected_confirmation = 1
        self.assert_stops()

    def test_remounted_confirmation_is_not_considered_exited(self):
        self.setup_confirmation_change("popup.querySelector('#confirm-default').onclick=()=>{window.confirmationClicks++;popup.replaceWith(popup.cloneNode(true))}")
        self.expected_confirmation = 1
        self.assert_stops()

    def test_error_after_confirmation_is_redacted_and_not_retried(self):
        self.setup_confirmation_change("popup.querySelector('#confirm-default').onclick=()=>{window.confirmationClicks++;popup.insertAdjacentHTML('beforeend','<div role=alert>Private server error</div>')}")
        self.expected_confirmation = 1
        self.assert_stops()

    def test_unknown_next_dialog_stops_without_clicking_or_claiming_success(self):
        self.setup_confirmation_change("popup.querySelector('#confirm-default').onclick=()=>{window.confirmationClicks++;popup.hidden=true;document.getElementById('grid').hidden=true;document.body.insertAdjacentHTML('beforeend','<div role=dialog id=next-step><h2>Next operation</h2><button onclick=\"window.wrongClicks++\">Continue</button></div>')}")
        self.expected_confirmation = 1
        self.assert_stops()
        self.assertTrue(self.page.locator('#next-step').is_visible())

    def test_preexisting_confirmation_without_dialog_role_is_not_reused(self):
        self.page.evaluate("window.showConfirmation();document.getElementById('confirmation').removeAttribute('role')")
        self.assert_stops()

    def setup_success_change(self, body):
        self.setup_confirmation_change('''popup.querySelector('#confirm-default').onclick=()=>{
            window.confirmationClicks++;popup.hidden=true;window.showSuccess();
            new Function('popup', ''' + repr(body) + ''')(document.getElementById('default-success'));
        }''')
        self.expected_confirmation = 1

    def test_wrong_success_tail_never_clicks_done(self):
        self.setup_success_change("popup.querySelector('#success-title').textContent='Visa ···· 9999 is now your default'")
        self.assert_stops()

    def test_confirmation_wizard_can_reuse_button_for_success_done(self):
        self.setup_confirmation_change('''const button=popup.querySelector('#confirm-default');
            button.onclick=()=>{
                window.confirmationClicks++;
                popup.setAttribute('data-surface','/bizweb:billing_hub/wizard:make_primary');
                popup.querySelector('h2').remove();
                popup.querySelector('p').textContent='Visa ···· 1111 is now your default';
                button.textContent='Done';
                button.onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;window.confirmDefault()};
            }''')
        self.expected_confirmation = self.expected_done = 1
        self.assertTrue(self.run_default()['default_confirmed'])

    def test_duplicate_success_popups_never_click_done(self):
        self.setup_success_change('popup.after(popup.cloneNode(true))')
        self.assert_stops()

    def test_duplicate_success_done_buttons_never_click(self):
        self.setup_success_change("popup.querySelector('[data-pagelet]').insertAdjacentHTML('beforeend','<button>Done</button>')")
        self.assert_stops()

    def test_success_done_waits_until_visible_and_enabled(self):
        self.setup_success_change("const button=popup.querySelector('#default-done');button.hidden=true;button.setAttribute('aria-disabled','true');setTimeout(()=>{button.hidden=false;button.setAttribute('aria-disabled','false')},100)")
        self.expected_done = 1
        self.assertTrue(self.run_default()['default_confirmed'])

    def test_success_popup_can_load_after_confirmation_exits(self):
        self.setup_success_change('popup.hidden=true;setTimeout(()=>popup.hidden=false,100)')
        self.expected_done = 1
        self.assertTrue(self.run_default()['default_confirmed'])

    def test_disabled_success_done_is_not_clicked(self):
        self.setup_success_change("popup.querySelector('#default-done').setAttribute('aria-disabled','true')")
        self.assert_stops()

    def test_success_popup_role_dialog_supported_without_surface(self):
        self.setup_success_change("popup.removeAttribute('data-surface');popup.style.display='';popup.setAttribute('role','dialog')")
        self.expected_done = 1
        self.assertTrue(self.run_default()['default_confirmed'])

    def test_unrecognized_success_container_not_clicked(self):
        self.setup_success_change("popup.removeAttribute('data-surface')")
        self.assert_stops()

    def test_unrelated_done_and_hidden_wrong_success_are_ignored(self):
        self.setup_success_change("const hidden=popup.cloneNode(true);hidden.hidden=true;hidden.querySelector('#success-title').textContent='Visa ···· 9999 is now your default';popup.after(hidden);document.body.insertAdjacentHTML('beforeend','<button onclick=\"window.wrongClicks++\">Done</button>')")
        self.expected_done = 1
        self.assertTrue(self.run_default()['default_confirmed'])

    def test_missing_success_done_stops_even_if_markers_updated(self):
        self.setup_success_change("popup.querySelector('#default-done').remove();window.confirmDefault()")
        self.assert_stops()

    def test_done_exit_timeout_does_not_repeat_any_click(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>window.defaultDoneClicks++")
        self.expected_done = 1
        self.assert_stops()

    def test_remounted_success_popup_does_not_count_as_done_exit(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.replaceWith(popup.cloneNode(true))}")
        self.expected_done = 1
        self.assert_stops()

    def test_markers_can_update_after_done_exits(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;setTimeout(window.confirmDefault,100)}")
        self.expected_done = 1
        self.assertTrue(self.run_default()['default_confirmed'])

    def test_old_card_default_remaining_stops_even_when_target_is_default(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;document.querySelector('#new-card>div').insertAdjacentHTML('beforeend','<span class=default>Default</span>')}")
        self.expected_done = 1
        self.assert_stops()
        self.assertEqual(self.page.locator('#old-card .default').count(), 1)

    def test_unparsed_old_card_default_is_not_missed(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;window.confirmDefault();document.querySelector('[data-pagelet=BillingHubPaymentMethodsBillableAccountCard]').insertAdjacentHTML('beforeend','<section><span>Other card</span><span>Default</span></section>')}")
        self.expected_done = 1
        self.assert_stops()

    def test_done_without_target_default_never_claims_success(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true}")
        self.expected_done = 1
        self.assert_stops()

    def test_target_expiry_changes_after_done_stops(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;window.confirmDefault();document.querySelector('#new-card span:nth-child(2)').textContent='Expires 5/29'}")
        self.expected_done = 1
        self.assert_stops()

    def test_account_changes_after_done_stops(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.hidden=true;window.confirmDefault();document.getElementById('random-account-label').textContent='Other account (999)'}")
        self.expected_done = 1
        self.assert_stops()

    def test_success_verification_fields_stop_before_done(self):
        self.setup_success_change("popup.querySelector('[data-pagelet]').insertAdjacentHTML('beforeend','<input aria-label=Code>')")
        self.assert_stops()

    def test_success_error_after_done_stops_without_retry_or_raw_error(self):
        self.setup_success_change("popup.querySelector('#default-done').onclick=()=>{window.defaultDoneClicks++;popup.querySelector('[data-pagelet]').insertAdjacentHTML('beforeend','<div role=alert>Private processing error</div>')}")
        self.expected_done = 1
        self.assert_stops()

    def test_preexisting_generic_success_popup_is_not_reused(self):
        self.page.evaluate('window.showSuccess()')
        self.assert_stops()

    def test_already_default_with_old_default_still_present_stops(self):
        self.page.locator('#new-card>div').first.evaluate("e=>e.insertAdjacentHTML('beforeend','<span class=default>Default</span>')")
        self.assert_stops()

    def test_browser_exception_is_redacted(self):
        page = Mock(url=self.url)
        page.locator.return_value.and_.return_value.count.return_value = 0
        page.evaluate.side_effect = PlaywrightError(self.parameters['card_number']+' '+self.parameters['cvv'])
        with self.assertRaises(BillingCardDefaultReview) as failure:
            set_card_as_default(page, self.parameters, loading_timeout=0.1)
        self.assertNotIn(self.parameters['card_number'], str(failure.exception))
        self.assertIsNone(failure.exception.__cause__)


if __name__ == '__main__':
    unittest.main()
