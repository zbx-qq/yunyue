from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from threading import RLock

from task_queue.account_service import RowSource,Scope,ScopeStore,ProductionBridge,Service,SourceRowError
from account_creation import batch
from account_creation.batch_state import BatchStore, BatchStateError
from task_queue.sheet_accounts import account_from_row,SheetReadUnavailable,SheetError


def row(number=213,**changes):
    return {'rowNumber':number,'email':f'fixture{number}@example.invalid','email_password':'fixture',
            'name':'Example Person','proxy':'localhost:1080:fixture:fixture','status':'NEW','adsPowerId':'',**changes}


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.source=RowSource('https://script.google.com/macros/s/fixture/exec','fixture-token','fixture',
                              start_row=213,group_id='11059201')

    def page(self,rows,**changes):
        return {'rows':rows,'total':len(rows),'offset':0,'hasMore':False,**changes}

    def test_floor_and_limit_apply_to_actual_rows_without_adding_outside_accounts(self):
        self.source.call=Mock(return_value=self.page([row(88),row(212),row(213),row(214),row(215)]))
        found=self.source.candidates({},limit=2)
        self.assertEqual([r for r,_ in found],[213,214])

    def test_known_failed_and_completed_accounts_are_never_claimed_again(self):
        records=[row(213),row(214),row(215)]
        keys=[account_from_row(self.source.source,r).task_id for r in records]
        self.source.call=Mock(return_value=self.page(records))
        found=self.source.candidates({keys[0]:{'state':'reported'},keys[1]:{'state':'review'}})
        self.assertEqual([r for r,_ in found],[215])

    def test_later_page_is_read_when_previous_rows_are_below_floor(self):
        self.source.call=Mock(side_effect=[self.page([row(212)],total=2,hasMore=True),self.page([row(213)],total=2,offset=1)])
        self.assertEqual([r for r,_ in self.source.candidates({})],[213])
        self.assertEqual(self.source.call.call_args.kwargs['offset'],1)

    def test_invalid_and_changed_pagination_never_returns_partial_candidates(self):
        self.source.call=Mock(side_effect=[self.page([row(213)],total=2,hasMore=True),self.page([row(214)],total=3,offset=1)])
        with self.assertRaises(SheetError):self.source.candidates({})

    def test_current_source_lookup_does_not_use_a_cached_account(self):
        candidate=account_from_row(self.source.source,row(213),group_id='11059201')
        self.source.call=Mock(return_value=self.page([row(213,proxy='localhost:1080:u:new-secret')]))
        actual=self.source.find({candidate.task_id})[candidate.task_id][1]
        self.assertNotEqual(candidate.fingerprint,actual.fingerprint)

    def test_invalid_proxy_does_not_block_valid_rows_and_is_rechecked_after_correction(self):
        bad=row(213,proxy='localhost:bad-port:fixture:fixture')
        identity=account_from_row(self.source.source,row(213)).task_id
        self.source.call=Mock(return_value=self.page([bad,row(214),row(215)]))
        found=self.source.candidates({},limit=2)
        self.assertEqual([n for n,_ in found],[214,215])
        self.assertEqual(self.source.invalid_rows,{identity:(213,'SOCKS5 代理字段无效')})
        self.source.call=Mock(return_value=self.page([row(213),row(214)]))
        self.assertEqual([n for n,_ in self.source.candidates({},limit=2)],[213,214])
        self.assertEqual(self.source.invalid_rows,{})

    def test_invalid_row_between_pages_does_not_count_towards_batch_limit(self):
        self.source.call=Mock(side_effect=[
            self.page([row(213,proxy='localhost:bad:u:p')],total=2,hasMore=True),
            self.page([row(214)],total=2,offset=1)])
        self.assertEqual([n for n,_ in self.source.candidates({},limit=1)],[214])

    def test_dispatch_lookup_reports_invalid_target_but_ignores_unrelated_invalid_rows(self):
        good=account_from_row(self.source.source,row(214))
        bad=account_from_row(self.source.source,row(213))
        self.source.call=Mock(return_value=self.page([row(213,proxy='localhost:no:u:p'),row(214)]))
        self.assertEqual(self.source.find({good.task_id})[good.task_id][0],214)
        with self.assertRaises(SourceRowError) as caught:self.source.find({bad.task_id})
        self.assertEqual((caught.exception.number,caught.exception.task_id),(213,bad.task_id))


