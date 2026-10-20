import base64
import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from task_queue import dingtalk_notifications as notify
from task_queue.account_store import AccountStore
from task_queue.store import prepare_database
from billing import binding_queue, card_check_queue


WEBHOOK = 'https://oapi.dingtalk.com/robot/send?access_token=fictional_token_1234'
SECRET = 'SECfictionalSecret1234'
RECEIPT = '12345678-1234-1234-1234-123456789abc'
ACCOUNT = 'account-' + 'a' * 64


class DingTalkTests(unittest.TestCase):
    def response(self, code=200, result=None):
        return Mock(status_code=code, json=Mock(return_value=result))

    def test_signs_exact_payload_and_disables_redirects(self):
        response = self.response(result={'errcode': 0})
        post = Mock(return_value=response)
        notify.DingTalk(WEBHOOK, SECRET, post=post, clock=lambda: 1234.5).send('云跃异常通知')
        args, kwargs = post.call_args
        query = parse_qs(urlsplit(args[0]).query)
        expected = base64.b64encode(hmac.new(SECRET.encode(), ('1234500\n' + SECRET).encode(), hashlib.sha256).digest()).decode()
        self.assertEqual(query['sign'], [expected])
        self.assertEqual(query['timestamp'], ['1234500'])
        self.assertFalse(kwargs['allow_redirects'])
        self.assertFalse(kwargs['json']['at']['isAtAll'])
        self.assertEqual(kwargs['timeout'], (5, 10))
        response.close.assert_called_once()

    def test_only_integer_zero_and_http_200_confirm(self):
        for code, result in [(302, {'errcode': 0}), (500, {'errcode': 0}), (200, {}),
                             (200, {'errcode': False}), (200, {'errcode': '0'}),
                             (200, {'errcode': 310000}), (200, [])]:
            with self.subTest(code=code, result=result):
                response = self.response(code, result)
                with self.assertRaises(notify.NotificationError):
                    notify.DingTalk(WEBHOOK, SECRET, post=Mock(return_value=response)).send('test')
                response.close.assert_called_once()

    def test_http_and_json_exceptions_do_not_expose_credentials(self):
        response = self.response()
        response.json.side_effect = ValueError(SECRET)
        for post in (Mock(side_effect=RuntimeError(WEBHOOK)), Mock(return_value=response)):
            with self.assertRaises(notify.NotificationError) as error:
                notify.DingTalk(WEBHOOK, SECRET, post=post).send('test')
            self.assertNotIn(SECRET, str(error.exception))
            self.assertNotIn('access_token', str(error.exception))
            self.assertTrue(error.exception.__suppress_context__)

    def test_rejects_other_hosts_and_precomputed_or_extra_queries(self):
        for url in [WEBHOOK.replace('oapi.dingtalk.com', 'example.test'),
                    WEBHOOK.replace('https:', 'http:'), WEBHOOK + '&sign=old',
                    WEBHOOK + '&access_token=second', WEBHOOK + '#fragment',
                    WEBHOOK.replace('oapi.dingtalk.com', 'user@oapi.dingtalk.com')]:
            with self.subTest(url=url), self.assertRaises(notify.NotificationError):
                notify.DingTalk(url, SECRET)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 1000.0
        self.store = notify.NotificationStore(self.root / 'notifications.sqlite3', clock=lambda: self.now)
        self.client = Mock()

    def tearDown(self):
        self.temp.cleanup()

    def source(self, kind, identifier=None):
        return {'id': identifier or kind, 'kind': kind, 'database': (self.root / (kind + '.sqlite3')).resolve()}

    def events(self):
        with self.store.transaction() as db:
            return [dict(row) for row in db.execute('SELECT * FROM events ORDER BY id')]

    def row(self, state, reference='42', reason=''):
        return {'identity': reference, 'reference': reference, 'state': state, 'reason': reason}

    def test_baseline_new_failures_restart_and_report_retry_do_not_duplicate(self):
        source = self.source('invitation')
        self.store.observe(source, [self.row('failed')])
        self.assertEqual(self.events(), [])
        self.store.observe(source, [self.row('failed'), self.row('needs_review', '43')])
        self.assertEqual(len(self.events()), 1)
        restarted = notify.NotificationStore(self.store.database, clock=lambda: self.now)
        restarted.observe(source, [self.row('failed'), self.row('needs_review', '43')])
        self.assertEqual(len(self.events()), 1)

    def test_recovered_task_can_raise_new_failure(self):
        source = self.source('invitation')
        self.store.observe(source, [self.row('pending')])
        self.store.observe(source, [self.row('failed')])
        self.store.observe(source, [self.row('processing')])
        self.store.observe(source, [self.row('failed')])
        self.assertEqual(len(self.events()), 2)

    def test_explicit_existing_anomalies_and_success_suppression(self):
        source = self.source('account')
        rows = [self.row('failed', ACCOUNT), self.row('reported', 'success'),
                self.row('completed', 'missing_date', 'completion_date_required'),
                self.row('completed', 'transient', 'writeback_pending')]
        self.store.observe(source, rows, include_existing=True)
        self.assertEqual([row['signal'] for row in self.events()], ['failed', 'completion_date_required'])
        self.store.observe(source, rows, include_existing=True)
        self.assertEqual(len(self.events()), 2)

    def test_delivery_backoff_survives_restart_and_other_events_continue(self):
        source = self.source('invitation')
        self.store.observe(source, [self.row('failed'), self.row('needs_review', '43')], include_existing=True)
        self.client.send.side_effect = notify.NotificationError('fixed error')
        self.assertEqual(self.store.deliver_one(self.client), 'retry')
        first = self.events()[0]
        self.assertEqual((first['attempts'], first['next_at']), (1, self.now + 60))
        self.client.send.side_effect = None
        restarted = notify.NotificationStore(self.store.database, clock=lambda: self.now)
        self.assertEqual(restarted.deliver_one(self.client), 'waiting')
        self.now += 4
        self.assertEqual(restarted.deliver_one(self.client), 'sent')
        self.now += 56
        self.assertEqual(restarted.deliver_one(self.client), 'sent')
        self.now += 4
        self.assertEqual(restarted.deliver_one(self.client), 'idle')
        self.assertTrue(all(row['sent_at'] is not None for row in self.events()))

    def test_retry_has_stable_notification_id_and_excludes_raw_error(self):
        self.store.observe(self.source('account'), [self.row('review', 'email-password-secret', SECRET)], include_existing=True)
        self.client.send.side_effect = notify.NotificationError(SECRET)
        self.store.deliver_one(self.client)
        self.now += 60
        self.client.send.side_effect = None
        self.store.deliver_one(self.client)
        messages = [call.args[0] for call in self.client.send.call_args_list]
        self.assertEqual(messages[0], messages[1])
        self.assertIn('北京时间', messages[0])
        self.assertNotIn('email-password-secret', messages[0])
        self.assertNotIn(SECRET, messages[0])

    def test_source_identity_and_output_database_are_protected(self):
        source = self.source('invitation')
        self.store.observe(source, [])
        changed = dict(source, database=self.root / 'other.sqlite3')
        with self.assertRaises(notify.NotificationError):
            self.store.observe(changed, [])
        config = {'database': str(self.store.database), 'sources': [dict(source, database=str(self.store.database))]}
        with self.assertRaises(notify.NotificationError):
            notify.sources_from_config(config)
        prepare_database(source['database'])
        before = source['database'].read_bytes()
        with self.assertRaises(notify.NotificationError):
            notify.NotificationStore(source['database'])
        self.assertEqual(source['database'].read_bytes(), before)

    def test_missing_source_is_not_created_or_baselined(self):
        missing = self.source('account')
        self.assertEqual(notify.scan(self.store, [missing]), ['account'])
        self.assertFalse(missing['database'].exists())
        with self.store.transaction() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sources').fetchone()[0], 0)

    def test_reads_actual_four_business_schemas_without_modifying_them(self):
        sources = [self.source(kind) for kind in notify.SCHEMAS]
        account, invitation, binding, check = [source['database'] for source in sources]
        with AccountStore(account, 'fictional_source', cipher=object()).transaction() as db:
            db.execute('INSERT INTO account_tasks(task_id,fingerprint,state,created_at,updated_at) VALUES (?,?,?,0,0)',
                       (ACCOUNT, 'fake', 'review'))
        prepare_database(invitation)
        with sqlite3.connect(invitation) as db:
            db.execute("INSERT INTO approval_tasks(task_id,request_id,payload,status,created_at,updated_at) VALUES (42,'fake','SENSITIVE','failed','0','0')")
        db.close()
        with patch.object(binding_queue.TaskVault, 'load', return_value=object()):
            binding_queue.initialize(binding)
        with sqlite3.connect(binding) as db:
            db.execute("INSERT INTO bindings(receipt_id,request_id,fingerprint,status,created_at,updated_at) VALUES (?,'fake','fake','needs_review',0,0)", (RECEIPT,))
        db.close()
        card_check_queue.initialize(check)
        with sqlite3.connect(check) as db:
            db.execute("INSERT INTO card_checks(receipt_id,request_id,parameters,status,created_at,updated_at) VALUES (?,'fake','SENSITIVE','not_matched',0,0)", (RECEIPT,))
        # sqlite3.Connection 上下文只提交，不负责关闭；显式关掉最后的连接。
        db.close()
        for source in sources:
            with self.subTest(kind=source['kind']):
                before = source['database'].read_bytes()
                rows = notify.read_source(source)
                self.assertEqual(set(rows[0]), {'identity', 'reference', 'state', 'reason'})
                self.store.observe(source, rows, include_existing=True)
                self.assertEqual(source['database'].read_bytes(), before)
        self.assertEqual(len(self.events()), 4)
        for _ in range(4):
            self.store.deliver_one(self.client)
            self.now += 4
        self.assertEqual(self.client.send.call_count, 4)
        self.assertNotIn('SENSITIVE', repr(self.client.send.call_args_list))

    def test_one_unavailable_source_does_not_block_healthy_source(self):
        source = self.source('invitation')
        prepare_database(source['database'])
        with sqlite3.connect(source['database']) as db:
            db.execute("INSERT INTO approval_tasks(task_id,request_id,payload,status,created_at,updated_at) VALUES (42,'fake','{}','failed','0','0')")
        db.close()
        self.assertEqual(notify.scan(self.store, [self.source('account'), source], include_existing=True), ['account'])
        self.assertEqual(len(self.events()), 1)

    def test_check_mode_does_not_send_or_create_outbox(self):
        source = self.source('invitation')
        prepare_database(source['database'])
        outbox = self.root / 'new_outbox.sqlite3'
        config = self.root / 'config.json'
        config.write_text(json.dumps({'database': str(outbox), 'dingtalk': {'webhook': WEBHOOK, 'secret': SECRET},
                                     'sources': [dict(source, database=str(source['database']))]}), encoding='utf-8')
        with patch.object(notify.requests, 'post') as post, patch('builtins.print'):
            self.assertEqual(notify.main(['--config', str(config), '--check']), 0)
            post.assert_not_called()
        self.assertFalse(outbox.exists())


if __name__ == '__main__':
    unittest.main()
