"""独立核对接口、临时队列、消费者；禁止连接真实环境。"""
import base64
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from billing_card_check import check_parameters, CardCheckReview, CardMenuReview, CardDefaultReview
import billing_card_check_queue as queue
from billing_card_check_server import create_app, run_one, guard_environment, EnvironmentBusy


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.db=self.root/'checks.sqlite3'
        self.token='temporary-test-credential-'+'a'*32;self.key=b'0'*32
        (self.root/'调用密钥.txt').write_text(self.token,encoding='utf-8')
        (self.root/'AES密钥.txt').write_bytes(self.key)
        (self.root/'访问白名单.txt').write_text('203.0.113.10\n',encoding='utf-8')
        (self.root/'服务配置.json').write_text(json.dumps(dict(tunnel_provider='cloudflare',public_base_url='https://example.test')),encoding='utf-8')
        self.client=create_app(self.root,self.db).test_client()
        self.headers={'Host':'example.test','CF-Connecting-IP':'203.0.113.10','Authorization':'Bearer '+self.token}
        self.payload=dict(request_id='check-1',data=dict(code='123',bm_code='456',environment_ids=['env-a'],card_no='4'+'1'*15,cvv='000',expired_at='01/30'))

    def tearDown(self):self.temp.cleanup()

    def encrypted(self,payload=None):
        iv=b'x'*12
        raw=json.dumps(self.payload if payload is None else payload).encode()
        return dict(data=base64.b64encode(iv+AESGCM(self.key).encrypt(iv,raw,b'')).decode())

    def post(self,payload=None,headers=None):
        return self.client.post('/api/card-check',json=self.encrypted(payload),headers=self.headers if headers is None else headers)

    def parameters(self):return check_parameters(self.payload['data'])

    def test_acceptance_is_async_and_only_tail_is_saved(self):
        with self.assertLogs('billing_card_check',level='INFO') as logs:response=self.post()
        self.assertEqual(response.status_code,202);self.assertEqual(response.json['status'],'pending')
        self.assertNotIn(self.payload['data']['card_no'],str(logs.output)+response.get_data(as_text=True))
        with queue.connection(self.db) as db:raw=db.execute('SELECT parameters FROM card_checks').fetchone()[0]
        self.assertNotIn(self.payload['data']['card_no'],raw);self.assertNotIn('cvv',raw);self.assertNotIn('expired_at',raw)
        self.assertEqual(json.loads(raw)['last4'],'1111')
        result=self.client.get(response.json['result_url'],headers=self.headers)
        self.assertEqual(result.json['status'],'pending');self.assertIsNone(result.json['result'])

    def test_duplicate_request_does_not_duplicate_work(self):
        first=self.post();second=self.post()
        self.assertEqual(first.json['receipt_id'],second.json['receipt_id']);self.assertTrue(second.json['duplicate'])
        checker=Mock(return_value=dict(status='matched',matched=True,matching_card_count=1))
        self.assertTrue(run_one(self.db,checker,Mock()));self.assertFalse(run_one(self.db,checker,Mock()))
        checker.assert_called_once()
        third=self.post();self.assertEqual(third.json['status'],'matched')

    def test_request_id_conflict_rejected(self):
        self.post();self.payload['data']['code']='999'
        self.assertEqual(self.post().status_code,409)

    def test_plaintext_missing_authorization_wrong_host_or_ip_rejected(self):
        self.assertEqual(self.client.post('/api/card-check',json=self.payload,headers=self.headers).status_code,400)
        for changes,status in (({'Authorization':''},401),({'Host':'wrong.test'},403),({'CF-Connecting-IP':'203.0.113.11'},403)):
            self.assertEqual(self.post(headers=self.headers|changes).status_code,status)
        with queue.connection(self.db) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM card_checks').fetchone()[0],0)

    def test_invalid_data_and_tampered_cipher_rejected(self):
        self.payload['data']['environment_ids']=[]
        self.assertEqual(self.post().status_code,400)
        self.assertEqual(self.client.post('/api/card-check',json={'data':'bad'},headers=self.headers).status_code,400)

    def test_get_result_is_authenticated_and_absent_receipt_is_404(self):
        response=self.post()
        self.assertEqual(self.client.get(response.json['result_url'],headers=self.headers|{'Authorization':''}).status_code,401)
        self.assertEqual(self.client.get('/api/card-check/00000000-0000-0000-0000-000000000000',headers=self.headers).status_code,404)

    def test_worker_distinguishes_no_match_and_review(self):
        for current in (dict(status='not_matched',matched=False),CardCheckReview('private page data')):
            with self.subTest(kind=type(current).__name__):
                self.payload['request_id']+='x';received=self.post()
                checker=Mock(side_effect=current) if isinstance(current,Exception) else Mock(return_value=current)
                run_one(self.db,checker,Mock())
                result=self.client.get(received.json['result_url'],headers=self.headers).json
                self.assertEqual(result['status'],'needs_review' if isinstance(current,Exception) else 'not_matched')
                self.assertNotIn('private page data',str(result))

    def test_multiple_environments_follow_order_and_stop_at_match(self):
        self.payload['data']['environment_ids']=['a','b','c'];received=self.post()
        checker=Mock(side_effect=[dict(status='not_matched',matched=False),dict(status='matched',matched=True,matching_card_count=2)])
        run_one(self.db,checker,Mock())
        self.assertEqual([call.args[0] for call in checker.call_args_list],['a','b'])
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'matched');self.assertEqual(saved['result']['environment_id'],'b')

    def test_busy_environment_defers_without_marking_not_matched(self):
        received=self.post();checker=Mock(side_effect=EnvironmentBusy('busy'))
        run_one(self.db,checker,Mock())
        self.assertEqual(queue.get_result(self.db,received.json['receipt_id'])['status'],'pending')
        self.assertIsNone(queue.claim(self.db))

    def test_menu_opened_result_is_saved_and_duplicate_never_reopens_it(self):
        received=self.post()
        def checker(environment,parameters,guard,before_menu_click,before_default_click=None,before_confirmation_click=None,before_done_click=None):
            before_menu_click()
            return dict(status='menu_opened',matched=True,matching_card_count=1,
                        menu_clicked=True,menu_click_attempted=True,menu_opened=True)
        action=Mock(side_effect=checker)
        run_one(self.db,action,Mock())
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'menu_opened');self.assertTrue(saved['result']['menu_opened'])
        self.assertTrue(self.post().json['duplicate'])
        self.assertFalse(run_one(self.db,action,Mock()));action.assert_called_once()

    def test_menu_uncertainty_stops_without_switching_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        checker=Mock(side_effect=CardMenuReview('menu unclear',True))
        run_one(self.db,checker,Mock());checker.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertTrue(saved['result']['matched']);self.assertTrue(saved['result']['menu_click_attempted'])

    def test_crash_after_menu_attempt_is_not_requeued(self):
        received=self.post();queue.claim(self.db)
        queue.mark_menu_attempt(self.db,received.json['receipt_id'])
        with self.assertRaises(RuntimeError):queue.mark_menu_attempt(self.db,received.json['receipt_id'])
        queue.recover_reads(self.db)
        self.assertEqual(queue.get_result(self.db,received.json['receipt_id'])['status'],'needs_review')
        self.assertIsNone(queue.claim(self.db))

    def test_unexpected_error_after_recording_click_never_switches_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def fail(environment,parameters,guard,before_menu_click,before_default_click=None,before_confirmation_click=None,before_done_click=None):
            before_menu_click()
            raise RuntimeError('private browser failure')
        checker=Mock(side_effect=fail)
        run_one(self.db,checker,Mock());checker.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review');self.assertTrue(saved['result']['menu_click_attempted'])
        self.assertNotIn('private browser failure',str(saved))

    def test_concurrent_enqueue_and_claim_are_atomic(self):
        parameters=self.parameters()
        with ThreadPoolExecutor(max_workers=4) as pool:
            received=list(pool.map(lambda _:queue.enqueue(self.db,'concurrent',parameters),range(8)))
        self.assertEqual(len({r['receipt_id'] for r in received}),1)
        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed=list(pool.map(lambda _:queue.claim(self.db),range(4)))
        self.assertEqual(sum(x is not None for x in claimed),1)

    def test_confirmation_ready_is_saved_and_duplicate_does_not_repeat_actions(self):
        received=self.post()
        def checker(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click=None,before_done_click=None):
            before_menu_click();before_default_click()
            return dict(status='default_confirmation_ready',matched=True,matching_card_count=1,
                        menu_click_attempted=True,menu_clicked=True,menu_opened=True,
                        default_click_attempted=True,default_menu_clicked=True,
                        confirmation_ready=True,default_confirmed=False,menu_id='transient-control')
        action=Mock(side_effect=checker)
        run_one(self.db,action,Mock())
        saved=self.client.get(received.json['result_url'],headers=self.headers).json
        self.assertEqual(saved['status'],'default_confirmation_ready')
        self.assertTrue(saved['result']['confirmation_ready'])
        self.assertFalse(saved['result']['default_confirmed'])
        self.assertNotIn('menu_id',saved['result'])
        with queue.connection(self.db) as db:
            row=db.execute('SELECT menu_attempted,default_attempted FROM card_checks').fetchone()
        self.assertEqual(tuple(row),(1,1))
        self.assertTrue(self.post().json['duplicate'])
        self.assertFalse(run_one(self.db,action,Mock()));action.assert_called_once()

    def test_default_attempt_requires_menu_record_and_cannot_repeat(self):
        received=self.post();queue.claim(self.db);receipt=received.json['receipt_id']
        with self.assertRaises(RuntimeError):queue.mark_default_attempt(self.db,receipt)
        queue.mark_menu_attempt(self.db,receipt);queue.mark_default_attempt(self.db,receipt)
        with self.assertRaises(RuntimeError):queue.mark_default_attempt(self.db,receipt)

    def test_restart_after_default_attempt_requires_review_without_requeue(self):
        received=self.post();queue.claim(self.db);receipt=received.json['receipt_id']
        queue.mark_menu_attempt(self.db,receipt);queue.mark_default_attempt(self.db,receipt)
        queue.recover_reads(self.db)
        saved=queue.get_result(self.db,receipt)
        self.assertEqual(saved['status'],'needs_review')
        self.assertEqual(saved['result']['reason'],'default_menu_step_interrupted')
        self.assertTrue(saved['result']['default_click_attempted'])
        self.assertFalse(saved['result']['default_confirmed'])
        queue.recover_reads(self.db)
        self.assertEqual(queue.get_result(self.db,receipt),saved)
        self.assertIsNone(queue.claim(self.db))

    def test_default_error_after_recording_attempt_never_switches_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def fail(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click=None,before_done_click=None):
            before_menu_click();before_default_click()
            raise RuntimeError('private browser failure')
        checker=Mock(side_effect=fail)
        run_one(self.db,checker,Mock());checker.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertTrue(saved['result']['default_click_attempted'])
        self.assertEqual(saved['result']['reason'],'default_menu_unconfirmed')
        self.assertNotIn('private browser failure',str(saved))

    def test_default_review_flags_stop_without_switching_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        checker=Mock(side_effect=CardMenuReview('private page data',True,True))
        run_one(self.db,checker,Mock());checker.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertTrue(saved['result']['default_click_attempted'])
        self.assertFalse(saved['result']['confirmation_ready'])
        self.assertFalse(saved['result']['default_confirmed'])
        self.assertNotIn('private page data',str(saved))

    def test_confirmation_status_cannot_claim_final_default_success(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def invalid(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click=None,before_done_click=None):
            before_menu_click();before_default_click()
            return dict(status='default_confirmation_ready',matched=True,
                        confirmation_ready=True,default_confirmed=True)
        checker=Mock(side_effect=invalid)
        run_one(self.db,checker,Mock());checker.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertFalse(saved['result']['default_confirmed'])

    def test_single_consumer_lock_and_recovery(self):
        received=self.post();queue.claim(self.db)
        with queue.consumer_lock(self.db):
            with self.assertRaises(RuntimeError):
                with queue.consumer_lock(self.db):pass
            queue.recover_reads(self.db)
            self.assertEqual(queue.get_result(self.db,received.json['receipt_id'])['status'],'pending')
        with queue.consumer_lock(self.db):pass

    def test_submitted_confirmation_result_is_saved_without_final_success(self):
        received=self.post()
        def checker(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click=None):
            before_menu_click();before_default_click();before_confirmation_click()
            return dict(status='default_success_ready',matched=True,
                        confirmation_click_attempted=True,confirmation_clicked=True,
                        default_success_ready=True,done_clicked=False,default_confirmed=False)
        action=Mock(side_effect=checker)
        run_one(self.db,action,Mock())
        saved=self.client.get(received.json['result_url'],headers=self.headers).json
        self.assertEqual(saved['status'],'default_success_ready')
        self.assertTrue(saved['result']['confirmation_clicked'])
        self.assertTrue(saved['result']['default_success_ready'])
        self.assertFalse(saved['result']['done_clicked']);self.assertFalse(saved['result']['default_confirmed'])
        with queue.connection(self.db) as db:
            row=db.execute('SELECT menu_attempted,default_attempted,confirmation_attempted FROM card_checks').fetchone()
        self.assertEqual(tuple(row),(1,1,1))
        self.assertTrue(self.post().json['duplicate']);self.assertFalse(run_one(self.db,action,Mock()))
        queue.recover_reads(self.db)
        self.assertEqual(queue.get_result(self.db,received.json['receipt_id'])['status'],'default_success_ready')
        action.assert_called_once()

    def test_confirmation_attempt_requires_both_prior_steps_and_cannot_repeat(self):
        received=self.post();queue.claim(self.db);receipt=received.json['receipt_id']
        with self.assertRaises(RuntimeError):queue.mark_confirmation_attempt(self.db,receipt)
        queue.mark_menu_attempt(self.db,receipt)
        with self.assertRaises(RuntimeError):queue.mark_confirmation_attempt(self.db,receipt)
        queue.mark_default_attempt(self.db,receipt);queue.mark_confirmation_attempt(self.db,receipt)
        with self.assertRaises(RuntimeError):queue.mark_confirmation_attempt(self.db,receipt)

    def test_confirmation_restart_is_review_and_never_requeued(self):
        received=self.post();queue.claim(self.db);receipt=received.json['receipt_id']
        queue.mark_menu_attempt(self.db,receipt);queue.mark_default_attempt(self.db,receipt)
        queue.mark_confirmation_attempt(self.db,receipt);queue.recover_reads(self.db)
        saved=queue.get_result(self.db,receipt)
        self.assertEqual(saved['status'],'needs_review')
        self.assertEqual(saved['result']['reason'],'default_confirmation_step_interrupted')
        self.assertTrue(saved['result']['confirmation_click_attempted'])
        self.assertFalse(saved['result']['default_confirmed'])
        queue.recover_reads(self.db);self.assertEqual(queue.get_result(self.db,receipt),saved)
        self.assertIsNone(queue.claim(self.db))

    def test_generic_error_after_confirmation_attempt_never_switches_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def fail(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click=None):
            before_menu_click();before_default_click();before_confirmation_click()
            raise RuntimeError('private submit error')
        action=Mock(side_effect=fail)
        run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertEqual(saved['result']['reason'],'default_confirmation_unconfirmed')
        self.assertTrue(saved['result']['confirmation_click_attempted'])
        self.assertNotIn('private submit error',str(saved))

    def test_confirmation_review_flags_never_switch_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        action=Mock(side_effect=CardMenuReview('private page content',True,True,True))
        run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertTrue(saved['result']['confirmation_click_attempted'])
        self.assertFalse(saved['result']['default_confirmed'])
        self.assertNotIn('private page content',str(saved))

    def test_inconsistent_success_stage_cannot_be_saved_as_success(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def invalid(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click=None):
            before_menu_click();before_default_click();before_confirmation_click()
            return dict(status='default_success_ready',matched=True,confirmation_clicked=True,
                        default_success_ready=True,done_clicked=True,default_confirmed=True)
        action=Mock(side_effect=invalid)
        run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review');self.assertFalse(saved['result']['default_confirmed'])

    def test_migration_preserves_completed_tasks_without_running_actions(self):
        legacy=self.root/'legacy.sqlite3'
        with closing(sqlite3.connect(legacy)) as db:
            db.execute('''CREATE TABLE card_checks(receipt_id TEXT PRIMARY KEY,request_id TEXT UNIQUE,
                parameters TEXT,status TEXT,result TEXT,created_at REAL,updated_at REAL,
                available_at REAL DEFAULT 0,menu_attempted INTEGER DEFAULT 0,default_attempted INTEGER DEFAULT 0)''')
            db.execute('INSERT INTO card_checks(receipt_id,request_id,parameters,status,result,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                       ('old','old-request','{}','default_confirmation_ready','{"matched":true}',1,1))
            db.commit()
        queue.initialize(legacy);queue.initialize(legacy);queue.recover_reads(legacy)
        self.assertEqual(queue.get_result(legacy,'old')['status'],'default_confirmation_ready')
        self.assertIsNone(queue.claim(legacy))
        with queue.connection(legacy) as db:
            self.assertEqual(db.execute('SELECT confirmation_attempted FROM card_checks').fetchone()[0],0)

    def test_real_approval_database_cannot_be_used_as_check_queue(self):
        with self.assertRaises(ValueError):queue.initialize(queue.APPROVAL_DB)

    def test_final_verified_result_is_saved_and_never_reexecuted_on_duplicate_or_restart(self):
        received=self.post()
        def checker(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
            before_menu_click();before_default_click();before_confirmation_click();before_done_click()
            return dict(status='default_verified',matched=True,done_clicked=True,success_closed=True,
                        default_confirmed=True,target_is_default=True,matching_card_count=1,
                        default_count=1,other_default_count=0)
        action=Mock(side_effect=checker);run_one(self.db,action,Mock())
        saved=self.client.get(received.json['result_url'],headers=self.headers).json
        self.assertEqual(saved['status'],'default_verified');self.assertTrue(saved['result']['default_confirmed'])
        self.assertTrue(saved['result']['target_is_default']);self.assertEqual(saved['result']['default_count'],1)
        self.assertEqual(saved['result']['other_default_count'],0)
        self.assertTrue(self.post().json['duplicate']);queue.recover_reads(self.db)
        self.assertFalse(run_one(self.db,action,Mock()));action.assert_called_once()
        self.assertEqual(queue.get_result(self.db,received.json['receipt_id'])['status'],'default_verified')

    def test_final_default_review_preserves_done_closed_and_never_switches_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def fail(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
            before_menu_click();before_default_click();before_confirmation_click();before_done_click()
            raise CardDefaultReview('private page data')
        action=Mock(side_effect=fail);run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review');self.assertTrue(saved['result']['done_clicked'])
        self.assertTrue(saved['result']['success_closed']);self.assertFalse(saved['result']['default_confirmed'])
        self.assertEqual(saved['result']['reason'],'default_state_unconfirmed')
        self.assertNotIn('private page data',str(saved));self.assertIsNone(queue.claim(self.db))

    def test_inconsistent_final_marker_counts_cannot_report_verified(self):
        for fields in ({'default_count':2},{'other_default_count':1},{'target_is_default':False},
                       {'matching_card_count':2},{'default_confirmed':False}):
            with self.subTest(fields=fields):
                self.payload['request_id']+='x';self.payload['data']['environment_ids']=['a','b'];received=self.post()
                def invalid(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
                    before_menu_click();before_default_click();before_confirmation_click();before_done_click()
                    return dict(status='default_verified',matched=True,done_clicked=True,success_closed=True,
                                default_confirmed=True,target_is_default=True,matching_card_count=1,
                                default_count=1,other_default_count=0)|fields
                action=Mock(side_effect=invalid);run_one(self.db,action,Mock());action.assert_called_once()
                saved=queue.get_result(self.db,received.json['receipt_id'])
                self.assertEqual(saved['status'],'needs_review');self.assertFalse(saved['result']['default_confirmed'])
                self.assertEqual(saved['result']['reason'],'default_state_unconfirmed')

    def test_final_verified_claim_requires_done_closed(self):
        received=self.post()
        def invalid(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
            before_menu_click();before_default_click();before_confirmation_click();before_done_click()
            return dict(status='default_verified',matched=True,done_clicked=True,success_closed=False,
                        default_confirmed=True,target_is_default=True,matching_card_count=1,
                        default_count=1,other_default_count=0)
        run_one(self.db,Mock(side_effect=invalid),Mock())
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review');self.assertFalse(saved['result']['success_closed'])
        self.assertFalse(saved['result']['default_confirmed'])

    def test_done_closed_result_is_saved_deduped_without_final_default_claim(self):
        received=self.post()
        def checker(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
            before_menu_click();before_default_click();before_confirmation_click();before_done_click()
            return dict(status='default_done_closed',matched=True,done_click_attempted=True,
                        done_clicked=True,success_closed=True,default_confirmed=False)
        action=Mock(side_effect=checker)
        run_one(self.db,action,Mock())
        saved=self.client.get(received.json['result_url'],headers=self.headers).json
        self.assertEqual(saved['status'],'default_done_closed')
        self.assertTrue(saved['result']['done_clicked']);self.assertTrue(saved['result']['success_closed'])
        self.assertFalse(saved['result']['default_confirmed'])
        with queue.connection(self.db) as db:
            row=db.execute('SELECT menu_attempted,default_attempted,confirmation_attempted,done_attempted FROM card_checks').fetchone()
        self.assertEqual(tuple(row),(1,1,1,1))
        self.assertTrue(self.post().json['duplicate']);self.assertFalse(run_one(self.db,action,Mock()))
        queue.recover_reads(self.db)
        self.assertEqual(queue.get_result(self.db,received.json['receipt_id'])['status'],'default_done_closed')
        action.assert_called_once()

    def test_done_attempt_requires_prior_confirmation_and_cannot_repeat(self):
        received=self.post();queue.claim(self.db);receipt=received.json['receipt_id']
        with self.assertRaises(RuntimeError):queue.mark_done_attempt(self.db,receipt)
        queue.mark_menu_attempt(self.db,receipt);queue.mark_default_attempt(self.db,receipt)
        with self.assertRaises(RuntimeError):queue.mark_done_attempt(self.db,receipt)
        queue.mark_confirmation_attempt(self.db,receipt);queue.mark_done_attempt(self.db,receipt)
        with self.assertRaises(RuntimeError):queue.mark_done_attempt(self.db,receipt)

    def test_done_restart_requires_review_without_requeue(self):
        received=self.post();queue.claim(self.db);receipt=received.json['receipt_id']
        queue.mark_menu_attempt(self.db,receipt);queue.mark_default_attempt(self.db,receipt)
        queue.mark_confirmation_attempt(self.db,receipt);queue.mark_done_attempt(self.db,receipt)
        queue.recover_reads(self.db);saved=queue.get_result(self.db,receipt)
        self.assertEqual(saved['status'],'needs_review')
        self.assertEqual(saved['result']['reason'],'default_done_step_interrupted')
        self.assertTrue(saved['result']['done_click_attempted'])
        self.assertFalse(saved['result']['success_closed']);self.assertFalse(saved['result']['default_confirmed'])
        queue.recover_reads(self.db);self.assertEqual(queue.get_result(self.db,receipt),saved)
        self.assertIsNone(queue.claim(self.db))

    def test_generic_error_after_done_attempt_never_switches_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def fail(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
            before_menu_click();before_default_click();before_confirmation_click();before_done_click()
            raise RuntimeError('private done failure')
        action=Mock(side_effect=fail);run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review')
        self.assertEqual(saved['result']['reason'],'default_done_unconfirmed')
        self.assertTrue(saved['result']['done_click_attempted'])
        self.assertNotIn('private done failure',str(saved))

    def test_done_review_flags_stop_without_switching_environment(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        action=Mock(side_effect=CardMenuReview('private page failure',True,True,True,True))
        run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review');self.assertTrue(saved['result']['done_click_attempted'])
        self.assertFalse(saved['result']['success_closed']);self.assertNotIn('private page failure',str(saved))

    def test_unconfirmed_close_cannot_be_saved_as_done_closed(self):
        self.payload['data']['environment_ids']=['a','b'];received=self.post()
        def invalid(environment,parameters,guard,before_menu_click,before_default_click,before_confirmation_click,before_done_click):
            before_menu_click();before_default_click();before_confirmation_click();before_done_click()
            return dict(status='default_done_closed',matched=True,done_clicked=True,
                        success_closed=False,default_confirmed=True)
        action=Mock(side_effect=invalid);run_one(self.db,action,Mock());action.assert_called_once()
        saved=queue.get_result(self.db,received.json['receipt_id'])
        self.assertEqual(saved['status'],'needs_review');self.assertFalse(saved['result']['default_confirmed'])

    def test_done_column_migration_keeps_previous_success_stage_untouched(self):
        received=self.post();receipt=received.json['receipt_id']
        with queue.connection(self.db) as db:
            db.execute('ALTER TABLE card_checks DROP COLUMN done_attempted')
            db.execute("UPDATE card_checks SET status='default_success_ready' WHERE receipt_id=?",(receipt,))
        queue.initialize(self.db);queue.initialize(self.db);queue.recover_reads(self.db)
        self.assertEqual(queue.get_result(self.db,receipt)['status'],'default_success_ready')
        self.assertIsNone(queue.claim(self.db))
        with queue.connection(self.db) as db:
            self.assertEqual(db.execute('SELECT done_attempted FROM card_checks').fetchone()[0],0)

    def test_approval_guard_is_read_only_and_checks_array_or_legacy_environment(self):
        path=self.root/'approval.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE approval_tasks(status TEXT,payload TEXT)')
            db.execute('INSERT INTO approval_tasks VALUES (?,?)',('processing',json.dumps({'environment_ids':['busy']})))
            db.execute('INSERT INTO approval_tasks VALUES (?,?)',('pending',json.dumps({'environment_id':'legacy'})))
            db.execute('INSERT INTO approval_tasks VALUES (?,?)',('needs_review',json.dumps({'environment_ids':['old']})))
            db.commit()
        before=path.read_bytes();guard_environment('old',path)
        for environment in ('busy','legacy'):
            with self.assertRaises(EnvironmentBusy):guard_environment(environment,path)
        self.assertEqual(path.read_bytes(),before)
        with self.assertRaises(CardCheckReview):guard_environment('a',self.root/'missing.sqlite3')


if __name__=='__main__':unittest.main()
