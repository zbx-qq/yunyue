from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from account_creation import batch, recovery
from account_creation.workflow import Workflow
from account_creation.workflow_state import WorkflowState, STEPS
from task_queue.account_cluster import Coordinator, create_app
from task_queue.account_cluster_store import ClusterStore, ClusterError
from task_queue.account_pipeline import Pipeline
from task_queue.pipeline_cleanup import cleanup_requested
from task_queue.pipeline_ad_node import AdPipelineNode
from account_creation.ad_account_id import AdAccountResult,save_result
from account_creation.pipeline_proof import read_proof
from tests.test_account_cluster import Cipher, account


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory=TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.now=10000.
        self.store=ClusterStore(Path(self.directory.name)/'db.sqlite3',cipher=Cipher(),clock=lambda:self.now)
        self.store.configure(10,12,enabled=True)
        self.entries=[(n,account(n)) for n in range(10,13)]
        self.store.ingest(self.entries);self.store.heartbeat('node78',{})
        self.tasks=self.store.claim('node78','a'*32,{a.task_id for _,a in self.entries})
        for task in self.tasks:
            self.store.result('node78',task['task_id'],{'outcome':'failed','environment':'env-'+str(task['row']),
                'serial':str(task['row']),'reason':'original-failure',
                'recovery':{'mode':'resume','window_closed':True}})
        self.coordinator=Coordinator({'google':{}},store=self.store);self.pipeline=self.coordinator.pipeline
        with self.store.tx() as db:
            db.execute("UPDATE pipeline_settings SET value='60' WHERE key='fallback_rate'")

    def seed(self,index=0,*,personal=True,registered=True,page=None,ad_id='',closed=True):
        task=self.tasks[index];email=task['config']['remark'];name=task['config']['full_name']
        proof={'registered':registered,'personal_complete':personal,'source_closed':closed,
            'personal_completed_on':'2026-10-26' if personal else None,
            'page':page or {'steps':{},'restriction':None,'page_id':None},'ad_account_id':ad_id,
            'identity':hashlib.sha256((email+'\0'+'\0'.join(name.split())).encode()).hexdigest()}
        row={**task,'id':task['task_id'],'environment':'env-'+str(task['row']),'owner':'node78','serial':str(task['row'])}
        self.pipeline.register(row,{'email':email,'name':name},proof)
        return task['task_id']

    def start(self,kind):
        self.pipeline.control('start',kind)

    def report(self,claimed,kind,*,closed=True,outcome=None):
        data={'job_id':claimed['job']['job_id'],'environment':claimed['job']['environment'],
            'lease_id':claimed['lease_id'],'outcome':outcome or ('verified' if kind=='ad' else 'completed'),
            'window_closed':closed}
        if kind=='ad':data['account_id']='12345678901234567890'
        else:data.update(page_id='99999999',completed_on='2026-10-26')
        self.pipeline.result(kind,'node201' if kind=='ad' else 'node13',data)
        return data

    def test_registered_but_personal_failed_only_ad_is_eligible(self):
        parent=self.seed(personal=False);self.start('ad');self.start('page')
        self.assertIsNone(self.pipeline.claim('page','node13'))
        self.assertEqual(self.pipeline.claim('ad','node201')['job']['parent_id'],parent)

    def test_scope_bounds_claims_and_preview_without_changing_other_queues(self):
        self.seed(1);first=self.seed(0);self.seed(2)
        self.pipeline.control('scope','ad',start=10,end=10)
        self.start('ad');self.start('page')
        self.assertEqual(self.pipeline.claim('ad','node201')['job']['parent_id'],first)
        self.assertEqual(self.pipeline.claim('page','node13')['job']['parent_id'],self.tasks[1]['task_id'])
        snapshot=self.pipeline.snapshot(kind='ad')
        self.assertEqual([j['row_number'] for j in snapshot['jobs']],[10])
        self.assertEqual(sum(snapshot['counts']['ad'].values()),1)
        self.assertEqual(self.store.settings()['start_row'],10)
        self.assertEqual(self.store.settings()['end_row'],12)

    def test_coordinator_checks_only_in_scope_original_environment(self):
        self.seed(0);target=self.seed(1);self.seed(2)
        self.pipeline.control('scope','ad',start=11,end=11);self.start('ad')
        self.coordinator.original_node_call=Mock(return_value={'closed':True})
        claimed=self.coordinator.claim_followup('ad','node201')
        self.assertEqual(claimed['job']['parent_id'],target)
        self.assertEqual(self.coordinator.original_node_call.call_args.args[2]['environment'],'env-11')

    def test_scope_validation_and_inflight_change_protection(self):
        for start,end in [(None,12),(10,None),(True,12),(1,12),(12,10),(10,1000001)]:
            with self.subTest(start=start,end=end),self.assertRaises(ClusterError):
                self.pipeline.control('scope','ad',start=start,end=end)
        self.seed();self.start('ad');claimed=self.pipeline.claim('ad','node201')
        self.pipeline.pause()
        with self.assertRaises(ClusterError):self.pipeline.control('scope','ad',start=10,end=11)
        self.report(claimed,'ad');self.pipeline.control('scope','ad',start=10,end=11)
        self.pipeline.control('scope','ad',start=None,end=None)
        self.assertIsNone(self.pipeline.snapshot()['settings']['ad_start_row'])

    def test_history_preparation_respects_scope_without_starting_any_queue(self):
        self.pipeline.control('scope','ad',start=11,end=11)
        sheet=Mock();sheet.source='fixture/Sheet1'
        sheet.read_rows.return_value=[{'email':t['config']['remark'],'name':'Example Person'} for t in self.tasks]
        self.coordinator.original_node_call=Mock(return_value={'results':[]})
        with patch('task_queue.account_cluster.SheetClient',return_value=sheet):
            result=self.coordinator.prepare_followups('ad')
        self.assertEqual(result['outside_scope'],2)
        items=self.coordinator.original_node_call.call_args.args[2]['items']
        self.assertEqual([i['id'] for i in items],[self.tasks[1]['task_id']])
        self.assertFalse(self.pipeline.snapshot()['settings']['ad_enabled'])

    def test_scope_uses_fresh_sheet_row_and_preserves_original_business_row(self):
        parent=self.seed();self.pipeline.control('scope','ad',start=62,end=62)
        with self.store.tx() as db:
            row=dict(db.execute('SELECT * FROM pipeline_accounts WHERE task_id=?',(parent,)).fetchone())
            proof=json.loads(row['facts'])
        task=self.tasks[0]
        self.pipeline.register({**task,'id':parent,'environment':'env-10','owner':'node78','serial':'10'},
            {'email':task['config']['remark'],'name':'Example Person','rowNumber':62},proof)
        self.start('ad');claimed=self.pipeline.claim('ad','node201')
        self.assertEqual(claimed['job']['parent_id'],parent)
        self.assertEqual(self.pipeline.snapshot(kind='ad')['jobs'][0]['row_number'],62)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT row_number FROM tasks WHERE id=?',(parent,)).fetchone()[0],10)

    def test_closed_original_account_can_probe_login_without_old_registration_flag(self):
        self.seed(registered=False,personal=False);self.start('ad')
        task=self.pipeline.claim('ad','node201')
        self.assertFalse(task['job']['registered']);self.assertTrue(task['job']['allow_login_probe'])
        self.report(task,'ad',outcome='unavailable')
        self.seed(1,closed=False)
        self.assertIsNone(self.pipeline.claim('ad','node201'))

    def test_refresh_eligibility_preserves_original_personal_state(self):
        parent=self.seed(registered=False,personal=False)
        with self.store.tx() as db:
            db.execute("UPDATE pipeline_jobs SET state='blocked' WHERE parent_id=? AND kind='ad'",(parent,))
        self.assertEqual(self.pipeline.refresh_ad_eligibility(),1)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?',(parent,)).fetchone()[0],'failed')
            self.assertEqual(db.execute('SELECT registered FROM pipeline_accounts WHERE task_id=?',(parent,)).fetchone()[0],0)

    def test_real_sheet_row_is_updated_even_when_original_proof_refresh_fails(self):
        parent=self.seed();self.pipeline.control('scope','ad',start=62,end=62)
        with self.store.tx() as db:
            db.execute('UPDATE tasks SET row_number=1 WHERE id=?',(parent,))
            db.execute('UPDATE pipeline_accounts SET sheet_row=NULL WHERE task_id=?',(parent,))
        sheet=Mock();sheet.source='fixture/Sheet1';sheet.read_rows.return_value=[{
            'email':self.tasks[0]['config']['remark'],'name':'Example Person','rowNumber':62}]
        self.coordinator.original_node_call=Mock(side_effect=RuntimeError('fixture'))
        with patch('task_queue.account_cluster.SheetClient',return_value=sheet):
            result=self.coordinator.prepare_followups('ad')
        self.assertEqual(result['row_updates'],1)
        self.start('ad');self.assertEqual(self.pipeline.claim('ad','node201')['job']['parent_id'],parent)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT row_number FROM tasks WHERE id=?',(parent,)).fetchone()[0],1)

    def test_stale_closed_flag_requires_live_original_node_confirmation(self):
        parent=self.seed(closed=False)
        self.coordinator.original_node_call=Mock(return_value={'closed':False})
        self.assertEqual(self.coordinator.refresh_ad_closures()['confirmed_closed'],0)
        self.coordinator.original_node_call.return_value={'closed':True}
        self.assertEqual(self.coordinator.refresh_ad_closures()['confirmed_closed'],1)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT source_closed FROM pipeline_accounts WHERE task_id=?',(parent,)).fetchone()[0],1)

    def test_invalid_row_mapping_is_atomic_and_does_not_demote_known_ids(self):
        first=self.seed(ad_id='1234567890');second=self.seed(1)
        with self.assertRaises(ClusterError):self.pipeline.sync_sheet_rows({first:62,second:62})
        self.pipeline.sync_sheet_rows({first:62,second:63})
        self.pipeline.control('retry','ad',['ad-'+first])
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM pipeline_jobs WHERE parent_id=? AND kind=?',(first,'ad')).fetchone()[0],'delivery')
            self.assertEqual(db.execute('SELECT row_number FROM tasks WHERE id=?',(first,)).fetchone()[0],10)

    def test_deployment_and_prepare_do_not_start_any_queue(self):
        self.seed()
        for kind,worker in [('page','node13'),('ad','node201')]:
            self.assertIsNone(self.pipeline.claim(kind,worker))

    def test_two_queues_cannot_claim_same_environment_concurrently(self):
        self.seed();self.start('page');self.start('ad')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda args:self.pipeline.claim(*args),[('page','node13'),('ad','node201')]))
        self.assertEqual(sum(result is not None for result in results),1)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_environment_locks').fetchone()[0],1)

    def test_main_retry_cannot_open_environment_held_by_ad_queue(self):
        parent=self.seed(personal=False);self.start('ad');self.pipeline.claim('ad','node201')
        self.store.retry(parent);self.store.heartbeat('node78',{})
        self.assertEqual(self.store.claim('node78','b'*32,{parent}),[])

    def test_completed_personal_failure_routes_to_followups_without_replaying_registration(self):
        parent=self.seed();result=self.store.retry(parent)
        self.assertEqual(result['queued'],0);self.assertEqual(result['routed'],1)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?',(parent,)).fetchone()[0],'failed')

    def test_lost_claim_response_replays_same_lease_without_spending_second_quota(self):
        self.seed();self.start('ad')
        first=self.pipeline.claim('ad','node201')
        self.assertEqual(first,self.pipeline.claim('ad','node201'))
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_claims').fetchone()[0],1)

    def test_offline_node_never_auto_releases_lease(self):
        parent=self.seed();self.start('ad');self.start('page');self.pipeline.claim('ad','node201')
        self.now+=10**7
        self.assertIsNone(self.pipeline.claim('page','node13',eligible={parent}))

    def test_three_ad_slots_are_distinct_replayable_and_refill_independently(self):
        for index in range(3):self.seed(index)
        self.start('ad')
        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks=list(pool.map(lambda slot:self.pipeline.claim('ad','node201',slot=slot),range(3)))
        self.assertEqual(len({task['job']['environment'] for task in tasks}),3)
        for slot,task in enumerate(tasks):
            self.assertEqual(task['slot'],slot)
            self.assertEqual(self.pipeline.claim('ad','node201',slot=slot),task)
        self.report(tasks[1],'ad',closed=False)
        self.assertIsNone(self.pipeline.claim('ad','node201',slot=1))
        self.assertEqual(self.pipeline.claim('ad','node201',slot=0),tasks[0])
        with self.assertRaises(ClusterError):self.pipeline.claim('ad','node201',slot=3)
        with self.assertRaises(ClusterError):self.pipeline.claim('page','node13',slot=1)
        with self.assertRaises(ClusterError):self.coordinator.claim_followup('ad','node201',slot=True)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_environment_locks').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_claims').fetchone()[0],3)
        # Release slot 0 and explicitly queue its completed source again as a new fixture task state.
        self.report(tasks[0],'ad',outcome='unavailable')
        self.pipeline.control('retry','ad',[tasks[0]['job']['job_id']])
        replacement=self.pipeline.claim('ad','node201',slot=0)
        self.assertEqual(replacement['job']['environment'],tasks[0]['job']['environment'])
        self.assertNotEqual(replacement['lease_id'],tasks[0]['lease_id'])
        self.assertEqual(self.pipeline.claim('ad','node201',slot=2),tasks[2])

    def test_pause_stops_new_claims_but_current_lease_remains_valid(self):
        self.seed();self.start('page');claimed=self.pipeline.claim('page','node13')
        self.pipeline.pause()
        request={'job_id':claimed['job']['job_id'],'environment':claimed['job']['environment'],'lease_id':claimed['lease_id']}
        self.assertTrue(self.pipeline.lease('page','node13',request)['owned'])
        self.pipeline.control('stop_all')
        self.assertFalse(self.pipeline.lease('page','node13',request)['owned'])

    def test_page_paced_claims_and_hourly_quota_follow_actual_rate(self):
        self.seed();self.seed(1);self.start('page')
        first=self.pipeline.claim('page','node13');self.report(first,'page')
        self.assertIsNone(self.pipeline.claim('page','node13'))
        self.now+=60
        self.assertIsNotNone(self.pipeline.claim('page','node13'))

    def test_ad_continues_without_production_baseline_spacing_or_hourly_quota(self):
        parents=[self.seed(i) for i in range(3)];self.start('ad')
        with self.store.tx() as db:
            db.execute("UPDATE pipeline_settings SET value='0' WHERE key='fallback_rate'")
            db.execute("UPDATE pipeline_settings SET value='1' WHERE key='rate_ceiling'")
        first=self.pipeline.claim('ad','node201')
        self.assertEqual(first['job']['parent_id'],parents[0])
        self.assertEqual(self.pipeline.claim('ad','node201'),first)
        self.report(first,'ad',outcome='unavailable')
        with self.store.tx() as db:
            db.execute("UPDATE pipeline_settings SET value='60' WHERE key='fallback_rate'")
        for parent in parents[1:]:
            task=self.pipeline.claim('ad','node201')
            self.assertEqual(task['job']['parent_id'],parent)
            self.report(task,'ad')
        self.assertIsNone(self.pipeline.snapshot(kind='ad')['rate_per_hour'])
        self.assertFalse(self.pipeline.snapshot(kind='ad')['rate_limited'])
        self.assertEqual(self.pipeline.snapshot(kind='page')['rate_per_hour'],1)
        self.assertTrue(self.pipeline.snapshot(kind='page')['rate_limited'])

    def test_verified_id_survives_close_and_writeback_failure_and_is_not_requeued(self):
        parent=self.seed();self.start('ad')
        data=self.report(self.pipeline.claim('ad','node201'),'ad',closed=False)
        sheet=Mock();sheet.write_failed_ad_account_id.side_effect=[RuntimeError('fixture'),None]
        self.pipeline.deliver(sheet)
        with self.store.tx() as db:
            job=db.execute('SELECT * FROM pipeline_jobs WHERE id=?',(data['job_id'],)).fetchone()
            self.assertEqual(job['state'],'delivery')
            self.assertEqual(self.store.cipher.open(job['result'],job['id'])['account_id'],data['account_id'])
            self.assertTrue(self.pipeline.blocked(parent,db))
        self.now+=31;self.pipeline.deliver(sheet)
        self.pipeline.control('retry','ad',[data['job_id']])
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM pipeline_jobs WHERE id=?',(data['job_id'],)).fetchone()[0],'completed')
            self.assertEqual(db.execute('SELECT account_id FROM ad_account_results WHERE task_id=?',(parent,)).fetchone()[0],data['account_id'])
        self.assertIsNone(self.pipeline.claim('ad','node201'))

    def test_last_active_hour_is_used_for_history_without_inventing_new_output(self):
        with self.store.tx() as db:
            db.execute("UPDATE pipeline_settings SET value='0' WHERE key='fallback_rate'")
        self.store.event('personal_completed',row=10,task_id='one')
        self.store.event('personal_completed',row=10,task_id='one')
        self.now+=10**6
        with self.store.tx() as db:
            self.assertEqual(self.pipeline.rate(db),1)

    def test_changed_name_or_ambiguous_submit_requires_explicit_preparation(self):
        refusal={'steps':{'submit':'attempting'},'restriction':'already_managed_page_name','page_id':None}
        parent=self.seed(page=refusal)
        with self.assertRaises(Exception):self.pipeline.prepare_page(parent)
        self.pipeline.prepare_page(parent,page_name='Different Page')
        self.start('page');self.assertEqual(self.pipeline.claim('page','node13')['job']['page_name'],'Different Page')

    def test_unknown_submit_never_queues_new_creation(self):
        parent=self.seed(page={'steps':{'submit':'attempting'},'restriction':None,'page_id':None})
        with self.assertRaises(ClusterError):self.pipeline.prepare_page(parent)

    def test_fresh_page_requires_target_live_sync_proof(self):
        self.seed();self.start('page');claimed=self.pipeline.claim('page','node13')
        self.assertFalse(claimed['job']['sync_confirmed'])
        self.assertEqual(claimed['job']['source_refusal'],'not_attempted')

    def test_rejected_page_new_attempt_gets_new_bound_checkpoint_and_keeps_old_result(self):
        parent=self.seed();self.start('page');first=self.pipeline.claim('page','node13')
        result={'job_id':first['job']['job_id'],'environment':first['job']['environment'],
            'lease_id':first['lease_id'],'outcome':'unavailable','restriction':'already_managed_page_name',
            'window_closed':True,'page_id':None,'completed_on':'2026-10-26'}
        self.pipeline.result('page','node13',result)
        self.pipeline.deliver(Mock())
        self.pipeline.control('retry','page',[first['job']['job_id']])
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM pipeline_jobs WHERE id=?',(first['job']['job_id'],)).fetchone()[0],'unavailable')
        self.pipeline.prepare_page(parent,page_name='Different Page')
        self.now+=60;second=self.pipeline.claim('page','node13')
        self.assertNotEqual(first['job']['job_id'],second['job']['job_id'])
        self.assertEqual(second['job']['source_refusal'],'already_managed_page_name')
        self.assertTrue(self.pipeline.lease('page','node13',{'job_id':second['job']['job_id'],
            'environment':second['job']['environment'],'lease_id':second['lease_id']})['owned'])
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_job_history').fetchone()[0],1)

    def test_successful_id_is_shared_with_main_retry_and_preserves_failure(self):
        parent=self.seed(personal=False);self.start('ad');claimed=self.pipeline.claim('ad','node201')
        data=self.report(claimed,'ad')
        self.assertEqual(self.pipeline.result('ad','node201',data),{'accepted':True})
        self.store.retry(parent);self.store.heartbeat('node78',{})
        task=self.store.claim('node78','b'*32,{parent})[0]
        self.assertEqual(task['known_ad_account_id'],data['account_id'])

    def test_mismatched_lease_or_environment_cannot_report(self):
        self.seed();self.start('ad');claimed=self.pipeline.claim('ad','node201')
        data={'job_id':claimed['job']['job_id'],'environment':'wrong','lease_id':claimed['lease_id'],
              'outcome':'verified','account_id':'1234567','window_closed':True}
        with self.assertRaises(ClusterError):self.pipeline.result('ad','node201',data)

    def test_closed_false_keeps_lock_until_explicit_close_retry(self):
        self.seed();self.start('ad');claimed=self.pipeline.claim('ad','node201');data=self.report(claimed,'ad',closed=False)
        self.assertEqual(self.pipeline.cleanup('ad','node201',{})['tasks'],[])
        self.pipeline.control('close','ad',[data['job_id']])
        cleanup=self.pipeline.cleanup('ad','node201',{})['tasks'][0]
        self.pipeline.cleanup('ad','node201',{**cleanup,'window_closed':True},closed=True)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_environment_locks').fetchone()[0],0)

    def test_writeback_failure_retries_only_id_and_does_not_promote_original_task(self):
        parent=self.seed();self.start('ad');self.report(self.pipeline.claim('ad','node201'),'ad')
        sheet=Mock();sheet.write_failed_ad_account_id.side_effect=[RuntimeError('fixture'),None]
        self.pipeline.deliver(sheet);self.pipeline.deliver(sheet);self.now+=31;self.pipeline.deliver(sheet)
        self.assertEqual(sheet.write_failed_ad_account_id.call_count,2);sheet.write_result.assert_not_called()
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT state FROM tasks WHERE id=?',(parent,)).fetchone()[0],'failed')

    def test_snapshot_has_no_email_name_job_or_encrypted_payload(self):
        self.seed();snapshot=json.dumps(self.pipeline.snapshot())
        self.assertNotIn('@',snapshot);self.assertNotIn('Example Person',snapshot);self.assertNotIn('payload',snapshot)

    def test_queue_api_requires_own_worker_credentials_and_admin_csrf(self):
        config={'google':{},'session_secret':'fixture','dashboard_password':'fixture','nodes':{
            'node13':{'token':'page-token'},'node201':{'token':'ad-token'},'node78':{'token':'main-token'}}}
        app=create_app(Coordinator(config,store=self.store));client=app.test_client()
        self.assertEqual(client.post('/page-worker/claim',json={},headers={'Authorization':'Bearer ad-token'}).status_code,403)
        self.assertEqual(client.post('/worker/claim',json={},headers={'Authorization':'Bearer page-token'}).status_code,403)
        self.assertEqual(client.post('/api/pipeline/control',json={'action':'start','kind':'page'}).status_code,401)

    def test_ad_http_claims_bind_slot_and_replay_without_changing_worker_identity(self):
        for index in range(3):self.seed(index)
        self.start('ad')
        config={'google':{},'session_secret':'fixture','dashboard_password':'fixture','nodes':{
            'node13':{'token':'page-token'},'node201':{'token':'ad-token'},'node78':{'token':'main-token'}}}
        coordinator=Coordinator(config,store=self.store)
        coordinator.original_node_call=Mock(return_value={'closed':True})
        client=create_app(coordinator).test_client();headers={'Authorization':'Bearer ad-token'}
        tasks=[]
        for slot in range(3):
            response=client.post('/ad-worker/claim',json={'slot':slot},headers=headers)
            self.assertEqual(response.status_code,200)
            tasks.append(response.json['task'])
        self.assertEqual(len({t['job']['environment'] for t in tasks}),3)
        replay=client.post('/ad-worker/claim',json={},headers=headers)
        self.assertEqual(replay.json['task'],tasks[0])
        self.assertEqual(client.post('/ad-worker/claim',json={'slot':3},headers=headers).status_code,409)

    def test_old_serial_lease_migrates_to_slot_zero_without_reassignment(self):
        self.seed();self.start('ad');before=self.pipeline.claim('ad','node201')
        with self.store.tx() as db:
            db.execute('ALTER TABLE pipeline_jobs DROP COLUMN claim_slot')
        reopened=ClusterStore(self.store.path,cipher=self.store.cipher,clock=self.store.clock)
        migrated=Coordinator({'google':{}},store=reopened).pipeline
        self.assertEqual(migrated.claim('ad','node201'),before)
        with self.store.tx() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pipeline_environment_locks').fetchone()[0],1)


