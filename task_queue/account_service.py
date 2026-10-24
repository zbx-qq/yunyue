"""Explicitly authorized parallel account service; reuses original business and queue."""
import argparse
from contextlib import closing, ExitStack
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

from account_creation import batch
from shared.environment_lock import environment_lock
from shared.paths import PROJECT_ROOT
from task_queue.account_store import AccountStore, AccountStateError
from task_queue.account_worker import AccountRunner, load_adapter, _read_api_key_file
from task_queue.sheet_accounts import SheetClient, SheetError, SheetReadUnavailable, SheetAccount, account_from_row, email_key

DIRECTORY = PROJECT_ROOT / 'work/account_queue'


def now():
    return datetime.now().astimezone().isoformat()


def read_table(path, table):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {r[0]:dict(r) for r in db.execute('SELECT * FROM '+table)}


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


class SourceRowError(SheetError):
    """Invalid account data affects only this identifiable source row."""
    def __init__(self, number, task_id, reason):
        super().__init__(reason)
        self.number, self.task_id = number, task_id


class RowSource(SheetClient):
    def __init__(self, *args, start_row, group_id, **kwargs):
        super().__init__(*args, **kwargs)
        self.start_row, self.group_id = start_row, str(group_id)
        self.invalid_rows = {}

    def account(self, number, row):
        identity = 'account-'+hashlib.sha256((self.source+'\0'+email_key(row['email'])).encode()).hexdigest()
        try:
            return account_from_row(self.source,row,group_id=self.group_id)
        except SheetError as error:
            raise SourceRowError(number,identity,str(error)) from None

    def records(self):
        offset, total, seen = 0, None, set()
        while True:
            data = self.call('read_pending', limit=100, offset=offset)
            rows, count, more = data.get('rows'), data.get('total'), data.get('hasMore')
            if (not isinstance(rows,list) or type(count) is not int or count < 0
                    or type(more) is not bool or len(rows)>100 or data.get('offset')!=offset
                    or total is not None and total!=count):
                raise SheetError('来源分页变化，停止本轮领取')
            total = count
            end = offset+len(rows)
            if end>total or more and (not rows or end>=total) or not more and end!=total:
                raise SheetError('来源分页不完整，停止本轮领取')
            for row in rows:
                number = row.get('rowNumber')
                if type(number) is not int or number<2:
                    raise SheetError('来源实际行号无效')
                email = email_key(row.get('email'))
                if email in seen:
                    raise SheetError('来源账号重复，停止本轮领取')
                seen.add(email)
                if number>=self.start_row:
                    yield number, row
            offset = end
            if not more:
                return

    def candidates(self, existing, limit=100):
        selected, invalid = [], {}
        for number, row in self.records():
            identity = 'account-'+hashlib.sha256((self.source+'\0'+email_key(row['email'])).encode()).hexdigest()
            saved = existing.get(identity)
            if saved and saved['state']!='pending' and not (
                    saved['state']=='review' and saved.get('reason')=='source_changed'
                    and saved.get('environment_id') is None):
                continue
            try:
                account = self.account(number,row)
            except SourceRowError as error:
                invalid[error.task_id] = (error.number,str(error))
                continue
            selected.append((number, account))
            if len(selected)>=limit:
                break
        self.invalid_rows = invalid
        return selected

    def find(self, wanted):
        found = {}
        for number, row in self.records():
            identity = 'account-'+hashlib.sha256((self.source+'\0'+email_key(row['email'])).encode()).hexdigest()
            if identity in wanted:
                found[identity]=(number, self.account(number,row))
                if found.keys()>=wanted:
                    break
        return found


class Scope:
    def __init__(self, path, source, start_row):
        self.path, self.source, self.start_row = path, source, start_row
        self.lock = threading.RLock()
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        if data and (data.get('source')!=source or data.get('start_row')!=start_row):
            raise AccountStateError('生产范围已有不同来源或起始行，停止核查')
        self.positions = data.get('positions',{})
        if any(not isinstance(k,str) or type(v) is not int or v<start_row for k,v in self.positions.items()):
            raise AccountStateError('生产范围记录损坏')

    def ids(self):
        with self.lock:
            return set(self.positions)

    def add(self, entries):
        with self.lock:
            self.positions.update({account.task_id:row for row,account in entries})
            atomic_json(self.path,{'source':self.source,'start_row':self.start_row,'positions':self.positions})

    def row(self, task):
        with self.lock:
            return self.positions[task]


class ScopeStore(AccountStore):
    def __init__(self, *args, scope, **kwargs):
        super().__init__(*args,**kwargs)
        self.scope = scope

    def rows(self, state):
        allowed = self.scope.ids()
        return [r for r in super().rows(state) if r['task_id'] in allowed]


