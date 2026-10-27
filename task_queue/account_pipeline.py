"""Independent Page/ad queues; durable cross-machine ownership and paced claims."""
from dataclasses import asdict
import hashlib
import json
import re
import secrets
import time

from task_queue.account_cluster_store import ClusterError
from task_queue.sheet_accounts import SheetError, email_key, serial_number, completion_date


KINDS = {'page', 'ad'}
AD_CAPACITY = 3


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS pipeline_accounts(
            task_id TEXT PRIMARY KEY,environment TEXT NOT NULL UNIQUE,owner TEXT NOT NULL,
            payload BLOB NOT NULL,registered INTEGER NOT NULL,personal_complete INTEGER NOT NULL,
            source_closed INTEGER NOT NULL,serial TEXT,personal_completed_on TEXT,facts TEXT NOT NULL,
            checked REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_jobs(
            id TEXT PRIMARY KEY,parent_id TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,
            payload BLOB,worker TEXT,lease_id TEXT,result BLOB,reason TEXT NOT NULL DEFAULT '',
            next_report REAL NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL,updated REAL NOT NULL,UNIQUE(parent_id,kind));
        CREATE TABLE IF NOT EXISTS pipeline_environment_locks(
            environment TEXT PRIMARY KEY,parent_id TEXT NOT NULL,kind TEXT NOT NULL,
            worker TEXT NOT NULL,lease_id TEXT NOT NULL,at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_claims(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS pipeline_claims_time ON pipeline_claims(kind,at);
        CREATE TABLE IF NOT EXISTS pipeline_rates(kind TEXT PRIMARY KEY,next_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_workers(worker TEXT PRIMARY KEY,kind TEXT NOT NULL,heartbeat REAL NOT NULL,ready INTEGER NOT NULL,blocked INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS pipeline_job_history(id TEXT PRIMARY KEY,parent_id TEXT NOT NULL,payload BLOB,result BLOB,at REAL NOT NULL);
    ''')
    if 'cleanup_requested' not in {r[1] for r in db.execute('PRAGMA table_info(pipeline_jobs)')}:
        db.execute('ALTER TABLE pipeline_jobs ADD COLUMN cleanup_requested INTEGER NOT NULL DEFAULT 0')
    if 'sheet_row' not in {r[1] for r in db.execute('PRAGMA table_info(pipeline_accounts)')}:
        db.execute('ALTER TABLE pipeline_accounts ADD COLUMN sheet_row INTEGER')
    if 'claim_slot' not in {r[1] for r in db.execute('PRAGMA table_info(pipeline_jobs)')}:
        db.execute('ALTER TABLE pipeline_jobs ADD COLUMN claim_slot INTEGER NOT NULL DEFAULT 0')
    for key, value in [('page_enabled', False), ('ad_enabled', False), ('page_stop_now',False),('ad_stop_now',False),('rate_ceiling', 0), ('fallback_rate', 0)]:
        db.execute('INSERT OR IGNORE INTO pipeline_settings VALUES (?,?)', (key, json.dumps(value)))
    for kind in KINDS:
        for suffix in ('start_row','end_row'):
            db.execute('INSERT OR IGNORE INTO pipeline_settings VALUES (?,?)',(kind+'_'+suffix,'null'))


class Pipeline:
    def __init__(self, coordinator):
        self.coordinator, self.store = coordinator, coordinator.store

    def settings(self, db):
        return {r[0]: json.loads(r[1]) for r in db.execute('SELECT key,value FROM pipeline_settings')}

    def in_scope(self,kind,row_number,db):
        settings=self.settings(db);start=settings[kind+'_start_row'];end=settings[kind+'_end_row']
        return start is None or type(row_number) is int and start<=row_number<=end

    def sync_sheet_rows(self,mapping):
        """Trusted source/email task IDs map to current Sheet rows, even if proof refresh later fails."""
        if (not isinstance(mapping,dict) or len(set(mapping.values()))!=len(mapping)
                or any(not isinstance(key,str) or not re.fullmatch(r'account-[a-f0-9]{64}',key)
                       or type(row) is not int or row<2 for key,row in mapping.items())):
            raise ClusterError('来源实际行号映射无效')
        changed=0
        with self.store.tx() as db:
            for task,row in mapping.items():
                changed+=db.execute('''UPDATE pipeline_accounts SET sheet_row=? WHERE task_id=?
                    AND (sheet_row IS NULL OR sheet_row<>?)''',(row,task,row)).rowcount
        return changed

    def refresh_ad_eligibility(self):
        """A closed, identity-bound original environment may prove login even without old completion flags."""
        changed=0
        with self.store.tx() as db:
            rows=list(db.execute('''SELECT j.id,a.*,t.environment AS original_environment,t.owner AS original_owner,
                COALESCE(a.sheet_row,t.row_number) AS effective_row
                FROM pipeline_jobs j JOIN pipeline_accounts a ON a.task_id=j.parent_id
                JOIN tasks t ON t.id=a.task_id WHERE j.kind='ad' AND j.state='blocked' AND a.source_closed=1
                AND t.state NOT IN ('assigned','running')'''))
            for row in rows:
                if not self.in_scope('ad',row['effective_row'],db) or self.blocked(row['task_id'],db):continue
                if row['environment']!=row['original_environment'] or row['owner']!=row['original_owner']:continue
                source=self.store.cipher.open(row['payload'],row['task_id'])
                expected=hashlib.sha256((email_key(source['email'])+'\0'+'\0'.join(source['name'].split())).encode()).hexdigest()
                if json.loads(row['facts']).get('identity')!=expected:continue
                changed+=db.execute("UPDATE pipeline_jobs SET state='pending',reason='',updated=? WHERE id=?",
                                    (self.store.clock(),row['id'])).rowcount
        return changed

    def candidates(self,kind,db,limit=None):
        settings=self.settings(db);start=settings[kind+'_start_row'];end=settings[kind+'_end_row']
        query='''SELECT j.*,a.environment,a.owner AS source_owner,a.source_closed,a.registered,a.personal_complete,
            COALESCE(a.sheet_row,t.row_number) AS row_number
            FROM pipeline_jobs j JOIN pipeline_accounts a ON a.task_id=j.parent_id JOIN tasks t ON t.id=j.parent_id
            WHERE j.kind=? AND j.state='pending' AND a.source_closed=1
            AND t.state NOT IN ('assigned','running')
            AND NOT EXISTS(SELECT 1 FROM pipeline_environment_locks l WHERE l.environment=a.environment)
            AND (? IS NULL OR COALESCE(a.sheet_row,t.row_number) BETWEEN ? AND ?)
            ORDER BY COALESCE(a.sheet_row,t.row_number),j.created,j.id'''
        params=[kind,start,start,end]
        if limit is not None:query+=' LIMIT ?';params.append(limit)
        return db.execute(query,params).fetchall()

    def pause(self):
        with self.store.tx() as db:
            db.execute("UPDATE pipeline_settings SET value='false' WHERE key IN ('page_enabled','ad_enabled')")

    def rate(self, db):
        # Count unique personal completions, never retries. Last active hour is the historical baseline.
        latest = db.execute("SELECT max(at) FROM events WHERE event='personal_completed'").fetchone()[0]
        if latest is not None:
            anchor = latest-3600 if latest < self.store.clock()-3600 else self.store.clock()-3600
            produced = db.execute("SELECT count(DISTINCT details) FROM events WHERE event='personal_completed' AND at>?", (anchor,)).fetchone()[0]
        else:
            anchor = db.execute("SELECT max(at) FROM events WHERE event='reported'").fetchone()[0]
            produced = db.execute("SELECT count(DISTINCT row_number) FROM events WHERE event='reported' AND at>?", ((anchor or 0)-3600,)).fetchone()[0]
        settings = self.settings(db)
        rate = produced or settings['fallback_rate']
        return min(rate, settings['rate_ceiling']) if settings['rate_ceiling'] else rate

    def blocked(self, parent, db):
        return bool(db.execute('SELECT 1 FROM pipeline_environment_locks WHERE parent_id=?', (parent,)).fetchone())

    def register(self, task, source, proof):
        """Source proof must be obtained over the authenticated original-node endpoint."""
        email, name = email_key(source['email']), source['name'].strip()
        sheet_row=source.get('rowNumber')
        if sheet_row is not None and (type(sheet_row) is not int or sheet_row<2):
            raise ClusterError('来源表格行号无效')
        serial = task.get('serial')
        if serial is not None:
            serial = serial_number(str(serial))
        if not isinstance(proof.get('registered'), bool) or not isinstance(proof.get('personal_complete'), bool):
            raise ClusterError('原账号证明缺失')
        if proof['personal_complete'] and not proof['registered']:
            raise ClusterError('个人完成记录缺少注册证明')
        expected = hashlib.sha256((email+'\0'+'\0'.join(name.split())).encode()).hexdigest()
        if proof.get('identity') != expected:
            raise ClusterError('账号身份与原注册记录不一致')
        page = proof.get('page', {})
        closed = proof.get('source_closed') is True or task.get('window_closed') == 1
        complete = proof['personal_complete']
        date = proof.get('personal_completed_on')
        if date is not None:
            date = completion_date(date)
        facts = {**proof, 'source_closed': closed}
        bound = {'email': email, 'name': name}
        with self.store.tx() as db:
            live = db.execute('SELECT state,environment,owner FROM tasks WHERE id=?', (task['id'],)).fetchone()
            if (not live or live['environment'] != task['environment'] or live['owner'] != task['owner']
                    or live['state'] in {'assigned','running'}):
                raise ClusterError('来源仍在执行或归属已变化')
            if self.blocked(task['id'], db):
                raise ClusterError('原环境由其他队列占用')
            old = db.execute('SELECT environment,owner FROM pipeline_accounts WHERE task_id=?', (task['id'],)).fetchone()
            if old and (old['environment'] != task['environment'] or old['owner'] != task['owner']):
                raise ClusterError('禁止变更历史环境归属')
            db.execute('''INSERT INTO pipeline_accounts(task_id,environment,owner,payload,registered,personal_complete,
                source_closed,serial,personal_completed_on,facts,checked,sheet_row) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(task_id) DO UPDATE SET payload=excluded.payload,registered=excluded.registered,
                personal_complete=excluded.personal_complete,source_closed=excluded.source_closed,
                serial=COALESCE(excluded.serial,pipeline_accounts.serial),
                personal_completed_on=COALESCE(pipeline_accounts.personal_completed_on,excluded.personal_completed_on),
                facts=excluded.facts,checked=excluded.checked,
                sheet_row=COALESCE(excluded.sheet_row,pipeline_accounts.sheet_row)''',
                (task['id'],task['environment'],task['owner'],self.store.cipher.seal(bound,task['id']),
                 int(proof['registered']),int(complete),int(closed),serial,date,json.dumps(facts),self.store.clock(),sheet_row))
            for kind in KINDS:
                job_id = kind+'-'+task['id']
                if kind == 'ad':
                    state = 'completed' if source.get('ad_account_id') or proof.get('ad_account_id') else 'pending' if closed else 'blocked'
                    reason = '' if state in {'pending','completed'} else '等待原环境释放和关闭核查'
                else:
                    state = 'completed' if page.get('steps',{}).get('verify') == 'done' else 'manual'
                    reason = '等待个人流程完成' if not complete else '等待确认同步、名称或原主页断点'
                current = db.execute('SELECT id,state,payload FROM pipeline_jobs WHERE parent_id=? AND kind=?',(task['id'],kind)).fetchone()
                if current:
                    job_id=current['id']
                if current and (current['state'] in {'assigned','completed','unavailable','delivery','linked_delivery'}
                                or kind=='page' and current['payload'] is not None):
                    continue
                db.execute('''INSERT INTO pipeline_jobs(id,parent_id,kind,state,reason,created,updated) VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET state=excluded.state,reason=excluded.reason,updated=excluded.updated''',
                    (job_id,task['id'],kind,state,reason,self.store.clock(),self.store.clock()))
            # A source-verified ID can be delivered independently of original business success.
            if proof.get('ad_account_id') and not source.get('ad_account_id'):
                from account_creation.ad_account_id import account_id
                value = account_id(proof['ad_account_id'])
                job_id = 'ad-'+task['id']
                result = {'outcome':'verified','account_id':value,'environment':task['environment'],'window_closed':closed}
                original_delivery=(live['state']=='completed' or db.execute(
                    'SELECT 1 FROM ad_account_writebacks WHERE task_id=?',(task['id'],)).fetchone())
                if original_delivery:
                    db.execute("UPDATE pipeline_jobs SET state='linked_delivery' WHERE id=?",(job_id,))
                else:
                    db.execute("UPDATE pipeline_jobs SET state='delivery',result=? WHERE id=?",
                               (self.store.cipher.seal(result,job_id),job_id))
        # A fresh Page has positive evidence of no prior submission. Target login is proved live.
        if complete and closed and not page.get('steps') and not page.get('restriction'):
            try:
                self.prepare_page(task['id'])
            except ClusterError:
                pass

    def prepare_page(self, parent, *, page_name=None, sync_confirmed=False, not_before=0):
        from account_creation.page_completion import CompletionJob
        from account_creation.workflow_state import PAGE_STEPS
        if (isinstance(not_before,bool) or not isinstance(not_before,(int,float)) or not 0<=not_before<=1e11
                or page_name is not None and not isinstance(page_name,str)):
            raise ClusterError('主页名称或等待时间无效')
        with self.store.tx() as db:
            source = db.execute('SELECT * FROM pipeline_accounts WHERE task_id=?',(parent,)).fetchone()
            if not source or not source['personal_complete'] or not source['source_closed']:
                raise ClusterError('个人流程或原环境关闭尚未确认')
            if self.blocked(parent,db):
                raise ClusterError('环境正在被其他队列占用')
            meta = self.store.cipher.open(source['payload'],parent)
            facts = json.loads(source['facts']); page=facts.get('page',{}); steps=page.get('steps',{})
            if steps.get('verify') == 'done':
                raise ClusterError('主页已经完成，无需补建')
            restriction = page.get('restriction')
            source_step = None
            if any(s in steps for s in PAGE_STEPS[7:]):
                source_step = next((s for s in PAGE_STEPS[7:] if steps.get(s) != 'done'),None)
            fresh = not steps and not restriction and not page.get('page_id')
            if not fresh and not source_step and not restriction:
                raise ClusterError('原主页提交结果不明，须先核查，不能重新创建')
            current=db.execute("SELECT * FROM pipeline_jobs WHERE parent_id=? AND kind='page'",(parent,)).fetchone()
            if current and current['state'] in {'assigned','completed','delivery'}:
                raise ClusterError('主页任务执行中或已完成')
            if restriction in {'generic_location_name','already_managed_page_name'} and not page_name:
                raise ClusterError('名称被拒绝，需明确填写本次新主页名称')
            job_id=current['id'] if current else 'page-'+parent
            if current and current['payload']:
                old_spec=self.store.cipher.open(current['payload'],current['id'])
                if (current['state']=='unavailable' or old_spec.get('page_name')!=(page_name or meta['name']).strip()
                        or old_spec.get('not_before')!=not_before or old_spec.get('source_refusal')!=('not_attempted' if fresh else restriction)):
                    new_id='page-'+parent+'-'+secrets.token_hex(6)
                    db.execute('INSERT OR IGNORE INTO pipeline_job_history VALUES (?,?,?,?,?)',
                               (current['id'],parent,current['payload'],current['result'],self.store.clock()))
                    db.execute('UPDATE pipeline_jobs SET id=?,result=NULL,worker=NULL,lease_id=NULL WHERE id=?',(new_id,current['id']))
                    job_id=new_id
            job = CompletionJob(job_id,parent,source['environment'],meta['name'],
                (page_name or meta['name']).strip(),'resume' if source_step else 'create',True,bool(sync_confirmed),True,
                source_refusal='not_attempted' if fresh else restriction,previous_page_name=meta.get('last_page_name',meta['name']),
                source_step=source_step,expected_page_id=page.get('page_id'),not_before=not_before)
            try:
                job.validate(now=max(time.time(),not_before),require_sync=False)
            except Exception as error:
                raise ClusterError(str(error)) from None
            db.execute("UPDATE pipeline_jobs SET payload=?,state='pending',reason='',updated=? WHERE id=?",
                       (self.store.cipher.seal(asdict(job),job.job_id),self.store.clock(),job.job_id))

    def claim(self, kind, worker, *, eligible=None, slot=0):
        if kind not in KINDS or type(slot) is not int or not 0<=slot<(AD_CAPACITY if kind=='ad' else 1):
            raise ClusterError('队列无效')
        with self.store.tx() as db:
            if not self.settings(db)[kind+'_enabled']:
                return None
            held=list(db.execute('''SELECT j.* FROM pipeline_environment_locks l JOIN pipeline_jobs j
                ON j.parent_id=l.parent_id AND j.kind=l.kind AND j.lease_id=l.lease_id
                WHERE l.worker=?''',(worker,)))
            for row in held:
                if row['claim_slot']==slot:
                    # Each stable slot replays its own immutable lease; unknown closes still occupy it.
                    return self._payload(row,db) if row['state']=='assigned' else None
            if len(held)>=(AD_CAPACITY if kind=='ad' else 1):
                return None
            now=self.store.clock()
            # Historical ID collection runs independently of personal-account production.
            # Page creation retains both the hourly quota and smooth claim spacing.
            rate=self.rate(db) if kind=='page' else None
            if kind=='page':
                last=db.execute('SELECT max(at) FROM pipeline_claims WHERE kind=?',(kind,)).fetchone()[0]
                used=db.execute('SELECT count(*) FROM pipeline_claims WHERE kind=? AND at>?',(kind,now-3600)).fetchone()[0]
                if not rate or used>=rate or last is not None and last+3600/rate>now:
                    return None
            rows=self.candidates(kind,db)
            for row in rows:
                if eligible is not None and row['parent_id'] not in eligible:
                    continue
                if kind=='page' and (not row['personal_complete'] or not row['payload']):
                    continue
                if kind=='page':
                    spec=self.store.cipher.open(row['payload'],row['id'])
                    if spec.get('not_before',0)>now:
                        continue
                lease=secrets.token_hex(24)
                db.execute('INSERT INTO pipeline_environment_locks VALUES (?,?,?,?,?,?)',
                           (row['environment'],row['parent_id'],kind,worker,lease,now))
                db.execute("UPDATE pipeline_jobs SET state='assigned',worker=?,lease_id=?,claim_slot=?,updated=? WHERE id=?",
                           (worker,lease,slot,now,row['id']))
                db.execute('INSERT INTO pipeline_claims(kind,at) VALUES (?,?)',(kind,now))
                if rate is not None:
                    db.execute('INSERT INTO pipeline_rates VALUES (?,?) ON CONFLICT(kind) DO UPDATE SET next_at=excluded.next_at',
                               (kind,now+3600/rate))
                return self._payload(db.execute('SELECT * FROM pipeline_jobs WHERE id=?',(row['id'],)).fetchone(),db)
            return None

    def _payload(self,row,db):
        if row is None:
            return None
        source=db.execute('SELECT * FROM pipeline_accounts WHERE task_id=?',(row['parent_id'],)).fetchone()
        meta=self.store.cipher.open(source['payload'],row['parent_id'])
        facts=json.loads(source['facts'])
        job=(self.store.cipher.open(row['payload'],row['id']) if row['kind']=='page' else
             {'job_id':row['id'],'parent_id':row['parent_id'],'environment':source['environment'],
              'email':meta['email'],'account_name':meta['name'],'registered':bool(source['registered']),
              'allow_login_probe':True,'registration_status':facts.get('registration_status','submitted_needs_review'),
              'two_factor_enabled':facts.get('two_factor_enabled') is True or bool(source['personal_complete'])})
        # Email is metadata for exact AdsPower remark verification, outside the Page job binding.
        return {'job':job,'email':meta['email'],'lease_id':row['lease_id'],'source_owner':source['owner'],
                'slot':row['claim_slot']}

    def lease(self,kind,worker,data):
        with self.store.tx() as db:
            row=db.execute('SELECT * FROM pipeline_environment_locks WHERE environment=?',(data.get('environment'),)).fetchone()
            job=(db.execute('SELECT id FROM pipeline_jobs WHERE parent_id=? AND kind=? AND worker=? AND lease_id=?',
                            (row['parent_id'],kind,worker,data.get('lease_id'))).fetchone() if row else None)
            owned=bool(row and row['worker']==worker and row['kind']==kind and row['lease_id']==data.get('lease_id')
                       and job and job['id']==data.get('job_id') and not self.settings(db)[kind+'_stop_now'])
            if owned:
                db.execute('UPDATE pipeline_environment_locks SET at=? WHERE environment=?',(self.store.clock(),row['environment']))
            return {'owned':owned,'node_id':worker,'job_id':data.get('job_id'),
                    'environment':data.get('environment'),'lease_id':data.get('lease_id')}

    def result(self,kind,worker,data):
        from account_creation.ad_account_id import account_id
        if kind not in KINDS or data.get('outcome') not in {'verified','completed','unavailable','review'}:
            raise ClusterError('后续任务结果无效')
        if kind=='page' and data.get('outcome')=='verified' or kind=='ad' and data.get('outcome')=='completed':
            raise ClusterError('结果类型与队列不一致')
        with self.store.tx() as db:
            row=db.execute('SELECT * FROM pipeline_jobs WHERE id=?',(data.get('job_id'),)).fetchone()
            if not row or row['kind']!=kind or row['worker']!=worker or row['lease_id']!=data.get('lease_id'):
                raise ClusterError('后续任务归属或批次不一致')
            source=db.execute('SELECT * FROM pipeline_accounts WHERE task_id=?',(row['parent_id'],)).fetchone()
            if source['environment']!=data.get('environment'):
                raise ClusterError('后续结果环境不一致')
            if row['result'] is not None:
                if self.store.cipher.open(row['result'],row['id'])!=data:
                    raise ClusterError('同一租约的结果冲突')
                return {'accepted':True}
            if kind=='ad' and data['outcome']=='verified':
                value=account_id(data.get('account_id'))
                old=db.execute('SELECT * FROM ad_account_results WHERE task_id=?',(row['parent_id'],)).fetchone()
                if old and (old['environment']!=source['environment'] or old['account_id'] and old['account_id']!=value):
                    raise ClusterError('采集ID与原已核实结果冲突')
                db.execute('INSERT OR REPLACE INTO ad_account_results VALUES (?,?,?,?,?)',
                           (row['parent_id'],source['environment'],'verified',value,''))
            if kind=='page' and data['outcome']=='completed':
                if not isinstance(data.get('page_id'),str) or not re.fullmatch(r'[1-9][0-9]*',data['page_id']):
                    raise ClusterError('主页结果缺少已核实ID')
                completion_date(data.get('completed_on'))
            if kind=='page' and data['outcome']=='unavailable':
                from account_creation.page_restriction import RESTRICTIONS
                if data.get('restriction') not in RESTRICTIONS:
                    raise ClusterError('主页拒绝结果缺少明确原因')
                from account_creation.workflow_state import PAGE_STEPS
                facts=json.loads(source['facts'])
                facts['page']={'steps':{**dict.fromkeys(PAGE_STEPS[:6],'done'),'submit':'attempting'},
                               'restriction':data['restriction'],'page_id':None}
                metadata=self.store.cipher.open(source['payload'],row['parent_id'])
                metadata['last_page_name']=self.store.cipher.open(row['payload'],row['id'])['page_name']
                db.execute('UPDATE pipeline_accounts SET facts=?,payload=? WHERE task_id=?',
                           (json.dumps(facts),self.store.cipher.seal(metadata,row['parent_id']),row['parent_id']))
            delivery=data['outcome'] in {'verified','completed','unavailable'} and (kind=='page' or data['outcome']=='verified')
            state='delivery' if delivery else 'unavailable' if data['outcome']=='unavailable' else 'manual'
            reason='' if data.get('window_closed') is True else '原窗口关闭未确认，保留跨机器占用'
            if kind=='ad' and data['outcome'] in {'review','unavailable'}:
                from account_creation.ad_account_id import FAILURE_LABELS
                from account_creation.login_recovery import REASONS
                label=REASONS.get(data.get('reason')) or FAILURE_LABELS.get(data.get('reason'))
                if data.get('api_diagnostic'):
                    from account_creation.api_diagnostics import ApiDiagnostic
                    label=ApiDiagnostic.decode(data['api_diagnostic']).describe()
                if not label:
                    label={'environment_identity':'原环境账号资料核查失败','open_environment':'原环境打开失败',
                           'browser_connection':'浏览器控制通道连接失败','collect_ad_id':'广告ID采集待核查'}.get(
                               str(data.get('reason','')).split(':',1)[0],'广告ID采集结果待核查')
                hints={'kernel':'浏览器内核','download':'下载','permission':'环境权限','already_open':'环境已被占用',
                       'parameters':'接口参数','synchronization':'环境同步','not_found':'原环境不存在',
                       'upgrade':'版本更新','network':'网络或代理','login':'AdsPower登录状态'}
                suffix=[hints[h] for h in data.get('startup_hints',[]) if isinstance(h,str) and h in hints]
                if suffix:label+='；相关项：'+'、'.join(suffix)
                reason=reason+'；'+label if reason else label
            db.execute('UPDATE pipeline_jobs SET state=?,result=?,reason=?,updated=? WHERE id=?',
                       (state,self.store.cipher.seal(data,row['id']),reason,self.store.clock(),row['id']))
            if data.get('window_closed') is True:
                db.execute('DELETE FROM pipeline_environment_locks WHERE environment=? AND lease_id=?',
                           (source['environment'],row['lease_id']))
            return {'accepted':True}

    def control(self,action,kind=None,tasks=None,**options):
        if action=='pause_all':
            return self.pause()
        if action=='stop_all':
            with self.store.tx() as db:
                db.execute("UPDATE pipeline_settings SET value='false' WHERE key IN ('page_enabled','ad_enabled')")
                db.execute("UPDATE pipeline_settings SET value='true' WHERE key IN ('page_stop_now','ad_stop_now')")
            return
        if action=='scope' and kind in KINDS:
            start,end=options.get('start'),options.get('end')
            if not (start is None and end is None) and not (
                    type(start) is int and type(end) is int and 2<=start<=end<=1000000):
                raise ClusterError('请填写有效的起止行号，或同时留空表示全部历史')
            with self.store.tx() as db:
                if self.settings(db)[kind+'_enabled'] or db.execute(
                        'SELECT 1 FROM pipeline_environment_locks WHERE kind=?',(kind,)).fetchone():
                    raise ClusterError('请先暂停当前队列并等待环境释放，再修改范围')
                for suffix,value in [('start_row',start),('end_row',end)]:
                    db.execute('UPDATE pipeline_settings SET value=? WHERE key=?',
                               (json.dumps(value),kind+'_'+suffix))
            return
        if action in {'start','pause'} and kind in KINDS:
            with self.store.tx() as db:
                db.execute('UPDATE pipeline_settings SET value=? WHERE key=?',(json.dumps(action=='start'),kind+'_enabled'))
                if action=='start':
                    db.execute("UPDATE pipeline_settings SET value='false' WHERE key=?",(kind+'_stop_now',))
            return
        if action=='rate':
            value=options.get('rate',0)
            if type(value) is not int or not 0<=value<=10000:
                raise ClusterError('限速须为0至10000，0表示按个号实际速度')
            with self.store.tx() as db:
                db.execute('UPDATE pipeline_settings SET value=? WHERE key=?',(json.dumps(value),'rate_ceiling'))
            return
        if action=='close' and kind in KINDS and isinstance(tasks,list):
            with self.store.tx() as db:
                for job_id in tasks:
                    db.execute('''UPDATE pipeline_jobs SET cleanup_requested=1 WHERE id=? AND kind=?
                        AND EXISTS(SELECT 1 FROM pipeline_environment_locks l WHERE l.parent_id=pipeline_jobs.parent_id)''',(job_id,kind))
            return
        if action=='retry' and kind in KINDS and isinstance(tasks,list):
            with self.store.tx() as db:
                for job_id in tasks:
                    row=db.execute('SELECT * FROM pipeline_jobs WHERE id=? AND kind=?',(job_id,kind)).fetchone()
                    if not row or row['state'] not in {'manual','unavailable','blocked'} or self.blocked(row['parent_id'],db):
                        continue
                    if kind=='page' and row['state']=='unavailable':
                        # A new Page attempt needs an explicit name/wait decision and a new job identity.
                        continue
                    source=db.execute('SELECT * FROM pipeline_accounts WHERE task_id=?',(row['parent_id'],)).fetchone()
                    if not source['source_closed'] or kind=='page' and not row['payload']:
                        continue
                    db.execute("UPDATE pipeline_jobs SET state='pending',result=NULL,lease_id=NULL,worker=NULL,reason='',updated=? WHERE id=?",
                               (self.store.clock(),job_id))
            return
        raise ClusterError('队列操作无效')

    def cleanup(self,kind,worker,data,*,closed=False):
        with self.store.tx() as db:
            if not closed:
                return {'tasks':[{'job_id':r['id'],'environment':r['environment'],'lease_id':r['lease_id']}
                    for r in db.execute('''SELECT j.id,l.environment,l.lease_id FROM pipeline_jobs j
                        JOIN pipeline_environment_locks l ON l.parent_id=j.parent_id
                        WHERE j.kind=? AND j.worker=? AND j.cleanup_requested=1''',(kind,worker))]}
            row=db.execute('''SELECT j.id,l.environment,l.lease_id FROM pipeline_jobs j
                JOIN pipeline_environment_locks l ON l.parent_id=j.parent_id
                WHERE j.id=? AND j.kind=? AND j.worker=? AND j.cleanup_requested=1''',
                (data.get('job_id'),kind,worker)).fetchone()
            if not row or row['environment']!=data.get('environment') or row['lease_id']!=data.get('lease_id'):
                raise ClusterError('关闭核查与原租约不符')
            if data.get('window_closed') is True:
                db.execute('DELETE FROM pipeline_environment_locks WHERE environment=? AND lease_id=?',
                           (row['environment'],row['lease_id']))
                db.execute("UPDATE pipeline_jobs SET cleanup_requested=0,reason='' WHERE id=?",(row['id'],))
                db.execute("UPDATE pipeline_jobs SET state='manual',reason='中断窗口已关闭，等待明确重试' WHERE id=? AND state='assigned'",(row['id'],))
            else:
                db.execute('UPDATE pipeline_jobs SET cleanup_requested=0 WHERE id=?',(row['id'],))
            return {'accepted':True}

    def heartbeat(self,kind,worker,data):
        with self.store.tx() as db:
            db.execute('''INSERT INTO pipeline_workers VALUES (?,?,?,?,?) ON CONFLICT(worker) DO UPDATE SET
                heartbeat=excluded.heartbeat,ready=excluded.ready,blocked=excluded.blocked''',
                (worker,kind,self.store.clock(),int(data.get('ready') is True),int(data.get('blocked') is True)))
        return {'ok':True}

    def deliver(self,sheet):
        with self.store.tx() as db:
            rows=[dict(r) for r in db.execute('''SELECT j.*,a.payload AS account_payload,a.serial,a.environment,
                COALESCE(a.sheet_row,t.row_number) AS row_number
                FROM pipeline_jobs j JOIN pipeline_accounts a ON a.task_id=j.parent_id JOIN tasks t ON t.id=j.parent_id
                WHERE j.state='delivery' AND j.next_report<=?''',(self.store.clock(),))]
        for row in rows:
            try:
                if row['worker'] is None:
                    with self.store.tx() as db:
                        if (not self.settings(db)[row['kind']+'_enabled']
                                or not self.in_scope(row['kind'],row['row_number'],db)):
                            continue
                data=self.store.cipher.open(row['result'],row['id'])
                source=self.store.cipher.open(row['account_payload'],row['parent_id'])
                if data['environment']!=row['environment']:
                    raise ClusterError('回填环境不匹配')
                if row['kind']=='ad':
                    sheet.write_failed_ad_account_id(source['email'],data['account_id'],row['serial'])
                else:
                    sheet.write_page_result(source['email'],row['serial'],
                                            '' if data['outcome']=='completed' else '无法创建主页')
                with self.store.tx() as db:
                    db.execute("UPDATE pipeline_jobs SET state=?,updated=? WHERE id=? AND state='delivery'",
                               ('completed' if data['outcome'] in {'completed','verified'} else 'unavailable',self.store.clock(),row['id']))
            except Exception:
                with self.store.tx() as db:
                    db.execute('UPDATE pipeline_jobs SET attempts=attempts+1,next_report=? WHERE id=?',
                               (self.store.clock()+30,row['id']))

    def snapshot(self,page=1,kind='page'):
        if kind not in KINDS or type(page) is not int or page<1:
            raise ClusterError('队列页码无效')
        with self.store.tx() as db:
            settings=self.settings(db)
            counts={k:dict(db.execute('''SELECT j.state,count(*) FROM pipeline_jobs j JOIN tasks t ON t.id=j.parent_id
                JOIN pipeline_accounts a ON a.task_id=j.parent_id
                WHERE j.kind=? AND (? IS NULL OR COALESCE(a.sheet_row,t.row_number) BETWEEN ? AND ?) GROUP BY j.state''',
                (k,settings[k+'_start_row'],settings[k+'_start_row'],settings[k+'_end_row']))) for k in KINDS}
            total=sum(counts[kind].values())
            pages=max(1,(total+99)//100);page=min(page,pages)
            rows=[dict(r) for r in db.execute('''SELECT j.id,j.parent_id,j.kind,j.state,j.worker,j.reason,j.updated,j.claim_slot,
                COALESCE(a.sheet_row,t.row_number) AS row_number,a.serial,a.registered,a.personal_complete,a.source_closed
                FROM pipeline_jobs j JOIN pipeline_accounts a ON a.task_id=j.parent_id JOIN tasks t ON t.id=j.parent_id
                WHERE j.kind=? AND (? IS NULL OR COALESCE(a.sheet_row,t.row_number) BETWEEN ? AND ?)
                ORDER BY COALESCE(a.sheet_row,t.row_number) LIMIT 100 OFFSET ?''',
                (kind,settings[kind+'_start_row'],settings[kind+'_start_row'],settings[kind+'_end_row'],(page-1)*100))]
            return {'settings':self.settings(db),'rate_per_hour':self.rate(db) if kind=='page' else None,
                    'rate_limited':kind=='page','capacity':AD_CAPACITY if kind=='ad' else 1,'counts':counts,'jobs':rows,
                    'pagination':{'page':page,'pages':pages,'total':total},
                    'workers':[dict(r) for r in db.execute('SELECT * FROM pipeline_workers')],
                    'held_environments':db.execute('SELECT count(*) FROM pipeline_environment_locks').fetchone()[0]}