class SourceProofTests(unittest.TestCase):
    def fixture(self,root):
        item={'environment':'fixture-env','email':'fixture@example.invalid','name':'Example Person'}
        identity=hashlib.sha256(('fixture@example.invalid\0Example\0Person').encode()).hexdigest()
        database=root/'batch.db'
        with closing(sqlite3.connect(database)) as db:
            db.execute('CREATE TABLE tasks(account TEXT,environment TEXT,close_state TEXT)')
            db.execute('INSERT INTO tasks VALUES (?,?,?)',
                (hashlib.sha256(item['email'].encode()).hexdigest(),item['environment'],'closed'))
            db.commit()
        path=root/'work/account_creation/registration'/(hashlib.sha256(item['environment'].encode()).hexdigest()+'.json')
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'version':1,'status':'profile_home_opened','identity':identity,'birthday':'1982-08-06'}))
        return item,database,identity

    def test_registration_proof_does_not_require_personal_workflow_or_create_files(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);item,database,_=self.fixture(root)
            before={str(p.relative_to(root)):p.read_bytes() for p in root.rglob('*') if p.is_file()}
            proof=read_proof(item,database,root=root)
            self.assertTrue(proof['registered']);self.assertFalse(proof['personal_complete'])
            self.assertEqual(before,{str(p.relative_to(root)):p.read_bytes() for p in root.rglob('*') if p.is_file()})

    def test_mismatched_registration_cannot_prove_account(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);item,database,_=self.fixture(root)
            with self.assertRaises(ValueError):read_proof({**item,'name':'Different Person'},database,root=root)

