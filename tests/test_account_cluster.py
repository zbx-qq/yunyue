from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from task_queue.account_cluster import Coordinator, ShifterSource, create_app
from task_queue.account_cluster_store import ClusterStore, ClusterError
from task_queue.sheet_accounts import SheetError, account_from_row


class Cipher:
    def seal(self, value, task):
        return json.dumps(value).encode()

    def open(self, value, task):
        return json.loads(value)


def account(number):
    return account_from_row('fixture/Sheet1', {'email': f'fixture{number}@example.invalid',
        'email_password': 'fixture-secret', 'name': 'Example Person', 'proxy': 'proxy.invalid:443:u:p',
        'status': 'NEW', 'adsPowerId': '', 'rowNumber': number})


class ClusterTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = 1000
        self.store = ClusterStore(Path(self.temp.name) / 'tasks.sqlite3', cipher=Cipher(), clock=lambda: self.clock)
        self.store.configure(10, 30, enabled=True)
        self.entries = [(n, account(n)) for n in range(10, 25)]
        self.store.ingest(self.entries)
        for node in ('node78', 'node19', 'local'):
            self.store.heartbeat(node, {'ready': True})

    def claim(self, node, request='a' * 32):
        return self.store.claim(node, request, {a.task_id for _, a in self.entries})

    def test_three_simultaneous_nodes_receive_disjoint_three_account_batches(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            batches = list(pool.map(self.claim, ('node78', 'node19', 'local')))
        self.assertEqual([len(batch) for batch in batches], [3, 3, 3])
        identities = [t['task_id'] for batch in batches for t in batch]
        self.assertEqual(len(set(identities)), 9)
        self.assertEqual(self.claim('node78', 'b' * 32), [])

    def test_replayed_claim_returns_same_batch_without_new_assignments(self):
        first = self.claim('node78')
        self.assertEqual(first, self.claim('node78'))
        self.assertEqual(self.store.snapshot()['counts']['assigned'], 3)

    def test_offline_owner_is_never_reassigned_after_restart(self):
        first = self.claim('node78')
        self.clock += 3600
        reopened = ClusterStore(self.store.path, cipher=Cipher(), clock=lambda: self.clock)
        reopened.heartbeat('node19', {'ready': True})
        second = reopened.claim('node19', 'b' * 32, {a.task_id for _, a in self.entries})
        self.assertFalse({t['task_id'] for t in first} & {t['task_id'] for t in second})
        self.assertEqual(len(reopened.active('node78')), 3)

    def test_paused_deployment_does_not_claim_any_account(self):
        self.store.control('pause')
        self.assertEqual(self.claim('node78'), [])
        self.assertEqual(self.store.active('node78'), [])

    def test_historical_bound_account_is_excluded_even_when_sheet_has_no_serial(self):
        fresh = account(29)
        self.store.seed_history([{'id': fresh.task_id, 'row_number': 29, 'environment': 'fixture-env',
                                'owner': 'local', 'state': 'review'}])
        self.store.ingest([(29, fresh)])
        with self.store.tx() as db:
            row = db.execute('SELECT state,owner,environment FROM tasks WHERE id=?', (fresh.task_id,)).fetchone()
        self.assertEqual(tuple(row), ('external', 'local', 'fixture-env'))

    def test_cannot_move_bound_environment_or_report_for_another_node(self):
        task = self.claim('node78')[0]
        self.store.update_task('node78', task['task_id'], environment='env-original')
        with self.assertRaises(ClusterError):
            self.store.update_task('node78', task['task_id'], environment='env-new')
        with self.assertRaises(ClusterError):
            self.store.result('node19', task['task_id'], {'outcome': 'failed'})

    def test_whole_batch_barrier_and_ten_second_delay(self):
        tasks = self.claim('node78')
        self.store.result('node78', tasks[0]['task_id'], {'outcome': 'failed'})
        with self.assertRaises(ClusterError):
            self.store.batch_finished('node78')
        self.assertEqual(self.claim('node78', 'b' * 32), [])
        for task in tasks[1:]:
            self.store.result('node78', task['task_id'], {'outcome': 'failed'})
        self.store.batch_finished('node78')
        self.assertEqual(self.claim('node78', 'b' * 32), [])
        self.clock += 10
        self.assertEqual(len(self.claim('node78', 'b' * 32)), 3)

    def test_retry_is_bound_to_original_owner_and_environment(self):
        tasks = self.claim('node78')
        first = tasks[0]
        self.store.update_task('node78', first['task_id'], environment='original')
        for task in tasks:
            self.store.result('node78', task['task_id'], {'outcome': 'failed'})
        self.store.retry(first['task_id'])
        others = self.claim('node19', 'c' * 32)
        self.assertNotIn(first['task_id'], [t['task_id'] for t in others])
        resumed = self.claim('node78', 'b' * 32)
        original = next(t for t in resumed if t['task_id'] == first['task_id'])
        self.assertEqual(original['environment'], 'original')

    def test_result_replay_never_regresses_completion(self):
        task = self.claim('node78')[0]
        result = {'outcome': 'completed', 'serial': '42', 'completed_on': '2026-10-23', 'environment': 'fixture'}
        self.store.result('node78', task['task_id'], result)
        self.store.result('node78', task['task_id'], {'outcome': 'failed'})
        with self.store.tx() as db:
            row = db.execute('SELECT state,serial FROM tasks WHERE id=?', (task['task_id'],)).fetchone()
        self.assertEqual(tuple(row), ('completed', '42'))

    def test_central_image_selection_is_global_and_idempotent(self):
        self.store.inventory([{'kind': 'avatar', 'filename': str(i) + '.jpg', 'position': i,
                               'digest': str(i) * 64} for i in (1, 2, 3)])
        first = self.claim('node78')[0]
        second = self.claim('node19', 'b' * 32)[0]
        self.store.update_task('node78', first['task_id'], environment='env1')
        self.store.update_task('node19', second['task_id'], environment='env2')
        a = self.store.reserve_image('node78', 'env1', 'avatar')
        b = self.store.reserve_image('node19', 'env2', 'avatar')
        self.assertEqual((a['filename'], b['filename']), ('1.jpg', '2.jpg'))
        self.assertEqual(a, self.store.reserve_image('node78', 'env1', 'avatar'))
        with self.assertRaises(ClusterError):
            self.store.reserve_image('node19', 'env1', 'avatar')

    def test_range_change_rejected_while_tasks_in_flight(self):
        self.claim('node78')
        with self.assertRaises(ClusterError):
            self.store.configure(50, 60)

    def test_bound_retry_keeps_original_proxy_and_credentials_when_sheet_changes(self):
        tasks = self.claim('node78')
        first = tasks[0]
        self.store.update_task('node78', first['task_id'], environment='original')
        for task in tasks:
            self.store.result('node78', task['task_id'], {'outcome': 'failed'})
        self.store.retry(first['task_id'])
        changed = account(10)
        changed.config['proxy']['password'] = 'new-sheet-fixture'
        self.store.ingest([(10, changed)])
        resumed = self.claim('node78', 'b' * 32)[0]
        self.assertEqual(resumed['config']['proxy']['password'], 'p')

    def test_completed_result_requires_original_environment(self):
        task = self.claim('node78')[0]
        with self.assertRaises(ClusterError):
            self.store.result('node78', task['task_id'], {'outcome': 'completed', 'serial': '42',
                'completed_on': '2026-10-23'})

    def test_ad_id_is_saved_with_result_and_delivered_without_business_replay(self):
        task = self.claim('node78')[0]
        value = '12345678901234567890'
        self.store.result('node78', task['task_id'], {'outcome': 'completed', 'serial': '42',
            'environment': 'fixture-env', 'completed_on': '2026-10-23',
            'ad_account': {'status': 'verified', 'account_id': value, 'reason': ''}})
        coordinator = Coordinator({'google': {}}, store=self.store)
        with patch('task_queue.account_cluster.SheetClient') as sheet:
            sheet.return_value.write_ad_account_id.side_effect = [SheetError('fixture'), None]
            coordinator.deliver()
            with self.store.tx() as db:
                self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?', (task['task_id'],)).fetchone()[0], 'completed')
                ad = db.execute('SELECT environment,account_id FROM ad_account_results WHERE task_id=?', (task['task_id'],)).fetchone()
                self.assertEqual(tuple(ad), ('fixture-env', value))
            with patch('task_queue.account_cluster.time.time', return_value=time.time() + 31):
                coordinator.deliver()
            self.assertEqual(sheet.return_value.write_ad_account_id.call_count, 2)
            with self.store.tx() as db:
                self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?', (task['task_id'],)).fetchone()[0], 'reported')

    def test_close_pending_writeback_preserves_original_close_only_retry(self):
        tasks = self.claim('node78')
        first = tasks[0]
        self.store.result('node78', first['task_id'], {'outcome': 'close_pending', 'serial': '42',
            'completed_on': '2026-10-23', 'environment': 'original'})
        for task in tasks[1:]:
            self.store.result('node78', task['task_id'], {'outcome': 'failed'})
        coordinator = Coordinator({'google': {}}, store=self.store)
        with patch('task_queue.account_cluster.SheetClient') as sheet:
            coordinator.deliver()
            sheet.return_value.write_result.assert_called_once()
        with self.store.tx() as db:
            row = db.execute('SELECT state,payload FROM tasks WHERE id=?', (first['task_id'],)).fetchone()
        self.assertEqual(row['state'], 'close_pending')
        self.assertIsNotNone(row['payload'])
        self.store.configure(10, 10, enabled=True)
        self.store.retry(first['task_id'])
        coordinator.source = Mock(side_effect=AssertionError('A close-only retry must not read Google NEW rows'))
        resumed = coordinator.claim('node78', 'b' * 32)
        self.assertEqual(resumed[0]['environment'], 'original')

    def test_new_legacy_environment_excludes_previous_pending_cluster_candidate(self):
        first = self.entries[0][1]
        self.store.seed_history([{'id': first.task_id, 'row_number': 10, 'environment': 'legacy',
                                 'owner': 'local', 'state': 'review'}])
        self.assertNotIn(first.task_id, [t['task_id'] for t in self.claim('node78')])

    def test_browser_serial_is_available_before_business_completion(self):
        task = self.claim('node78')[0]
        self.store.update_task('node78', task['task_id'], environment='original', serial='42')
        row = next(t for t in self.store.snapshot()['tasks'] if t['id'] == task['task_id'])
        self.assertEqual(row['serial'], '42')
        self.assertEqual(row['state'], 'running')


class SourceTests(unittest.TestCase):
    def source(self):
        return ShifterSource({'url': 'https://script.google.com/macros/s/fixture/exec', 'token': 'fixture',
            'spreadsheet_id': 'fixture', 'sheet': 'Sheet1'}, {'host': 'p.shifter.io', 'base_user': 'customer-fixture',
            'password': 'fixture-proxy-secret', 'session_namespace': 'fixture'}, {'start_row': 10, 'end_row': 20})

    def row(self, number):
        return {'rowNumber': number, 'email': f'fixture{number}@example.invalid', 'email_password': 'fixture',
                'name': 'Example Person', 'proxy': 'old-proxy-is-invalid', 'status': 'NEW', 'adsPowerId': ''}

    def test_all_new_proxy_configs_use_shifter_us_1800_and_stable_unique_sessions(self):
        source = self.source()
        source.call = Mock(return_value={'rows': [self.row(10), self.row(11)], 'total': 2, 'offset': 0, 'hasMore': False})
        first, errors = source.entries()
        second, _ = source.entries()
        self.assertEqual(errors, [])
        self.assertEqual(first, second)
        users = [a.config['proxy']['username'] for _, a in first]
        self.assertNotEqual(users[0], users[1])
        self.assertTrue(all('-country-us-sid-' in u and u.endswith('-ttl-1800') for u in users))
        self.assertTrue(all(a.config['proxy']['host'] == 'p.shifter.io' for _, a in first))

    def test_invalid_row_does_not_stop_next_valid_row(self):
        source = self.source()
        bad = {**self.row(10), 'name': 'One'}
        source.call = Mock(return_value={'rows': [bad, self.row(11)], 'total': 2, 'offset': 0, 'hasMore': False})
        found, invalid = source.entries()
        self.assertEqual([n for n, _ in found], [11])
        self.assertEqual(invalid[0][0], 10)

    def test_pagination_failure_does_not_return_partially_valid_tasks(self):
        source = self.source()
        source.call = Mock(side_effect=[{'rows': [self.row(10)], 'total': 2, 'offset': 0, 'hasMore': True},
                                       {'rows': [self.row(11)], 'total': 3, 'offset': 1, 'hasMore': False}])
        with self.assertRaises(SheetError):
            source.entries()


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ClusterStore(Path(self.temp.name) / 'tasks.sqlite3', cipher=Cipher())
        self.config = {'session_secret': 'fixture-session', 'dashboard_password': 'fixture-password',
            'nodes': {'node78': {'token': 'fixture-node-token', 'label': '远程 .78', 'url': 'https://127.0.0.1:8089'}}}
        self.coordinator = Coordinator(self.config, store=self.store)
        self.app = create_app(self.coordinator)
        self.client = self.app.test_client()

    def test_dashboard_requires_login_and_post_requires_csrf(self):
        self.assertEqual(self.client.get('/api/status').status_code, 302)
        self.client.post('/login', data={'password': 'fixture-password'}, base_url='https://localhost')
        self.assertEqual(self.client.post('/api/control', json={'action': 'start'}, base_url='https://localhost').status_code, 403)
        status = self.client.get('/api/status', base_url='https://localhost').json
        self.assertFalse(status['settings']['enabled'])
        self.assertEqual(status['per_node_limit'], 3)
        result = self.client.post('/api/control', json={'action': 'start'}, headers={'X-CSRF-Token': status['csrf']}, base_url='https://localhost')
        self.assertEqual(result.status_code, 409)  # No scope has been authorized.

    def test_worker_needs_own_token_and_gets_no_tasks_when_paused(self):
        self.assertEqual(self.client.post('/worker/claim', json={'request_id': 'a' * 32}).status_code, 401)
        headers = {'Authorization': 'Bearer fixture-node-token'}
        self.client.post('/worker/heartbeat', json={'ready': True, 'config': {'password': 'must-not-be-stored'}}, headers=headers)
        response = self.client.post('/worker/claim', json={'request_id': 'a' * 32}, headers=headers)
        self.assertEqual(response.json['tasks'], [])
        self.assertNotIn('must-not-be-stored', json.dumps(self.store.snapshot()))

    def test_public_health_shows_paused_without_disclosing_secrets(self):
        response = self.client.get('/health')
        self.assertFalse(response.json['execution_enabled'])
        self.assertNotIn('token', response.get_data(as_text=True))

    def test_internal_dashboard_opens_without_password_but_worker_token_remains_required(self):
        self.config['dashboard_login_required'] = False
        response = self.client.get('/', base_url='https://localhost')
        self.assertEqual(response.status_code, 200)
        response.close()
        response = self.client.get('/api/status', base_url='https://localhost')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['csrf'])
        self.assertEqual(self.client.get('/login', base_url='https://localhost').status_code, 302)
        self.assertEqual(self.client.post('/worker/claim', json={'request_id': 'a'*32},
            base_url='https://localhost').status_code, 401)

    def test_internal_dashboard_still_rejects_cross_site_control_without_csrf(self):
        self.config['dashboard_login_required'] = False
        self.assertEqual(self.client.post('/api/control', json={'action': 'pause'},
            base_url='https://localhost').status_code, 403)
        csrf = self.client.get('/api/status', base_url='https://localhost').json['csrf']
        response = self.client.post('/api/control', json={'action': 'pause'},
            headers={'X-CSRF-Token': csrf}, base_url='https://localhost')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.store.settings()['enabled'])

    def test_stop_does_not_wait_behind_slow_google_claim_lock(self):
        held, release = threading.Event(), threading.Event()
        def hold():
            with self.coordinator.claim_lock:
                held.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(1))
        self.client.post('/login', data={'password': 'fixture-password'}, base_url='https://localhost')
        csrf = self.client.get('/api/status', base_url='https://localhost').json['csrf']
        started = time.monotonic()
        response = self.client.post('/api/control', json={'action': 'stop'},
            headers={'X-CSRF-Token': csrf}, base_url='https://localhost')
        self.assertEqual(response.status_code, 200)
        self.assertLess(time.monotonic() - started, 1)


