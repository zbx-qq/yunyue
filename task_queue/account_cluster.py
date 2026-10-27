"""Authenticated LAN dashboard and central task ownership. Starts paused by default."""
import argparse
from contextlib import closing
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import ssl
import threading
import time
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server

from flask import Flask, jsonify, request, session, redirect, send_file
import requests

from task_queue.account_cluster_store import ClusterStore, ClusterError
from task_queue.sheet_accounts import SheetClient, SheetError, email_key, account_from_row


class ShifterSource(SheetClient):
    def __init__(self, google, shifter, scope, *, session=None):
        super().__init__(**google, session=session)
        self.shifter, self.scope = shifter, scope

    def entries(self, *, wanted=None, excluded=(), limit=100):
        start, end = self.scope['start_row'], self.scope['end_row']
        if start is None or end is None:
            return [], []
        offset, total, selected, invalid, seen = 0, None, [], [], set()
        while True:
            data = self.call('read_pending', limit=100, offset=offset)
            rows, count, more = data.get('rows'), data.get('total'), data.get('hasMore')
            if (not isinstance(rows, list) or type(count) is not int or count < 0
                    or type(more) is not bool or data.get('offset') != offset
                    or total is not None and count != total):
                raise SheetError('来源分页变化，本轮不领取新任务')
            total = count
            for row in rows:
                number = row.get('rowNumber')
                if type(number) is not int or number < 2:
                    raise SheetError('来源行号无效')
                if number > end:
                    return selected, invalid
                if number < start:
                    continue
                try:
                    email = email_key(row.get('email'))
                    task = 'account-' + hashlib.sha256((self.source + '\0' + email).encode()).hexdigest()
                    if task in seen:
                        invalid.append((number, '同邮箱任务已出现，未重复分配'))
                        continue
                    seen.add(task)
                    if task in excluded or wanted is not None and task not in wanted:
                        continue
                    sid = hashlib.sha256((self.shifter['session_namespace'] + task).encode()).hexdigest()[:24]
                    username = f"{self.shifter['base_user']}-country-us-sid-{sid}-ttl-1800"
                    proxy = f"{self.shifter['host']}:443:{username}:{self.shifter['password']}"
                    account = account_from_row(self.source, {**row, 'proxy': proxy}, group_id='0')
                    selected.append((number, account))
                except SheetError as error:
                    invalid.append((number, str(error)))
                    continue
                if len(selected) >= limit or wanted is not None and wanted <= {a.task_id for _, a in selected}:
                    return selected, invalid
            offset += len(rows)
            if offset > total or more and (not rows or offset >= total) or not more and offset != total:
                raise SheetError('来源分页不完整，本轮不领取新任务')
            if not more:
                return selected, invalid


