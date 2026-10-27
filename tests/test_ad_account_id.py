import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

from account_creation.ad_account_id import (
    AdAccountResult, SETTINGS_URL, collect, inspect_result, load_result, save_result,
)
from task_queue.ad_id_backfill import BackfillError, Journal, deliver, run, select_candidates, task_key
from task_queue.sheet_accounts import SheetClient, SheetError

EMAIL = 'person@example.invalid'
ID = '12345678901234567890'
URL = SETTINGS_URL + '?act=' + ID
TEXT = 'Ad account settings\nContact information\nperson@example.invalid\nYour account\n1 ad account\nAd account ID: ' + ID


class Cipher:
    def seal(self, value, task):
        return json.dumps(value).encode()

    def open(self, value, task):
        return json.loads(value)


class AdIdTests(unittest.TestCase):
    def test_disabled_configuration_cannot_open_any_environment(self):
        with self.assertRaises(BackfillError):
            run({'execution_enabled': False}, execute=True)

    def test_only_official_url_and_single_complete_act_are_required(self):
        self.assertEqual(inspect_result(URL),AdAccountResult('verified',ID))
        for url in [URL.replace('adsmanager.facebook.com','example.invalid'),URL+'&act=999999',
                    URL+'&act=',SETTINGS_URL,SETTINGS_URL+'?act=not-an-id',
                    URL.replace('https://','http://'),URL.replace('adsmanager.facebook.com','adsmanager.facebook.com:444'),
                    URL.replace('https://','https://someone@')]:
            with self.subTest(url=url):
                self.assertEqual(inspect_result(url).status,'unavailable')

    def test_loading_timeout_does_not_discard_valid_url_id_or_read_controls(self):
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        context=Mock();page=context.new_page.return_value;page.url=URL
        page.goto.side_effect=PlaywrightTimeoutError('fixture loading timeout')
        with TemporaryDirectory() as directory,patch('account_creation.ad_account_id.bounded_browser_call'):
            self.assertEqual(collect(context,'fixture-env',EMAIL,directory=directory,timeout_ms=100),AdAccountResult('verified',ID))
        page.evaluate.assert_not_called();page.get_by_role.assert_not_called();page.locator.assert_not_called()

    def test_durable_result_bound_to_email_and_environment(self):
        with TemporaryDirectory() as directory:
            save_result('fixture-env', EMAIL, AdAccountResult('verified', ID), directory=directory)
            self.assertEqual(load_result('fixture-env', directory=directory, email=EMAIL).account_id, ID)
            with self.assertRaises(ValueError):
                load_result('fixture-env', directory=directory, email='other@example.invalid')
            context = Mock()
            self.assertEqual(collect(context, 'fixture-env', EMAIL, directory=directory).account_id, ID)
            context.new_page.assert_not_called()
            raw = next(Path(directory).glob('*.json')).read_text()
            self.assertNotIn(EMAIL, raw)

    def test_interrupted_read_is_not_silently_replayed(self):
        with TemporaryDirectory() as directory:
            save_result('fixture-env', EMAIL, AdAccountResult('reading'), directory=directory)
            context = Mock()
            self.assertEqual(collect(context, 'fixture-env', EMAIL, directory=directory).status, 'reading')
            context.new_page.assert_not_called()

    def test_candidates_ignore_serial_date_and_original_task_state(self):
        source = 'fixture/Sheet1'
        row = {'rowNumber': 2, 'email': EMAIL, 'adsPowerId': '', 'completed_on': '', 'ad_account_id': ''}
        available = {'2058': {'user_id': 'env-one', 'remark': EMAIL + '|fixture-secret|'}}
        selected, _ = select_candidates([row], available, source)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]['sheet_serial'], '')
        self.assertEqual(selected[0]['serial'], '2058')
        for state in ('NEW', 'running', 'failed', 'review', 'DONE'):
            self.assertEqual(len(select_candidates([{**row, 'status': state}], available, source)[0]), 1)
        self.assertEqual(select_candidates([{**row, 'ad_account_id': ID}], available, source)[0], [])
        self.assertEqual(select_candidates([row], {}, source)[0], [])
        duplicate = {**available, '2059': {'user_id': 'env-two', 'remark': EMAIL}}
        self.assertEqual(select_candidates([row], duplicate, source)[0], [])

    def test_writeback_retries_saved_id_without_reopening_browser(self):
        with TemporaryDirectory() as directory:
            journal = Journal(Path(directory) / 'progress.sqlite3', cipher=Cipher())
            entry = {'task': 'fixture', 'email': EMAIL, 'serial': '2058', 'environment': 'env-one', 'row': 2}
            journal.add(entry)
            journal.update('fixture', status='verified', account_id=ID)
            sheet = Mock()
            sheet.write_ad_account_id.side_effect = [SheetError('fixture'), None]
            deliver(journal, sheet)
            self.assertEqual(journal.counts(), {'verified': 1})
            deliver(journal, sheet)
            self.assertEqual(journal.counts(), {'delivered': 1})
            self.assertEqual(sheet.write_ad_account_id.call_count, 2)
            sheet.write_result.assert_not_called()

    def test_restarting_journal_does_not_reset_uncertain_work(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'progress.sqlite3'
            journal = Journal(path, cipher=Cipher())
            entry = {'task': 'fixture', 'email': EMAIL, 'serial': '2058', 'environment': 'env-one', 'row': 2}
            journal.add(entry)
            journal.update('fixture', status='running', closed=0)
            restarted = Journal(path, cipher=Cipher())
            self.assertEqual(restarted.rows('unavailable')[0]['reason'], 'interrupted_read')
            restarted.add(entry)
            self.assertEqual(restarted.rows('pending'), [])
            with self.assertRaises(RuntimeError):
                restarted.add({**entry, 'environment': 'another'})

    def test_sheet_client_verifies_ad_id_and_serial_readback(self):
        session = Mock()
        response = {'success': True, 'apiVersion': 'v5', 'source': 'fixture/Sheet1',
                    'updatedFields': ['ad_account_id'], 'row': {'email': EMAIL, 'adsPowerId': '2058', 'ad_account_id': ID}}
        session.post.return_value.json.return_value = response
        sheet = SheetClient('https://script.google.com/macros/s/fixture/exec', 'fixture', 'fixture', session=session)
        sheet.write_ad_account_id(EMAIL, ID, '2058')
        self.assertEqual(session.post.call_args.kwargs['json']['action'], 'update_ad_id')
        response['row']['adsPowerId'] = '2059'
        with self.assertRaises(SheetError):
            sheet.write_ad_account_id(EMAIL, ID, '2058')

    def test_missing_sheet_serial_does_not_block_id_delivery(self):
        session = Mock()
        session.post.return_value.json.return_value = {
            'success': True, 'apiVersion': 'v5', 'source': 'fixture/Sheet1',
            'updatedFields': ['ad_account_id'], 'row': {'email': EMAIL, 'adsPowerId': '', 'ad_account_id': ID}}
        sheet = SheetClient('https://script.google.com/macros/s/fixture/exec', 'fixture', 'fixture', session=session)
        sheet.write_ad_account_id(EMAIL, ID, '')
        self.assertEqual(session.post.call_args.kwargs['json']['expected_serial'], '')


class SelectedAccountDomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True,proxy={'server':'http://127.0.0.1:9'})

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.context.route('**/*', lambda route: route.abort())

    def test_direct_collection_ignores_unavailable_personal_profile(self):
        requested=[]
        def route(request):
            requested.append(request.request.url)
            request.fulfill(content_type='text/html',body=(
                '<div>Account picker is unavailable</div><button>9999999</button>'
                '<script>history.replaceState({},"","?act='+ID+'");</script>'))
        self.context.unroute('**/*');self.context.route('**/*',route)
        with TemporaryDirectory() as directory, patch(
                'account_creation.profile_home.profile_is_confirmed',side_effect=AssertionError('profile must not be checked')):
            result=collect(self.context,'fixture-env',EMAIL,directory=directory,retry=True)
        self.assertEqual(result,AdAccountResult('verified',ID))
        self.assertTrue(requested);self.assertTrue(all(urlsplit(url).hostname=='adsmanager.facebook.com' for url in requested))

    def test_direct_collection_restores_login_then_reads_ads_without_me_navigation(self):
        from account_creation.login_recovery import restore_login
        for rejected in (False,True):
            with self.subTest(rejected=rejected), self.browser.new_context() as context, TemporaryDirectory() as directory:
                requested=[];submitted=[];authenticated=[]
                login='<form method="post" action="/login/"><input name="email"><input name="pass" type="password"><button>Log in</button></form>'
                def route(route):
                    url=route.request.url;requested.append(url)
                    if urlsplit(url).hostname=='adsmanager.facebook.com':
                        if not authenticated:
                            route.fulfill(content_type='text/html',body='<script>location.replace("https://www.facebook.com/login/");</script>');return
                        route.fulfill(content_type='text/html',body='<select><option selected>'+ID+'</option></select>'
                            '<script>history.replaceState({},"","?act='+ID+'");</script>');return
                    if route.request.method=='POST':
                        submitted.append(True)
                        if rejected:route.fulfill(content_type='text/html',body='<p>Incorrect password</p>'+login);return
                        authenticated.append(True)
                        route.fulfill(content_type='text/html',body='<main>Welcome</main>',
                            headers={'Set-Cookie':'c_user=123456789; Path=/; Secure; SameSite=Lax'});return
                    route.fulfill(content_type='text/html',body=login)
                context.route('**/*',route)
                recover=lambda page:restore_login(page,context,'fixture-env',EMAIL,'fixture-password','Example Person',
                    directory=Path(directory)/'login',attempt_id='fixture-round',timeout_ms=2000,require_profile=False)
                result=collect(context,'fixture-env',EMAIL,directory=Path(directory)/'ids',retry=True,restore_login=recover,timeout_ms=3000)
                self.assertEqual(result.status,'unavailable' if rejected else 'verified',(result,requested,submitted))
                self.assertEqual(result.reason,'login_rejected' if rejected else '',(result,requested,submitted))
                self.assertEqual(len(submitted),1)
                self.assertFalse(any(urlsplit(url).path=='/me/' for url in requested))


if __name__ == '__main__':
    unittest.main()
