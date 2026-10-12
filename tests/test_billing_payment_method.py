import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from billing_payment_method import (BillingPaymentMethodReview, select_card_payment_method,
                                    click_card_payment_next, select_card_and_next)


FIXTURE = """<!doctype html><style>[role="radio"]{display:inline-block;width:16px;height:16px}</style><div role="dialog">
<h2>Add payment information</h2><h3>Add payment method</h3>
<div role="button" tabindex="0" id="card-row" onclick="selectCard()">
<div><span>Debit or credit card</span><span>+ more</span></div>
<div role="radio" tabindex="0" aria-label="radio" aria-checked="false" id="card-radio"></div></div>
<div role="button" tabindex="0" onclick="window.otherClicks++"><span>PayPal</span><div role="radio" aria-checked="true"></div></div>
<div role="button" tabindex="0" onclick="window.otherClicks++"><span>Online banking</span><div role="radio" aria-checked="false"></div></div>
<button onclick="window.nextClicks++">Next</button></div>
<div role="dialog" hidden><h2>Add payment information</h2><h3>Add payment method</h3><div role="button"><span>Debit or credit card</span><div role="radio" aria-checked="true"></div></div></div>
<div role="button" onclick="window.otherClicks++"><span>Debit or credit card</span><div role="radio" aria-checked="false"></div></div>
<script>
window.cardClicks=0;window.otherClicks=0;window.nextClicks=0;
function selectCard(){window.cardClicks++;document.getElementById('card-radio').setAttribute('aria-checked','true');}
</script>"""


