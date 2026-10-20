"""临时限速记录、虚构传输和真实spawn；不调用真实AdsPower或读取真实备注。"""
import base64
import io
import json
import multiprocessing
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests

from account_creation import api_rate_limit as rate, batch, profile_remark as remarks, profiles
from account_creation.api_diagnostics import ApiDiagnostic, error_diagnostic, attach_diagnostic
from account_creation.cover_files import CoverReviewRequired
from account_creation.batch_state import BatchStateError, BatchStore
from account_creation.totp_setup import TotpSetupKey
from account_creation.workflow import Workflow
from account_creation.workflow_state import STEPS, WorkflowState, digest
from shared.environment_lock import environment_lock


KEY = TotpSetupKey(base64.b32encode(b'fictional-only-api-control-key').decode().rstrip('='))
PREFIX = 'example@example.test|fictional-mail-password'
URL = 'http://localhost:50325'


def rate_worker(directory, database, index):
    host = ('localhost', '127.0.0.1', 'local.adspower.net', '[::1]')[index % 4]
    with rate.api_slot(f'http://{host}:50325', directory=directory, interval=.10):
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO events VALUES (?,?)', (time.time(), 'start'))
        time.sleep(.025)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO events VALUES (?,?)', (time.time(), 'end'))
    return index


def hold_rate_slot(directory, ready):
    with rate.api_slot(URL, directory=directory, interval=.35):
        ready.set()
        time.sleep(20)


def browser_start_worker(directory, database, index):
    # 实际跨进程锁/原子记录，测试仅压缩冷却常量以免等待真实15秒。
    rate.BROWSER_START_INTERVAL = .10
    host = ('localhost', '127.0.0.1', 'local.adspower.net', '[::1]')[index % 4]
    with rate.browser_start_slot(f'http://{host}:50325', directory=directory):
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO events VALUES (?,?)', (time.time(), 'start'))
        time.sleep(.025)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('INSERT INTO events VALUES (?,?)', (time.time(), 'end'))
    return index


