from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from tests.test_account_cluster import Cipher, account as fixture_account
from task_queue.account_cluster_store import ClusterStore, ClusterError
from task_queue.account_cluster import Coordinator
from account_creation import batch, recovery


class RecoveryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = 1000
        self.store = ClusterStore(Path(self.temp.name)/'tasks.db', cipher=Cipher(), clock=lambda:self.clock)
        self.store.configure(10,30,enabled=True)
        self.entries = [(n,fixture_account(n)) for n in range(10,25)]
        self.store.ingest(self.entries)
        for node in ('node78','node19','local'):
            self.store.heartbeat(node,{})

    def claim(self,node,request='a'*32):
        return self.store.claim(node,request,{a.task_id for _,a in self.entries})

    def fail_batch(self, closed=True, mode='resume'):
        tasks = self.claim('node78')
        for t in tasks:
            self.store.result('node78', t['task_id'], {'outcome': 'failed', 'environment': 'env-' + str(t['row']),
                'batch_id': t['batch_id'], 'reason': 'original-failure',
                'recovery': {'mode': mode, 'window_closed': closed, 'evidence': 'a'*32}})
        self.store.batch_finished('node78')
        return tasks

    def test_paused_upgrade_preserves_records_and_never_claims_recovery(self):
        tasks = self.fail_batch()
        self.store.control('pause')
        reopened = ClusterStore(self.store.path, cipher=Cipher(), clock=lambda: self.clock)
        self.assertEqual(reopened.snapshot()['counts']['failed'], 3)
        self.assertFalse(reopened.settings()['recovery_enabled'])
        self.assertEqual(self.claim('node78', 'b'*32), [])

    def test_failed_tasks_never_auto_recover_and_explicit_retry_has_no_two_round_cap(self):
        self.store.control('start')
        tasks = self.fail_batch()
        self.store.control('pause')
        self.store.control('start')
        with self.store.tx() as db:
            db.execute("UPDATE tasks SET state='external' WHERE state='pending'")
        for round_number in (1, 2, 3):
            self.clock += 3600
            self.store.heartbeat('node78', {})
            self.assertEqual(self.claim('node78', 'f'*32), [])
            self.assertEqual(self.store.snapshot()['recovery_counts']['manual'], 3)
            self.store.control('pause')
            self.assertEqual(self.store.retry_many([t['task_id'] for t in tasks])['queued'], 3)
            self.assertFalse(self.store.settings()['enabled'])
            self.assertEqual(self.claim('node19', 'e'*32), [])
            current = self.claim('node78', str(round_number)*32)
            self.assertEqual(len(current), 3)
            self.assertTrue(all(t['recovery_round'] == round_number for t in current))
            for t in current:
                self.store.result('node78', t['task_id'], {'outcome': 'failed', 'environment': t['environment'],
                    'batch_id': t['batch_id'], 'recovery': {'mode': 'resume', 'window_closed': True}})
            self.store.batch_finished('node78')
        self.assertFalse(self.store.snapshot()['automatic_recovery'])
        self.assertEqual(self.store.snapshot()['recovery_delay_seconds'], 0)

    def test_existing_delayed_queue_cancelled_without_changing_original_binding(self):
        tasks = self.fail_batch()
        with self.store.tx() as db:
            db.execute("UPDATE recovery SET phase='waiting',next_at=1300")
            db.execute("UPDATE tasks SET state='retry_wait' WHERE state='failed'")
            before = [tuple(r) for r in db.execute('SELECT id,owner,environment,payload,fingerprint,batch_id FROM tasks ORDER BY id')]
        reopened = ClusterStore(self.store.path, cipher=Cipher(), clock=lambda:self.clock)
        with reopened.tx() as db:
            self.assertEqual(before, [tuple(r) for r in db.execute('SELECT id,owner,environment,payload,fingerprint,batch_id FROM tasks ORDER BY id')])
            self.assertEqual(db.execute("SELECT count(*) FROM recovery WHERE phase='waiting'").fetchone()[0], 0)
        self.assertEqual(reopened.snapshot()['counts']['failed'], 3)
        self.store.retry_many([tasks[0]['task_id']])
        reopened = ClusterStore(self.store.path, cipher=Cipher(), clock=lambda:self.clock)
        self.assertEqual(reopened.snapshot()['recovery_counts']['waiting'], 1)

    def test_unclosed_failures_block_openings_and_only_claim_cleanup(self):
        self.store.control('start')
        tasks = self.fail_batch(closed=False, mode='manual')
        self.clock += 10
        self.store.heartbeat('node78', {})
        self.assertEqual(self.claim('node78', 'b'*32), [])
        self.clock += 290
        self.store.heartbeat('node78', {})
        self.assertEqual(self.claim('node78', 'c'*32), [])
        self.store.retry_many([t['task_id'] for t in tasks])
        claimed = self.claim('node78', 'c'*32)
        self.assertEqual(len(claimed), 3)
        self.assertTrue(all(t['recovery_mode'] == 'close' and t['recovery_round'] == 0 for t in claimed))
        for t in claimed:
            self.store.result('node78', t['task_id'], {'outcome': 'failed', 'cleanup_only': True,
                'window_closed': True, 'environment': t['environment'], 'batch_id': t['batch_id']})
        snapshot = self.store.snapshot()
        self.assertEqual(snapshot['recovery_counts']['manual'], 3)
        self.assertEqual(snapshot['counts']['review'], 3)
        self.assertTrue(all(t['reason'] == 'original-failure' for t in snapshot['tasks'] if t['id'] in {x['task_id'] for x in tasks}))

    def test_cleanup_replay_does_not_regress_or_repeat_writeback(self):
        first, *rest = self.claim('node78')
        self.store.result('node78', first['task_id'], {'outcome': 'close_pending', 'environment': 'original',
            'serial': '42', 'completed_on': '2026-10-23'})
        for t in rest:
            self.store.result('node78', t['task_id'], {'outcome': 'failed'})
        coordinator = Coordinator({'google': {}}, store=self.store)
        with patch('task_queue.account_cluster.SheetClient') as sheet:
            coordinator.deliver()
            self.store.control('pause')
            self.store.retry_many([first['task_id']])
            task = self.claim('node78', 'b'*32)[0]
            payload = {'outcome': 'failed', 'cleanup_only': True, 'window_closed': True,
                       'environment': 'original', 'batch_id': task['batch_id']}
            self.store.result('node78', task['task_id'], payload)
            self.store.result('node78', task['task_id'], payload)
            coordinator.deliver()
            sheet.return_value.write_result.assert_called_once()
        row = next(t for t in self.store.snapshot()['tasks'] if t['id'] == first['task_id'])
        self.assertEqual((row['state'], row['serial']), ('reported', '42'))

    def test_stale_batch_result_cannot_finish_current_recovery(self):
        tasks = self.fail_batch()
        self.store.retry_many([tasks[0]['task_id']])
        self.clock += 10
        self.store.heartbeat('node78', {})
        task = self.claim('node78', 'b'*32)[0]
        with self.assertRaises(ClusterError):
            self.store.result('node78', task['task_id'], {'outcome': 'failed', 'batch_id': 'a'*32})
        self.assertEqual(len(self.store.active('node78')), 3)  # includes new rows allowed by existing production

    def test_failed_closure_requires_explicit_retry_and_keeps_capacity_reserved(self):
        self.store.control('start')
        tasks = self.fail_batch(closed=False,mode='manual')
        for number in (1, 2, 3):
            self.clock += 3600
            self.store.heartbeat('node78', {})
            self.assertEqual(self.claim('node78','f'*32), [])
            self.store.retry_many([t['task_id'] for t in tasks])
            current = self.claim('node78', str(number)*32)
            self.assertEqual(len(current), 3)
            for task in current:
                self.store.result('node78', task['task_id'], {'outcome':'failed','cleanup_only':True,
                    'window_closed':False,'environment':task['environment'],'batch_id':task['batch_id']})
            self.store.batch_finished('node78')
        self.assertEqual(self.store.snapshot()['recovery_counts']['manual'], 3)

    def test_upgrade_only_adds_recovery_metadata_and_leaves_original_task_unchanged(self):
        tasks=self.claim('node78')
        for task in tasks:
            self.store.result('node78',task['task_id'],{'outcome':'failed','environment':'env-'+str(task['row'])})
        with self.store.tx() as db:
            db.execute('PRAGMA user_version=1')
            before=[tuple(r) for r in db.execute('SELECT * FROM tasks ORDER BY id')]
        self.store.control('pause')
        reopened=ClusterStore(self.store.path,cipher=Cipher())
        with reopened.tx() as db:
            self.assertEqual(before,[tuple(r) for r in db.execute('SELECT * FROM tasks ORDER BY id')])
        self.assertEqual(reopened.snapshot()['recovery_counts']['manual'],3)
        self.assertFalse(reopened.settings()['recovery_enabled'])


