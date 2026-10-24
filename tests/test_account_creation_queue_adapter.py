"""仅临时原业务库、虚构配置和假业务/HTTP；不启动真实账号或服务。"""
from contextlib import closing, nullcontext, redirect_stdout
from datetime import datetime
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import requests

from account_creation import batch, batch_state, completion_date, queue_adapter, webmail, workflow
from account_creation.batch_state import BatchStateError, BatchStore
from account_creation.profiles import ProfileCreationUncertain
from account_creation.registration import RegistrationReviewRequired
from account_creation.workflow_state import WorkflowState, STEPS, PAGE_STEPS
from shared.environment_lock import environment_lock


TASK = 'account-' + 'a' * 64
ENV = 'fictional-env'


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.database = self.root / 'batch/tasks.sqlite3'
        self.authority = patch.object(batch_state, 'DEFAULT_DATABASE', self.database)
        self.authority.start()
        self.addCleanup(self.authority.stop)
        self.runtime = {'batch_database': str(self.database), 'base_url': 'http://127.0.0.1:50325',
                        'avatar_directory': str(self.root / 'avatars'),
                        'background_directory': str(self.root / 'covers')}
        self.adapter = queue_adapter.create_adapter(self.runtime)
        self.store = self.adapter.store
        # 原手动入口已创建的临时业务索引；适配器不能自行创建它。
        with self.store.transaction():
            pass
        self.config = batch.parse_accounts(
            'person@example.test fake-password Example Person 192.0.2.1:1080:user:secret',
            options=self.adapter.options)[0].config
        self.account = batch.account_from_config(self.config, self.adapter.options)
        self.client = MagicMock()
        self.client.create_profile.return_value = SimpleNamespace(environment_id=ENV)
        self.adapter.client = self.client
        self.precheck = patch.object(batch, '_precheck_images')
        self.reserve = patch.object(batch, '_reserve_images')
        self.precheck_mock = self.precheck.start()
        self.reserve_mock = self.reserve.start()
        self.addCleanup(self.precheck.stop)
        self.addCleanup(self.reserve.stop)
        self.login = patch.object(batch, '_login', return_value=SimpleNamespace(
            environment_id=ENV, facebook_home_status='opened', completed_on='2026-10-20'))
        self.login_mock = self.login.start()
        self.addCleanup(self.login.stop)
        # execute_account 正常创建自己的关闭客户端；全部替换，绝不真实 HTTP。
        self.close = patch.object(batch.BatchClient, 'close_completed')
        self.close_mock = self.close.start()
        self.addCleanup(self.close.stop)
        self.sleep = patch.object(batch.time, 'sleep')
        self.sleep_mock = self.sleep.start()
        self.addCleanup(self.sleep.stop)
        self.output = redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def execute(self, *, environment=None, config=None, callback=None, task_id=TASK):
        return self.adapter.execute(task_id=task_id, config=config or self.config,
                                    environment_id=environment,
                                    on_environment_created=callback or MagicMock())

    def test_page_refusal_optional_result_survives_completed_recovery(self):
        self.login_mock.return_value = SimpleNamespace(environment_id=ENV, facebook_home_status='opened',
            page_creation_required=True, page_creation_status='unavailable', page_id=None,
            page_creation_restriction='too_many_pages', completed_on='2026-10-22')
        result = self.execute()
        self.assertEqual((result['outcome'], result['page_creation_result'], result['completed_on']),
                         ('completed', '无法创建主页', '2026-10-22'))
        self.login_mock.side_effect = AssertionError('Must not replay completed business')
        self.assertEqual(self.execute(environment=ENV)['page_creation_result'], '无法创建主页')

    def ready(self, *, completed=False, closed=False, date=None):
        a = self.account
        self.store.register(a.account, a.fingerprint)
        self.store.update(a.account, a.fingerprint, creation='creating')
        self.store.update(a.account, a.fingerprint, creation='ready', environment=ENV,
                          images_ready=1, token='c' * 32)
        if completed:
            self.store.update(a.account, a.fingerprint, outcome='completed', completed_on=date)
        if closed:
            self.store.update(a.account, a.fingerprint, close_state='closed')

    def row(self):
        return self.store.get(self.account.account)

    def test_factory_requires_explicit_paths_and_original_database(self):
        for key in ('batch_database', 'base_url', 'avatar_directory', 'background_directory'):
            runtime = {k: v for k, v in self.runtime.items() if k != key}
            with self.subTest(key=key), self.assertRaises(queue_adapter.QueueAdapterError):
                queue_adapter.create_adapter(runtime)
        alternate = self.root / 'another/tasks.sqlite3'
        with self.assertRaises(queue_adapter.QueueAdapterError):
            queue_adapter.create_adapter({**self.runtime, 'batch_database': str(alternate)})
        self.assertFalse(alternate.exists())

    def test_missing_empty_or_unguarded_original_database_never_initialized(self):
        for damage in ('missing', 'empty', 'guard', 'version', 'columns'):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'tasks.sqlite3'
                store = BatchStore(path)
                with store.transaction():
                    pass
                if damage == 'missing':
                    path.unlink()
                elif damage == 'empty':
                    path.write_bytes(b'')
                elif damage == 'guard':
                    path.with_suffix('.initialized').unlink()
                else:
                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute('PRAGMA user_version=0' if damage == 'version'
                                   else 'ALTER TABLE tasks DROP COLUMN diagnostic')
                before = path.read_bytes() if path.exists() else None
                with patch.object(batch_state, 'DEFAULT_DATABASE', path):
                    adapter = queue_adapter.create_adapter({**self.runtime, 'batch_database': str(path)})
                    with self.assertRaises(queue_adapter.QueueAdapterError):
                        adapter.execute(task_id=TASK, config=self.config, environment_id=None,
                                        on_environment_created=MagicMock())
                self.assertEqual(path.read_bytes() if path.exists() else None, before)
        self.client.create_profile.assert_not_called()
        self.login_mock.assert_not_called()

    def test_keyword_only_contract_and_invalid_input_stop_without_business(self):
        with self.assertRaises(TypeError):
            self.adapter.execute(TASK, self.config, None, MagicMock())
        for kwargs in ({'task_id': 'bad'}, {'environment_id': '../env'},
                       {'config': {**self.config, 'status': 'NEW'}}, {'on_environment_created': None}):
            args = dict(task_id=TASK, config=self.config, environment_id=None,
                        on_environment_created=MagicMock())
            with self.subTest(kwargs=tuple(kwargs)), self.assertRaises(queue_adapter.QueueAdapterError):
                self.adapter.execute(**{**args, **kwargs})
        self.client.create_profile.assert_not_called()

    def test_manual_and_config_entry_use_identical_original_fingerprint(self):
        original = batch.parse_accounts(
            'person@example.test fake-password Example Person 192.0.2.1:1080:user:secret',
            options=self.adapter.options)[0]
        self.assertEqual((self.account.account, self.account.fingerprint),
                         (original.account, original.fingerprint))
        self.ready()
        callback = MagicMock()
        result = self.execute(callback=callback)
        self.assertEqual(result['outcome'], 'completed')
        self.assertEqual(result['environment_id'], ENV)
        callback.assert_called_once_with(ENV)
        self.client.create_profile.assert_not_called()
        self.precheck_mock.assert_not_called()
        self.reserve_mock.assert_not_called()

    def test_new_environment_durable_callback_precedes_images_and_business(self):
        events = []
        def callback(environment):
            self.assertEqual((self.row()['creation'], self.row()['environment']), ('ready', ENV))
            self.assertEqual(self.row()['images_ready'], 0)
            self.login_mock.assert_not_called()
            events.append('callback')
        self.reserve_mock.side_effect = lambda *args: events.append('images')
        self.login_mock.side_effect = lambda *args, **kwargs: (
            events.append('business') or SimpleNamespace(environment_id=ENV, facebook_home_status='opened',
                                                       completed_on='2026-10-20'))
        result = self.execute(callback=callback)
        self.assertEqual(events, ['callback', 'images', 'business'])
        self.assertEqual(result, {'outcome': 'completed', 'environment_id': ENV,
                                  'completed_on': '2026-10-20'})
        self.client.create_profile.assert_called_once()
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT task_id,account FROM queue_tasks').fetchall(),
                             [(TASK, self.account.account)])
        for secret in ('fake-password', 'person@example.test', 'Example Person', '192.0.2.1'):
            self.assertNotIn(secret, repr(result))
            self.assertNotIn(secret.encode(), self.database.read_bytes())

    def test_callback_failure_stops_after_durable_id_then_resume_without_create(self):
        with self.assertRaisesRegex(queue_adapter.QueueAdapterError, '回调失败'):
            self.execute(callback=MagicMock(side_effect=OSError('do-not-expose-secret')))
        self.assertEqual((self.row()['creation'], self.row()['environment']), ('ready', ENV))
        self.reserve_mock.assert_not_called()
        self.login_mock.assert_not_called()
        result = self.execute()
        self.assertEqual(result['outcome'], 'completed')
        self.client.create_profile.assert_called_once()

    def test_existing_explicit_environment_reused_and_unknown_id_never_creates(self):
        self.assertEqual(self.execute(environment=ENV)['outcome'], 'review')
        self.assertIsNone(self.row())
        self.ready()
        self.assertEqual(self.execute(environment='another-env')['outcome'], 'review')
        self.assertEqual(self.row()['environment'], ENV)
        self.assertEqual(self.execute(environment=ENV)['outcome'], 'completed')
        self.client.create_profile.assert_not_called()

    def test_unknown_creation_stops_and_never_recreates(self):
        self.store.register(self.account.account, self.account.fingerprint)
        self.store.update(self.account.account, self.account.fingerprint, creation='creating')
        callback = MagicMock()
        self.assertEqual(self.execute(callback=callback)['outcome'], 'review')
        self.assertEqual(self.execute(environment=ENV)['outcome'], 'review')
        self.client.create_profile.assert_not_called()
        callback.assert_not_called()
        self.login_mock.assert_not_called()

    def test_ambiguous_create_persists_uncertain_and_later_run_cannot_resend(self):
        self.client.create_profile.side_effect = ProfileCreationUncertain('secret')
        self.assertEqual(self.execute()['outcome'], 'review')
        self.assertEqual(self.row()['creation'], 'uncertain')
        self.assertEqual(self.execute()['outcome'], 'review')
        self.client.create_profile.assert_called_once()
        self.login_mock.assert_not_called()

    def test_fingerprint_mismatch_keeps_old_index_and_never_calls_callback(self):
        self.ready()
        before = self.row()
        # 表格新 name 不等于旧手动 batch-name，不能偷偷改原 fingerprint。
        config = {**self.config, 'name': 'sheet-new-name'}
        callback = MagicMock()
        result = self.execute(config=config, callback=callback)
        self.assertEqual(result['outcome'], 'review')
        self.assertIsNone(result['environment_id'])
        self.assertEqual(self.row(), before)
        callback.assert_not_called()
        self.client.create_profile.assert_not_called()

    def test_task_id_cannot_retarget_another_email(self):
        self.ready(completed=True, closed=True, date='2026-10-19')
        self.assertEqual(self.execute()['outcome'], 'completed')
        result = self.execute(config={**self.config, 'remark': 'other@example.test'})
        self.assertEqual(result['outcome'], 'review')
        self.client.create_profile.assert_not_called()
        self.login_mock.assert_not_called()

    def test_coordinator_and_account_locks_block_duplicate_dispatch(self):
        self.ready()
        for key in ('account-creation-batch-coordinator', self.account.account):
            with self.subTest(key=key), environment_lock(key, self.store.locks):
                self.assertEqual(self.execute()['outcome'], 'review')
        self.client.create_profile.assert_not_called()
        self.login_mock.assert_not_called()

    def test_success_date_is_saved_before_close_and_reused_on_later_run(self):
        def close(environment):
            row = self.row()
            self.assertEqual((row['outcome'], row['completed_on']), ('completed', '2026-10-20'))
        self.close_mock.side_effect = close
        first = self.execute()
        self.login_mock.reset_mock()
        self.login_mock.return_value.completed_on = '2026-10-21'
        callback = MagicMock()
        later = self.execute(callback=callback)
        self.assertEqual(later['completed_on'], first['completed_on'])
        callback.assert_called_once_with(ENV)
        self.login_mock.assert_not_called()
        self.close_mock.assert_called_once_with(ENV)

    def test_close_pending_retries_only_close_keeps_original_date(self):
        self.close_mock.side_effect = OSError('private-error')
        first = self.execute()
        self.assertEqual((first['outcome'], first['completed_on']), ('close_pending', '2026-10-20'))
        self.assertEqual(self.login_mock.call_count, 1)
        self.assertEqual(self.close_mock.call_count, 4)
        self.assertEqual(self.sleep_mock.call_args_list, [unittest.mock.call(15)] * 3)
        self.login_mock.reset_mock()
        self.close_mock.side_effect = None
        later = self.execute(environment=ENV)
        self.assertEqual((later['outcome'], later['completed_on']), ('completed', '2026-10-20'))
        self.login_mock.assert_not_called()
        self.client.create_profile.assert_called_once()

    def test_legacy_completed_unknown_date_stays_missing_and_only_closes(self):
        self.ready(completed=True)
        first = self.execute()
        self.assertEqual(first['outcome'], 'completed')
        self.assertIsNone(first['completed_on'])
        self.assertIsNone(self.execute()['completed_on'])
        self.login_mock.assert_not_called()
        self.client.create_profile.assert_not_called()

    def test_business_failure_retry_budget_keeps_original_environment_and_token(self):
        self.login_mock.side_effect = RuntimeError('private-business-error')
        result = self.execute()
        self.assertEqual(result['outcome'], 'failed')
        self.assertIsNone(result['completed_on'])
        self.assertEqual(self.login_mock.call_count, 4)
        self.assertTrue(all(c.args[0] == ENV for c in self.login_mock.call_args_list))
        self.client.create_profile.assert_called_once()
        self.reserve_mock.assert_called_once()
        self.close_mock.assert_not_called()

    def test_completion_persistence_failure_never_closes_or_reports_completed(self):
        self.ready()
        original = BatchStore.update
        def update(store, *args, **kwargs):
            if kwargs.get('outcome') == 'completed':
                raise BatchStateError('fake disk error')
            return original(store, *args, **kwargs)
        with patch.object(BatchStore, 'update', update):
            result = self.execute()
        self.assertEqual(result['outcome'], 'review')
        self.close_mock.assert_not_called()
        self.assertEqual(self.row()['outcome'], 'running')

    def test_crash_gap_after_home_before_batch_completion_recovers_original_day(self):
        directory = self.root / 'workflows'
        state = WorkflowState(ENV, 'd' * 64, directory=directory)
        for step in STEPS[:-1]:
            if step == 'remark':
                state.metadata('key_digest', 'e' * 64)
            state.mark(step)

        def login(*args, **kwargs):
            current = WorkflowState(ENV, 'd' * 64, directory=directory)
            current.mark('home')
            obj = object.__new__(workflow.Workflow)
            obj.environment_id, obj.state, obj.op, obj.key = ENV, current, webmail, None
            return obj.result('logged_in')
        self.login_mock.side_effect = login
        original = BatchStore.update
        def update(store, *args, **kwargs):
            if kwargs.get('outcome') == 'completed':
                raise BatchStateError('fake disk error')
            return original(store, *args, **kwargs)
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-20'), \
                patch.object(BatchStore, 'update', update):
            self.assertEqual(self.execute()['outcome'], 'review')
        self.close_mock.assert_not_called()
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-21') as clock:
            result = self.execute(environment=ENV)
        clock.assert_not_called()
        self.assertEqual((result['outcome'], result['completed_on']), ('completed', '2026-10-20'))
        self.assertEqual(self.row()['completed_on'], '2026-10-20')
        self.client.create_profile.assert_called_once()

    def test_callback_failure_on_existing_completed_item_stops_close(self):
        self.ready(completed=True, date='2026-10-19')
        with self.assertRaises(queue_adapter.QueueAdapterError):
            self.execute(callback=MagicMock(side_effect=OSError('fake')))
        self.assertEqual(self.row()['completed_on'], '2026-10-19')
        self.close_mock.assert_not_called()
        self.login_mock.assert_not_called()

    def test_verified_page_crash_before_queue_completion_keeps_original_day_and_environment(self):
        directory = self.root / 'new-page-workflow'
        state = WorkflowState(ENV, 'f' * 64, directory=directory, require_page_creation=True)
        state.metadata('key_digest', 'e' * 64)
        for step in STEPS:
            state.mark(step)
        self.assertIsNone(state.record['completed_on'])

        def login(*args, **kwargs):
            current = WorkflowState(ENV, 'f' * 64, directory=directory, require_page_creation=True)
            if current.page_status('verify') != 'done':
                for step in PAGE_STEPS[:-1]:
                    current.mark_page(step)
                current.finish_page('700000000000001')
            obj = object.__new__(workflow.Workflow)
            obj.environment_id, obj.state, obj.op, obj.key = ENV, current, webmail, None
            return obj.result('resumed')

        self.login_mock.side_effect = login
        original = BatchStore.update

        def update(store, *args, **kwargs):
            if kwargs.get('outcome') == 'completed':
                raise BatchStateError('offline crash gap')
            return original(store, *args, **kwargs)

        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-22'), \
                patch.object(BatchStore, 'update', update):
            self.assertEqual(self.execute()['outcome'], 'review')
        self.close_mock.assert_not_called()
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-23') as clock:
            result = self.execute(environment=ENV)
        clock.assert_not_called()
        self.assertEqual((result['outcome'], result['completed_on']), ('completed', '2026-10-22'))
        self.client.create_profile.assert_called_once()
        loaded = WorkflowState(ENV, 'f' * 64, directory=directory, require_page_creation=True)
        self.assertEqual(loaded.record['page_creation']['page_id'], '700000000000001')

    def test_query_exact_id_returns_only_actual_numeric_serial_without_business(self):
        for serial in ('2058', 2058):
            self.client._remark_request.return_value = {'list': [
                {'user_id': 'another', 'serial_number': '1'},
                {'user_id': ENV, 'serial_number': serial, 'remark': 'private'}]}
            self.assertEqual(self.adapter.query_environment(environment_id=ENV),
                             {'environment_id': ENV, 'serial_number': '2058'})
        self.client._remark_request.assert_called_with('GET', '/api/v1/user/list',
            params={'user_id': ENV, 'page': 1, 'page_size': 100})
        self.client.create_profile.assert_not_called()
        self.client.start_environment.assert_not_called()
        self.login_mock.assert_not_called()

    def test_query_wrong_missing_duplicate_invalid_serial_cannot_fall_back_to_create(self):
        for data in (None, {}, {'list': []}, {'list': [{'user_id': 'wrong', 'serial_number': '2058'}]},
                     {'list': [{'user_id': ENV}, {'user_id': ENV}]}):
            self.client._remark_request.return_value = data
            with self.subTest(data=data), self.assertRaises(queue_adapter.QueueAdapterError):
                self.adapter.query_environment(environment_id=ENV)
        for serial in (None, True, 1.5, 0, -1, '', '000', '1.0', ' 2058', 'env-id', '２０５８'):
            self.client._remark_request.return_value = {'list': [{'user_id': ENV, 'serial_number': serial}]}
            with self.subTest(serial=serial), self.assertRaises(queue_adapter.QueueAdapterError):
                self.adapter.query_environment(environment_id=ENV)
        self.client._remark_request.side_effect = OSError('never expose')
        with self.assertRaisesRegex(queue_adapter.QueueAdapterError, '仅可重试补查'):
            self.adapter.query_environment(environment_id=ENV)
        self.client.create_profile.assert_not_called()
        self.client.start_environment.assert_not_called()

    def test_query_reuses_existing_auth_rate_gate_and_no_browser_even_on_failure(self):
        with patch.dict('os.environ', {'ADSPOWER_API_KEY': 'fictional-key'}):
            self.adapter.client = batch.BatchClient(self.runtime['base_url'])
        response = MagicMock(status_code=200)
        response.json.return_value = {'code': 0, 'data': {'list': [
            {'user_id': ENV, 'serial_number': '2058'}]}}
        session = MagicMock()
        session.__enter__.return_value = session
        session.request.return_value = response
        with patch.object(self.adapter.client, 'api_slot', return_value=nullcontext()) as gate, \
                patch.object(requests, 'Session', return_value=session), \
                patch.object(self.adapter.client, 'create_profile') as create, \
                patch.object(self.adapter.client, 'start_environment') as start:
            self.assertEqual(self.adapter.query_environment(environment_id=ENV)['serial_number'], '2058')
            gate.assert_called_once()
            self.assertFalse(session.trust_env)
            kwargs = session.request.call_args.kwargs
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer fictional-key')
            self.assertFalse(kwargs['allow_redirects'])
            response.status_code = 429
            with self.assertRaises(queue_adapter.QueueAdapterError):
                self.adapter.query_environment(environment_id=ENV)
            create.assert_not_called()
            start.assert_not_called()


class CompletionDateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def state(self):
        return WorkflowState(ENV, 'a' * 64, directory=self.root)

    def through_done(self):
        state = self.state()
        for step in STEPS[:-1]:
            if step == 'remark':
                state.metadata('key_digest', 'b' * 64)
            state.mark(step)
        return state

    def test_beijing_midnight_uses_utc_plus_eight_not_machine_timezone(self):
        for utc, expected in (('2026-10-20T15:59:59+00:00', '2026-10-20'),
                              ('2026-10-20T16:00:00+00:00', '2026-10-21')):
            moment = datetime.fromisoformat(utc)
            with patch.object(completion_date, 'datetime') as clock:
                clock.now.side_effect = lambda tz: moment.astimezone(tz)
                self.assertEqual(completion_date.beijing_today(), expected)
                self.assertEqual(clock.now.call_args.args[0].utcoffset(None).total_seconds(), 8 * 3600)

    def test_first_home_success_date_atomic_and_returned_from_actual_workflow_result(self):
        state = self.through_done()
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-20'):
            state.mark('home', 'attempting')
            self.assertIsNone(self.state().record['completed_on'])
            state.mark('home')
        with patch('account_creation.workflow_state.beijing_today', return_value='2026-10-21'):
            resumed = self.state()
            resumed.mark('home')
        self.assertEqual(self.state().record['completed_on'], '2026-10-20')
        obj = object.__new__(workflow.Workflow)
        obj.environment_id, obj.state, obj.op, obj.key = ENV, resumed, webmail, None
        self.assertEqual(obj.result('logged_in').completed_on, '2026-10-20')

    def test_legacy_home_done_no_date_never_guesses_today(self):
        state = self.through_done()
        state.mark('home')
        record = json.loads(state.path.read_text())
        del record['completed_on']
        state.path.write_text(json.dumps(record))
        with patch('account_creation.workflow_state.beijing_today') as clock:
            self.state().mark('home')
        clock.assert_not_called()
        self.assertIsNone(self.state().record['completed_on'])

    def test_home_checkpoint_disk_failure_preserves_unfinished_no_date(self):
        state = self.through_done()
        state.mark('home', 'attempting')
        with patch('account_creation.workflow_state.os.replace', side_effect=OSError('fake')):
            with self.assertRaises(RegistrationReviewRequired):
                state.mark('home')
        self.assertEqual(self.state().status('home'), 'attempting')
        self.assertIsNone(self.state().record['completed_on'])

    def test_invalid_workflow_dates_and_premature_dates_stop(self):
        state = self.through_done()
        for value in ('2026-02-30', '2026-1-01', '2026-10-20', True, 123):
            state.path.write_text(json.dumps({**state.record, 'completed_on': value}))
            with self.subTest(value=value), self.assertRaises(RegistrationReviewRequired):
                self.state()

    def test_batch_v2_migration_keeps_legacy_id_and_unknown_date(self):
        path = self.root / 'tasks.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('''CREATE TABLE tasks(account TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,
                creation TEXT NOT NULL,environment TEXT UNIQUE,images_ready INTEGER NOT NULL DEFAULT 0,
                outcome TEXT NOT NULL DEFAULT 'pending',close_state TEXT NOT NULL DEFAULT 'pending',
                token TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '',
                diagnostic TEXT NOT NULL DEFAULT '')''')
            db.execute('PRAGMA user_version=2')
            db.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)',
                       ('a' * 64, 'b' * 64, 'ready', ENV, 1, 'completed', 'pending', 'c' * 32, '', ''))
        store = BatchStore(path)
        row = store.get('a' * 64)
        self.assertEqual((row['environment'], row['outcome'], row['token']), (ENV, 'completed', 'c' * 32))
        self.assertIsNone(row['completed_on'])
        with self.assertRaises(BatchStateError):
            store.update('a' * 64, 'b' * 64, completed_on='2026-10-20')

    def test_batch_known_date_cannot_be_changed_removed_or_set_before_success(self):
        store = BatchStore(self.root / 'tasks.sqlite3')
        a, f = 'a' * 64, 'b' * 64
        store.register(a, f)
        with self.assertRaises(BatchStateError):
            store.update(a, f, completed_on='2026-10-20')
        store.update(a, f, creation='creating')
        store.update(a, f, creation='ready', environment=ENV, images_ready=1, token='c' * 32)
        for date in ('2026-02-30', '2026-1-20'):
            with self.assertRaises(BatchStateError):
                store.update(a, f, outcome='completed', completed_on=date)
        store.update(a, f, outcome='completed', completed_on='2026-10-20')
        for date in (None, '2026-10-21'):
            with self.assertRaises(BatchStateError):
                store.update(a, f, completed_on=date)
        self.assertEqual(store.get(a)['completed_on'], '2026-10-20')


if __name__ == '__main__':
    unittest.main()