class Coordinator:
    def __init__(self, config, *, store=None, source_factory=ShifterSource):
        self.config = config
        self.store = store or ClusterStore(config['database'])
        self.source_factory = source_factory
        self.claim_lock = threading.RLock()
        self.stopping = threading.Event()
        from task_queue.account_pipeline import Pipeline
        self.pipeline = Pipeline(self)

    def original_node_call(self,node,path,data):
        details=self.config['nodes'].get(node)
        if not details:
            raise ClusterError('原节点未配置')
        with requests.Session() as session:
            session.trust_env=False
            response=session.post(details['url']+path,json=data,
                headers={'Authorization':'Bearer '+details['token']},verify=self.config['tls_certificate'],timeout=(5,30))
            if response.status_code!=200:
                raise ClusterError('原节点暂时无法核查')
            return response.json()

    def prepare_followups(self,kind=None):
        if kind is not None and kind not in {'page','ad'}:
            raise ClusterError('队列无效')
        sheet=SheetClient(**self.config['google'])
        sources={email_key(r['email']):r for r in sheet.read_rows()}
        by_task={'account-'+hashlib.sha256((sheet.source+'\0'+email).encode()).hexdigest():row for email,row in sources.items()}
        row_updates=self.pipeline.sync_sheet_rows({task:row['rowNumber'] for task,row in by_task.items()
                                                   if type(row.get('rowNumber')) is int})
        with self.store.tx() as db:
            scope=self.pipeline.settings(db)
            tasks=[dict(r) for r in db.execute('''SELECT t.*,r.window_closed FROM tasks t
                LEFT JOIN recovery r ON r.task_id=t.id WHERE t.environment IS NOT NULL
                AND t.state NOT IN ('assigned','running')''')]
        grouped={};blocked=prepared=outside=0
        for task in tasks:
            source=by_task.get(task['id'])
            if source is None:
                blocked+=1;continue
            if kind is not None:
                start,end=scope[kind+'_start_row'],scope[kind+'_end_row']
                number=source.get('rowNumber',task['row_number'])
                included=start is None or type(number) is int and start<=number<=end
                if not included:
                    outside+=1;continue
            # A source-bound task ID uniquely identifies an email; names are verified by the original node.
            grouped.setdefault(task['owner'],[]).append((task,source))
        for owner,items in grouped.items():
            for offset in range(0,len(items),100):
                part=items[offset:offset+100]
                try:
                    response=self.original_node_call(owner,'/pipeline/proofs',{'items':[
                        {'id':t['id'],'environment':t['environment'],'email':s['email'],'name':s['name']} for t,s in part]})
                    proofs={r['id']:r.get('proof') for r in response.get('results',[])}
                except Exception:
                    blocked+=len(part);continue
                for task,source in part:
                    try:
                        if not proofs.get(task['id']):
                            raise ClusterError('原断点未核对')
                        proof=proofs[task['id']]
                        if kind=='ad' and not proof.get('source_closed') and task.get('window_closed')!=1:
                            closed=self.original_node_call(owner,'/pipeline/source-closed',{'environment':task['environment']})
                            if closed.get('closed') is True:proof={**proof,'source_closed':True}
                        self.pipeline.register(task,source,proof);prepared+=1
                    except Exception:
                        blocked+=1
        if kind=='ad':self.pipeline.refresh_ad_eligibility()
        return {'prepared':prepared,'blocked':blocked,'outside_scope':outside,'row_updates':row_updates}

    def refresh_ad_closures(self):
        """Reconcile stale closure flags from authenticated original-node observations only."""
        with self.store.tx() as db:
            rows=[dict(r) for r in db.execute('''SELECT a.task_id,a.environment,a.owner,
                COALESCE(a.sheet_row,t.row_number) AS effective_row FROM pipeline_accounts a JOIN tasks t ON t.id=a.task_id
                WHERE a.source_closed=0 AND a.environment=t.environment AND a.owner=t.owner
                AND t.state NOT IN ('assigned','running')''') if self.pipeline.in_scope('ad',r['effective_row'],db)]
        confirmed=0
        for row in rows:
            try:
                if self.original_node_call(row['owner'],'/pipeline/source-closed',{'environment':row['environment']}).get('closed') is not True:
                    continue
                with self.store.tx() as db:
                    live=db.execute('SELECT * FROM tasks WHERE id=?',(row['task_id'],)).fetchone()
                    if (not live or live['state'] in {'assigned','running'} or live['environment']!=row['environment']
                            or live['owner']!=row['owner'] or self.pipeline.blocked(row['task_id'],db)):continue
                    confirmed+=db.execute('UPDATE pipeline_accounts SET source_closed=1 WHERE task_id=? AND environment=?',
                                          (row['task_id'],row['environment'])).rowcount
            except Exception:continue
        return {'checked':len(rows),'confirmed_closed':confirmed}

    def claim_followup(self,kind,worker,*,slot=0):
        from task_queue.account_pipeline import AD_CAPACITY
        if type(slot) is not int or not 0<=slot<(AD_CAPACITY if kind=='ad' else 1):
            raise ClusterError('队列窗口编号无效')
        with self.store.tx() as db:
            if not self.pipeline.settings(db)[kind+'_enabled']:
                return None
            existing=db.execute("SELECT 1 FROM pipeline_jobs WHERE worker=? AND state='assigned' AND claim_slot=?",(worker,slot)).fetchone()
            candidates=[dict(r) for r in self.pipeline.candidates(kind,db,limit=20)]
        if existing:
            return self.pipeline.claim(kind,worker,slot=slot)
        eligible=set()
        for row in candidates:
            try:
                if self.original_node_call(row['source_owner'],'/pipeline/source-closed',{'environment':row['environment']}).get('closed') is True:
                    eligible.add(row['parent_id']);break
            except Exception:
                continue
        return self.pipeline.claim(kind,worker,eligible=eligible,slot=slot)

    def source(self):
        return self.source_factory(self.config['google'], self.config['shifter'], self.store.settings())

    def sync(self):
        with self.claim_lock:
            with self.store.tx() as db:
                excluded = {r[0] for r in db.execute("SELECT id FROM tasks WHERE state!='pending'")}
            entries, invalid = self.source().entries(excluded=excluded)
            self.store.ingest(entries)
            for number, reason in invalid:
                self.store.event('source_row_invalid', row=number, reason=reason)
            return {'count': len(entries), 'invalid_rows': [n for n, _ in invalid]}

    def claim(self, node, request_id):
        with self.claim_lock:
            active = self.store.active(node)
            if active:
                return active if all(t['batch_id'] == request_id for t in active) else []
            settings = self.store.settings()
            if not (settings['enabled'] or settings['recovery_enabled']):
                return []
            candidates = self.store.peek(node)
            if not candidates and settings['enabled']:
                self.sync()
                candidates = self.store.peek(node)
            original = {r['id'] for r in candidates if r['environment'] or r.get('recovery_mode')}
            wanted = {r['id'] for r in candidates} - original
            if not candidates:
                return []
            entries, invalid = self.source().entries(wanted=wanted, limit=3) if wanted else ([], [])
            self.store.ingest(entries)
            for number, reason in invalid:
                self.store.event('source_row_invalid', row=number, reason=reason)
            valid = {a.task_id for _, a in entries} | original
            with self.store.tx() as db:
                for task in wanted - valid:
                    db.execute("UPDATE tasks SET state='review',reason='来源不再符合待创建条件',updated=? WHERE id=? AND state='pending'", (time.time(), task))
            tasks = self.store.claim(node, request_id, valid)
            for task in tasks:
                self.store.event('assigned', node=node, row=task['row'])
            return tasks

    def deliver(self):
        with self.store.tx() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM tasks WHERE state='completed' AND next_report<=?", (time.time(),))]
        sheet = SheetClient(**self.config['google'])
        for row in rows:
            try:
                payload = self.store.cipher.open(row['payload'], row['id'])
                sheet.write_result(payload['email'], row['serial'], row['completed_on'], page_creation_result=row['page_result'])
                with self.store.tx() as db:
                    ad = db.execute('SELECT * FROM ad_account_results WHERE task_id=?', (row['id'],)).fetchone()
                if ad and ad['status'] == 'verified':
                    if ad['environment'] != row['environment']:
                        raise ClusterError('广告账户环境绑定不一致')
                    sheet.write_ad_account_id(payload['email'], ad['account_id'], row['serial'])
                    with self.store.tx() as db:
                        db.execute("UPDATE pipeline_jobs SET state='completed' WHERE parent_id=? AND kind='ad' AND state='linked_delivery'",(row['id'],))
                with self.store.tx() as db:
                    db.execute('DELETE FROM ad_account_writebacks WHERE task_id=?', (row['id'],))
                    close_pending = db.execute('SELECT 1 FROM pending_closures WHERE task_id=?', (row['id'],)).fetchone()
                    db.execute("UPDATE tasks SET state=?,payload=CASE WHEN ? THEN payload ELSE NULL END,updated=? WHERE id=? AND state='completed'",
                               ('close_pending' if close_pending else 'reported', bool(close_pending), time.time(), row['id']))
                self.store.event('reported', node=row['owner'], row=row['row_number'])
            except Exception:
                with self.store.tx() as db:
                    db.execute('UPDATE tasks SET report_attempts=report_attempts+1,next_report=? WHERE id=?', (time.time() + 30, row['id']))
                self.store.event('writeback_pending', node=row['owner'], row=row['row_number'])
        self.deliver_failed_ad_ids(sheet)
        self.pipeline.deliver(sheet)

    def deliver_failed_ad_ids(self, sheet):
        # Separate durable writeback queue: a captured ID never turns a failed task into success.
        with self.store.tx() as db:
            rows = [dict(r) for r in db.execute('''SELECT t.id,t.payload,t.environment,t.serial,t.owner,t.row_number,
                a.environment AS ad_environment,a.account_id,w.account_id AS pending_id FROM tasks t
                JOIN ad_account_results a ON a.task_id=t.id JOIN ad_account_writebacks w ON w.task_id=t.id
                WHERE t.state IN ('failed','review') AND a.status='verified' AND w.next_report<=?''', (time.time(),))]
        for row in rows:
            try:
                if row['environment'] != row['ad_environment'] or row['account_id'] != row['pending_id']:
                    raise ClusterError('广告账户环境绑定不一致')
                payload = self.store.cipher.open(row['payload'], row['id'])
                sheet.write_failed_ad_account_id(payload['email'], row['account_id'], row['serial'])
                with self.store.tx() as db:
                    db.execute("UPDATE pipeline_jobs SET state='completed' WHERE parent_id=? AND kind='ad' AND state='linked_delivery'",(row['id'],))
                    db.execute('DELETE FROM ad_account_writebacks WHERE task_id=? AND account_id=?',
                               (row['id'], row['account_id']))
                self.store.event('ad_id_reported', node=row['owner'], row=row['row_number'])
            except Exception:
                with self.store.tx() as db:
                    db.execute('UPDATE ad_account_writebacks SET attempts=attempts+1,next_report=? WHERE task_id=?',
                               (time.time() + 30, row['id']))
                self.store.event('ad_id_writeback_pending', node=row['owner'], row=row['row_number'])

    def background(self):
        while not self.stopping.wait(15):
            try:
                self.deliver()
                settings = self.store.settings()
                if settings['enabled'] and time.time() - settings['last_sync'] > 60:
                    self.sync()
            except SheetError as error:
                self.store.source_error(str(error))
            except Exception:
                self.store.source_error('来源同步待恢复，保留全部原任务')


