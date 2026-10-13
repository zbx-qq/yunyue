"""上线分流及跨进程环境锁回归；只用临时库和虚构任务。"""
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from shared.environment_lock import environment_lock, environment_locks, EnvironmentInUse
from task_queue.gateway import Gateway


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_other_process_cannot_enter_and_process_exit_releases_lock(self):
        script = ('import sys; from shared.environment_lock import environment_lock; '
                  'from pathlib import Path; '
                  'ctx=environment_lock("fixture-env", Path(sys.argv[1])); '
                  'ctx.__enter__(); print("ready",flush=True); sys.stdin.read()')
        child = subprocess.Popen([sys.executable, '-B', '-c', script, str(self.root)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(child.stdout.readline().strip(), b'ready')
            with self.assertRaises(EnvironmentInUse):
                with environment_lock('fixture-env', self.root):
                    self.fail('concurrent environment acquired')
            with environment_lock('different-env', self.root):
                pass
        finally:
            child.kill()
            child.communicate(timeout=10)
        with environment_lock('fixture-env', self.root):
            pass

    def test_partial_multi_environment_acquisition_is_released(self):
        with environment_lock('b', self.root):
            with self.assertRaises(EnvironmentInUse):
                with environment_locks(['a', 'b'], self.root):
                    self.fail('partial lock group entered')
            with environment_lock('a', self.root):
                pass

    def test_approval_is_deferred_before_browser_or_checkpoint(self):
        from task_queue import worker
        from shared.errors import RetryableTaskError
        with patch('shared.environment_lock.LOCK_DIRECTORY', self.root), environment_lock('fixture-env', self.root), \
                patch.object(worker, 'execute_task') as execute:
            checkpoint, outcome = Mock(), Mock()
            with self.assertRaises(RetryableTaskError):
                worker.execute_task_with_locks({'environment_ids': ['fixture-env']}, checkpoint, outcome)
            execute.assert_not_called()
            checkpoint.assert_not_called()
            outcome.assert_not_called()

    def test_binding_locked_by_approval_is_deferred_without_execution(self):
        from billing import binding_queue as queue
        from billing.server import run_binding_one
        from billing.binding_payload import binding_parameters
        database = self.root / 'bind.sqlite3'
        vault = queue.initialize(database)
        parameters = binding_parameters(dict(code='123', bm_code='456', environment_ids=['fixture-env'],
                                             timezone='GMT +8:00', business_street='Example street',
                                             business_city='Example city', business_state='FL', business_zip='00123',
                                             card_no='4'+'1'*15, cvv='000', expired_at='12/31'))
        receipt = queue.enqueue(database, vault, 'fixture-bind-lock', parameters)['receipt_id']
        with patch('shared.environment_lock.LOCK_DIRECTORY', self.root), environment_lock('fixture-env', self.root):
            checker = Mock()
            self.assertTrue(run_binding_one(database, vault, checker, Mock()))
            checker.assert_not_called()
        self.assertEqual(queue.get_result(database, receipt)['status'], 'pending')

    def test_resource_wait_does_not_exhaust_approval_connection_budget(self):
        from task_queue import store
        from shared.errors import TaskDeferred
        database = self.root / 'approval.sqlite3'
        with store.connection(database) as db:
            store.initialize_queue(db)
            db.execute("INSERT INTO approval_tasks(task_id,request_id,payload,status,created_at,updated_at) VALUES(123,'fixture','{}','pending','fixture','fixture')")
        execute = Mock(side_effect=TaskDeferred('fixture busy'))
        report = Mock()
        worker = store.QueueWorker(database, execute, report, Mock())
        for _ in range(5):
            with store.connection(database) as db:
                db.execute('UPDATE approval_tasks SET retry_next_at=0')
            self.assertTrue(worker.step())
            row = store.get_task(database, 1)
            self.assertEqual(row['status'], 'pending')
            self.assertEqual(row['retry_count'], 0)
        report.assert_not_called()

    def test_default_card_locked_by_approval_is_deferred_without_execution(self):
        from billing import card_check_queue as queue
        from billing.card_check import check_parameters
        from billing.card_check_server import run_one
        database = self.root / 'check.sqlite3'
        queue.initialize(database)
        parameters = check_parameters(dict(code='123', bm_code='456', environment_ids=['fixture-env'], card_last4='1111'))
        receipt = queue.enqueue(database, 'fixture-check-lock', parameters)['receipt_id']
        with patch('shared.environment_lock.LOCK_DIRECTORY', self.root), environment_lock('fixture-env', self.root):
            checker = Mock()
            self.assertTrue(run_one(database, checker, Mock()))
            checker.assert_not_called()
        self.assertEqual(queue.get_result(database, receipt)['status'], 'pending')

    def test_gateway_preserves_request_and_separates_business_paths(self):
        for path in ('/api/bind-card', '/api/bind-card/fixture', '/api/card-check', '/api/card-check/fixture'):
            with self.subTest(path=path):
                approval = Mock(side_effect=AssertionError('card payload reached approval logger'))
                billing = Mock(return_value=[b'billing'])
                environ = {'PATH_INFO': path, 'REQUEST_METHOD': 'POST', 'HTTP_AUTHORIZATION': 'Bearer fixture',
                           'HTTP_CF_CONNECTING_IP': '203.0.113.1', 'wsgi.input': io.BytesIO(b'fixture-card-body')}
                self.assertEqual(Gateway(approval, billing)(environ, Mock()), [b'billing'])
                self.assertIs(billing.call_args.args[0], environ)
                approval.assert_not_called()

    def test_gateway_health_alias_and_approval_path_boundaries(self):
        approval, billing = Mock(return_value=[b'approval']), Mock(return_value=[b'billing'])
        gateway = Gateway(approval, billing)
        environ = {'PATH_INFO': '/billing/health'}
        self.assertEqual(gateway(environ, Mock()), [b'billing'])
        self.assertEqual(billing.call_args.args[0]['PATH_INFO'], '/health')
        self.assertEqual(environ['PATH_INFO'], '/billing/health')
        for path in ('/api/push', '/health', '/api/bind-card-unrelated', '/api/card-check-unrelated'):
            self.assertEqual(gateway({'PATH_INFO': path}, Mock()), [b'approval'])
