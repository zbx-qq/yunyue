"""Local monitoring never exposes payloads or writes to the production database."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from task_queue.monitor import HealthSampler, create_app, read_database
from task_queue.webhook import initialize_database


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.database = self.root / 'messages.sqlite3'
        initialize_database(self.database)
        with closing(sqlite3.connect(self.database)) as db, db:
            for index in range(1, 31):
                db.execute("INSERT INTO approval_tasks(task_id,request_id,payload,status,remark,created_at,updated_at) VALUES(?,?,?,'success',?,?,?)",
                           (index, 'fixture-'+str(index), '{"secret":"fixture-sensitive-payload"}', 'fixture-private-remark',
                            '2026-10-13T12:00:00+08:00', '2026-10-13T12:01:00+08:00'))
            db.execute("INSERT INTO messages VALUES('fixture-receipt','fixture-request','fixture-sensitive-message','203.0.113.1','2026-10-13T12:00:00+08:00')")
        self.provider = Mock(return_value=dict(checked_at='2026-10-13T12:00:00+00:00', components={}, history=[]))
        self.app = create_app(self.database, self.provider)
        self.client = self.app.test_client()

    def get(self, url, **kwargs):
        return self.client.get(url, base_url='http://localhost:8765', **kwargs)

    def test_overview_and_pagination_exclude_sensitive_fields(self):
        before = self.database.read_bytes()
        overview = self.get('/api/overview').get_json()
        self.assertEqual(overview['database']['task_count'], 30)
        self.assertEqual(overview['database']['message_count'], 1)
        first = self.get('/api/tasks').get_json()
        self.assertEqual(len(first['items']), 25)
        self.assertEqual(first['items'][0]['task_id'], 30)
        second = self.get('/api/tasks?page=2').get_json()
        self.assertEqual(len(second['items']), 5)
        self.assertEqual(second['items'][0]['task_id'], 5)
        messages = self.get('/api/messages').get_json()
        wire = json.dumps([overview, first, second, messages])
        for sensitive in ('fixture-sensitive-payload', 'fixture-sensitive-message', 'fixture-private-remark',
                          'payload', 'remark', 'sender_ip', 'execution_state'):
            self.assertNotIn(sensitive, wire)
        self.assertEqual(self.database.read_bytes(), before)

    def test_exact_search_and_filters_use_parameters(self):
        self.assertEqual(self.get('/api/tasks?q=15').get_json()['total'], 1)
        self.assertEqual(self.get('/api/tasks?q=fixture-15').get_json()['total'], 1)
        self.assertEqual(self.get('/api/tasks?status=failed').get_json()['total'], 0)
        self.assertEqual(self.get('/api/tasks?report_status=not_ready').get_json()['total'], 30)
        self.assertEqual(self.get('/api/tasks', query_string={'q': "' OR 1=1 --"}).get_json()['total'], 0)
        self.assertEqual(self.get('/api/messages?q=fixture-receipt').get_json()['total'], 1)

    def test_requested_email_and_failure_reason_are_derived_read_only(self):
        payload = json.dumps(dict(temp_email='recipient@example.test', environment_ids=['fixture-env'], secret='fixture-private-key'))
        remark = '所有环境均未完成审批；环境 fixture-env：未找到匹配 Removed-user 类型和 temp_email 的待审核请求'
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE approval_tasks SET status='failed',payload=?,remark=? WHERE task_id=1", (payload, remark))
        before = self.database.read_bytes()
        result = self.get('/api/tasks?q=1').get_json()['items'][0]
        self.assertEqual(result['temp_email'], 'recipient@example.test')
        self.assertEqual(result['execution_reason'], '未找到与该邮箱匹配的 Removed-user 待审核请求')
        self.assertNotIn('fixture-env', json.dumps(result))
        self.assertNotIn('fixture-private-key', json.dumps(result))
        self.assertNotIn('payload', result)
        self.assertNotIn('remark', result)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(self.database.read_bytes(), before)
        success = self.get('/api/tasks?q=2').get_json()['items'][0]
        self.assertEqual(success['execution_reason'], '成功')

    def test_review_missing_history_and_sensitive_reason(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE approval_tasks SET status='needs_review',remark='审批可能已提交，请人工核查' WHERE task_id=1")
            db.execute("UPDATE approval_tasks SET status='failed',payload='invalid-json',remark='' WHERE task_id=2")
            db.execute("UPDATE approval_tasks SET status='failed',remark='连接超时; Authorization=fixture-hidden-token' WHERE task_id=3")
        self.assertEqual(self.get('/api/tasks?q=1').get_json()['items'][0]['execution_reason'], '审批可能已提交，请人工核查')
        old = self.get('/api/tasks?q=2').get_json()['items'][0]
        self.assertIsNone(old['temp_email'])
        self.assertIn('历史记录未保存具体原因', old['execution_reason'])
        failure = self.get('/api/tasks?q=3').get_json()['items'][0]['execution_reason']
        self.assertIn('连接超时', failure)
        self.assertNotIn('fixture-hidden-token', failure)

    def test_multiple_environment_failure_reasons_are_preserved(self):
        payload = json.dumps(dict(temp_email='recipient@example.test', environment_ids=['fixture-env-a', 'fixture-env-b']))
        remark = ('所有环境均未完成审批；环境 fixture-env-a：未找到匹配 Removed-user 类型和 temp_email 的待审核请求；'
                  '环境 fixture-env-b：连接浏览器超时')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE approval_tasks SET status='failed',payload=?,remark=? WHERE task_id=1", (payload, remark))
        reason = self.get('/api/tasks?q=1').get_json()['items'][0]['execution_reason']
        self.assertIn('未找到与该邮箱匹配', reason)
        self.assertIn('连接浏览器超时', reason)
        self.assertNotIn('fixture-env', reason)

    def test_task_receipt_time_matches_message_and_preserves_batch_and_legacy_rows(self):
        received = '2026-10-12T08:30:00+08:00'
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO messages VALUES('received-fixture','fixture-1','{}','127.0.0.1',?)", (received,))
            db.execute("UPDATE approval_tasks SET request_id='fixture-1' WHERE task_id=2")
            db.execute("UPDATE approval_tasks SET request_id='legacy:3' WHERE task_id=3")
        before = self.database.read_bytes()
        one = self.get('/api/tasks?q=1').get_json()['items'][0]
        self.assertEqual(one['received_at'], received)
        self.assertNotEqual(one['received_at'], one['created_at'])
        batch = self.get('/api/tasks?q=fixture-1').get_json()
        self.assertEqual(batch['total'], 2)
        self.assertEqual({row['received_at'] for row in batch['items']}, {received})
        self.assertIsNone(self.get('/api/tasks?q=3').get_json()['items'][0]['received_at'])
        page = self.get('/api/tasks').get_json()
        self.assertEqual(page['total'], 30)
        self.assertEqual(len(page['items']), 25)
        self.assertEqual(self.database.read_bytes(), before)

    def test_report_retry_updates_do_not_change_receipt_time(self):
        received = '2026-10-12T08:30:00+08:00'
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO messages VALUES('received-fixture','fixture-1','{}','127.0.0.1',?)", (received,))
        original = self.get('/api/tasks?q=1').get_json()['items'][0]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE approval_tasks SET report_attempts=50,updated_at='2026-10-14T11:00:00+08:00' WHERE task_id=1")
        retried = self.get('/api/tasks?q=1').get_json()['items'][0]
        self.assertEqual(retried['received_at'], original['received_at'])
        self.assertNotEqual(retried['updated_at'], original['updated_at'])

    def test_invalid_filters_and_bounds_are_rejected(self):
        for query in ('page=0', 'page=bad', 'page_size=101', 'status=bad', 'report_status=bad', 'q='+'x'*129):
            self.assertEqual(self.get('/api/tasks?'+query).status_code, 400)

    def test_remote_host_origin_and_tunnel_access_are_denied(self):
        for kwargs in ({'environ_overrides': {'REMOTE_ADDR': '192.0.2.1'}},
                       {'headers': {'Host': 'wewallautomate.com'}},
                       {'headers': {'Origin': 'https://evil.example'}},
                       {'headers': {'CF-Connecting-IP': '203.0.113.1'}},
                       {'headers': {'Sec-Fetch-Site': 'cross-site'}}):
            self.assertEqual(self.get('/api/tasks', **kwargs).status_code, 403)
        self.assertEqual(self.client.get('/api/tasks', base_url='http://localhost:80').status_code, 403)

    def test_missing_database_is_not_created_and_sqlite_is_read_only(self):
        missing = self.root / 'absent.sqlite3'
        client = create_app(missing).test_client()
        self.assertEqual(client.get('/api/tasks', base_url='http://localhost:8765').status_code, 503)
        self.assertFalse(client.get('/api/overview', base_url='http://localhost:8765').get_json()['database']['readable'])
        self.assertFalse(missing.exists())
        with read_database(self.database) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('DELETE FROM messages')
        self.assertEqual(self.client.post('/api/tasks', base_url='http://localhost:8765').status_code, 405)

    def test_static_page_uses_local_assets_and_no_inline_scripts(self):
        page = self.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'/assets/monitor.js', page.data)
        self.assertIn("frame-ancestors 'none'", page.headers['Content-Security-Policy'])
        self.assertEqual(page.headers['Cache-Control'], 'no-store')
        page.close()
        asset = self.get('/assets/monitor.js')
        self.assertEqual(asset.status_code, 200)
        asset.close()
        self.assertEqual(self.get('/assets/other.js').status_code, 404)

    def test_sampler_stale_heartbeat_and_network_failure_are_visible_without_secrets(self):
        old = datetime.now(timezone.utc) - timedelta(seconds=45)
        (self.root / 'invitation-heartbeat.json').write_text(json.dumps(dict(at=old.isoformat(),cycle_ok=True)))
        (self.root / 'worker-runtime.json').write_text(json.dumps(dict(pid=123,database=str(self.database))))
        sampler = HealthSampler(self.root, self.root, self.database)
        with patch('task_queue.monitor.process_alive', return_value=True), \
             patch('task_queue.monitor.read_access_files', return_value=('cloudflare','fixture-token',[],'fixture.example',False)), \
             patch('requests.Session.get', side_effect=RuntimeError('fixture-private-token')):
            sampler.probe()
        result = sampler.snapshot()
        self.assertFalse(result['components']['supervisor']['ok'])
        self.assertTrue(result['components']['worker']['ok'])
        self.assertFalse(result['components']['webhook']['ok'])
        self.assertFalse(result['history'][0]['ok'])
        self.assertNotIn('fixture-private-token', json.dumps(result))
