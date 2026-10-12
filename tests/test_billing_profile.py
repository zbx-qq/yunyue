import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from playwright.sync_api import sync_playwright
from billing_profile import BillingProfileReview, read_selected_profile_name

stub = types.ModuleType('shared.adspower')
stub.connect_environment = Mock(side_effect=AssertionError('禁止连接真实环境'))
spec = importlib.util.spec_from_file_location('offline_profile_binding', PROJECT / 'billing' / 'binding.py')
binding = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'shared.adspower': stub}):
    spec.loader.exec_module(binding)


FIXTURE = """<!doctype html>
<div role="button" tabindex="-1" id="avatar" onclick="openProfiles()">
<svg width="32" height="32"><image width="32" height="32"/></svg><img alt="Facebook" width="12" height="12"></div>
<aside id="profiles" hidden>
<div><h2>Your profiles</h2><button aria-label="Close" id="close" onclick="closeProfiles()"><svg width="20" height="20"></svg></button></div>
<div id="random-other-row"><input type="radio" name="profile" aria-checked="false" aria-labelledby="random-other-row" onclick="window.switches++">
<h4 role="heading">Other Saved Person</h4></div>
<div id="random-selected-row"><input type="radio" name="profile" checked aria-checked="true" aria-labelledby="random-selected-row" onclick="window.switches++">
<h4 role="heading">Chosen Profile Person</h4></div>
<div>Other saved profiles</div><button onclick="window.switches++">Log in with another account</button>
<button onclick="window.logouts++">Log out</button></aside>
<script>
window.avatarClicks=0;window.closeClicks=0;window.switches=0;window.logouts=0;
function openProfiles(){window.avatarClicks++;document.getElementById('profiles').hidden=false;}
function closeProfiles(){window.closeClicks++;document.getElementById('profiles').hidden=true;}
</script>"""


class BillingProfileTests(unittest.TestCase):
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
        self.page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=FIXTURE))
        self.parameters = {'asset_id':'123', 'business_id':'456'}
        self.page.goto(binding.build_billing_url(self.parameters))
        self.expected_avatar = 0
        self.expected_close = 0

    def tearDown(self):
        self.assertEqual(self.page.evaluate('window.avatarClicks'), self.expected_avatar)
        self.assertEqual(self.page.evaluate('window.closeClicks'), self.expected_close)
        self.assertEqual(self.page.evaluate('window.switches'), 0)
        self.assertEqual(self.page.evaluate('window.logouts'), 0)
        stub.connect_environment.assert_not_called()
        self.page.close()

    def test_reads_selected_profile_not_first_saved_profile_and_closes(self):
        name = read_selected_profile_name(self.page)
        self.expected_avatar = self.expected_close = 1
        self.assertEqual(name, 'Chosen Profile Person')
        self.assertTrue(self.page.locator('#profiles').is_hidden())

    def test_existing_panel_and_outside_selected_radio_are_scoped(self):
        self.page.evaluate("""document.getElementById('profiles').hidden=false;
            document.body.insertAdjacentHTML('beforeend','<input type="radio" checked aria-checked="true"><div role="heading">Unrelated Person</div>')""")
        self.assertEqual(read_selected_profile_name(self.page), 'Chosen Profile Person')
        self.expected_close = 1

    def test_dynamic_reference_is_followed(self):
        self.page.evaluate("""() => {const row=document.getElementById('random-selected-row');
            row.id='new-dynamic-row';row.querySelector('input').setAttribute('aria-labelledby',row.id);}""")
        self.assertEqual(read_selected_profile_name(self.page), 'Chosen Profile Person')
        self.expected_avatar = self.expected_close = 1

    def test_missing_selected_profile_stops_without_switching(self):
        self.page.evaluate("""() => {const radio=document.querySelector('#random-selected-row input');
            radio.checked=false;radio.setAttribute('aria-checked','false');}""")
        self.expected_avatar = 1
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page)

    def test_multiple_selected_profiles_stop(self):
        self.page.evaluate("""() => {document.querySelectorAll('input').forEach(e=>e.removeAttribute('name'));
            const radio=document.querySelector('#random-other-row input');radio.checked=true;radio.setAttribute('aria-checked','true');}""")
        self.expected_avatar = 1
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page)

    def test_conflicting_native_and_aria_state_stops(self):
        self.page.evaluate("document.querySelector('#random-selected-row input').setAttribute('aria-checked','false')")
        self.expected_avatar = 1
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page)

    def test_multiple_names_in_selected_reference_stop(self):
        self.page.evaluate("""document.getElementById('random-selected-row').insertAdjacentHTML('beforeend',
            '<h4 role="heading">Another Name</h4>')""")
        self.expected_avatar = 1
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page)

    def test_empty_name_stops(self):
        self.page.evaluate("document.querySelector('#random-selected-row [role=heading]').innerText=''")
        self.expected_avatar = 1
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page)

    def test_ambiguous_avatar_stops_without_guessing(self):
        self.page.evaluate("document.body.appendChild(document.getElementById('avatar').cloneNode(true))")
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page)

    def test_unnamed_close_icon_is_scoped_to_header(self):
        self.page.evaluate("document.getElementById('close').removeAttribute('aria-label')")
        self.assertEqual(read_selected_profile_name(self.page), 'Chosen Profile Person')
        self.expected_avatar = self.expected_close = 1

    def test_uncertain_close_result_stops_without_repeated_click(self):
        self.page.evaluate("() => {document.getElementById('close').onclick=()=>window.closeClicks++;}")
        self.expected_avatar = self.expected_close = 1
        with self.assertRaises(BillingProfileReview):
            read_selected_profile_name(self.page, timeout=0.2)

    def test_resume_fill_reads_helper_page_and_ignores_push_name(self):
        parameters = {**self.parameters,'name_on_card':'Ignore Push Name', 'card_number':'4'+'1'*15,
                      'expiry':'12/30','cvv':'0'*3}
        context = Mock()
        context.pages = [self.page]
        helper = Mock()
        helper.url = self.page.url
        helper.goto.return_value = Mock(status=200)
        context.new_page.return_value = helper
        with patch.object(binding,'connect_environment',return_value=(Mock(),context)), \
                patch.object(binding,'sync_playwright'), \
                patch.object(binding,'read_selected_profile_name',return_value='Chosen Profile Person') as read, \
                patch.object(binding,'fill_card_details',return_value={'matched':True,'changed':[]}) as fill, \
                patch.object(binding,'bind_bank_card_feature_one') as started:
            self.assertEqual(binding.open_billing_pages('offline','1',parameters,'fill-card',True),0)
        read.assert_called_once_with(helper)
        helper.close.assert_called_once()
        started.assert_not_called()
        self.assertEqual(fill.call_args.args[1]['name_on_card'],'Chosen Profile Person')
        self.assertEqual(parameters['name_on_card'],'Ignore Push Name')
        self.assertFalse(self.page.is_closed())

    def test_profile_failure_blocks_following_steps(self):
        context = Mock()
        context.pages = [self.page]
        with patch.object(binding,'connect_environment',return_value=(Mock(),context)), \
                patch.object(binding,'sync_playwright'), \
                patch.object(binding,'read_selected_profile_name',side_effect=BillingProfileReview('资料不明确')), \
                patch.object(binding,'bind_bank_card_feature_one') as started:
            self.assertEqual(binding.open_billing_pages('offline','1',self.parameters,'profile-name'),1)
        started.assert_not_called()


if __name__ == '__main__':
    unittest.main()