def create_app(coordinator):
    app = Flask(__name__)
    config, store = coordinator.config, coordinator.store
    app.secret_key = config['session_secret']
    app.config.update(MAX_CONTENT_LENGTH=8 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict', SESSION_COOKIE_SECURE=True)

    def worker_id():
        supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
        for node, details in config['nodes'].items():
            if hmac.compare_digest(supplied, details['token']):
                return node
        return None

    @app.before_request
    def authenticate():
        if request.path in {'/login', '/health'}:
            return
        if request.path.startswith(('/worker/','/page-worker/','/ad-worker/')):
            if worker_id() is None:
                return jsonify(error='节点认证失败'), 401
            expected='node13' if request.path.startswith('/page-worker/') else 'node201' if request.path.startswith('/ad-worker/') else None
            if expected and worker_id()!=expected or not expected and worker_id() in {'node13','node201'}:
                return jsonify(error='节点业务入口不匹配'),403
            return
        if not config.get('dashboard_login_required', True):
            if not session.get('csrf'):
                session['csrf'] = secrets.token_urlsafe(24)
        elif not session.get('admin'):
            return redirect('/login') if request.method == 'GET' else (jsonify(error='请先登录'), 401)
        if request.method != 'GET' and not hmac.compare_digest(request.headers.get('X-CSRF-Token', ''), session.get('csrf', 'missing')):
            return jsonify(error='操作会话已失效，请刷新页面'), 403

    @app.errorhandler(ClusterError)
    @app.errorhandler(SheetError)
    def known_error(error):
        return jsonify(error=str(error)), 409

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if not config.get('dashboard_login_required', True):
            return redirect('/')
        if request.method == 'POST' and hmac.compare_digest(request.form.get('password', ''), config['dashboard_password']):
            session.clear()
            session.update(admin=True, csrf=secrets.token_urlsafe(24))
            return redirect('/')
        return '<meta charset="utf-8"><title>云跃账号创建</title><body style="background:#f3f5f8;font-family:Arial;padding:12vh 12vw"><h1>云跃账号创建</h1><p>输入管理密码</p><form method="post"><input type="password" name="password" autofocus required style="padding:12px"><button style="padding:12px">登录</button></form></body>'

    @app.get('/health')
    def health():
        return jsonify(ok=True, service='account-cluster', execution_enabled=store.settings()['enabled'])

    @app.get('/')
    def dashboard():
        return send_file(Path(__file__).with_name('account_cluster.html'))

    @app.get('/api/status')
    def status():
        try:
            page = int(request.args.get('page', '1'))
        except ValueError:
            raise ClusterError('页码无效') from None
        data = store.snapshot(page, request.args.get('filter', 'all'))
        data['csrf'] = session['csrf']
        for node in data['nodes']:
            node['label'] = config['nodes'].get(node['id'], {}).get('label', node['id'])
        return jsonify(data)

    @app.post('/api/control')
    def control():
        data = request.get_json() or {}
        action = data.get('action')
        if action == 'scope':
            with coordinator.claim_lock:
                store.configure(data.get('start'), data.get('end'))
                result = coordinator.sync()
                store.event('scope_prepared')
                return jsonify(ok=True, **result)
        if action in {'retry', 'retry_selected', 'retry_all'}:
            if action == 'retry_selected' and not isinstance(data.get('tasks'), list):
                raise ClusterError('请选择要恢复的任务')
            result = store.retry_many(None if action == 'retry_all' else
                                      [data.get('task')] if action == 'retry' else data.get('tasks'))
            store.event('control_recovery', **result)
            return jsonify(ok=True, **result)
        else:
            # Stop controls must not wait behind a slow Google request.
            store.control(action, data.get('node'))
            if action in {'pause','stop'}:
                coordinator.pipeline.control('stop_all' if action=='stop' else 'pause_all')
        store.event('control_' + str(action), node=data.get('node'))
        return jsonify(ok=True)

    @app.get('/api/pipeline')
    def pipeline_status():
        try:
            page=int(request.args.get('page','1'))
        except ValueError:
            raise ClusterError('页码无效') from None
        return jsonify(coordinator.pipeline.snapshot(page,request.args.get('kind','page')))

    @app.post('/api/pipeline/control')
    def pipeline_control():
        data=request.get_json() or {};action=data.get('action')
        if action=='prepare':
            return jsonify(ok=True,**coordinator.prepare_followups(data.get('kind')))
        if action=='page_prepare':
            coordinator.pipeline.prepare_page(data.get('parent_id'),page_name=data.get('page_name'),
                sync_confirmed=data.get('sync_confirmed') is True,not_before=data.get('not_before',0))
        elif action=='start_all':
            features=SheetClient(**config['google']).call('read',limit=1).get('features',[])
            if not {'page_result','ad_account_id'}<=set(features):
                raise ClusterError('请先更新并发布主页及广告ID回填脚本')
            store.control('start')
            coordinator.pipeline.control('start','page');coordinator.pipeline.control('start','ad')
        else:
            if action=='start':
                feature='page_result' if data.get('kind')=='page' else 'ad_account_id'
                if feature not in SheetClient(**config['google']).call('read',limit=1).get('features',[]):
                    raise ClusterError('请先更新并发布对应回填脚本')
            coordinator.pipeline.control(action,data.get('kind'),data.get('tasks'),rate=data.get('rate',0),
                                         start=data.get('start'),end=data.get('end'))
        store.event('pipeline_'+str(action))
        return jsonify(ok=True)

    def followup_route(kind):
        operation=request.path.rsplit('/',1)[-1];data=request.get_json() or {}
        if operation=='claim':
            return jsonify(task=coordinator.claim_followup(kind,worker_id(),slot=data.get('slot',0)))
        if operation=='lease':
            return jsonify(coordinator.pipeline.lease(kind,worker_id(),data))
        if operation=='heartbeat':
            return jsonify(coordinator.pipeline.heartbeat(kind,worker_id(),data))
        if operation in {'cleanup','closed'}:
            return jsonify(coordinator.pipeline.cleanup(kind,worker_id(),data,closed=operation=='closed'))
        return jsonify(coordinator.pipeline.result(kind,worker_id(),data))

    for kind,prefix in [('page','page-worker'),('ad','ad-worker')]:
        for operation in ('claim','lease','result','heartbeat','cleanup','closed'):
            app.add_url_rule('/'+prefix+'/'+operation,endpoint=prefix+'_'+operation,
                             view_func=lambda k=kind:followup_route(k),methods=['POST'])

    @app.get('/api/screenshot/<task>')
    def screenshot(task):
        with store.tx() as db:
            row = db.execute('SELECT owner,environment FROM tasks WHERE id=?', (task,)).fetchone()
        if row is None or not row['environment']:
            return jsonify(error='此任务还没有浏览器环境'), 404
        node = config['nodes'][row['owner']]
        try:
            response = requests.get(node['url'] + '/screenshot/' + task,
                                    headers={'Authorization': 'Bearer ' + node['token']},
                                    verify=config['tls_certificate'], timeout=20)
            if response.status_code != 200:
                return jsonify(error='原机器暂无可用浏览器画面'), 409
            return response.content, 200, {'Content-Type': 'image/png', 'Cache-Control': 'no-store'}
        except requests.RequestException:
            return jsonify(error='原机器暂时无法连接'), 503

    @app.get('/api/logs/<node>')
    def logs(node):
        details = config['nodes'].get(node)
        if not details:
            return jsonify(error='节点不存在'), 404
        try:
            r = requests.get(details['url'] + '/logs', headers={'Authorization': 'Bearer ' + details['token']},
                             verify=config['tls_certificate'], timeout=10)
            if r.status_code != 200:
                raise requests.RequestException()
            return jsonify(lines=r.json().get('lines', []))
        except (requests.RequestException, ValueError):
            return jsonify(error='节点日志暂时不可用'), 503

    @app.get('/api/evidence/<task>')
    def evidence(task):
        with store.tx() as db:
            row = db.execute('''SELECT t.owner,r.evidence FROM tasks t JOIN recovery r ON r.task_id=t.id
                WHERE t.id=?''', (task,)).fetchone()
        if row is None or not row['evidence']:
            return jsonify(error='此任务没有可用的失败画面'), 404
        node = config['nodes'].get(row['owner'])
        if not node:
            return jsonify(error='原节点未配置'), 404
        try:
            response = requests.get(node['url'] + '/evidence/' + row['evidence'],
                headers={'Authorization': 'Bearer ' + node['token']}, verify=config['tls_certificate'], timeout=20)
            if response.status_code != 200:
                return jsonify(error='失败时画面不可读取，原断点仍保留'), 404
            return response.content, 200, {'Content-Type': 'image/png', 'Cache-Control': 'no-store'}
        except requests.RequestException:
            return jsonify(error='原节点暂不可用'), 503

    @app.post('/worker/heartbeat')
    def heartbeat():
        data = request.get_json() or {}
        # No credentials, cookie values or full configs are accepted into the dashboard.
        safe = {k: data[k] for k in ('ready', 'checks', 'active', 'last_error', 'session_id', 'stages', 'ip_checks') if k in data}
        if worker_id() == 'local' and isinstance(data.get('history'), list):
            history = [{k: r.get(k) for k in ('id', 'row_number', 'environment', 'state', 'serial', 'completed_on', 'page_result')}
                       for r in data['history'] if isinstance(r, dict)]
            for r in history:
                r['owner'] = 'local'
            store.seed_history(history)
        return jsonify(store.heartbeat(worker_id(), safe))

    @app.post('/worker/ip-event')
    def ip_event():
        data = request.get_json() or {}
        store.event('ip_changed', node=worker_id(), row=data.get('row'),
                    reason='代理出口IP发生变化，原任务继续')
        return jsonify(ok=True)

    @app.post('/worker/claim')
    def claim():
        value = (request.get_json() or {}).get('request_id', '')
        if not isinstance(value, str) or len(value) != 32 or any(c not in '0123456789abcdef' for c in value):
            raise ClusterError('领取标识无效')
        try:
            return jsonify(tasks=coordinator.claim(worker_id(), value))
        except SheetError as error:
            store.source_error(str(error))
            return jsonify(tasks=[], waiting_for_source=True)

    @app.get('/worker/active')
    def active():
        return jsonify(tasks=store.active(worker_id()))

    @app.post('/worker/update')
    def update():
        data = request.get_json() or {}
        store.update_task(worker_id(), data.get('task_id'), environment=data.get('environment'),
                          stage=data.get('stage'), reason=data.get('reason'), serial=data.get('serial'))
        return jsonify(ok=True)

    @app.post('/worker/result')
    def result():
        data = request.get_json() or {}
        store.result(worker_id(), data.get('task_id'), data)
        if isinstance(data.get('pipeline_proof'),dict):
            try:
                with store.tx() as db:
                    row=dict(db.execute('SELECT * FROM tasks WHERE id=?',(data['task_id'],)).fetchone())
                if row['payload']:
                    source=store.cipher.open(row['payload'],row['id'])
                    coordinator.pipeline.register(row,{'email':source['email'],'name':source['config']['full_name']},data['pipeline_proof'])
                    if data['pipeline_proof'].get('personal_complete'):
                        store.event('personal_completed',node=worker_id(),row=row['row_number'],task_id=row['id'])
            except Exception:
                store.event('pipeline_source_pending',node=worker_id(),row=data.get('row'))
        store.event('result', node=worker_id(), row=data.get('row'), outcome=data.get('outcome'))
        return jsonify(ok=True)

    @app.post('/worker/batch-finished')
    def finished():
        store.batch_finished(worker_id())
        return jsonify(ok=True)

    @app.post('/worker/image')
    def image():
        data = request.get_json() or {}
        return jsonify(store.reserve_image(worker_id(), data.get('environment'), data.get('kind')))

    return app


class ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def serve(app, host, port, certificate, key):
    server = make_server(host, port, app, server_class=ThreadedServer, handler_class=QuietHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    coordinator = Coordinator(config)
    # Deployment never restores production automatically, including after a machine reboot.
    coordinator.store.control('pause')
    coordinator.pipeline.pause()
    threading.Thread(target=coordinator.background, daemon=True).start()
    serve(create_app(coordinator), config.get('bind', '0.0.0.0'), config.get('port', 8088),
          config['tls_certificate'], config['tls_key'])


if __name__ == '__main__':
    main()