class PaginationTests(unittest.TestCase):
    def test_2361_rows_all_pages_filters_global_counts_and_no_payload(self):
        with TemporaryDirectory() as temp:
            store = ClusterStore(Path(temp)/'cluster.db', cipher=Cipher())
            with store.tx() as db:
                db.executemany('INSERT INTO tasks(id,row_number,fingerprint,state,payload,created,updated) VALUES (?,?,?,?,?,?,?)',
                    [(f'task-{i:04}', i+2, '', 'failed' if i%2 else 'reported', b'secret-fixture', 1, 1) for i in range(2361)])
            pages = [store.snapshot(page=i) for i in range(1, 6)]
            self.assertEqual([len(p['tasks']) for p in pages], [500,500,500,500,361])
            self.assertEqual(len({t['id'] for p in pages for t in p['tasks']}), 2361)
            self.assertEqual(store.snapshot(page=99)['pagination']['page'], 5)
            self.assertEqual(store.snapshot(filter='failures')['pagination']['total'], 1180)
            self.assertEqual(store.snapshot(filter='done')['pagination']['total'], 1181)
            self.assertEqual(pages[4]['counts'], pages[0]['counts'])
            self.assertNotIn('secret-fixture', json.dumps(pages))
            self.assertNotIn('payload', pages[0]['tasks'][0])
            with self.assertRaises(ClusterError):
                store.snapshot(page=0)