class PersonalAndCloseBudgetTests(unittest.TestCase):
    def test_personal_completion_preserves_old_page_checkpoints_and_date(self):
        with TemporaryDirectory() as directory:
            state=WorkflowState('fixture','a'*64,directory=directory,require_page_creation=True)
            for step in STEPS:
                if step=='remark':state.metadata('key_digest','b'*64)
                state.mark(step)
            before=json.loads(json.dumps(state.record['page_creation']))
            date=state.finish_personal();self.assertEqual(state.finish_personal(),date)
            reopened=WorkflowState('fixture','a'*64,directory=directory,require_page_creation=True)
            self.assertEqual(reopened.record['page_creation'],before)
            self.assertIsNone(reopened.record['completed_on'])

    def test_personal_only_never_calls_page_creation(self):
        flow=object.__new__(Workflow);flow.personal_only=True;flow.state=Mock();flow.result=Mock(return_value='personal-success')
        with patch('account_creation.workflow.run_page_creation') as create:
            self.assertEqual(flow._finish_page(Mock(),'resumed'),'personal-success')
        create.assert_not_called();flow.state.finish_personal.assert_called_once()

    def test_close_pending_finalizer_never_issues_fifth_close(self):
        with TemporaryDirectory() as directory:
            item=SimpleNamespace(row=10,account='fixture',fingerprint='fixture')
            result=batch.BatchResult(10,'fixture-env','close_pending','close_pending')
            record={'creation':'ready','environment':'fixture-env','outcome':'completed'}
            with patch.object(recovery,'load_plan',return_value=(('close','fixture'),record,None,None)), \
                    patch.object(batch,'BatchClient') as client:
                returned=recovery.finalize_failure(item,batch.BatchOptions(),Path(directory)/'batch.db',result,directory)
            client.assert_not_called();self.assertFalse(returned.recovery['window_closed'])
            self.assertEqual(returned.outcome,'close_pending')

    def test_explicit_close_retry_has_exactly_four_attempts_no_final_extra_call(self):
        call=Mock();call.side_effect=[{'tasks':[{'job_id':'fixture','environment':'env','lease_id':'a'*48}]},{'accepted':True}]
        client=Mock();client.close_completed.side_effect=RuntimeError('fixture');sleep=Mock()
        with TemporaryDirectory() as directory:
            cleanup_requested(call,client,'/page-worker',Path(directory),sleep=sleep)
        self.assertEqual(client.close_completed.call_count,4);self.assertEqual(sleep.call_count,3)