class Service:
    def __init__(self, config, start_row, directory=DIRECTORY):
        self.config, self.start_row, self.directory = config, start_row, Path(directory)
        self.source = RowSource(**config['google'],start_row=start_row,group_id=config['group_id'])
        self.scope = Scope(self.directory/'production_scope.json',self.source.source,start_row)
        self.store = ScopeStore(config['database'],self.source.source,scope=self.scope)
        self.adapter = load_adapter(config['adapter'],config['execution'])
        self.stop = threading.Event()
        self.state_lock = threading.RLock()
        self.invalid_source_tasks = set()
        self.state = {'state':'starting','pid':os.getpid(),'start_row':start_row,'poll_seconds':60,
                      'max_active_tasks':batch.MAX_ACTIVE_TASKS,'batch_size':batch.MAX_ACTIVE_TASKS,
                      'batch_pause_seconds':batch.BATCH_PAUSE_SECONDS,'retry_delay_seconds':batch.AUTO_RETRY_DELAY,
                      'started_at':now(),'active_rows':[]}

    def event(self, event, row=None, **values):
        item={'event':event,'row':row,'at':now(),**values}
        print(json.dumps(item,ensure_ascii=False),flush=True)
        with self.state_lock:
            self.state['last_event']=item
            if event=='dispatched':
                self.state['active_rows'].append(row)
            elif event=='result':
                self.state['active_rows']=[v for v in self.state['active_rows'] if v!=row]
            self.save_state()

    def save_state(self, **values):
        with self.state_lock:
            self.state.update(values,updated_at=now())
            atomic_json(self.directory/'runtime.json',self.state)

    def preflight(self):
        self.adapter._require_original_store()
        data=self.adapter.client._remark_request('GET','/api/v1/group/list',params={'page':1,'page_size':2000})
        if sum(str(g.get('group_id'))==str(self.config['group_id']) and g.get('group_name')=='个人户' for g in data.get('list',[]))!=1:
            raise AccountStateError('个人户分组未得到唯一确认')
        if not Path(self.adapter.options.avatar_directory).is_dir() or not Path(self.adapter.options.background_directory).is_dir():
            raise AccountStateError('图片目录缺失')
        existing=read_table(self.store.database,'account_tasks')
        if any(r['state']=='running' and r['task_id'] not in self.scope.ids() for r in existing.values()):
            raise AccountStateError('有生产范围外遗留执行中任务，停止核查')
        candidates=self.source.candidates(existing)
        return candidates

    def backup(self):
        destination=Path(os.environ['LOCALAPPDATA'])/'Yunyue/deployment/backups'/('production-start-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
        destination.mkdir(parents=True,exist_ok=False)
        for label,path in [('queue',self.store.database),('batch',self.adapter.store.database),
                           ('avatars',PROJECT_ROOT/'work/account_creation/avatars.sqlite3'),
                           ('covers',PROJECT_ROOT/'work/account_creation/covers.sqlite3')]:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as source:
                with closing(sqlite3.connect(destination/(label+'.sqlite3'))) as target:
                    source.backup(target)
                    if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                        raise AccountStateError('生产启动备份核查失败')
        self.event('backup_verified')

    def reconcile(self):
        running=self.store.rows('running')
        if not running:
            return
        business=read_table(self.adapter.store.database,'tasks')
        with environment_lock('account-creation-batch-coordinator',self.adapter.store.locks):
            for row in running:
                cfg=self.store.cipher.open(row['payload'],row['task_id'])
                original=batch.account_from_config(cfg,self.adapter.options)
                saved=business.get(original.account)
                with ExitStack() as locks:
                    locks.enter_context(environment_lock(original.account,self.adapter.store.locks))
                    if row['environment_id']:
                        locks.enter_context(environment_lock(row['environment_id']))
                    if (saved and saved['fingerprint']==original.fingerprint and saved['creation']=='ready'
                            and saved['environment']==row['environment_id'] and saved['outcome']=='completed'):
                        self.store.complete(row['task_id'],row['environment_id'],saved['completed_on'],
                                            page_creation_result=saved['page_creation_result'])
                        self.event('recovered_completed',self.scope.row(row['task_id']))
                    else:
                        self.store.stop(row['task_id'])
                        self.event('recovery_needs_review',self.scope.row(row['task_id']))

    def refresh_uncreated(self, account):
        original=batch.account_from_config(account.config,self.adapter.options)
        with environment_lock(original.account,self.adapter.store.locks):
            saved=self.store.get(account.task_id)
            if saved and (saved['environment_id'] is not None or not (
                    saved['state']=='pending' or saved['state']=='review' and saved['reason']=='source_changed')):
                return False
            old=self.adapter.store.get(original.account)
            if old:
                if (old['creation'] not in {'pending','rejected'} or old['environment'] is not None
                        or old['images_ready'] or old['token'] or old['outcome'] in {'running','completed'}):
                    return False
                if old['fingerprint']!=original.fingerprint:
                    self.adapter.store.refresh_uncreated(original.account,old['fingerprint'],original.fingerprint)
            return self.store.refresh_uncreated(account)

    def ingest(self, source):
        existing=read_table(self.store.database,'account_tasks')
        entries=source.candidates(existing)
        # 原环境索引须先核对；F为空不能作为新建许可。
        business=read_table(self.adapter.store.database,'tasks')
        accepted=[]
        for row,account in entries:
            original=batch.account_from_config(account.config,self.adapter.options)
            saved=existing.get(account.task_id);old=business.get(original.account)
            if not saved or saved['environment_id'] is None:
                if not self.refresh_uncreated(account):
                    self.event('existing_environment_needs_review',row)
                    continue
            elif old and saved['environment_id']==old['environment'] and old['creation']=='ready':
                # Bound environments keep their original registration inputs and checkpoints.
                config=self.store.cipher.open(saved['payload'],account.task_id)
                account=SheetAccount(account.task_id,saved['fingerprint'],email_key(config['remark']),config)
            else:
                self.event('existing_environment_needs_review',row)
                continue
            accepted.append((row,account))
        self.scope.add(accepted)
        self.store.ingest([a for _,a in accepted])
        with self.state_lock:
            self.invalid_source_tasks = set(source.invalid_rows)
        for number,reason in source.invalid_rows.values():
            self.event('source_row_invalid',number,reason=reason)
        self.save_state(invalid_source_rows={str(n):reason for n,reason in source.invalid_rows.values()})
        self.save_state(last_poll_at=now(),last_poll_ok=True,candidates_seen=len(accepted))
        self.event('poll_completed',count=len(accepted))

    def poller(self):
        source=RowSource(**self.config['google'],start_row=self.start_row,group_id=self.config['group_id'])
        while not self.stop.is_set():
            try:
                self.ingest(source)
            except SheetError as error:
                self.save_state(last_poll_at=now(),last_poll_ok=False,last_poll_error=str(error))
                self.event('source_poll_unavailable',reason=str(error))
            except Exception:
                self.save_state(state='needs_attention',last_poll_ok=False)
                self.event('source_poll_needs_review')
            self.stop.wait(60)

    def heartbeat(self):
        while not self.stop.wait(5):
            self.save_state()

    def choose(self):
        blocked=getattr(self,'invalid_source_tasks',set())
        pending=sorted((r for r in self.store.rows('pending') if r['task_id'] not in blocked),
                       key=lambda r:self.scope.row(r['task_id']))[:batch.MAX_ACTIVE_TASKS]
        accounts=[]
        for row in pending:
            cfg=self.store.cipher.open(row['payload'],row['task_id'])
            from task_queue.sheet_accounts import SheetAccount
            accounts.append(SheetAccount(row['task_id'],row['fingerprint'],email_key(cfg['remark']),cfg))
        return accounts

    def run(self):
        lock=hashlib.sha256(str(self.store.database.resolve()).encode()).hexdigest()
        with environment_lock(lock,self.store.lock_directory):
            try:
                self.preflight()
            except SheetError as error:
                # 来源故障保持服务可观测且等待运营修正；绝不派发缓存任务。
                self.save_state(last_poll_ok=False,last_poll_error=str(error))
                self.event('source_preflight_unavailable',reason=str(error))
            with environment_lock('account-creation-batch-coordinator',self.adapter.store.locks):
                self.backup()
            self.reconcile()
            try:
                self.ingest(self.source)
            except SheetError as error:
                self.save_state(last_poll_ok=False,last_poll_error=str(error))
                self.event('source_poll_unavailable',reason=str(error))
            threads=[threading.Thread(target=self.poller,daemon=True),threading.Thread(target=self.heartbeat,daemon=True)]
            # 首次已同步；后续轮询从60秒后开始，避免重复扫描。
            threads[0]=threading.Thread(target=lambda:(self.stop.wait(60) or self.poller()),daemon=True)
            for thread in threads:thread.start()
            try:
                self.event('service_started',start_row=self.start_row)
                while not (self.directory/'production.stop').exists():
                    self.save_state(state='running',counts=self.store.counts())
                    AccountRunner(self.store,self.source,self.adapter,group_id=self.config['group_id']).deliver()
                    accounts=self.choose()
                    if not accounts:
                        self.save_state(state='waiting_for_tasks' if self.state.get('last_poll_ok') else 'waiting_for_source')
                        self.stop.wait(2)
                        continue
                    bridge=ProductionBridge(self,accounts)
                    batch.run_batch(bridge,self.adapter.options,store=self.adapter.store,client=self.adapter.client,
                                    announce=bridge.announce,report=bridge.report)
                    self.save_state(state='waiting_for_source' if bridge.source_paused else 'batch_pause',counts=self.store.counts())
                    self.stop.wait(60 if bridge.source_paused else batch.BATCH_PAUSE_SECONDS)
                self.save_state(state='stopped',active_rows=[])
                self.event('service_stopped')
            finally:
                self.stop.set()
                for thread in threads:thread.join(timeout=2)


class ProductionBridge:
    def __init__(self, service, accounts):
        self.service=service
        self.selected={service.scope.row(a.task_id):a for a in accounts}
        self.allowed={a.task_id for a in accounts}
        self.source_paused=False

    def __len__(self):return len(self.selected)

    def __iter__(self):
        service=self.service
        for row,account in sorted(self.selected.items()):
            if (service.directory/'production.stop').exists():return
            try:
                found=service.source.find({account.task_id})
            except SourceRowError as error:
                with service.state_lock:
                    service.invalid_source_tasks.add(error.task_id)
                service.event('source_row_invalid',error.number,reason=str(error))
                continue
            except SheetError:
                self.source_paused=True
                service.event('source_read_paused',row)
                return
            current=found.get(account.task_id)
            if current is None:
                service.store.stop(account.task_id,'source_ineligible')
                service.event('skipped_changed_source',row)
                continue
            number,latest=current
            saved=service.store.get(account.task_id)
            if saved is None or saved['state']!='pending':
                continue
            if saved['environment_id'] is None and latest.fingerprint!=saved['fingerprint']:
                if not service.refresh_uncreated(latest):
                    service.event('existing_environment_needs_review',number)
                    continue
                account=latest
                service.event('source_updated_before_creation',number)
            elif saved['environment_id'] is None:
                account=latest
            if number!=row:
                self.selected.pop(row,None)
            self.selected[number]=account
            service.scope.add([(number,account)])
            row=number
            if not service.store.begin(account.task_id,fingerprint=account.fingerprint):continue
            service.event('dispatched',row)
            yield batch.account_from_config(account.config,service.adapter.options,row=row)

    def announce(self,row,environment):
        self.service.store.bind_environment(self.selected[row].task_id,environment)
        self.service.event('environment_bound',row)

    def report(self,result):
        service=self.service;task=self.selected[result.row].task_id
        if result.environment is not None:service.store.bind_environment(task,result.environment)
        if result.outcome in ('completed','close_pending'):
            service.store.complete(task,result.environment,result.completed_on,page_creation_result=result.page_creation_result)
        else:
            service.store.stop(task,'execution_failed' if result.outcome=='failed' else 'execution_review',failed=result.outcome=='failed')
        AccountRunner(service.store,service.source,service.adapter,group_id=service.config['group_id']).deliver()
        service.event('result',result.row,outcome=result.outcome)
        batch.print_result(result)


def main(argv=None):
    parser=argparse.ArgumentParser(description='Explicit parallel production account queue')
    parser.add_argument('--config',required=True)
    parser.add_argument('--start-row',type=int,required=True)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check',action='store_true')
    mode.add_argument('--execute',action='store_true')
    args=parser.parse_args(argv)
    if args.start_row<2:parser.error('实际起始行至少2')
    try:
        config=json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
        os.environ['ADSPOWER_API_KEY']=_read_api_key_file(config['execution']['api_key_file'])
        service=Service(config,args.start_row)
        if args.check:
            accounts=service.preflight()
            print(json.dumps({'preflight_ok':True,'start_row':args.start_row,'first_rows':[r for r,_ in accounts[:batch.MAX_ACTIVE_TASKS]],
                              'candidate_window':len(accounts),'execute':False,'poll_seconds':60,
                              'max_active_tasks':batch.MAX_ACTIVE_TASKS,'batch_size':batch.MAX_ACTIVE_TASKS,
                              'batch_pause_seconds':batch.BATCH_PAUSE_SECONDS,'retry_delay_seconds':batch.AUTO_RETRY_DELAY}),flush=True)
        else:service.run()
        return 0
    except KeyboardInterrupt:
        print('账号生产队列停止，保留原记录和断点',flush=True)
        return 130
    except Exception as error:
        # 日志不输出配置、请求或网页异常原文。
        detail=str(error) if isinstance(error,(SheetError,AccountStateError)) else type(error).__name__
        print('账号生产队列停止，需要核查；'+detail,flush=True)
        return 2


if __name__=='__main__':raise SystemExit(main())