class RecoveryPolicyTests(unittest.TestCase):
    def test_manual_creation_review_is_checked_before_batch_preparation(self):
        from task_queue import account_cluster_node as node
        import os
        with TemporaryDirectory() as temp:
            task={'row':10,'task_id':'fixture','batch_id':'a'*32,'environment':None,'config':{},'recovery_mode':'verify'}
            adapter=SimpleNamespace(options=object(),store=SimpleNamespace(database=Path(temp)/'batch.db'),_require_original_store=Mock())
            with patch.dict(os.environ,{}), patch.object(node,'_read_api_key_file',return_value='fixture'), \
                 patch.object(node,'load_adapter',return_value=adapter),patch.object(node,'validate_original_binding'), \
                 patch.object(node,'AccountCipher') as cipher,patch.object(node,'NodeClient'), \
                 patch.object(node,'JobBridge') as bridge,patch.object(batch,'account_from_config',return_value=object()), \
                 patch.object(recovery,'safe_plan',return_value=('manual','uncertain creation')),patch.object(batch,'run_batch') as run:
                cipher.return_value.open.return_value={'tasks':[task]}
                file=Path(temp)/'fixture.dpapi';file.write_bytes(b'fixture')
                node.run_job({'execution':{'api_key_file':'unused'},'adapter':'fixture','data_directory':temp,'group_id':'0'},file)
                run.assert_not_called()
                self.assertEqual(bridge.return_value.report.call_args[0][0].outcome,'review')

    def test_unacknowledged_outbox_is_not_overwritten_as_interrupted(self):
        from task_queue.account_cluster_node import Agent, NodeError
        with TemporaryDirectory() as temp:
            agent=Agent.__new__(Agent);agent.child=None;agent.root=Path(temp)
            agent.flush_outbox=Mock();agent.client=Mock()
            agent.client.call.return_value={'tasks':[{'task_id':'fixture','row':10,'batch_id':'a'*32}]}
            (agent.root/'outbox').mkdir();(agent.root/'outbox/fixture.json').write_text('{}')
            with self.assertRaises(NodeError):agent.recover_stopped()
            agent.client.call.assert_called_once_with('/worker/active')

    def test_2fa_and_page_wizard_never_reinitialize_after_close(self):
        record = {'creation': 'ready', 'environment': 'original', 'outcome': 'failed'}
        for step in ('entry','next'):
            workflow = {'steps': {'entry':'done', step:'attempting'}, 'page_creation': {}}
            self.assertEqual(recovery.plan(record, workflow)[0], 'manual')
        self.assertEqual(recovery.plan(record, {'steps':{'home':'done'}, 'page_creation':{'steps':{'submit':'attempting'}}})[0], 'manual')
        self.assertEqual(recovery.plan({**record, 'creation':'uncertain'})[0], 'manual')
        self.assertEqual(recovery.plan({**record, 'outcome':'completed'})[0], 'close')

    def test_evidence_saved_before_close_and_failure_stays_failed(self):
        with TemporaryDirectory() as temp:
            account = SimpleNamespace(row=10,account='fixture',fingerprint='fixture')
            result = batch.BatchResult(10,'env-original','failed','browser')
            record = {'creation':'ready','environment':'env-original','outcome':'failed'}
            client = Mock()
            def closing(env):
                files=list(Path(temp).glob('*/record.json'))
                self.assertEqual(len(files),1)
                saved=json.loads(files[0].read_text(encoding='utf-8'))
                self.assertFalse(saved['recovery']['window_closed'])
                self.assertTrue(files[0].with_name('screen.png').is_file())
            client.close_completed.side_effect=closing
            with patch.object(recovery, 'load_plan', return_value=(('resume','fixture'),record,None,None)), \
                 patch.object(batch,'BatchClient', return_value=client):
                returned=recovery.finalize_failure(account,batch.BatchOptions(),Path(temp)/'batch.db',result,temp,capture=lambda env:b'fixture-png')
            self.assertEqual(returned.outcome,'failed')
            self.assertTrue(returned.recovery['window_closed'])

    def test_close_only_never_prepares_or_executes_business(self):
        adapter=SimpleNamespace(options=object(), store=Mock(locks=Path('work/test-recovery-locks')),client=Mock())
        adapter.store.get.return_value={'environment':'original','outcome':'completed'}
        account=SimpleNamespace(account='fixture',fingerprint='fixture')
        with patch.object(batch,'account_from_config', return_value=account), patch.object(batch,'run_batch') as execute:
            recovery.close_only({'config':{},'row':10,'environment':'original'},adapter)
        execute.assert_not_called()
        adapter.client.close_completed.assert_called_once_with('original')

    def test_browser_start_diagnostics_are_specific_and_never_log_response_secrets(self):
        from account_creation.profiles import AdsPowerProfileClient, EnvironmentOpenError
        import requests
        client=AdsPowerProfileClient(api_key='fixture')
        responses=[(401,{},'authentication'),(200,{'code':7,'msg':'secret-password'},'api_rejected'),
                   (200,{'code':0,'data':{}},'invalid_response')]
        for status,body,reason in responses:
            with patch.object(client,'api_slot',return_value=nullcontext()), \
                 patch('account_creation.profiles.requests.Session') as session:
                session.return_value.__enter__.return_value.get.return_value=SimpleNamespace(status_code=status,json=lambda:body)
                with self.assertRaises(EnvironmentOpenError) as caught:
                    client.start_environment('original')
                self.assertEqual(caught.exception.diagnostic.reason,reason)
                self.assertNotIn('secret-password',str(caught.exception))
        with patch.object(client,'api_slot',return_value=nullcontext()), \
             patch('account_creation.profiles.requests.Session') as session:
            session.return_value.__enter__.return_value.get.side_effect=requests.Timeout('secret-password')
            with self.assertRaises(EnvironmentOpenError) as caught:
                client.start_environment('original')
            self.assertEqual(caught.exception.diagnostic.reason,'timeout')
            self.assertNotIn('secret-password',str(caught.exception))


if __name__ == '__main__':
    unittest.main()