class ApiRateTests(unittest.TestCase):
    def test_browser_start_slot_spawns_one_at_a_time_with_cooldown_after_response(self):
        self.assertEqual(rate.BROWSER_START_INTERVAL, 15)
        database = self.directory / 'start-events.sqlite3'
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE events(at REAL,phase TEXT)')
        with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context('spawn')) as executor:
            futures = [executor.submit(browser_start_worker, str(self.directory), str(database), index) for index in range(4)]
            self.assertEqual(sorted(f.result(timeout=15) for f in futures), list(range(4)))
        with closing(sqlite3.connect(database)) as db:
            events = db.execute('SELECT at,phase FROM events ORDER BY rowid').fetchall()
        self.assertEqual([phase for _, phase in events], ['start', 'end'] * 4)
        for previous_end, next_start in zip(events[1::2], events[2::2]):
            self.assertGreaterEqual(next_start[0] - previous_end[0], .085)

    def test_browser_start_waits_full_fifteen_after_slow_response_without_blocking_other_apis(self):
        clock = SimpleNamespace(now=100.)
        def sleep(seconds):
            clock.now += seconds
        fake_time = SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now, sleep=sleep)
        with patch.object(rate, 'time', fake_time):
            with rate.browser_start_slot(URL, directory=self.directory / 'starts'):
                self.assertEqual(clock.now, 100.)
                clock.now += 25.  # 公共API等待及慢启动响应
            with rate.api_slot(URL, directory=self.directory / 'apis'):
                self.assertEqual(clock.now, 125.)  # 备注槽不受窗口冷却阻塞
            with rate.browser_start_slot('http://127.0.0.1:50325', directory=self.directory / 'starts'):
                self.assertEqual(clock.now, 140.)

    def test_browser_start_unknown_result_preserves_cooldown_and_never_retries(self):
        clock = SimpleNamespace(now=100.)
        def sleep(seconds):
            clock.now += seconds
        fake_time = SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now, sleep=sleep)
        calls = []
        with patch.object(rate, 'time', fake_time):
            with self.assertRaisesRegex(RuntimeError, 'unknown'):
                with rate.browser_start_slot(URL, directory=self.directory):
                    calls.append(clock.now)
                    clock.now += 5
                    raise RuntimeError('unknown')
            with rate.browser_start_slot(URL, directory=self.directory):
                self.assertEqual(clock.now, 120.)
        self.assertEqual(calls, [100.])

    def test_browser_start_corrupt_record_or_exit_write_failure_is_diagnosed(self):
        path = self.directory / (rate.service_key(URL) + '.json')
        path.write_text('{"unexpected":"fictional-secret"}')
        with self.assertRaises(rate.ApiRateLimitError) as caught:
            with rate.browser_start_slot(URL, directory=self.directory):
                self.fail('must not start')
        self.assertEqual(caught.exception.diagnostic.stage, 'browser_start_gate')
        self.assertEqual(caught.exception.diagnostic.reason, 'gate_state')
        path.unlink()
        original = rate._write
        calls = []
        def write(*args):
            if calls:
                raise OSError('fictional-secret')
            calls.append('before')
            return original(*args)
        with patch.object(rate, '_write', side_effect=write):
            with self.assertRaises(rate.ApiRateLimitError) as caught:
                with rate.browser_start_slot(URL, directory=self.directory):
                    calls.append('started')
        self.assertEqual(calls, ['before', 'started'])
        self.assertEqual(caught.exception.diagnostic.reason, 'start_cooldown_state')
        self.assertEqual(batch._safe_reason(caught.exception), 'browser_start_gate')
        self.assertNotIn('fictional-secret', str(caught.exception))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def test_aliases_share_one_service_but_distinct_ports_and_hosts_do_not(self):
        self.assertEqual(len({rate.service_key(f'http://{host}:50325') for host in (
            'localhost', '127.0.0.1', 'local.adspower.net', '[::1]')}), 1)
        self.assertNotEqual(rate.service_key(URL), rate.service_key('http://localhost:50326'))
        self.assertNotEqual(rate.service_key(URL), rate.service_key('http://192.0.2.1:50325'))
        self.assertGreaterEqual(rate.MIN_INTERVAL, 1)

    def test_spawn_processes_use_one_slot_and_minimum_start_interval(self):
        database = self.directory / 'events.sqlite3'
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE events(at REAL,phase TEXT)')
        with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context('spawn')) as executor:
            futures = [executor.submit(rate_worker, str(self.directory), str(database), index) for index in range(4)]
            self.assertEqual(sorted(f.result(timeout=15) for f in futures), list(range(4)))
        with closing(sqlite3.connect(database)) as db:
            events = db.execute('SELECT at,phase FROM events ORDER BY rowid').fetchall()
        self.assertEqual([phase for _, phase in events], ['start', 'end'] * 4)
        starts = [at for at, phase in events if phase == 'start']
        self.assertTrue(all(b - a >= .085 for a, b in zip(starts, starts[1:])))
        self.assertEqual(len(list(self.directory.glob('*.json'))), 1)

    def test_killed_owner_releases_lock_but_leaves_committed_cooldown(self):
        context = multiprocessing.get_context('spawn')
        ready = context.Event()
        worker = context.Process(target=hold_rate_slot, args=(str(self.directory), ready))
        worker.start()
        try:
            self.assertTrue(ready.wait(10))
            path = self.directory / (rate.service_key(URL) + '.json')
            deadline = json.loads(path.read_text())['next_allowed']
            worker.terminate()
            worker.join(5)
            with rate.api_slot(URL, directory=self.directory, interval=.35):
                self.assertGreaterEqual(time.time(), deadline - .01)
        finally:
            if worker.is_alive():
                worker.terminate()
                worker.join(5)

    def test_busy_slot_timeout_never_enters_request_body(self):
        with environment_lock(rate.service_key(URL), self.directory):
            with self.assertRaises(rate.ApiRateLimitError) as caught:
                with rate.api_slot(URL, directory=self.directory, timeout=.06):
                    self.fail('must not send request')
        self.assertEqual(caught.exception.diagnostic.reason, 'gate_timeout')

    def test_corrupt_clock_or_persistence_failure_stops_before_http(self):
        path = self.directory / (rate.service_key(URL) + '.json')
        for record, expected in (({'version': 1, 'next_allowed': 'fictional-secret', 'next_monotonic': 1}, 'gate_state'),
                                 ({'version': 1, 'next_allowed': time.time() + 100, 'next_monotonic': time.monotonic()}, 'gate_clock'),
                                 ({'version': 1, 'next_allowed': time.time() + 1, 'next_monotonic': time.monotonic()}, 'gate_timeout')):
            path.write_text(json.dumps(record))
            with self.assertRaises(rate.ApiRateLimitError) as caught:
                with rate.api_slot(URL, directory=self.directory, timeout=.01):
                    self.fail('must not send request')
            self.assertEqual(caught.exception.diagnostic.reason, expected)
            self.assertNotIn('fictional-secret', str(caught.exception))
        path.unlink()
        with patch.object(rate.os, 'replace', side_effect=OSError('fictional-secret')):
            with self.assertRaises(rate.ApiRateLimitError):
                with rate.api_slot(URL, directory=self.directory):
                    self.fail('must not send request')

    def test_forward_wall_clock_change_does_not_bypass_monotonic_cooldown(self):
        path = self.directory / (rate.service_key(URL) + '.json')
        path.write_text(json.dumps({'version': 1, 'next_allowed': time.time() + .1,
                                    'next_monotonic': time.monotonic() + .1}))
        start = time.monotonic()
        jumped_time = time.time() + 3600
        with patch.object(rate.time, 'time', return_value=jumped_time):
            with rate.api_slot(URL, directory=self.directory, interval=.1):
                self.assertGreaterEqual(time.monotonic() - start, .08)


