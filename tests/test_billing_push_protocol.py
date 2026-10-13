"""新推送结构、原样关联和终态回传持久化；仅虚构数据、模拟执行。"""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from billing.server import create_app, run_binding_one
from billing import binding_queue as bindings, card_check_queue as checks
from billing.result_protocol import result_payload


class PushProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.binding_db = self.root / 'binding.sqlite3'
        self.check_db = self.root / 'checks.sqlite3'
        self.key = b'0' * 32
        token = 'fake-protocol-only-' + 'a' * 40
        for filename, content in {'调用密钥.txt': token, 'AES密钥.txt': self.key.decode(),
                '访问白名单.txt': '203.0.113.10', '服务配置.json': json.dumps(dict(
                tunnel_provider='cloudflare', public_base_url='https://example.test'))}.items():
            (self.root / filename).write_text(content, encoding='utf-8')
        self.app = create_app(self.root, self.binding_db, self.check_db)
        self.client = self.app.test_client()
        self.headers = {'Host': 'example.test', 'CF-Connecting-IP': '203.0.113.10',
                        'Authorization': 'Bearer ' + token}
        self.binding = dict(type=1, account_id=17, account_demand_id=0, card_id='fake-card-id',
            code='123', bm_code='456', environment_ids=['env-protocol-only'], timezone='GMT +8:00',
            currency_name='', business_country_code='US', business_street='Example street',
            business_street2='', business_city='Example city', business_state='FL', business_zip='00123',
            card_no='4111111111111111', cvv='000', expired_at='12/31')
        self.default = dict(type='2', account_id='17', account_card_id=23, card_id=29,
            card_type='Visa', card_no='411111******1111', last4='1111',
            code='123', bm_code='456', environment_ids=['env-protocol-only'])

    def post(self, data, route='/api/bind-card', request_id='protocol-only'):
        iv = os.urandom(12)
        raw = json.dumps(dict(request_id=request_id, data=data)).encode()
        body = dict(data=base64.b64encode(iv + AESGCM(self.key).encrypt(iv, raw, b'')).decode())
        return self.client.post(route, json=body, headers=self.headers)

    def outbox(self, database):
        with checks.connection(database) as db:
            return [dict(row) for row in db.execute('SELECT * FROM billing_result_outbox')]

    @staticmethod
    def verified(environment, parameters, guard, checkpoint):
        for stage in ('connecting', 'workflow_started', 'card_save', 'card_done', 'verify_card'):
            checkpoint(stage)
        return dict(status='binding_verified', flow='first', card_verified=True, default_confirmed=False)

    def test_binding_metadata_survives_terminal_purge_and_restart(self):
        response = self.post(self.binding)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.outbox(self.binding_db), [])
        with patch('requests.post', side_effect=AssertionError('No callback endpoint configured')):
            run_binding_one(self.binding_db, self.app.extensions['billing_vault'], self.verified, Mock())
        create_app(self.root, self.binding_db, self.check_db)
        row = self.outbox(self.binding_db)[0]
        self.assertEqual(row['status'], 'awaiting_endpoint')
        self.assertEqual(row['request_id'], 'protocol-only')
        self.assertEqual(json.loads(row['payload']), dict(code=200, type=1, account_id=17,
                        account_demand_id=0, card_id='fake-card-id', msg='成功'))
        with bindings.connection(self.binding_db) as db:
            self.assertIsNone(db.execute('SELECT payload FROM bindings').fetchone()[0])
        for secret in (self.binding['card_no'], 'cvv', 'expired_at', 'Example street'):
            self.assertNotIn(secret, row['payload'])
        self.assertTrue(self.post(self.binding).json['duplicate'])
        self.assertEqual(len(self.outbox(self.binding_db)), 1)

    def test_empty_timezone_rejected_with_reason_before_enqueue(self):
        for value in ('', '   ', None):
            response = self.post(self.binding | dict(timezone=value))
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json['msg'], 'timezone 不能为空')
        missing = dict(self.binding)
        missing.pop('timezone')
        self.assertEqual(self.post(missing).json['msg'], 'timezone 不能为空')
        with bindings.connection(self.binding_db) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM bindings').fetchone()[0], 0)

    def test_street2_is_ignored_without_affecting_idempotency(self):
        first = self.post(self.binding)
        again = self.post(self.binding | dict(business_street2='unused'))
        self.assertEqual(first.json['receipt_id'], again.json['receipt_id'])
        self.assertTrue(again.json['duplicate'])

    def test_account_card_id_is_optional_and_empty_values_preserved(self):
        for value in ('', None, 0):
            response = self.post(self.binding | dict(account_card_id=value), request_id='optional-' + str(value))
            self.assertEqual(response.status_code, 202)
            run_binding_one(self.binding_db, self.app.extensions['billing_vault'], self.verified, Mock())
            outcome = json.loads(self.outbox(self.binding_db)[-1]['payload'])
            self.assertEqual(outcome['account_card_id'], value)
            self.assertIs(type(outcome['account_card_id']), type(value))

    def test_masked_default_card_uses_last4_and_exact_echo_types(self):
        response = self.post(self.default, '/api/card-check')
        self.assertEqual(response.status_code, 202)
        task = checks.claim(self.check_db)
        self.assertEqual(task['parameters']['last4'], '1111')
        for key in ('card_no', 'card_type', 'cvv', 'expired_at'):
            self.assertNotIn(key, task['parameters'])
        checks.finish(self.check_db, task['receipt_id'], dict(status='default_verified', matched=True))
        outcome = json.loads(self.outbox(self.check_db)[0]['payload'])
        self.assertEqual(outcome, dict(code=200, type='2', account_id='17', card_id=29,
                                      account_card_id=23, msg='成功'))
        self.assertIsInstance(outcome['type'], str)
        self.assertIsInstance(outcome['account_card_id'], int)
        self.assertTrue(self.post(self.default, '/api/card-check').json['duplicate'])

    def test_default_accepts_last4_alone_and_missing_account_card_id(self):
        data = dict(self.default)
        data.pop('account_card_id')
        data.pop('card_no')
        self.assertEqual(self.post(data, '/api/card-check').status_code, 202)
        task = checks.claim(self.check_db)
        checks.finish(self.check_db, task['receipt_id'], dict(status='not_matched', matched=False))
        outcome = json.loads(self.outbox(self.check_db)[0]['payload'])
        self.assertNotIn('account_card_id', outcome)
        self.assertEqual(outcome['code'], 404)
        self.assertTrue(outcome['msg'])

    def test_conflicting_tails_rejected_and_unknown_binding_fields_still_rejected(self):
        for changes in (dict(last4='9999'), dict(card_last4='9999'), dict(last4='xx11')):
            self.assertEqual(self.post(self.default | changes, '/api/card-check').status_code, 400)
        self.assertEqual(self.post(self.binding | dict(unknown=True)).status_code, 400)

    def test_changed_metadata_conflicts_in_both_routes(self):
        for data, route in ((self.binding, '/api/bind-card'), (self.default, '/api/card-check')):
            self.assertEqual(self.post(data, route).status_code, 202)
            self.assertEqual(self.post(data | dict(account_id=999), route).status_code, 409)

    def test_binding_crash_recovery_preserves_echo_and_failure_reason_once(self):
        self.post(self.binding)
        bindings.claim(self.binding_db)
        bindings.recover(self.binding_db)
        bindings.recover(self.binding_db)
        rows = self.outbox(self.binding_db)
        self.assertEqual(len(rows), 1)
        outcome = json.loads(rows[0]['payload'])
        self.assertEqual(outcome['account_demand_id'], 0)
        self.assertEqual(outcome['code'], 409)
        self.assertIn('中断', outcome['msg'])
        self.assertIsNone(bindings.claim(self.binding_db))

    def test_default_recovery_preserves_echo_and_only_interrupted_clicks_report(self):
        self.post(self.default, '/api/card-check')
        task = checks.claim(self.check_db)
        checks.mark_menu_attempt(self.check_db, task['receipt_id'])
        checks.recover_reads(self.check_db)
        checks.recover_reads(self.check_db)
        outcome = json.loads(self.outbox(self.check_db)[0]['payload'])
        self.assertEqual(outcome['account_card_id'], 23)
        self.assertEqual(outcome['code'], 409)
        self.post(self.default, '/api/card-check', 'no-clicks')
        checks.claim(self.check_db)
        checks.recover_reads(self.check_db)
        self.assertEqual(len(self.outbox(self.check_db)), 1)

    def test_outbox_failure_rolls_back_terminal_state_and_sensitive_purge(self):
        self.post(self.binding)
        task = bindings.claim(self.binding_db)
        with patch('billing.binding_queue.save_outcome', side_effect=RuntimeError('disk unavailable')):
            with self.assertRaises(RuntimeError):
                bindings.finish(self.binding_db, task['receipt_id'], dict(status='failed'))
        with bindings.connection(self.binding_db) as db:
            row = db.execute('SELECT status,payload FROM bindings').fetchone()
            self.assertEqual(row['status'], 'processing')
            self.assertIsNotNone(row['payload'])
        self.assertEqual(self.outbox(self.binding_db), [])

    def test_failure_message_never_copies_unknown_exception_or_card_data(self):
        outcome = result_payload(dict(type=1), dict(status='needs_review', reason=self.binding['card_no']))
        self.assertEqual(outcome['code'], 409)
        self.assertNotIn(self.binding['card_no'], json.dumps(outcome))
