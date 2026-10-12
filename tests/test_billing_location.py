import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright

from billing_location import (BillingLocationReview, set_location_settings, click_location_next, set_location_and_next,
                              location_targets, read_location_settings)


FIXTURE = """<!doctype html><div role="dialog">
<h2>Select location and currency</h2>
<div role="combobox" aria-controls="country-random-42" onclick="show('country')">
<span>Country/region</span><span id="selected-country">United States of America</span></div>
<div role="combobox" aria-controls="currency-random-17" onclick="show('currency')">
<span>Currency</span><span id="selected-currency">US Dollars</span></div>
<section><h3>Set time zone</h3><p>Ads run according to your time zone.</p>
<div role="button" aria-haspopup="listbox" aria-controls="timezone-random-93" onclick="show('timezone')">
<span id="selected-timezone">Costa Rica, America (GMT-06:00)</span></div></section>
<div id="country-random-42" role="listbox" aria-hidden="true" style="display:none">
<div role="option" onclick="choose('country',this)">United States of America</div>
<div role="option" onclick="choose('country',this)">Canada</div></div>
<div id="currency-random-17" role="listbox" aria-hidden="true" style="display:none">
<div role="option" onclick="choose('currency',this)">US Dollars</div>
<div role="option" onclick="choose('currency',this)">Canadian Dollars</div></div>
<div id="timezone-random-93" role="listbox" aria-hidden="true" style="display:none">
<div role="option" onclick="choose('timezone',this)">Costa Rica, America (GMT-06:00)</div>
<div role="option" onclick="choose('timezone',this)">Toronto, America (GMT-05:00)</div></div>
<button onclick="window.nextClicks++">Next</button></div>
<div role="combobox" aria-hidden="true"><span>Currency</span>Wrong hidden currency</div>
<div role="listbox" aria-hidden="true"><div role="option">Canada</div></div>
<script>
window.nextClicks=0; window.changed=[]; window.opened=[];
function show(field){
 document.querySelectorAll('[role=listbox]').forEach(e=>{e.style.display='none';e.setAttribute('aria-hidden','true')});
 const ids={country:'country-random-42',currency:'currency-random-17',timezone:'timezone-random-93'};
 const e=document.getElementById(ids[field]);e.style.display='block';e.setAttribute('aria-hidden','false');window.opened.push(field);
}
function choose(field, option){
 document.getElementById('selected-'+field).innerText=option.innerText;
 const e=option.parentElement;e.style.display='none';e.setAttribute('aria-hidden','true');window.changed.push(field);
 if(field==='country'){
  document.getElementById('selected-currency').innerText='Canadian Dollars';
  document.getElementById('selected-timezone').innerText='Costa Rica, America (GMT-06:00)';
 }
}
</script>"""