class Cipher:
    def seal(self,value,task):return json.dumps(value).encode()
    def open(self,value,task):return json.loads(value)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.scope=Scope(self.root/'scope.json','fixture/Sheet1',213)
        self.accounts=[account_from_row('fixture/Sheet1',row(n),group_id='11059201') for n in (213,214,215)]
        self.scope.add(list(zip((213,214,215),self.accounts)))
        self.store=ScopeStore(self.root/'queue.sqlite3','fixture/Sheet1',scope=self.scope,cipher=Cipher())
        self.store.ingest(self.accounts)
        self.source=Mock()
        self.service=SimpleNamespace(scope=self.scope,store=self.store,source=self.source,directory=self.root,event=Mock(),
                                    adapter=SimpleNamespace(options=SimpleNamespace()),state_lock=RLock(),invalid_source_tasks=set())
        self.service.refresh_uncreated=self.store.refresh_uncreated
        self.bridge=ProductionBridge(self.service,self.accounts)

    def test_scope_is_durable_and_rejects_a_changed_start_row(self):
        self.assertEqual(Scope(self.root/'scope.json','fixture/Sheet1',213).ids(),self.scope.ids())
        with self.assertRaises(Exception):Scope(self.root/'scope.json','fixture/Sheet1',214)

    def test_service_selects_three_pending_tasks_in_row_order_without_claiming(self):
        extra=[account_from_row('fixture/Sheet1',row(n),group_id='11059201') for n in (219,218,217,216)]
        self.scope.add([(int(a.config['remark'].split('@')[0][7:]),a) for a in extra])
        self.store.ingest(extra)
        self.store.stop(self.accounts[0].task_id)
        selected=Service.choose(self.service)
        self.assertEqual([self.scope.row(a.task_id) for a in selected],[214,215,216])
        self.assertEqual(self.store.counts(),{'review':1,'pending':6})

    def test_timeout_keeps_undispatched_rows_pending(self):
        self.source.find.side_effect=SheetReadUnavailable('fixture')
        self.assertEqual(list(self.bridge),[])
        self.assertEqual(self.store.counts(),{'pending':3})
        self.assertTrue(self.bridge.source_paused)

    def test_bad_proxy_found_at_dispatch_does_not_block_other_tasks_or_use_cached_proxy(self):
        first=self.accounts[0]
        self.source.find.side_effect=[SourceRowError(213,first.task_id,'SOCKS5 代理字段无效'),
            {a.task_id:(n,a) for n,a in zip((214,215),self.accounts[1:])},
            {self.accounts[2].task_id:(215,self.accounts[2])}]
        with patch('task_queue.account_service.batch.account_from_config',side_effect=lambda cfg,options,row:row):
            self.assertEqual(list(self.bridge),[214,215])
        self.assertFalse(self.bridge.source_paused)
        self.assertEqual(self.store.get(first.task_id)['state'],'pending')
        self.assertEqual(self.service.invalid_source_tasks,{first.task_id})
        self.assertEqual(Service.choose(self.service),[])

    def test_invalid_pending_rows_do_not_starve_valid_tasks_beyond_first_batch(self):
        self.service.invalid_source_tasks={a.task_id for a in self.accounts}
        next_account=account_from_row('fixture/Sheet1',row(216),group_id='11059201')
        self.scope.add([(216,next_account)])
        self.store.ingest([next_account])
        self.assertEqual(Service.choose(self.service),[next_account])

    def test_latest_proxy_and_moved_row_continue_without_review(self):
        latest=account_from_row('fixture/Sheet1',row(213,proxy='localhost:2080:new:updated'),group_id='11059201')
        self.source.find.side_effect=[{self.accounts[0].task_id:(213,latest)},
                                     {self.accounts[1].task_id:(214,self.accounts[1])},{}]
        with patch('task_queue.account_service.batch.account_from_config',side_effect=lambda config,options,row:row):
            self.assertEqual(list(self.bridge),[213,214])
        self.assertEqual(self.store.get(latest.task_id)['fingerprint'],latest.fingerprint)
        self.assertEqual(self.store.counts(),{'running':2,'review':1})

    def test_moved_source_updates_actual_row_mapping(self):
        self.source.find.return_value={self.accounts[0].task_id:(220,self.accounts[0])}
        with patch('task_queue.account_service.batch.account_from_config',side_effect=lambda config,options,row:row):
            self.assertEqual(next(iter(self.bridge)),220)
        self.assertEqual(self.scope.row(self.accounts[0].task_id),220)

    def test_source_changed_review_is_recovered_with_latest_proxy_and_original_identity(self):
        original=self.accounts[0]
        self.store.stop(original.task_id,'source_changed')
        latest=account_from_row('fixture/Sheet1',row(213,proxy='localhost:2080:new:updated'),group_id='11059201')
        options=batch.BatchOptions()
        business=BatchStore(self.root/'business.sqlite3')
        old=batch.account_from_config(original.config,options)
        business.register(old.account,old.fingerprint)
        service=SimpleNamespace(store=self.store,adapter=SimpleNamespace(store=business,options=options))
        self.assertTrue(Service.refresh_uncreated(service,latest))
        saved=self.store.get(original.task_id)
        self.assertEqual((saved['state'],saved['reason'],saved['fingerprint']),('pending','',latest.fingerprint))
        self.assertEqual(self.store.cipher.open(saved['payload'],original.task_id),latest.config)
        new=batch.account_from_config(latest.config,options)
        self.assertEqual(business.get(old.account)['fingerprint'],new.fingerprint)

    def test_refresh_rejects_started_or_uncertain_creation(self):
        original=self.accounts[0];options=batch.BatchOptions();business=BatchStore(self.root/'business.sqlite3')
        old=batch.account_from_config(original.config,options)
        business.register(old.account,old.fingerprint)
        business.update(old.account,old.fingerprint,creation='creating')
        latest=account_from_row('fixture/Sheet1',row(213,proxy='localhost:2080:new:updated'),group_id='11059201')
        service=SimpleNamespace(store=self.store,adapter=SimpleNamespace(store=business,options=options))
        self.assertFalse(Service.refresh_uncreated(service,latest))
        self.assertEqual(business.get(old.account)['fingerprint'],old.fingerprint)
        self.assertEqual(self.store.get(original.task_id)['fingerprint'],original.fingerprint)

    def test_refresh_never_changes_bound_environment(self):
        original=self.accounts[0]
        self.store.begin(original.task_id);self.store.bind_environment(original.task_id,'original-env')
        self.store.stop(original.task_id,'source_changed')
        latest=account_from_row('fixture/Sheet1',row(213,proxy='localhost:2080:new:updated'),group_id='11059201')
        self.assertFalse(self.store.refresh_uncreated(latest))
        self.assertEqual(self.store.get(original.task_id)['environment_id'],'original-env')

    def test_begin_cannot_dispatch_stale_configuration(self):
        original=self.accounts[0]
        latest=account_from_row('fixture/Sheet1',row(213,proxy='localhost:2080:new:updated'),group_id='11059201')
        self.assertTrue(self.store.refresh_uncreated(latest))
        self.assertFalse(self.store.begin(original.task_id,fingerprint=original.fingerprint))
        self.assertTrue(self.store.begin(original.task_id,fingerprint=latest.fingerprint))

    def test_stop_file_prevents_beginning_any_more_accounts(self):
        (self.root/'production.stop').touch()
        self.assertEqual(list(self.bridge),[])
        self.assertEqual(self.store.counts(),{'pending':3})
        self.source.find.assert_not_called()

    def test_revalidation_and_begin_happen_before_business_preparation(self):
        self.source.find.return_value={self.accounts[0].task_id:(213,self.accounts[0])}
        with patch('task_queue.account_service.batch.account_from_config',return_value='prepared'):
            self.assertEqual(next(iter(self.bridge)),'prepared')
        self.assertEqual(self.store.rows('running')[0]['task_id'],self.accounts[0].task_id)

    def test_default_dispatcher_saves_inflight_result_when_source_becomes_unavailable(self):
        finish=Event();self.addCleanup(finish.set)
        self.service.config={'group_id':'11059201'}
        self.service.adapter.options=batch.BatchOptions(avatar_directory=self.temp.name,background_directory=self.temp.name)
        self.service.adapter.query_environment=lambda **kwargs:{'environment_id':'env-213','serial_number':'99'}
        def find(wanted):
            if self.accounts[0].task_id in wanted:return {self.accounts[0].task_id:(213,self.accounts[0])}
            finish.set();raise SheetReadUnavailable('fixture')
        self.source.find.side_effect=find
        def worker(account,*args,on_window_opened=None):
            if on_window_opened:on_window_opened()
            if not finish.wait(5):raise RuntimeError('fixture completion did not drain')
            return batch.BatchResult(213,'env-213','completed',completed_on='2026-10-23')
        fake=SimpleNamespace(locks=self.root/'business-locks',database=self.root/'business.sqlite3',
                             get=lambda *args:{'environment':'env-213'})
        with patch('task_queue.account_service.batch.prepare_account',return_value='fixture-token'), \
                patch('task_queue.account_service.batch.BROWSER_START_INTERVAL',0),redirect_stdout(io.StringIO()):
            results=batch.run_batch(self.bridge,self.service.adapter.options,store=fake,client=Mock(),
                executor_factory=lambda:ThreadPoolExecutor(max_workers=3),worker=worker,
                announce=self.bridge.announce,report=self.bridge.report)
        self.assertEqual([r.row for r in results],[213])
        self.assertEqual(self.store.counts(),{'pending':2,'reported':1})
        self.assertTrue(self.bridge.source_paused)
        self.source.write_result.assert_called_once()


if __name__=='__main__':unittest.main()