@unittest.skipUnless(sys.platform == 'win32', 'Owned process handles are Windows-specific')
class NodeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(15)'],
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.addCleanup(self.child.wait)
        self.addCleanup(self.child.terminate)

    def test_agent_restart_reattaches_live_original_job_without_reporting_interrupted(self):
        from task_queue.account_cluster_node import Agent, ExistingJob
        process = ExistingJob(self.child.pid)
        self.addCleanup(process.close)
        Path(self.temp.name, 'job-process.json').write_text(json.dumps({'pid': self.child.pid,
            'created': process.created}), encoding='utf-8')
        agent = Agent({'data_directory': self.temp.name})
        self.addCleanup(agent.child.close)
        agent.client = Mock()
        agent.recover_stopped()
        self.assertEqual(agent.child.pid, self.child.pid)
        agent.client.call.assert_not_called()

    def test_reused_pid_creation_time_does_not_adopt_unrelated_process(self):
        from task_queue.account_cluster_node import Agent
        Path(self.temp.name, 'job-process.json').write_text(json.dumps({'pid': self.child.pid,
            'created': 1}), encoding='utf-8')
        agent = Agent({'data_directory': self.temp.name})
        self.assertIsNone(agent.child)


class OriginalBindingTests(unittest.TestCase):
    def setUp(self):
        from account_creation.batch import BatchOptions, account_from_config
        from account_creation.batch_state import BatchStore
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = SimpleNamespace(store=BatchStore(Path(self.temp.name)/'batch.sqlite3'), options=BatchOptions())
        self.task = {'config': account(10).config, 'environment': None}
        self.original = account_from_config(self.task['config'], self.adapter.options)
        self.adapter.store.register(self.original.account, 'a'*64)

    def test_shifter_refresh_uses_existing_uncreated_validator(self):
        from task_queue.account_cluster_node import validate_original_binding
        validate_original_binding(self.adapter, self.task)
        self.assertEqual(self.adapter.store.get(self.original.account)['fingerprint'], self.original.fingerprint)

    def test_uncertain_creation_cannot_refresh_or_recreate_environment(self):
        from task_queue.account_cluster_node import validate_original_binding
        from account_creation.batch_state import BatchStateError
        self.adapter.store.update(self.original.account, 'a'*64, creation='creating')
        with self.assertRaises(BatchStateError):
            validate_original_binding(self.adapter, self.task)

    def test_bound_environment_on_another_machine_is_never_recreated(self):
        from task_queue.account_cluster_node import validate_original_binding, NodeError
        self.task['environment'] = 'original-env'
        with self.assertRaises(NodeError):
            validate_original_binding(self.adapter, self.task)


if __name__ == '__main__':
    unittest.main()