class AdWorkerTests(unittest.TestCase):
    def fixture(self,directory):
        node=object.__new__(AdPipelineNode);node.root=Path(directory);node.cipher=Cipher()
        node.pool=ThreadPoolExecutor(max_workers=3);node.running={};node.wake=threading.Event()
        self.addCleanup(node.pool.shutdown,wait=True)
        node.config={'environment_lock_directory':str(node.root/'locks'),'integration_ready':True,'execution_enabled':True}
        node.client=Mock();node.client.get_remark.return_value='fixture@example.invalid|fixture-totp|'
        node.client._remark_request.return_value={'status':'Inactive'}
        node.call=Mock(side_effect=lambda path,data:{'owned':True} if path.endswith('/lease') else {'tasks':[]} if path.endswith('/cleanup') else {'ok':True})
        job={'job_id':'ad-account-'+'a'*64,'parent_id':'account-'+'a'*64,'environment':'fixture-env',
             'registered':True,'email':'fixture@example.invalid','account_name':'Example Person'}
        return node,{'job':job,'lease_id':'b'*48}

    def test_cached_verified_id_is_delivered_without_starting_browser(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory)
            save_result('fixture-env','fixture@example.invalid',AdAccountResult('verified','1234567890'),directory=node.root/'collected')
            node.execute(payload)
            node.client.start_environment.assert_not_called()
            result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
            self.assertEqual(result['outcome'],'verified');self.assertTrue(result['window_closed'])

    def test_remark_email_mismatch_prevents_collection_and_open(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory)
            node.client.get_remark.return_value='other@example.invalid|fixture'
            with patch('task_queue.pipeline_ad_node.collect') as collect:
                node.execute(payload)
            node.client.start_environment.assert_not_called();collect.assert_not_called()

    def test_worker_collects_directly_without_personal_profile_gate(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory)
            with patch('task_queue.pipeline_ad_node.sync_playwright') as driver, \
                    patch('task_queue.pipeline_ad_node.collect',return_value=AdAccountResult('verified','1234567890')) as collect, \
                    patch('task_queue.pipeline_ad_node.restore_login') as restore, \
                    patch('task_queue.pipeline_ad_node.close_owned'):
                browser=driver.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
                browser.contexts=[Mock()]
                node.execute(payload)
                self.assertTrue(collect.call_args.kwargs['retry'])
                collect.call_args.kwargs['restore_login'](Mock())
                self.assertIs(restore.call_args.kwargs['require_profile'],False)
            result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
            self.assertEqual(result['account_id'],'1234567890')

    def test_remark_retries_only_transient_safe_reads(self):
        from account_creation.api_diagnostics import ApiDiagnostic
        from account_creation.profile_remark import ProfileRemarkReviewRequired
        with TemporaryDirectory() as directory:
            node,_=self.fixture(directory)
            error=ProfileRemarkReviewRequired(diagnostic=ApiDiagnostic('remark_read','rate_limited'))
            node.client.get_remark.side_effect=[error,error,'fixture@example.invalid|fixture-secret']
            with patch('task_queue.pipeline_ad_node.time.sleep') as sleep:
                self.assertEqual(node.read_remark('fixture-env'),'fixture@example.invalid|fixture-secret')
            self.assertEqual(sleep.call_count,2);self.assertEqual(node.client.get_remark.call_count,3)
            node.client.get_remark.reset_mock()
            node.client.get_remark.side_effect=ProfileRemarkReviewRequired(diagnostic=ApiDiagnostic('remark_read','not_unique'))
            with self.assertRaises(ProfileRemarkReviewRequired):node.read_remark('fixture-env')
            self.assertEqual(node.client.get_remark.call_count,1)

    def test_disabled_worker_never_claims(self):
        with TemporaryDirectory() as directory:
            node,_=self.fixture(directory);node.config['execution_enabled']=False
            node.tick()
            self.assertFalse(any(call.args[0].endswith('/claim') for call in node.call.call_args_list))
            node.client.start_environment.assert_not_called()

    def test_three_windows_overlap_and_only_finished_slot_is_refilled(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory)
            entered=threading.Barrier(4);release=[threading.Event() for _ in range(3)]
            def run(item):
                entered.wait(timeout=5)
                release[item['slot']].wait(timeout=5)
            node.run_payload=run
            claims=[]
            def call(path,data):
                if path.endswith('/cleanup'):return {'tasks':[]}
                if path.endswith('/claim'):
                    claims.append(data['slot'])
                    return {'task':{**payload,'slot':data['slot']}} if len(claims)<=3 else {'task':None}
                return {'ok':True}
            node.call=Mock(side_effect=call)
            try:
                self.assertTrue(node.tick());entered.wait(timeout=5)
                self.assertEqual(set(node.running),{0,1,2})
                node.tick();self.assertEqual(claims,[0,1,2])
                release[1].set();node.running[1].result(timeout=5)
                node.tick();self.assertEqual(claims,[0,1,2,1])
                self.assertEqual(set(node.running),{0,2})
                self.assertGreaterEqual(sum(c.args[0].endswith('/heartbeat') for c in node.call.call_args_list),3)
            finally:
                for event in release:event.set()
                for future in node.running.values():future.result(timeout=5)

    def test_unresolved_journal_and_close_marker_reserve_only_their_slots(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory)
            (node.root/'jobs').mkdir();(node.root/'blocked-windows').mkdir()
            job_id=payload['job']['job_id']
            (node.root/'jobs'/(job_id+'.dpapi')).write_bytes(node.cipher.seal({**payload,'slot':1},job_id))
            (node.root/'blocked-windows'/'fixture.json').write_text('{"closed":false,"slot":2}')
            node.tick()
            claims=[c.args[1]['slot'] for c in node.call.call_args_list if c.args[0].endswith('/claim')]
            self.assertEqual(claims,[0]);node.client.start_environment.assert_not_called()

    def test_preexisting_active_window_is_not_closed_or_released(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory);node.client._remark_request.return_value={'status':'Active'}
            node.execute(payload)
            node.client.start_environment.assert_not_called()
            self.assertEqual(node.client._remark_request.call_count,1)
            result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
            self.assertIsNot(result['window_closed'],True)
            self.assertTrue(any((node.root/'blocked-windows').glob('*.json')))

    def test_failed_open_with_inactive_window_does_not_block_next_job(self):
        with TemporaryDirectory() as directory:
            node,payload=self.fixture(directory)
            node.client.start_environment.side_effect=RuntimeError('fixture-secret-must-not-be-recorded')
            with patch('task_queue.pipeline_ad_node.close_owned') as close:
                node.execute(payload)
            close.assert_not_called()
            result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
            self.assertTrue(result['window_closed']);self.assertEqual(result['outcome'],'review')
            self.assertEqual(result['reason'],'open_environment:RuntimeError')
            self.assertFalse(list((node.root/'blocked-windows').glob('*.json')))
            evidence=next((node.root/'evidence').glob('*.json')).read_text()
            self.assertNotIn('fixture-secret',evidence)
            self.assertEqual(json.loads(evidence)['stage'],'open_environment')

    def test_remark_read_failure_before_open_only_checks_window_status(self):
        for status in ('Inactive','Active'):
            with self.subTest(status=status),TemporaryDirectory() as directory:
                node,payload=self.fixture(directory)
                node.client.get_remark.side_effect=RuntimeError('fixture')
                node.client._remark_request.return_value={'status':status}
                with patch('task_queue.pipeline_ad_node.close_owned') as close:
                    node.execute(payload)
                close.assert_not_called();node.client.start_environment.assert_not_called()
                result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
                self.assertEqual(result['window_closed'],status=='Inactive')
                self.assertEqual(bool(list((node.root/'blocked-windows').glob('*.json'))),status!='Inactive')

    def test_failed_open_with_active_or_unknown_window_still_blocks(self):
        for status in ('Active','Unknown','query_error'):
            with self.subTest(status=status),TemporaryDirectory() as directory:
                node,payload=self.fixture(directory)
                node.client.start_environment.side_effect=RuntimeError('fixture')
                node.client._remark_request.side_effect=[{'status':'Inactive'},
                    RuntimeError('fixture') if status=='query_error' else {'status':status}]
                with patch('task_queue.pipeline_ad_node.close_owned') as close:
                    node.execute(payload)
                close.assert_not_called()
                result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
                self.assertFalse(result['window_closed'])
                self.assertTrue(list((node.root/'blocked-windows').glob('*.json')))

    def test_close_exception_is_reconciled_by_read_only_check_without_second_close(self):
        for status in ('Inactive','Active'):
            with self.subTest(status=status),TemporaryDirectory() as directory:
                node,payload=self.fixture(directory)
                node.client._remark_request.side_effect=[{'status':'Inactive'},{'status':status}]
                with patch('task_queue.pipeline_ad_node.sync_playwright') as driver, \
                        patch('task_queue.pipeline_ad_node.collect',
                              return_value=AdAccountResult('verified','1234567890')), \
                        patch('task_queue.pipeline_ad_node.close_owned',side_effect=RuntimeError('fixture')) as close:
                    browser=driver.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
                    browser.contexts=[Mock()]
                    node.execute(payload)
                close.assert_called_once_with(node.client,'fixture-env')
                result=node.cipher.open(next((node.root/'outbox').glob('*.dpapi')).read_bytes(),'unused')
                self.assertEqual(result['account_id'],'1234567890')
                self.assertEqual(result['window_closed'],status=='Inactive')
                self.assertEqual(bool(list((node.root/'blocked-windows').glob('*.json'))),status!='Inactive')
                evidence=json.loads(next((node.root/'evidence').glob('*.json')).read_text())
                self.assertEqual(evidence['close_error_type'],'RuntimeError')


if __name__=='__main__':unittest.main()