class BillingPaymentMethodTests(unittest.TestCase):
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
        self.page.route("**/*", lambda route: route.abort())
        self.page.set_content(FIXTURE)
        self.expected_clicks = 0
        self.expected_next_clicks = 0

    def tearDown(self):
        self.assertEqual(self.page.evaluate("window.cardClicks"), self.expected_clicks)
        self.assertEqual(self.page.evaluate("window.otherClicks"), 0)
        self.assertEqual(self.page.evaluate("window.nextClicks"), self.expected_next_clicks)
        self.page.close()

    def test_selects_only_card_row_ignoring_hidden_and_outside_duplicates(self):
        result = select_card_payment_method(self.page)
        self.expected_clicks = 1
        self.assertEqual(result, {"selected": True, "clicked": True})

    def test_already_selected_does_not_click(self):
        self.page.evaluate("document.getElementById('card-radio').setAttribute('aria-checked','true')")
        self.assertEqual(select_card_payment_method(self.page), {"selected": True, "clicked": False})

    def prepare_second_case_options(self):
        # 第二种弹窗只有支付方式四选项，品牌图标及 + more 不参与文字定位。
        self.page.evaluate('''() => {
            const row=document.getElementById('card-row');
            row.querySelector('div').insertAdjacentHTML('beforeend',
                '<img aria-hidden="true" alt="" width="30" height="20"><img aria-hidden="true" alt="" width="30" height="20">');
            document.querySelector('[role=dialog] button').insertAdjacentHTML('beforebegin',
                '<div role="button" onclick="window.otherClicks++"><span>Ad credit</span><div role="radio" aria-checked="false"></div></div>');
        }''')

    def test_second_case_four_options_selects_card_row_and_stops_before_next(self):
        self.prepare_second_case_options()
        result = select_card_payment_method(self.page)
        self.expected_clicks = 1
        self.assertEqual(result, {"selected": True, "clicked": True})
        self.assertTrue(self.page.get_by_role('dialog').first.is_visible())

    def test_second_case_selected_radio_with_svg_skips_row_click(self):
        self.prepare_second_case_options()
        self.page.evaluate('''() => {
            const radio=document.getElementById('card-radio');radio.setAttribute('aria-checked','true');
            radio.innerHTML='<svg width="16" height="16"><title>radio button selected</title><circle cx="8" cy="8" r="6"></circle></svg>';
        }''')
        self.assertEqual(select_card_payment_method(self.page), {"selected": True, "clicked": False})

    def test_duplicate_visible_card_rows_stop(self):
        self.page.evaluate("""document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
            '<div role="button"><span>Debit or credit card</span><div role="radio" aria-checked="false"></div></div>')""")
        with self.assertRaises(BillingPaymentMethodReview):
            select_card_payment_method(self.page)

    def test_multiple_radios_in_card_row_stop(self):
        self.page.evaluate("""document.getElementById('card-row').insertAdjacentHTML('beforeend',
            '<div role="radio" aria-checked="false"></div>')""")
        with self.assertRaises(BillingPaymentMethodReview):
            select_card_payment_method(self.page)

    def test_missing_explicit_checked_state_stops(self):
        self.page.evaluate("document.getElementById('card-radio').removeAttribute('aria-checked')")
        with self.assertRaises(BillingPaymentMethodReview):
            select_card_payment_method(self.page)

    def test_disabled_card_row_does_not_click(self):
        self.page.evaluate("document.getElementById('card-row').setAttribute('aria-disabled','true')")
        with self.assertRaises(BillingPaymentMethodReview):
            select_card_payment_method(self.page, timeout=0.2)

    def test_uncertain_selection_never_repeats_click(self):
        self.page.evaluate("() => {document.getElementById('card-row').onclick=()=>window.cardClicks++;}")
        self.expected_clicks = 1
        with self.assertRaises(BillingPaymentMethodReview):
            select_card_payment_method(self.page, timeout=0.2)

    def test_waits_for_selected_state_after_click(self):
        self.page.evaluate("""() => {document.getElementById('card-row').onclick=()=>{
            window.cardClicks++;setTimeout(()=>document.getElementById('card-radio').setAttribute('aria-checked','true'),150);
        };}""")
        result = select_card_payment_method(self.page, timeout=2)
        self.expected_clicks = 1
        self.assertTrue(result["selected"])

    def prepare_next_transition(self):
        self.page.evaluate("""() => {document.querySelector('button').onclick=()=>{
            window.nextClicks++;
            document.querySelector('[role=dialog]').hidden=true;
            document.body.insertAdjacentHTML('beforeend',
                '<div role="dialog"><h2>Debit or credit card</h2><h3>Card details</h3><div>Card details step</div></div>');
        };}""")

    def test_second_case_selected_card_clicks_nested_role_button_next_once(self):
        self.prepare_second_case_options()
        self.prepare_next_transition()
        self.page.evaluate('''() => {
            document.getElementById('card-radio').setAttribute('aria-checked','true');
            const original=document.querySelector('[role=dialog] button');
            const replacement=document.createElement('div');replacement.setAttribute('role','button');
            replacement.setAttribute('tabindex','0');replacement.innerHTML='<div><span><span>Next</span></span></div>';
            replacement.onclick=original.onclick;original.replaceWith(replacement);
            document.body.insertAdjacentHTML('beforeend','<button onclick="window.otherClicks++">Next</button><button hidden>Next</button>');
        }''')
        result = select_card_and_next(self.page, timeout=2)
        self.expected_next_clicks = 1
        self.assertFalse(result['clicked'])
        self.assertEqual(result['next_step'], 'payment_method_overview_exited')
        self.assertTrue(self.page.get_by_text('Card details step', exact=True).is_visible())

    def test_selects_card_then_clicks_only_current_overview_next(self):
        self.prepare_next_transition()
        self.page.evaluate("""document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.otherClicks++">Next</button><button hidden>Next</button>')""")
        result = select_card_and_next(self.page)
        self.expected_clicks = 1
        self.expected_next_clicks = 1
        self.assertEqual(result["next_step"], "payment_method_overview_exited")
        self.assertTrue(self.page.get_by_text('Card details step', exact=True).is_visible())

    def test_unselected_card_blocks_next(self):
        with self.assertRaises(BillingPaymentMethodReview):
            click_card_payment_next(self.page)

    def test_next_waits_until_enabled(self):
        self.prepare_next_transition()
        self.page.evaluate("""() => {
            document.getElementById('card-radio').setAttribute('aria-checked','true');
            const button=document.querySelector('button');button.disabled=true;
            setTimeout(()=>button.disabled=false,150);
        }""")
        click_card_payment_next(self.page, timeout=2)
        self.expected_next_clicks = 1

    def test_changed_selection_while_waiting_blocks_next(self):
        self.page.evaluate("""() => {
            const radio=document.getElementById('card-radio');radio.setAttribute('aria-checked','true');
            document.querySelector('button').disabled=true;
            setTimeout(()=>radio.setAttribute('aria-checked','false'),100);
        }""")
        with self.assertRaises(BillingPaymentMethodReview):
            click_card_payment_next(self.page, timeout=2)

    def test_duplicate_visible_next_buttons_block_click(self):
        self.page.evaluate("""document.getElementById('card-radio').setAttribute('aria-checked','true');
            document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend','<button>Next</button>')""")
        with self.assertRaises(BillingPaymentMethodReview):
            click_card_payment_next(self.page)

    def test_disabled_next_does_not_click(self):
        self.page.evaluate("""document.getElementById('card-radio').setAttribute('aria-checked','true');
            document.querySelector('button').setAttribute('aria-disabled','true')""")
        with self.assertRaises(BillingPaymentMethodReview):
            click_card_payment_next(self.page, timeout=0.2)

    def test_uncertain_next_result_does_not_repeat_click(self):
        self.page.evaluate("document.getElementById('card-radio').setAttribute('aria-checked','true')")
        self.expected_next_clicks = 1
        with self.assertRaises(BillingPaymentMethodReview):
            click_card_payment_next(self.page, timeout=0.2)

    def test_disappearing_overview_alone_does_not_confirm_transition(self):
        self.page.evaluate("""() => {
            document.getElementById('card-radio').setAttribute('aria-checked','true');
            document.querySelector('button').onclick=()=>{
                window.nextClicks++;document.querySelector('[role=dialog]').hidden=true;
            };
        }""")
        self.expected_next_clicks = 1
        with self.assertRaises(BillingPaymentMethodReview):
            click_card_payment_next(self.page, timeout=0.2)


if __name__ == "__main__":
    unittest.main()
