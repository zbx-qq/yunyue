"""Invitation callbacks acknowledge transport delivery solely by HTTP 200."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from task_queue.reporting import report_result
from task_queue.store import QueueWorker, connection, next_report
from task_queue.webhook import initialize_database


class ReportingTests(unittest.TestCase):
    def test_http_200_accepts_encrypted_rejected_or_non_json_body_without_parsing(self):
        for body in ({'encrypted': True, 'data': 'fixture-cipher', 'iv': 'fixture-iv'},
                     {'code': 422, 'success': False}, 'not-json', None):
            with self.subTest(body=body):
                response = Mock(status_code=200)
                response.json.side_effect = AssertionError('Body must not be parsed')
                with patch('task_queue.reporting.requests.post', return_value=response) as post:
                    report_result(123, '1', 'unused-success-remark')
                response.json.assert_not_called()
                self.assertEqual(post.call_args.kwargs['files'],
                                 {'id': (None, '123'), 'status': (None, '1'), 'remark': (None, '')})
                self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_other_http_statuses_and_timeouts_remain_failures(self):
        for code in (201, 202, 204, 301, 400, 500):
            with self.subTest(code=code):
                response = Mock(status_code=code)
                if code >= 400:
                    response.raise_for_status.side_effect = requests.HTTPError('fixture-http-error')
                with patch('task_queue.reporting.requests.post', return_value=response):
                    with self.assertRaises((ValueError, requests.HTTPError)):
                        report_result(123, '2', 'fixture-failure')
                response.json.assert_not_called()
        with patch('task_queue.reporting.requests.post', side_effect=requests.Timeout):
            with self.assertRaises(requests.Timeout):
                report_result(123, '1', '')

    def test_success_and_failure_results_are_delivered_without_rerunning_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'messages.sqlite3'
            initialize_database(database)
            with connection(database) as db:
                for task_id, state, result in ((123, 'success', '1'), (124, 'failed', '2')):
                    db.execute("""INSERT INTO approval_tasks
                        (task_id,request_id,payload,status,result_status,remark,report_status,created_at,updated_at)
                        VALUES(?,?,'{}',?,?,'fixture-reason','pending','fixture-time','fixture-time')""",
                               (task_id, 'fixture-' + str(task_id), state, result))
            execute = Mock(side_effect=AssertionError('Completed tasks must not execute again'))
            worker = QueueWorker(database, execute, report_result, Mock())
            with patch('task_queue.reporting.requests.post', return_value=Mock(status_code=200)):
                self.assertTrue(worker.step())
                self.assertTrue(worker.step())
                self.assertFalse(worker.step())
            execute.assert_not_called()
            self.assertIsNone(next_report(database))
            with connection(database) as db:
                self.assertEqual([tuple(row) for row in db.execute(
                    'SELECT status,result_status,report_status FROM approval_tasks ORDER BY task_id')],
                    [('success', '1', 'reported'), ('failed', '2', 'reported')])
