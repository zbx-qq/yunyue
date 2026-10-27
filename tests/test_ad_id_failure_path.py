import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from playwright.sync_api import sync_playwright

from account_creation import ad_account_id as ads
from account_creation.webmail import WebmailCredentials, run_profile_workflow
from task_queue.account_cluster import Coordinator
from task_queue.account_cluster_node import report_result
from task_queue.account_cluster_store import ClusterStore
from task_queue.sheet_accounts import SheetClient, SheetError, account_from_row


EMAIL = 'fixture@example.invalid'
ID = '12345678901234567890'


class Cipher:
    def seal(self, value, task):
        return json.dumps(value).encode()

    def open(self, value, task):
        return json.loads(value)


class FailureCollectionTests(unittest.TestCase):
    def workflow(self):
        flow = Mock(environment_id='fixture-env', name='Example Person')
        flow.name = 'Example Person'
        flow.registration.record = {'status': 'profile_home_opened'}
        return flow

    def test_failed_workflow_collects_without_changing_original_error(self):
        flow, context = self.workflow(), Mock(pages=[])
        original = RuntimeError('fixture failed step')
        flow.run.side_effect = original
        credentials = WebmailCredentials(EMAIL, 'fixture-secret')
        with patch('account_creation.webmail.allow_facebook_notifications'), \
                patch.object(ads, 'collect_after_failure', return_value=ads.AdAccountResult('verified', ID)) as collect:
            with self.assertRaises(RuntimeError) as caught:
                run_profile_workflow(flow, context, credentials)
        self.assertIs(caught.exception, original)
        self.assertEqual(collect.call_args.args,(context,'fixture-env',EMAIL,'Example Person','profile_home_opened'))
        self.assertTrue(callable(collect.call_args.kwargs['restore_login']))

    def test_collection_error_does_not_mask_business_failure_or_retry_business(self):
        flow, context = self.workflow(), Mock(pages=[])
        original = ValueError('fixture business')
        flow.run.side_effect = original
        with patch('account_creation.webmail.allow_facebook_notifications'), \
                patch.object(ads, 'collect_after_failure', side_effect=OSError('fixture disk')):
            with self.assertRaises(ValueError) as caught:
                run_profile_workflow(flow, context, WebmailCredentials(EMAIL, 'fixture'))
        self.assertIs(caught.exception, original)
        flow.run.assert_called_once()

    def test_manual_process_stop_does_not_start_collection(self):
        flow, context = self.workflow(), Mock(pages=[])
        flow.run.side_effect = KeyboardInterrupt()
        with patch('account_creation.webmail.allow_facebook_notifications'), \
                patch.object(ads, 'collect_after_failure') as collect:
            with self.assertRaises(KeyboardInterrupt):
                run_profile_workflow(flow, context, WebmailCredentials(EMAIL, 'fixture'))
        collect.assert_not_called()

    def test_success_refreshes_prior_unavailable_read(self):
        flow, context = self.workflow(), Mock(pages=[])
        with patch('account_creation.webmail.allow_facebook_notifications'), patch.object(ads, 'collect') as collect:
            self.assertIs(run_profile_workflow(flow, context, WebmailCredentials(EMAIL, 'fixture')), flow.run.return_value)
        collect.assert_called_once_with(context, 'fixture-env', EMAIL, retry=True)

    def test_unsubmitted_registration_never_opens_any_tab(self):
        context = Mock()
        self.assertIsNone(ads.collect_after_failure(context, 'fixture-env', EMAIL, 'Example Person', 'prepared'))
        context.new_page.assert_not_called()

    def test_login_failure_is_recorded_without_resubmitting_registration(self):
        from account_creation.login_recovery import LoginRecoveryRequired
        context=Mock();context.new_page.return_value.goto.return_value=None
        with TemporaryDirectory() as directory, \
                patch('account_creation.profile_home.profile_is_confirmed',return_value=False), \
                patch('account_creation.login_recovery.is_login_page',return_value=True), \
                patch.object(ads,'collect') as collect:
            login=Mock(side_effect=LoginRecoveryRequired('login_rejected'))
            result=ads.collect_after_failure(context,'fixture-env',EMAIL,'Example Person','prepared',
                directory=directory,restore_login=login,allow_login_probe=True)
            self.assertEqual(result.reason,'login_rejected');login.assert_called_once()
            self.assertEqual(ads.load_result('fixture-env',directory=directory,email=EMAIL).reason,'login_rejected')
            collect.assert_not_called()

    def test_existing_verified_id_never_opens_login_page(self):
        context=Mock();login=Mock()
        with TemporaryDirectory() as directory:
            ads.save_result('fixture-env',EMAIL,ads.AdAccountResult('verified',ID),directory=directory)
            result=ads.collect_after_failure(context,'fixture-env',EMAIL,'Example Person','submitted_needs_review',
                directory=directory,restore_login=login)
        self.assertEqual(result.account_id,ID);context.new_page.assert_not_called();login.assert_not_called()

    def test_identity_mismatch_cannot_read_ad_id_and_proof_tab_is_closed(self):
        context = Mock()
        context.new_page.return_value.goto.return_value = None
        with TemporaryDirectory() as directory, \
                patch('account_creation.profile_home.profile_is_confirmed', return_value=False), \
                patch.object(ads, 'collect') as collect, patch.object(ads, 'bounded_browser_call') as bounded:
            result = ads.collect_after_failure(context, 'fixture-env', EMAIL, 'Example Person',
                                               'profile_home_opened', directory=directory, timeout_ms=0)
            self.assertEqual(result.reason, 'personal_profile_not_confirmed')
            self.assertEqual(ads.load_result('fixture-env', email=EMAIL, directory=directory), result)
        collect.assert_not_called()
        bounded.assert_called_once_with(context.new_page.return_value, 'close', timeout=5)

    def test_profile_verified_before_collecting_and_only_disposable_tab_closed(self):
        context = Mock()
        context.new_page.return_value.goto.return_value = None
        with patch('account_creation.profile_home.profile_is_confirmed', return_value=True) as confirm, \
                patch.object(ads, 'collect', return_value=ads.AdAccountResult('verified', ID)) as collect, \
                patch.object(ads, 'bounded_browser_call') as bounded:
            result = ads.collect_after_failure(context, 'fixture-env', EMAIL, 'Example Person', 'submitted_needs_review')
        self.assertEqual(result.account_id, ID)
        confirm.assert_called_once_with(context.new_page.return_value, 'Example Person', require_actions=True)
        collect.assert_called_once_with(context, 'fixture-env', EMAIL, directory=None, retry=True)
        bounded.assert_called_once_with(context.new_page.return_value, 'close', timeout=5)

    def test_verified_failed_result_queries_original_environment_serial(self):
        task = {'task_id': 'fixture-task', 'row': 2, 'batch_id': 'fixture-batch', 'config': {'remark': EMAIL}}
        result = SimpleNamespace(outcome='failed', recovery={}, environment='fixture-env', completed_on=None,
                                 page_creation_result='', reason='fixture', diagnostic=None)
        adapter = Mock()
        adapter.query_environment.return_value = {'serial_number': '42'}
        with patch.object(ads, 'load_result', return_value=ads.AdAccountResult('verified', ID)), \
                patch('task_queue.account_cluster_node.current_stage', return_value='fixture'), \
                patch('task_queue.account_cluster_node.save_outbox') as save:
            report_result(Mock(), adapter, task, result, Path('unused'))
        self.assertEqual(save.call_args.args[1]['serial'], '42')
        self.assertEqual(save.call_args.args[1]['outcome'], 'failed')


class FailedIdDeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ClusterStore(Path(directory.name) / 'fixture.sqlite3', cipher=Cipher())
        self.store.configure(2, 2, enabled=True)
        entry = account_from_row('fixture/Sheet1', {'email': EMAIL, 'email_password': 'fixture',
            'name': 'Example Person', 'proxy': 'proxy.invalid:443:u:p', 'status': 'NEW', 'adsPowerId': '', 'rowNumber': 2})
        self.store.ingest([(2, entry)])
        self.store.heartbeat('local', {'ready': True})
        self.task = self.store.claim('local', 'a' * 32, {entry.task_id})[0]

    def finish(self, outcome='failed', status='verified'):
        self.store.result('local', self.task['task_id'], {'outcome': outcome, 'environment': 'fixture-env',
            'serial': '42', 'reason': 'fixture original failure',
            'ad_account': {'status': status, 'account_id': ID if status == 'verified' else '', 'reason': ''}})

    def test_failure_id_delivers_without_writing_creation_result_or_changing_state(self):
        for outcome in ['failed', 'review']:
            with self.subTest(outcome=outcome):
                # This test's second case uses a fresh, explicitly assigned fixture task.
                if outcome == 'review':
                    with self.store.tx() as db:
                        db.execute("UPDATE tasks SET state='assigned' WHERE id=?", (self.task['task_id'],))
                self.finish(outcome)
                coordinator = Coordinator({'google': {}}, store=self.store)
                with patch('task_queue.account_cluster.SheetClient') as sheet:
                    coordinator.deliver()
                    coordinator.deliver()
                sheet.return_value.write_failed_ad_account_id.assert_called_once_with(EMAIL, ID, '42')
                sheet.return_value.write_result.assert_not_called()
                with self.store.tx() as db:
                    row = db.execute('SELECT state,reason,completed_on FROM tasks').fetchone()
                    self.assertEqual(tuple(row), (outcome, 'fixture original failure', None))
                    self.assertEqual(db.execute('SELECT count(*) FROM ad_account_writebacks').fetchone()[0], 0)

    def test_write_failure_persists_across_restart_and_only_retries_id_delivery(self):
        self.finish()
        with patch('task_queue.account_cluster.SheetClient') as sheet:
            sheet.return_value.write_failed_ad_account_id.side_effect = [SheetError('fixture'), None]
            Coordinator({'google': {}}, store=self.store).deliver()
            restarted = ClusterStore(self.store.path, cipher=Cipher())
            Coordinator({'google': {}}, store=restarted).deliver()
            self.assertEqual(sheet.return_value.write_failed_ad_account_id.call_count, 1)
            with patch('task_queue.account_cluster.time.time', return_value=10**12):
                Coordinator({'google': {}}, store=restarted).deliver()
            self.assertEqual(sheet.return_value.write_failed_ad_account_id.call_count, 2)
            sheet.return_value.write_result.assert_not_called()
        with restarted.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM tasks').fetchone()[0], 'failed')

    def test_unavailable_id_is_not_queued_or_written(self):
        self.finish(status='unavailable')
        with patch('task_queue.account_cluster.SheetClient') as sheet:
            Coordinator({'google': {}}, store=self.store).deliver()
            sheet.return_value.write_failed_ad_account_id.assert_not_called()
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM ad_account_writebacks').fetchone()[0], 0)

    def test_blank_or_matching_sheet_serial_is_allowed_mismatch_is_rejected(self):
        sheet = SheetClient('https://script.google.com/macros/s/fixture/exec', 'fixture', 'fixture')
        sheet.read_account = Mock()
        sheet.write_ad_account_id = Mock()
        for serial in ['', '42']:
            sheet.read_account.return_value = {'email': EMAIL, 'adsPowerId': serial}
            sheet.write_failed_ad_account_id(EMAIL, ID, '42')
            sheet.write_ad_account_id.assert_called_with(EMAIL, ID, serial)
        sheet.write_ad_account_id.reset_mock()
        for environment_serial in ['43', None]:
            with self.assertRaises(SheetError):
                sheet.write_failed_ad_account_id(EMAIL, ID, environment_serial)
        sheet.write_ad_account_id.assert_not_called()


class FailureIdentityDomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def test_me_landing_checks_real_dom_and_preserves_failed_tab(self):
        for name, permitted in [('Example Person', True), ('Other Person', False)]:
            with self.subTest(name=name), self.browser.new_context() as context, TemporaryDirectory() as directory:
                def respond(route):
                    route.fulfill(status=200, content_type='text/html', body=(
                        '<h1>' + name + '</h1><button aria-label="Profile picture actions">Avatar</button>'
                        '<script>if(location.pathname==="/me/")history.replaceState({},"","/profile.php?id=123456");</script>'))
                context.route('**/*', respond)
                original = context.new_page()
                original.goto('https://www.facebook.com/pages/creation/')
                original_url, original_html = original.url, original.content()
                with patch.object(ads, 'collect', return_value=ads.AdAccountResult('verified', ID)) as collect:
                    ads.collect_after_failure(context, 'fixture-env', EMAIL, 'Example Person',
                                              'profile_home_opened', directory=directory, timeout_ms=1000)
                self.assertEqual(collect.call_count, int(permitted))
                self.assertEqual(context.pages, [original])
                self.assertEqual((original.url, original.content()), (original_url, original_html))


if __name__ == '__main__':
    unittest.main()