class BillingLocationTests(unittest.TestCase):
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
        self.expected_next_clicks = 0
        self.targets = {"country": "United States of America", "currency": "US Dollars",
                        "timezone": "Toronto, America (GMT-05:00)"}

    def tearDown(self):
        self.assertEqual(self.page.evaluate("window.nextClicks"), self.expected_next_clicks)
        self.page.close()

    def test_reads_three_controls_and_ignores_hidden_duplicates(self):
        fields = read_location_settings(self.page)["fields"]
        self.assertEqual(fields["country"]["value"], "United States of America")
        self.assertEqual(fields["currency"]["value"], "US Dollars")
        self.assertEqual(fields["timezone"]["value"], "Costa Rica, America (GMT-06:00)")

    def test_sets_all_differences_to_task_targets_by_default(self):
        self.page.evaluate("document.getElementById('selected-country').innerText='Canada'")
        self.page.evaluate("document.getElementById('selected-currency').innerText='Canadian Dollars'")
        result = set_location_settings(self.page, self.targets)
        self.assertEqual(result["mismatches"], [])
        self.assertTrue(result["matched"])
        self.assertEqual(result["current"], self.targets)
        self.assertEqual(self.page.evaluate("window.changed"), ["country", "currency", "timezone"])

    def test_country_change_rechecks_reset_currency_and_timezone(self):
        self.page.evaluate("document.getElementById('selected-country').innerText='Canada'")
        self.page.evaluate("document.getElementById('selected-currency').innerText='Canadian Dollars'")
        self.page.evaluate("document.getElementById('selected-timezone').innerText='Toronto, America (GMT-05:00)'")
        result = set_location_settings(self.page, self.targets)
        self.assertTrue(result["matched"])
        self.assertEqual(result["changed"], ["country", "currency", "timezone"])
        self.assertEqual(self.page.evaluate("window.changed"), ["country", "currency", "timezone"])

    def test_matching_values_do_not_click_any_control(self):
        targets = {"country": " united states of america ", "currency": "US Dollars",
                   "timezone": "Costa Rica, America (GMT-06:00)"}
        result = set_location_settings(self.page, targets)
        self.assertTrue(result["matched"])
        self.assertEqual(result["changed"], [])
        self.assertEqual(self.page.evaluate("window.opened"), [])

    def test_missing_target_stops_before_interaction(self):
        with self.assertRaises(BillingLocationReview):
            set_location_settings(self.page, {"country": "Canada"})
        self.assertEqual(self.page.evaluate("window.opened"), [])

    def test_duplicate_visible_option_does_not_choose_or_continue(self):
        self.page.evaluate("document.getElementById('selected-country').innerText='Canada'")
        self.page.evaluate("""document.getElementById('country-random-42').insertAdjacentHTML(
            'beforeend','<div role="option">United States of America</div>')""")
        with self.assertRaises(BillingLocationReview):
            set_location_settings(self.page, self.targets)
        self.assertEqual(self.page.evaluate("window.changed"), [])

    def test_offset_only_timezone_is_rejected(self):
        with self.assertRaises(BillingLocationReview):
            set_location_settings(self.page, {**self.targets, "timezone": "GMT-06:00"})
        self.assertEqual(self.page.evaluate("window.opened"), [])

    def test_push_offset_selects_matching_timezone(self):
        self.page.evaluate("""document.getElementById('timezone-random-93').insertAdjacentHTML('beforeend',
            `<div role="option" onclick="choose('timezone',this)">Example City, America (GMT-03:00)</div>`)""")
        targets = {"country": "United States of America", "currency": "US Dollars",
                   "timezone": "GMT -3:00", "timezone_offset_mode": True}
        result = set_location_settings(self.page, targets)
        self.assertTrue(result["matched"])
        self.assertEqual(result["changed"], ["timezone"])
        self.assertEqual(result["expected"]["timezone"], "Example City, America (GMT-03:00)")

    def test_matching_offset_preserves_existing_specific_timezone_without_opening_list(self):
        self.page.evaluate("document.getElementById('selected-timezone').innerText='San Luis, Argentina, America (GMT-03:00)'")
        result = set_location_settings(self.page, {"country": "United States of America", "currency": "US Dollars",
                                                  "timezone": "GMT -3:00", "timezone_offset_mode": True})
        self.assertTrue(result["matched"])
        self.assertEqual(result["changed"], [])
        self.assertEqual(self.page.evaluate("window.opened"), [])
        self.assertEqual(result["expected"]["timezone"], "San Luis, Argentina, America (GMT-03:00)")

    def test_push_offset_multiple_cities_selects_first_usable_option(self):
        self.page.evaluate("""document.getElementById('timezone-random-93').insertAdjacentHTML('beforeend',
            `<div role="option" onclick="choose('timezone',this)">Example City (GMT-03:00)</div>
             <div role="option" onclick="choose('timezone',this)">Other City (GMT-03:00)</div>`)""")
        result = set_location_settings(self.page, {"timezone": "GMT -3:00", "timezone_offset_mode": True})
        self.assertEqual(result["current"]["timezone"], "Example City (GMT-03:00)")
        self.assertEqual(self.page.evaluate("window.changed"), ["timezone"])

    def test_push_offset_skips_disabled_and_wrong_offset_options(self):
        self.page.evaluate("""document.getElementById('timezone-random-93').insertAdjacentHTML('beforeend',
            `<div role="option" onclick="choose('timezone',this)">Wrong sign (GMT+03:00)</div>
             <div role="option" onclick="choose('timezone',this)">Wrong minutes (GMT-03:30)</div>
             <div role="option" aria-disabled="true" onclick="choose('timezone',this)">Disabled (GMT-03:00)</div>
             <button role="option" disabled onclick="choose('timezone',this)">Native disabled (GMT-03:00)</button>
             <div role="option" onclick="choose('timezone',this)">Usable City (GMT-03:00)</div>`)""")
        result = set_location_settings(self.page, {"timezone": "GMT -3:00", "timezone_offset_mode": True})
        self.assertEqual(result["current"]["timezone"], "Usable City (GMT-03:00)")
        self.assertEqual(self.page.evaluate("window.changed"), ["timezone"])

    def test_push_offset_all_matching_options_disabled_stops(self):
        self.page.evaluate("""document.getElementById('timezone-random-93').insertAdjacentHTML('beforeend',
            '<div role="option" aria-disabled="true">Disabled (GMT-03:00)</div>')""")
        with self.assertRaises(BillingLocationReview):
            set_location_settings(self.page, {"timezone": "GMT -3:00", "timezone_offset_mode": True})
        self.assertEqual(self.page.evaluate("window.changed"), [])

    def test_country_currency_inputs_cannot_override_fixed_targets(self):
        for values in ({}, {"country": "Canada", "currency": "Canadian Dollars"},
                       {"country": None, "currency": 123}):
            with self.subTest(values=values):
                result = set_location_settings(self.page, {**values, "timezone": "Costa Rica, America (GMT-06:00)"})
                self.assertEqual(result["current"]["country"], "United States of America")
                self.assertEqual(result["current"]["currency"], "US Dollars")
                self.assertEqual(result["changed"], [])

    def test_push_offset_missing_option_stops_without_choosing(self):
        with self.assertRaises(BillingLocationReview):
            set_location_settings(self.page, {"country": "United States of America", "currency": "US Dollars",
                                             "timezone": "GMT -3:00", "timezone_offset_mode": True})
        self.assertEqual(self.page.evaluate("window.changed"), [])

    def test_push_offset_next_uses_confirmed_specific_timezone(self):
        self.page.evaluate("""document.getElementById('timezone-random-93').insertAdjacentHTML('beforeend',
            `<div role="option" onclick="choose('timezone',this)">Example City (GMT-03:00)</div>`)""")
        self.prepare_next_page()
        result = set_location_and_next(self.page, {"country": "United States of America", "currency": "US Dollars",
                                                 "timezone": "GMT -3:00", "timezone_offset_mode": True})
        self.expected_next_clicks = 1
        self.assertEqual(result["next_step"], "location_editor_exited")

    def test_unresolved_offset_never_allows_direct_next(self):
        with self.assertRaises(BillingLocationReview):
            click_location_next(self.page, {"country": "United States of America", "currency": "US Dollars",
                                           "timezone": "GMT -3:00", "timezone_offset_mode": True})

    def test_field_mapping_and_explicit_value_aliases(self):
        parameters = {"region_code": "CA", "currency_code": "CAD", "zone": "America/Toronto"}
        mapping = {"country": "region_code", "currency": "currency_code", "timezone": "zone"}
        aliases = {"country": {"CA": "Canada"}, "currency": {"CAD": "Canadian Dollars"},
                   "timezone": {"America/Toronto": "Toronto, America (GMT-05:00)"}}
        result = set_location_settings(self.page, parameters,
                                         field_map=mapping, value_aliases=aliases)
        self.assertTrue(result["matched"])
        self.assertEqual(location_targets(parameters, mapping, aliases), self.targets)

    def test_changes_only_the_different_field(self):
        targets = {"country": "United States of America", "currency": "US Dollars",
                   "timezone": self.targets["timezone"]}
        result = set_location_settings(self.page, targets)
        self.assertEqual(result["changed"], ["timezone"])
        self.assertEqual(result["current"], targets)
        self.assertEqual(self.page.evaluate("window.opened"), ["timezone"])

    def prepare_next_page(self):
        self.page.evaluate("""() => {
            document.querySelector('button').onclick = () => {
                window.nextClicks++;
                document.querySelector('[role=dialog]').style.display='none';
                document.body.insertAdjacentHTML('beforeend','<div role="dialog">Payment method</div>');
            };
        }""")

    def test_settings_then_next_clicks_once_and_exits_editor(self):
        self.prepare_next_page()
        self.page.evaluate("""document.body.insertAdjacentHTML('beforeend',
            '<button onclick="window.nextClicks+=100">Next</button><button hidden>Next</button>')""")
        result = set_location_and_next(self.page, self.targets)
        self.expected_next_clicks = 1
        self.assertEqual(result["current"], self.targets)
        self.assertEqual(result["next_step"], "location_editor_exited")
        self.assertTrue(self.page.get_by_text('Payment method', exact=True).is_visible())

    def test_next_waits_for_enabled_button(self):
        self.prepare_next_page()
        set_location_settings(self.page, self.targets)
        self.page.evaluate("""() => {
            const button=document.querySelector('button'); button.disabled=true;
            setTimeout(()=>button.disabled=false,150);
        }""")
        click_location_next(self.page, self.targets, timeout=2)
        self.expected_next_clicks = 1

    def test_mismatched_values_block_next(self):
        self.prepare_next_page()
        with self.assertRaises(BillingLocationReview):
            click_location_next(self.page, self.targets)

    def test_duplicate_visible_next_blocks_click(self):
        set_location_settings(self.page, self.targets)
        self.page.evaluate("document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend','<button>Next</button>')")
        with self.assertRaises(BillingLocationReview):
            click_location_next(self.page, self.targets)

    def test_disabled_next_does_not_click(self):
        set_location_settings(self.page, self.targets)
        self.page.evaluate("document.querySelector('button').setAttribute('aria-disabled','true')")
        with self.assertRaises(BillingLocationReview):
            click_location_next(self.page, self.targets, timeout=0.2)

    def test_uncertain_next_result_never_repeats_click(self):
        set_location_settings(self.page, self.targets)
        self.expected_next_clicks = 1
        with self.assertRaises(BillingLocationReview):
            click_location_next(self.page, self.targets, timeout=0.2)


if __name__ == "__main__":
    unittest.main()
