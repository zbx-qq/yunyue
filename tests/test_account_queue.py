import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from shared.environment_lock import EnvironmentInUse, environment_lock
from task_queue.account_secrets import AccountCipher, AccountSecretError
from task_queue.account_store import AccountStore, AccountStateError
from task_queue.account_worker import AccountRunner, load_adapter
from task_queue.sheet_accounts import SheetError, account_from_row


class FixtureCipher:
    def __init__(self):
        self.key = AESGCM(b'\x13' * 32)

    def seal(self, value, task_id):
        nonce = os.urandom(12)
        return nonce + self.key.encrypt(nonce, json.dumps(value).encode(), task_id.encode())

    def open(self, value, task_id):
        return json.loads(self.key.decrypt(value[:12], value[12:], task_id.encode()))


def account(**values):
    return account_from_row('fixture/Sheet1', {'email': 'one@example.invalid', 'email_password': 'fixture-password',
        'name': 'Example User', 'proxy': 'proxy.invalid:443:user:fixture-proxy',
        'status': 'NEW', 'adsPowerId': '', **values})


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000
        self.path = Path(self.temp.name) / 'queue.sqlite3'
        self.store = AccountStore(self.path, 'fixture/Sheet1', cipher=FixtureCipher(), clock=lambda: self.now)
        self.account = account()
        self.sheet = Mock()
        self.sheet.pending.return_value = [self.account]
        self.adapter = Mock()
        self.adapter.execute.side_effect = self.execute
        self.adapter.query_environment.return_value = {'environment_id': 'env-one', 'serial_number': '2058'}
        self.runner = AccountRunner(self.store, self.sheet, self.adapter)

    @staticmethod
    def execute(**kwargs):
        kwargs['on_environment_created']('env-one')
        return {'outcome': 'completed', 'environment_id': 'env-one', 'completed_on': '2026-10-19'}

    def test_repeated_poll_never_recreates_completed_account(self):
        self.runner.run_once()
        self.runner.run_once()
        self.assertEqual(self.adapter.execute.call_count, 1)
        self.assertEqual(self.sheet.write_result.call_count, 1)
        self.assertEqual(self.store.counts(), {'reported': 1})
        row = self.store.get(self.account.task_id)
        self.assertIsNone(row['payload'])
        self.assertIsNone(row['address'])

    def test_credentials_encrypted_at_rest(self):
        self.runner.sync()
        raw = self.path.read_bytes()
        for value in (b'fixture-password', b'fixture-proxy', b'one@example.invalid'):
            self.assertNotIn(value, raw)
        row = self.store.get(self.account.task_id)
        self.assertEqual(self.store.cipher.open(row['payload'], row['task_id']), self.account.config)

    def test_callback_is_durable_before_execute_continues(self):
        def execution(**kwargs):
            kwargs['on_environment_created']('env-one')
            self.assertEqual(self.store.get(kwargs['task_id'])['environment_id'], 'env-one')
            raise RuntimeError('private-data')
        self.adapter.execute.side_effect = execution
        self.runner.run_once()
        row = self.store.get(self.account.task_id)
        self.assertEqual(row['state'], 'review')
        self.assertNotIn('private-data', row['reason'])
        self.sheet.write_result.assert_not_called()

    def test_writeback_failure_retries_result_only_after_restart(self):
        self.sheet.write_result.side_effect = [SheetError('timeout'), None]
        self.runner.run_once()
        row = self.store.get(self.account.task_id)
        self.assertEqual(row['state'], 'completed')
        self.assertEqual(row['serial_number'], '2058')
        self.assertIsNone(row['payload'])
        self.now += 86431
        AccountRunner(self.store, self.sheet, self.adapter).run_once()
        self.assertEqual(self.store.counts(), {'reported': 1})
        self.assertEqual(self.adapter.execute.call_count, 1)
        self.assertEqual(self.adapter.query_environment.call_count, 1)
        for call in self.sheet.write_result.call_args_list:
            self.assertEqual(call.args, ('one@example.invalid', '2058', '2026-10-19'))

    def test_number_query_failure_never_replays_browser(self):
        self.adapter.query_environment.side_effect = [RuntimeError('unavailable'),
            {'environment_id': 'env-one', 'serial_number': '2058'}]
        self.runner.run_once()
        self.assertEqual(self.store.get(self.account.task_id)['state'], 'completed')
        self.now += 31
        self.runner.run_once()
        self.assertEqual(self.adapter.execute.call_count, 1)
        self.assertEqual(self.store.counts(), {'reported': 1})

    def test_missing_or_invalid_date_retains_business_completion_without_replay(self):
        self.adapter.execute.side_effect = lambda **kwargs: {'outcome': 'completed', 'environment_id': 'env-one'}
        self.runner.run_once()
        row = self.store.get(self.account.task_id)
        self.assertEqual(row['state'], 'completed')
        self.assertIsNone(row['completed_on'])
        self.assertEqual(row['reason'], 'completion_date_required')
        self.assertIsNone(row['payload'])
        self.now += 86400
        self.runner.run_once()
        self.assertEqual(self.adapter.execute.call_count, 1)
        self.sheet.write_result.assert_not_called()
        self.adapter.query_environment.assert_not_called()

    def test_v1_schema_migration_preserves_completion_without_inventing_date(self):
        import sqlite3
        from contextlib import closing
        self.runner.sync()
        self.store.begin(self.account.task_id)
        self.store.complete(self.account.task_id, 'env-one', '2026-10-19')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('ALTER TABLE account_tasks DROP COLUMN completed_on')
            db.execute('ALTER TABLE account_tasks DROP COLUMN page_creation_result')
            db.execute('PRAGMA user_version=1')
        row = self.store.get(self.account.task_id)
        self.assertEqual(row['state'], 'completed')
        self.assertEqual(row['environment_id'], 'env-one')
        self.assertIsNone(row['completed_on'])
        self.assertEqual(row['reason'], 'completion_date_required')
        self.runner.deliver()
        self.sheet.write_result.assert_not_called()
        self.adapter.query_environment.assert_not_called()

    def test_page_refusal_is_durable_and_writeback_retry_never_executes_again(self):
        def execute(**kwargs):
            return {**self.execute(**kwargs), 'page_creation_result': '无法创建主页'}
        self.adapter.execute.side_effect = execute
        self.sheet.write_result.side_effect = [SheetError('offline write failure'), None]
        self.runner.run_once()
        row = self.store.get(self.account.task_id)
        self.assertEqual((row['state'], row['page_creation_result'], row['completed_on']),
                         ('completed', '无法创建主页', '2026-10-19'))
        self.now += 31
        self.runner.run_once()
        self.adapter.execute.assert_called_once()
        self.assertEqual(self.store.get(self.account.task_id)['state'], 'reported')
        self.sheet.write_result.assert_called_with('one@example.invalid', '2058', '2026-10-19',
                                                  page_creation_result='无法创建主页')

    def test_v2_schema_preserves_existing_number_day_and_adds_empty_page_result(self):
        import sqlite3
        from contextlib import closing
        self.runner.run_once()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('ALTER TABLE account_tasks DROP COLUMN page_creation_result')
            db.execute('PRAGMA user_version=2')
        row = self.store.get(self.account.task_id)
        self.assertEqual((row['state'], row['serial_number'], row['completed_on'], row['page_creation_result']),
                         ('reported', '2058', '2026-10-19', ''))

    def test_wrong_metadata_environment_does_not_write(self):
        self.adapter.query_environment.return_value = {'environment_id': 'other', 'serial_number': '2058'}
        self.runner.run_once()
        self.sheet.write_result.assert_not_called()
        self.assertEqual(self.store.get(self.account.task_id)['state'], 'completed')

    def test_result_backoff_does_not_requery_or_execute_early(self):
        self.adapter.query_environment.side_effect = RuntimeError('unavailable')
        self.runner.run_once()
        self.runner.run_once()
        self.assertEqual(self.adapter.query_environment.call_count, 1)
        self.assertEqual(self.adapter.execute.call_count, 1)
        self.sheet.write_result.assert_not_called()

    def test_failed_business_not_restarted_by_new_scan(self):
        def failed(**kwargs):
            kwargs['on_environment_created']('env-one')
            return {'outcome': 'failed', 'environment_id': 'env-one'}
        self.adapter.execute.side_effect = failed
        self.runner.run_once()
        self.runner.run_once()
        self.assertEqual(self.adapter.execute.call_count, 1)
        self.sheet.write_result.assert_not_called()
        self.assertEqual(self.store.get(self.account.task_id)['state'], 'failed')

    def test_conflicting_environment_result_is_review(self):
        def conflicting(**kwargs):
            kwargs['on_environment_created']('env-one')
            return {'outcome': 'completed', 'environment_id': 'env-other'}
        self.adapter.execute.side_effect = conflicting
        self.runner.run_once()
        row = self.store.get(self.account.task_id)
        self.assertEqual(row['environment_id'], 'env-one')
        self.assertEqual(row['state'], 'review')
        self.sheet.write_result.assert_not_called()

    def test_close_pending_counts_as_business_completion(self):
        self.adapter.execute.side_effect = lambda **kwargs: {'outcome': 'close_pending', 'environment_id': 'env-one', 'completed_on': '2026-10-19'}
        self.runner.run_once()
        self.sheet.write_result.assert_called_once_with('one@example.invalid', '2058', '2026-10-19')

    def test_source_changed_or_withdrawn_before_dispatch_stops(self):
        for replacement in ([], [account(email_password='changed-password')]):
            with self.subTest(replacement=bool(replacement)):
                self.sheet.pending.side_effect = [[self.account], replacement]
                self.runner.run_once()
                self.assertEqual(self.store.get(self.account.task_id)['state'], 'review')
                self.adapter.execute.assert_not_called()

    def test_running_on_restart_is_review_not_automatic_reexecution(self):
        self.runner.sync()
        self.store.begin(self.account.task_id)
        self.runner.run_once()
        self.adapter.execute.assert_not_called()
        self.assertEqual(self.store.get(self.account.task_id)['reason'], 'interrupted')

    def test_manual_resume_requires_bound_environment(self):
        self.runner.sync()
        self.store.begin(self.account.task_id)
        self.store.stop(self.account.task_id)
        with self.assertRaises(AccountStateError):
            self.store.resume(self.account.task_id)
        # A separate failed task whose original environment was reliably persisted.
        other = account(email='two@example.invalid')
        self.store.ingest([other])
        self.store.begin(other.task_id)
        self.store.bind_environment(other.task_id, 'env-two')
        self.store.stop(other.task_id, 'execution_failed', failed=True)
        self.store.resume(other.task_id)
        self.assertEqual(self.store.get(other.task_id)['environment_id'], 'env-two')

    def test_changed_pending_config_is_not_overwritten(self):
        self.runner.sync()
        self.store.ingest([account(email_password='changed-password')])
        row = self.store.get(self.account.task_id)
        self.assertEqual(row['state'], 'review')
        self.assertEqual(row['fingerprint'], self.account.fingerprint)

    def test_missing_or_foreign_database_fails_closed(self):
        self.runner.sync()
        with self.assertRaises(AccountStateError):
            AccountStore(self.path, 'other/Sheet1').counts()
        self.path.unlink()
        with self.assertRaises(AccountStateError):
            self.store.counts()

    def test_coordinator_lock_rejects_second_process_owner(self):
        with environment_lock('fixture-coordinator', self.store.lock_directory):
            with self.assertRaises(EnvironmentInUse):
                with environment_lock('fixture-coordinator', self.store.lock_directory):
                    self.fail('second coordinator acquired lock')

    def test_no_adapter_refuses_execution(self):
        with self.assertRaises(AccountStateError):
            AccountRunner(self.store, self.sheet).run_once()
        self.sheet.pending.assert_not_called()

    def test_bad_adapter_factory_fails_without_returning_private_error(self):
        with self.assertRaises(AccountStateError):
            load_adapter('missing_fixture:factory', {})

    def _real_adapter_roundtrip(self, existing):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from account_creation import batch, batch_state
        original_path = Path(self.temp.name) / 'original-batch/tasks.sqlite3'
        original_store = batch_state.BatchStore(original_path)
        with original_store.transaction():
            pass  # Authoritative fixture store only; never touches the real business index.
        runtime = {'base_url': 'http://127.0.0.1:50325', 'batch_database': str(original_path),
                   'avatar_directory': str(Path(self.temp.name) / 'avatars'),
                   'background_directory': str(Path(self.temp.name) / 'covers')}
        client = Mock()
        client.create_profile.return_value = SimpleNamespace(environment_id='env-one')
        client._remark_request.return_value = {'list': [{'user_id': 'env-one', 'serial_number': '2058'}]}
        with ExitStack() as stack:
            stack.enter_context(patch.object(batch_state, 'DEFAULT_DATABASE', original_path))
            stack.enter_context(patch.object(batch, 'BatchClient', return_value=client))
            stack.enter_context(patch.object(batch, '_precheck_images'))
            stack.enter_context(patch.object(batch, '_reserve_images'))
            login = stack.enter_context(patch.object(batch, '_login', return_value=SimpleNamespace(
                environment_id='env-one', facebook_home_status='opened', completed_on='2026-10-20')))
            adapter = load_adapter('account_creation.queue_adapter:create_adapter', runtime)
            original_account = batch.parse_accounts(
                'one@example.invalid fixture-password Example User proxy.invalid:443:user:fixture-proxy',
                options=adapter.options)[0]
            if existing:
                original_store.register(original_account.account, original_account.fingerprint)
                original_store.update(original_account.account, original_account.fingerprint, creation='creating')
                original_store.update(original_account.account, original_account.fingerprint,
                                      creation='ready', environment='env-one', images_ready=1)
            runner = AccountRunner(self.store, self.sheet, adapter)
            runner.run_once()
            runner.run_once()
            self.assertEqual(self.store.counts(), {'reported': 1})
            self.assertEqual(original_store.get(original_account.account)['completed_on'], '2026-10-20')
            self.assertEqual(login.call_count, 1)
            self.sheet.write_result.assert_called_once_with('one@example.invalid', '2058', '2026-10-20')
            if existing:
                client.create_profile.assert_not_called()
            else:
                client.create_profile.assert_called_once()
            client._remark_request.assert_called_once_with('GET', '/api/v1/user/list', params={
                'user_id': 'env-one', 'page': 1, 'page_size': 100})

    def test_real_adapter_new_task_to_durable_date_and_number_writeback(self):
        self._real_adapter_roundtrip(existing=False)

    def test_real_adapter_reuses_manual_batch_record_without_creation(self):
        self._real_adapter_roundtrip(existing=True)

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI smoke test')
    def test_native_dpapi_is_bound_to_task(self):
        cipher = AccountCipher()
        blob = cipher.seal({'password': 'fictional-only'}, 'account-fixture')
        self.assertNotIn(b'fictional-only', blob)
        self.assertEqual(cipher.open(blob, 'account-fixture'), {'password': 'fictional-only'})
        with self.assertRaises(AccountSecretError):
            cipher.open(blob, 'account-other')


if __name__ == '__main__':
    unittest.main()
