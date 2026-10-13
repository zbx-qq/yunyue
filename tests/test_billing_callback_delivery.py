"""主动回传、旧库升级和重试隔离；不请求真实回传接口。"""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from billing import callback_delivery as delivery
from billing.card_check_queue import connection
from billing.result_protocol import initialize_outbox, save_outcome


class CallbackDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / 'results.sqlite3'
        with connection(self.database) as db:
            initialize_outbox(db)
        self.config = dict(url=delivery.CALLBACK_URL, method='POST', auth_mode='report_dpapi',
                           response_success_codes=[200], send_failures=True)
        self.headers = {'Content-Type': 'application/json', 'X-Access-Key': 'fixture-only'}

    def insert(self, receipt='fixture', status='binding_verified'):
        fields = dict(type='2', account_id=17, account_demand_id=0,
                      card_id='fixture-card', account_card_id=None)
        with connection(self.database) as db:
            save_outcome(db, receipt, 'request-' + receipt, fields, dict(status=status))
        return fields

    def row(self, receipt='fixture'):
        with connection(self.database) as db:
            return dict(db.execute('SELECT * FROM billing_result_outbox WHERE receipt_id=?',
                                   (receipt,)).fetchone())

    def test_success_sends_exact_terminal_fields_and_only_once(self):
        fields = self.insert()
        response = Mock(status_code=200)
        response.json.return_value = {'code': 200}
        post = Mock(return_value=response)
        self.assertTrue(delivery.deliver_one(self.database, self.config, self.headers, post))
        post.assert_called_once_with(delivery.CALLBACK_URL, json=dict(code=200, **fields, msg='成功'),
            headers=self.headers | {'Idempotency-Key': 'fixture'}, timeout=(10, 30), allow_redirects=False)
        row = self.row()
        self.assertEqual(row['status'], 'delivered')
        self.assertIsNotNone(row['delivered_at'])
        self.assertEqual(row['request_id'], 'request-fixture')
        self.assertFalse(delivery.deliver_one(self.database, self.config, self.headers, post))
        self.assertEqual(post.call_count, 1)

    def test_all_business_outcomes_delivered_to_same_endpoint(self):
        outcomes = [('first', 'binding_verified', 200), ('default', 'default_verified', 200),
                    ('failed', 'failed', 500), ('review', 'needs_review', 409),
                    ('missing', 'not_matched', 404)]
        post = Mock(return_value=Mock(status_code=200, json=Mock(return_value={'code': 200})))
        for receipt, status, code in outcomes:
            self.insert(receipt, status)
            delivery.deliver_one(self.database, self.config, self.headers, post)
            self.assertEqual(post.call_args.kwargs['json']['code'], code)
            self.assertEqual(post.call_args.args[0], delivery.CALLBACK_URL)
            self.assertEqual(self.row(receipt)['status'], 'delivered')

    def test_ack_requires_http_success_and_code_200(self):
        for http, body in [(200, {'code': 200}), (200, {'code': '200'}),
                           (200, {'code': 500}), (200, {}), (500, {'code': 200}),
                           (302, {'code': 200}), (200, {'code': 200, 'success': False}),
                           (200, []), (200, {'code': True})]:
            response = Mock(status_code=http, json=Mock(return_value=body))
            self.assertEqual(delivery.response_accepted(response, self.config),
                             http == 200 and body in ({'code': 200}, {'code': '200'}))
        self.assertFalse(delivery.response_accepted(
            Mock(status_code=200, json=Mock(side_effect=ValueError)), self.config))

    def test_unconfirmed_ack_retries_after_backoff_with_same_idempotency_key(self):
        self.insert()
        post = Mock(return_value=Mock(status_code=200, json=Mock(return_value={'code': 500})))
        with patch.object(delivery.time, 'time', return_value=100):
            delivery.deliver_one(self.database, self.config, self.headers, post)
            self.assertFalse(delivery.deliver_one(self.database, self.config, self.headers, post))
        row = self.row()
        self.assertEqual((row['status'], row['attempts'], row['next_attempt_at']), ('retry', 1, 130))
        post.return_value.json.return_value = {'code': 200}
        with patch.object(delivery.time, 'time', return_value=130):
            delivery.deliver_one(self.database, self.config, self.headers, post)
        self.assertEqual(self.row()['status'], 'delivered')
        self.assertEqual([call.kwargs['headers']['Idempotency-Key'] for call in post.call_args_list],
                         ['fixture', 'fixture'])

    def test_transport_error_never_logs_or_persists_exception_text(self):
        self.insert()
        post = Mock(side_effect=RuntimeError('sensitive-response-fixture'))
        with self.assertLogs('billing_service', level='INFO') as logs:
            delivery.deliver_one(self.database, self.config, self.headers, post)
        self.assertNotIn('sensitive-response-fixture', ''.join(logs.output))
        self.assertEqual(self.row()['last_error'], 'callback_transport_failed')
        self.assertEqual(self.row()['status'], 'retry')

    def test_expired_lease_recovered_and_old_claim_cannot_complete(self):
        self.insert()
        old = delivery.claim(self.database, True, now=100)
        self.assertIsNone(delivery.claim(self.database, True, now=101))
        new = delivery.claim(self.database, True, now=400)
        self.assertNotEqual(new['claim_token'], old['claim_token'])
        self.assertFalse(delivery.complete(self.database, old, now=401))
        self.assertTrue(delivery.complete(self.database, new, now=402))
        self.assertEqual(self.row()['attempts'], 2)

    def test_concurrent_claims_do_not_send_same_result(self):
        self.insert()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: delivery.claim(self.database, True, now=100), range(2)))
        self.assertEqual(sum(item is not None for item in results), 1)

    def test_backoff_is_capped_and_retries_do_not_execute_business(self):
        self.insert()
        with connection(self.database) as db:
            db.execute('UPDATE billing_result_outbox SET attempts=100')
        with patch('billing.server.run_binding_one') as binding, patch('billing.server.run_check_one') as default:
            item = delivery.claim(self.database, True, now=100)
            delivery.complete(self.database, item, 'callback_transport_failed', now=100)
            binding.assert_not_called()
            default.assert_not_called()
        self.assertEqual(self.row()['next_attempt_at'], 3700)

    def test_success_only_filter_excludes_failure_when_configured(self):
        self.insert('failure', 'failed')
        self.insert('success')
        self.assertEqual(delivery.claim(self.database, False)['receipt_id'], 'success')
        self.assertIsNone(delivery.claim(self.database, False))

    def test_legacy_database_upgrade_preserves_waiting_payload(self):
        legacy = self.root / 'legacy.sqlite3'
        with connection(legacy) as db:
            db.execute('CREATE TABLE billing_result_outbox (receipt_id TEXT PRIMARY KEY, '
                       'request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL '
                       "DEFAULT 'awaiting_endpoint',created_at REAL NOT NULL)")
            db.execute("INSERT INTO billing_result_outbox VALUES ('old','old-request',?, 'awaiting_endpoint',1)",
                       (json.dumps({'code': 500, 'msg': 'fixture'}),))
            initialize_outbox(db)
            initialize_outbox(db)
        item = delivery.claim(legacy, True)
        self.assertEqual(item['payload'], {'code': 500, 'msg': 'fixture'})
        self.assertEqual(item['attempts'], 1)

    def test_config_requires_confirmed_protocol(self):
        path = self.root / 'config.json'
        path.write_text(json.dumps(self.config), encoding='utf-8')
        self.assertEqual(delivery.load_config(path), self.config)
        for changes in [dict(url='https://example.test'), dict(method='GET'), dict(auth_mode='none'),
                        dict(response_success_codes=[]), dict(response_success_codes=[True]),
                        dict(send_failures='yes')]:
            path.write_text(json.dumps(self.config | changes), encoding='utf-8')
            with self.assertRaises(ValueError):
                delivery.load_config(path)

    def test_existing_dpapi_auth_and_optional_authorization_preserved(self):
        for token in ('', 'Bearer fixture-token'):
            protected = json.dumps(dict(X_ACCESS_KEY='fixture-key', ACCESS_TOKEN=token)).encode()
            with patch('billing.test_secrets._crypt', return_value=protected), \
                    patch.object(Path, 'read_bytes', return_value=b'fixture-encrypted'):
                headers = delivery.configured_headers(self.config)
            self.assertEqual(headers['Content-Type'], 'application/json')
            self.assertEqual(headers['X-Access-Key'], 'fixture-key')
            if token:
                self.assertEqual(headers['Authorization'], token)
            else:
                self.assertNotIn('Authorization', headers)

    def test_loop_services_both_databases_independently_of_consumer(self):
        stop = Mock()
        stop.is_set.side_effect = [False, False, False, True]
        with patch.object(delivery, 'load_config', return_value=self.config), \
                patch.object(delivery, 'configured_headers', return_value=self.headers), \
                patch.object(delivery, 'deliver_one', return_value=False) as send:
            delivery.delivery_loop(('binding-db', 'default-db'), 'fixture-config', stop)
        self.assertEqual([call.args[0] for call in send.call_args_list], ['binding-db', 'default-db'])


if __name__ == '__main__':
    unittest.main()