class ApiIntegrationTests(unittest.TestCase):
    def response(self, body, status=200):
        return MagicMock(status_code=status, json=MagicMock(return_value=body))

    def test_create_start_remark_read_write_active_stop_all_enter_gate(self):
        entries = []
        @contextmanager
        def slot(base_url):
            entries.append('enter')
            yield
            entries.append('exit')
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = self.response({'code': 0, 'data': {'ws': {'puppeteer': 'ws://127.0.0.1:1234/'}}})
        session.request.side_effect = [
            self.response({'code': 0, 'data': {'list': [{'user_id': 'env', 'remark': PREFIX}]}}),
            self.response({'code': 0, 'data': {}}),
            self.response({'code': 0, 'data': {'status': 'Active'}}),
            self.response({'code': 0, 'data': {}}),
            self.response({'code': 0, 'data': {'status': 'Inactive'}}),
        ]
        with patch.object(profiles, 'api_slot', side_effect=slot), patch.object(requests, 'Session', return_value=session), \
                patch.object(requests, 'post', return_value=self.response({'code': 0, 'data': {'id': 'env'}})), \
                patch.object(batch, 'environment_lock'):
            client = batch.BatchClient(URL, api_key='fake-key')
            client.create_profile(profiles.ProfileSpec(profiles.Socks5Proxy('192.0.2.1', 1080)))
            client.start_environment('env')
            client.get_remark('env')
            client.set_remark('env', PREFIX)
            client.close_completed('env')
        self.assertEqual(entries, ['enter', 'exit'] * 7)

    def test_gate_failure_prevents_create_start_and_write_requests(self):
        error = rate.ApiRateLimitError(diagnostic=ApiDiagnostic('api_gate', 'gate_timeout'))
        client = batch.BatchClient(URL, api_key='fake-key')
        with patch.object(profiles, 'api_slot', side_effect=error), patch.object(requests, 'post') as post, \
                patch.object(requests, 'Session') as session:
            with self.assertRaises(profiles.ProfileCreationError) as caught:
                client.create_profile(profiles.ProfileSpec(profiles.Socks5Proxy('192.0.2.1', 1080)))
            self.assertEqual(caught.exception.diagnostic.reason, 'gate_timeout')
            with self.assertRaises(profiles.EnvironmentOpenError):
                client.start_environment('env')
            with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                client.set_remark('env', PREFIX)
            self.assertEqual(caught.exception.diagnostic.stage, 'remark_write')
            post.assert_not_called()
            session.assert_not_called()


class RemarkDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.session = MagicMock()
        self.session.__enter__.return_value = self.session
        factory = patch.object(requests, 'Session', return_value=self.session)
        factory.start()
        self.addCleanup(factory.stop)
        from contextlib import nullcontext
        gate = patch.object(profiles.AdsPowerProfileClient, 'api_slot', side_effect=nullcontext)
        gate.start()
        self.addCleanup(gate.stop)
        self.client = remarks.AdsPowerRemarkClient(URL, api_key='fake-key')

    def test_http_api_rate_auth_and_invalid_response_have_fixed_diagnostics(self):
        secret = PREFIX + KEY.reveal()
        cases = [(429, {}, 'rate_limited', None), (403, {}, 'authentication', None),
                 (503, {}, 'http_error', None),
                 (200, {'code': -1, 'msg': 'Too many requests per second ' + secret}, 'rate_limited', -1),
                 (200, {'code': -9, 'msg': secret}, 'api_rejected', -9),
                 (200, {'code': False, 'msg': secret}, 'invalid_response', None)]
        for status, body, reason, code in cases:
            self.session.request.return_value = MagicMock(status_code=status, json=MagicMock(return_value=body))
            with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                self.client.get_remark('env')
            diagnostic = caught.exception.diagnostic
            self.assertEqual((diagnostic.stage, diagnostic.reason, diagnostic.http_status, diagnostic.api_code),
                             ('remark_read', reason, status, code))
            self.assertNotIn(secret, str(caught.exception))
            self.assertNotIn(KEY.reveal(), error_diagnostic(caught.exception))

    def test_timeout_connection_and_json_parse_are_distinct(self):
        for error, expected in ((requests.Timeout(PREFIX), 'timeout'),
                                (requests.ConnectionError(PREFIX), 'connection'),
                                (requests.RequestException(PREFIX), 'transport')):
            self.session.request.side_effect = error
            with self.assertRaises(remarks._RemarkWriteUncertain) as caught:
                self.client.set_remark('env', PREFIX)
            self.assertEqual(caught.exception.diagnostic.reason, expected)
        self.session.request.side_effect = None
        self.session.request.return_value = MagicMock(status_code=200, json=MagicMock(side_effect=ValueError(PREFIX)))
        with self.assertRaises(remarks._RemarkWriteUncertain) as caught:
            self.client.set_remark('env', PREFIX)
        self.assertEqual(caught.exception.diagnostic.reason, 'invalid_json')

    def test_each_save_phase_preserves_specific_error(self):
        expected = remarks.append_totp_key(PREFIX, KEY)
        for phase in ('remark_read', 'remark_recheck', 'remark_write', 'remark_verify'):
            client = MagicMock()
            failure = remarks.ProfileRemarkReviewRequired(diagnostic=ApiDiagnostic('remark_read', 'api_rejected', 200, -3))
            client.get_remark.side_effect = {
                'remark_read': [failure], 'remark_recheck': [PREFIX, failure],
                'remark_write': [PREFIX, PREFIX], 'remark_verify': [PREFIX, PREFIX, failure],
            }[phase]
            if phase == 'remark_write':
                client.set_remark.side_effect = failure
            with patch.object(remarks, 'AdsPowerRemarkClient', return_value=client):
                with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                    remarks.save_totp_key_to_remark('env', KEY)
            self.assertEqual(caught.exception.diagnostic.stage, phase)
            self.assertEqual(caught.exception.diagnostic.api_code, -3)
            self.assertLessEqual(client.set_remark.call_count, 1)

    def test_formatted_existing_key_only_reads_and_preserves_original_text(self):
        formatted = ' '.join(KEY.reveal()[i:i+4].lower() for i in range(0, len(KEY.reveal()), 4))
        original = PREFIX + '|' + formatted + '|'
        client = MagicMock()
        client.get_remark.return_value = original
        with patch.object(remarks, 'AdsPowerRemarkClient', return_value=client):
            self.assertEqual(remarks.save_totp_key_to_remark('env', KEY), 'verified')
        client.set_remark.assert_not_called()
        self.assertEqual(remarks.append_totp_key(original, KEY), original)


class DiagnosticPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.store = BatchStore(self.path / 'tasks.sqlite3')
        self.account, self.fingerprint = 'a' * 64, 'b' * 64

    def test_v1_migration_preserves_id_creation_checkpoint_and_token(self):
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute('''CREATE TABLE tasks(account TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,
                creation TEXT NOT NULL,environment TEXT UNIQUE,images_ready INTEGER NOT NULL DEFAULT 0,
                outcome TEXT NOT NULL DEFAULT 'pending',close_state TEXT NOT NULL DEFAULT 'pending',
                token TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '')''')
            db.execute('PRAGMA user_version=1')
            db.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)',
                       (self.account, self.fingerprint, 'ready', 'env', 1, 'failed', 'pending', 'c' * 32, 'remark'))
        row = self.store.get(self.account)
        self.assertEqual((row['creation'], row['environment'], row['token'], row['outcome']),
                         ('ready', 'env', 'c' * 32, 'failed'))
        self.assertEqual(row['diagnostic'], '')
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)
        self.assertIsNone(row['completed_on'])

    def test_safe_diagnostic_roundtrip_status_output_and_unsafe_payload_rejected(self):
        self.store.register(self.account, self.fingerprint)
        detail = ApiDiagnostic('remark_verify', 'rate_limited', 429, -1).encode()
        self.store.update(self.account, self.fingerprint, diagnostic=detail)
        with redirect_stdout(io.StringIO()) as output:
            batch.print_result(batch.BatchResult(1, 'env', 'failed', 'remark', detail))
        self.assertIn('429', output.getvalue())
        self.assertIn('写后回读确认', output.getvalue())
        for value in ('secret', json.dumps({'stage': 'remark_read', 'reason': PREFIX}),
                      detail[:-1] + ',"secret":"' + KEY.reveal() + '"}',
                      detail[:-1] + ',"reason":"rate_limited"}'):
            with self.assertRaises(BatchStateError):
                self.store.update(self.account, self.fingerprint, diagnostic=value)
        self.assertEqual(self.store.get(self.account)['diagnostic'], detail)

    def test_v2_missing_diagnostic_column_is_corrupt_and_not_silently_accepted(self):
        self.store.register(self.account, self.fingerprint)
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute('ALTER TABLE tasks DROP COLUMN diagnostic')
        with self.assertRaises(BatchStateError):
            self.store.get(self.account)

    def test_worker_persists_specific_diagnostic_and_never_logs_original_exception(self):
        account = batch.BatchAccount(1, self.account, self.fingerprint, {})
        self.store.register(self.account, self.fingerprint)
        self.store.update(self.account, self.fingerprint, creation='creating')
        self.store.update(self.account, self.fingerprint, creation='ready', environment='env', images_ready=1, token='c' * 32)
        failure = remarks.ProfileRemarkReviewRequired(PREFIX + KEY.reveal(),
            diagnostic=ApiDiagnostic('remark_recheck', 'rate_limited', 200, -1))
        login = MagicMock(side_effect=failure)
        result = batch.execute_account(account, batch.BatchOptions(), self.store.database, 'c' * 32, login=login)
        self.assertEqual(ApiDiagnostic.decode(result.diagnostic).stage, 'remark_recheck')
        self.assertEqual(self.store.get(self.account)['diagnostic'], result.diagnostic)
        self.assertNotIn(KEY.reveal(), self.store.database.read_bytes().decode(errors='ignore'))

    def test_cover_diagnostic_persists_and_is_visible_in_result_and_status_without_raw_data(self):
        account = batch.BatchAccount(1, self.account, self.fingerprint, {})
        self.store.register(self.account, self.fingerprint)
        self.store.update(self.account, self.fingerprint, creation='creating')
        self.store.update(self.account, self.fingerprint, creation='ready', environment='env', images_ready=1, token='c' * 32)
        failure = attach_diagnostic(CoverReviewRequired('fake-private-url-and-image'),
                                    'cover_verify', 'cover_signature_mismatch')
        login = MagicMock(side_effect=failure)
        with redirect_stdout(io.StringIO()) as output:
            result = batch.execute_account(account, batch.BatchOptions(), self.store.database, 'c' * 32, login=login)
            batch.print_result(result)
            with patch.object(batch, 'BatchStore', return_value=self.store), patch.object(batch, 'read_accounts', return_value=[account]):
                self.assertEqual(batch.main(['--file', 'unused.txt', '--status']), 0)
        stored = self.store.get(self.account)
        self.assertEqual((stored['reason'], stored['diagnostic']), ('cover', result.diagnostic))
        self.assertEqual(ApiDiagnostic.decode(stored['diagnostic']).reason, 'cover_signature_mismatch')
        self.assertIn('刷新后核对背景图', output.getvalue())
        self.assertIn('与保存前预览不匹配', output.getvalue())
        self.assertNotIn('fake-private', output.getvalue())
        self.assertNotIn('fake-private', self.store.database.read_bytes().decode(errors='ignore'))

    def test_saved_but_unconfirmed_remark_resume_only_reads_once(self):
        state = WorkflowState('env', 'f' * 64, directory=self.path / 'workflow')
        for step in STEPS[:STEPS.index('key') + 1]:
            state.mark(step)
        state.metadata('key_digest', digest(KEY.reveal()))
        expected = remarks.append_totp_key(PREFIX, KEY)
        state.metadata('remark_digest', digest(expected))
        state.mark('remark', 'attempting')
        runner = Workflow.__new__(Workflow)
        runner.state, runner.environment_id, runner.api_options = state, 'env', {'base_url': URL, 'api_key': 'fake-key'}
        runner.op = SimpleNamespace(save_totp_key_to_remark=MagicMock(side_effect=AssertionError('must not POST')))
        client = MagicMock()
        client.get_remark.return_value = expected
        with patch('account_creation.workflow.AdsPowerRemarkClient', return_value=client):
            runner._remark()
        self.assertEqual(state.status('remark'), 'done')
        client.get_remark.assert_called_once_with('env')
        runner.op.save_totp_key_to_remark.assert_not_called()

    def test_write_timeout_and_failed_readback_restart_only_reads_and_confirms(self):
        state = WorkflowState('env', 'f' * 64, directory=self.path / 'workflow')
        for step in STEPS[:STEPS.index('key') + 1]:
            state.mark(step)
        state.metadata('key_digest', digest(KEY.reveal()))
        runner = Workflow.__new__(Workflow)
        runner.state, runner.environment_id, runner.api_options = state, 'env', {'base_url': URL, 'api_key': 'fake-key'}
        runner.key = KEY
        runner.op = SimpleNamespace(save_totp_key_to_remark=remarks.save_totp_key_to_remark)
        client = MagicMock()
        client.get_remark.side_effect = [PREFIX, PREFIX, remarks.ProfileRemarkReviewRequired(
            diagnostic=ApiDiagnostic('remark_read', 'rate_limited', 429))]
        client.set_remark.side_effect = remarks._RemarkWriteUncertain(
            diagnostic=ApiDiagnostic('remark_write', 'timeout'))
        with patch.object(remarks, 'AdsPowerRemarkClient', return_value=client):
            with self.assertRaises(remarks.ProfileRemarkReviewRequired) as caught:
                runner._remark()
        self.assertEqual(caught.exception.diagnostic.stage, 'remark_verify')
        self.assertEqual(state.status('remark'), 'attempting')
        client.set_remark.assert_called_once()
        expected = client.set_remark.call_args.args[1]
        # 模拟进程重启，从临时磁盘读取旧尝试记录及摘要。
        runner.state = WorkflowState('env', 'f' * 64, directory=self.path / 'workflow')
        runner.key = None
        runner.op = SimpleNamespace(save_totp_key_to_remark=MagicMock(side_effect=AssertionError('must not POST again')))
        client.get_remark.side_effect = None
        client.get_remark.return_value = expected
        with patch('account_creation.workflow.AdsPowerRemarkClient', return_value=client):
            runner._remark()
        self.assertEqual(runner.state.status('remark'), 'done')
        client.set_remark.assert_called_once()
        runner.op.save_totp_key_to_remark.assert_not_called()


if __name__ == '__main__':
    unittest.main()
