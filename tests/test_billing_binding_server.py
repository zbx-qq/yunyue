"""新绑卡接口、加密临时队列和统一消费的离线回归。"""
import base64
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from billing import binding_queue as queue
from billing.server import create_app, run_binding_one, consume
from billing.binding_payload import binding_parameters
from billing.executor import PreflightError
from billing.card_check_server import EnvironmentBusy


class BindingServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db, self.checkdb = self.root/'binding.sqlite3', self.root/'checks.sqlite3'
        self.token, self.key = 'test-only-' + 'a'*40, b'0'*32
        for filename, content in {'调用密钥.txt': self.token, 'AES密钥.txt': self.key.decode(),
                                  '访问白名单.txt': '203.0.113.10',
                                  '服务配置.json': json.dumps(dict(tunnel_provider='cloudflare', public_base_url='https://example.test'))}.items():
            (self.root/filename).write_text(content, encoding='utf-8')
        self.app = create_app(self.root, self.db, self.checkdb)
        self.client = self.app.test_client()
        self.vault = self.app.extensions['billing_vault']
        self.headers = {'Host': 'example.test', 'CF-Connecting-IP': '203.0.113.10', 'Authorization': 'Bearer '+self.token}
        self.data = dict(code='123', bm_code='456', environment_ids=['env-a'], timezone='GMT +8:00',
                         currency_name='USD', business_country_code='US', business_street='Example street',
                         business_city='Example city', business_state='FL', business_zip='00123',
                         card_no='4'+'1'*15, cvv='000', expired_at='12/31')

    def envelope(self, data=None, request_id='bind-test'):
        raw = json.dumps(dict(request_id=request_id, data=self.data if data is None else data)).encode()
        iv = os.urandom(12)
        return dict(data=base64.b64encode(iv+AESGCM(self.key).encrypt(iv, raw, b'')).decode())

    def post(self, data=None, request_id='bind-test', headers=None):
        return self.client.post('/api/bind-card', json=self.envelope(data, request_id), headers=self.headers if headers is None else headers)

    def result(self, receipt):
        return queue.get_result(self.db, receipt)

    @staticmethod
    def verified(environment, parameters, guard, checkpoint):
        for stage in ('connecting', 'workflow_started', 'card_save', 'card_done', 'verify_card'):
            checkpoint(stage)
        return dict(status='binding_verified', flow='first', card_verified=True, default_confirmed=False)

    def test_acceptance_is_async_and_card_payload_is_encrypted(self):
        with self.assertLogs('billing_card_check', level='INFO') as logs:
            response = self.post()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json['status'], 'pending')
        raw_db = self.db.read_bytes() + Path(str(self.db)+'.key.dpapi').read_bytes()
        for secret in (self.data['card_no'], 'Example street', 'expired_at', 'cvv'):
            self.assertNotIn(secret.encode(), raw_db)
            self.assertNotIn(secret, str(response.json)+str(logs.output))
        task = queue.claim(self.db)
        decrypted = json.loads(self.vault.open(task['payload'], task['receipt_id']))
        self.assertEqual(decrypted['card_number'], self.data['card_no'])
        self.assertEqual(decrypted['cvv'], self.data['cvv'])
        self.assertEqual(self.client.get(response.json['result_url'], headers=self.headers).json['status'], 'processing')

    def test_reencrypted_retry_is_idempotent_even_after_terminal_purge(self):
        first, second = self.post(), self.post()
        self.assertEqual(first.json['receipt_id'], second.json['receipt_id'])
        checker = Mock(side_effect=self.verified)
        self.assertTrue(run_binding_one(self.db, self.vault, checker, Mock()))
        self.assertFalse(run_binding_one(self.db, self.vault, checker, Mock()))
        checker.assert_called_once()
        third = self.post()
        self.assertTrue(third.json['duplicate'])
        self.assertEqual(third.json['status'], 'binding_verified')
        with queue.connection(self.db) as db:
            self.assertIsNone(db.execute('SELECT payload FROM bindings').fetchone()[0])
        self.assertEqual(self.post(self.data | dict(cvv='999')).status_code, 409)

    def test_bad_headers_and_plaintext_never_enqueue(self):
        self.assertEqual(self.client.post('/api/bind-card', json=dict(request_id='x', data=self.data), headers=self.headers).status_code, 400)
        for changes, status in (({'Authorization': ''},401), ({'Host':'wrong.test'},403),
                                ({'CF-Connecting-IP':'203.0.113.11'},403)):
            self.assertEqual(self.post(headers=self.headers | changes).status_code, status)
        with queue.connection(self.db) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM bindings').fetchone()[0], 0)

    def test_invalid_payload_cipher_and_limits_are_rejected_safely(self):
        for change in (dict(code=False), dict(bm_code='https://bad'), dict(cvv=0), dict(expired_at='13/31'),
                       dict(environment_ids=[]), dict(environment_ids=['a','a']), dict(unexpected='private'), dict(business_zip=''),
                       dict(currency_name=[]), dict(business_country_code=None)):
            response = self.post(self.data | change)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn(self.data['card_no'], response.get_data(as_text=True))
        self.assertEqual(self.client.post('/api/bind-card', json={'data':'bad'}, headers=self.headers).status_code,400)
        self.assertEqual(self.client.post('/api/bind-card', data='x'*(1024*1024+1), content_type='application/json', headers=self.headers).status_code,413)

    def test_result_and_health_require_authentication(self):
        response = self.post()
        self.assertEqual(self.client.get(response.json['result_url'], headers=self.headers|{'Authorization':''}).status_code,401)
        self.assertEqual(self.client.get('/api/bind-card/00000000-0000-0000-0000-000000000000', headers=self.headers).status_code,404)
        self.assertEqual(self.client.get('/health', headers=self.headers).status_code,200)

    def test_existing_default_route_remains_available_with_separate_queue(self):
        data = dict(code='123', bm_code='456', environment_ids=['env-a'], card_last4='1111')
        response = self.client.post('/api/card-check', json=self.envelope(data), headers=self.headers)
        self.assertEqual(response.status_code,202)
        with queue.connection(self.db) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM bindings').fetchone()[0],0)

    def test_crash_recovery_never_reexecutes_claimed_tasks_and_purges_payload(self):
        response = self.post()
        task = queue.claim(self.db)
        queue.checkpoint(self.db, task['receipt_id'], 'connecting')
        queue.recover(self.db)
        self.assertEqual(self.result(response.json['receipt_id'])['status'],'needs_review')
        self.assertIsNone(queue.claim(self.db))
        with queue.connection(self.db) as db:
            self.assertIsNone(db.execute('SELECT payload FROM bindings').fetchone()[0])

    def test_only_preflight_failure_can_switch_environment(self):
        response = self.post(self.data | dict(environment_ids=['a','b']))
        def checker(environment, parameters, guard, checkpoint):
            if environment == 'a':
                checkpoint('connecting')
                raise PreflightError('safe error')
            return self.verified(environment, parameters, guard, checkpoint)
        run = Mock(side_effect=checker)
        run_binding_one(self.db, self.vault, run, Mock())
        self.assertEqual(run.call_count,2)
        self.assertEqual(self.result(response.json['receipt_id'])['status'], 'binding_verified')

    def test_uncertain_workflow_never_switches_or_logs_exception_text(self):
        response = self.post(self.data | dict(environment_ids=['a','b']))
        def checker(environment, parameters, guard, checkpoint):
            checkpoint('workflow_started')
            checkpoint('card_save')
            raise RuntimeError('private failure '+self.data['card_no'])
        run = Mock(side_effect=checker)
        run_binding_one(self.db, self.vault, run, Mock())
        run.assert_called_once()
        saved = self.result(response.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertEqual(saved['stage'],'card_save')
        self.assertNotIn(self.data['card_no'], str(saved))

    def test_busy_environment_defers_without_page_execution(self):
        response = self.post()
        run_binding_one(self.db, self.vault, Mock(side_effect=EnvironmentBusy('busy')), Mock())
        self.assertEqual(self.result(response.json['receipt_id'])['status'],'pending')
        self.assertIsNone(queue.claim(self.db))

    def test_unverified_success_is_never_reported_as_success(self):
        response = self.post()
        run_binding_one(self.db, self.vault, Mock(return_value=dict(status='binding_verified', flow='first', card_verified=True)),Mock())
        self.assertEqual(self.result(response.json['receipt_id'])['status'],'needs_review')

    def test_concurrent_receipts_and_claims_are_atomic(self):
        parameters = binding_parameters(self.data)
        with ThreadPoolExecutor(max_workers=4) as pool:
            received = list(pool.map(lambda _:queue.enqueue(self.db,self.vault,'same',parameters),range(8)))
        self.assertEqual(len({value['receipt_id'] for value in received}),1)
        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed = list(pool.map(lambda _:queue.claim(self.db),range(4)))
        self.assertEqual(sum(value is not None for value in claimed),1)

    def test_same_database_and_existing_business_tables_are_rejected(self):
        with self.assertRaises(ValueError): create_app(self.root,self.db,self.db)
        other = self.root/'other.sqlite3'
        with closing(sqlite3.connect(other)) as db:
            db.execute('CREATE TABLE approval_tasks (payload TEXT,status TEXT)')
            db.commit()
        with self.assertRaises(ValueError): queue.initialize(other)

    def test_checkpoint_cannot_repeat_save_or_requeue_after_workflow(self):
        self.post()
        task = queue.claim(self.db)
        queue.checkpoint(self.db,task['receipt_id'],'workflow_started')
        queue.checkpoint(self.db,task['receipt_id'],'card_save')
        with self.assertRaises(RuntimeError): queue.checkpoint(self.db,task['receipt_id'],'card_save')
        with self.assertRaises(RuntimeError): queue.defer(self.db,task['receipt_id'])

    def test_vault_survives_service_restart_and_authenticates_receipt(self):
        self.post()
        task = queue.claim(self.db)
        reloaded = queue.initialize(self.db)
        self.assertEqual(reloaded.open(task['payload'],task['receipt_id']),self.vault.open(task['payload'],task['receipt_id']))
        with self.assertRaises(RuntimeError): reloaded.open(task['payload'],'wrong-receipt')

    def test_lost_key_cannot_be_silently_replaced(self):
        self.post()
        Path(str(self.db)+'.key.dpapi').unlink()
        with self.assertRaises(RuntimeError): queue.initialize(self.db)

    def test_contract_matches_real_acceptance_and_terminal_response(self):
        from billing.contracts import BindingData, DefaultCardData
        document = json.loads((Path(__file__).resolve().parents[1]/'docs/billing-api.openapi.json').read_text(encoding='utf-8'))
        schemas = document['components']['schemas']
        self.assertEqual(set(schemas['BindingData']['required']), set(BindingData.__required_keys__))
        self.assertEqual(set(schemas['DefaultCardData']['required']), set(DefaultCardData.__required_keys__))
        accepted = self.post()
        run_binding_one(self.db,self.vault,self.verified,Mock())
        queried = self.client.get(accepted.json['result_url'],headers=self.headers)
        for name, body in (('AcceptedResponse',accepted.json),('BindingResultResponse',queried.json)):
            schema = schemas[name]
            self.assertTrue(set(schema['required']).issubset(body))
            self.assertTrue(set(body).issubset(schema['properties']))
            for field,value in body.items():
                property_schema = schema['properties'][field]
                if 'const' in property_schema: self.assertEqual(value,property_schema['const'])
                if 'enum' in property_schema: self.assertIn(value,property_schema['enum'])
        self.assertTrue(set(queried.json['result']).issubset(schemas['BindingResult']['properties']))

    def test_two_services_cannot_hold_the_same_consumer_lock(self):
        with queue.consumer_lock(self.db):
            with self.assertRaises(RuntimeError):
                with queue.consumer_lock(self.db):
                    self.fail('second consumer acquired the lock')

    def test_preflight_signal_after_workflow_cannot_switch_environment(self):
        response = self.post(self.data | dict(environment_ids=['a','b']))
        def checker(environment,parameters,guard,checkpoint):
            checkpoint('workflow_started')
            raise PreflightError('late error')
        run = Mock(side_effect=checker)
        run_binding_one(self.db,self.vault,run,Mock())
        run.assert_called_once()
        self.assertEqual(self.result(response.json['receipt_id'])['status'],'needs_review')

    def test_internal_storage_error_never_echoes_secret_or_exception(self):
        with patch('billing.server.bindings.enqueue',side_effect=RuntimeError('private-'+self.data['card_no'])), \
                self.assertLogs('billing_service',level='ERROR') as logs:
            response = self.post()
        self.assertEqual(response.status_code,500)
        self.assertEqual(response.json['code'],'internal_error')
        self.assertNotIn('private-',str(response.json)+str(logs.output))
        self.assertNotIn(self.data['card_no'],str(response.json)+str(logs.output))

    def test_second_flow_success_requires_final_default_state(self):
        for confirmed, expected in ((True,'binding_verified'),(False,'needs_review')):
            response = self.post(request_id='second-'+str(confirmed))
            def checker(environment,parameters,guard,checkpoint):
                for stage in ('connecting','workflow_started','card_save','card_done','set_default'):
                    checkpoint(stage)
                return dict(status='binding_verified',flow='second',card_verified=True,default_confirmed=confirmed)
            run_binding_one(self.db,self.vault,checker,Mock())
            self.assertEqual(self.result(response.json['receipt_id'])['status'],expected)

    def test_corrupted_stored_payload_stops_without_browser_execution(self):
        response = self.post()
        with queue.connection(self.db) as db:
            db.execute('UPDATE bindings SET payload=?',(b'invalid-encrypted-payload',))
        checker = Mock()
        run_binding_one(self.db,self.vault,checker,Mock())
        checker.assert_not_called()
        self.assertEqual(self.result(response.json['receipt_id'])['status'],'needs_review')

    def test_both_task_types_use_one_serial_consumer(self):
        stop = Mock()
        stop.is_set.side_effect = [False,False,True]
        events=[]
        configured_guard = Mock()
        with patch('billing.server.run_binding_one',side_effect=lambda *a,**kw:events.append('bind') or True) as bind, \
                patch('billing.server.run_check_one',side_effect=lambda *a,**kw:events.append('default') or True) as default:
            consume(self.db,self.checkdb,self.vault,stop,configured_guard)
            self.assertIs(bind.call_args.kwargs['guard'],configured_guard)
            self.assertIs(default.call_args.kwargs['guard'],configured_guard)
        self.assertEqual(events,['bind','default','bind','default'])
