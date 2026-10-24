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
                    close_pending = db.execute('SELECT 1 FROM pending_closures WHERE task_id=?', (row['id'],)).fetchone()
                    db.execute("UPDATE tasks SET state=?,payload=CASE WHEN ? THEN payload ELSE NULL END,updated=? WHERE id=? AND state='completed'",
                               ('close_pending' if close_pending else 'reported', bool(close_pending), time.time(), row['id']))
                self.store.event('reported', node=row['owner'], row=row['row_number'])
            except Exception:
                with self.store.tx() as db:
                    db.execute('UPDATE tasks SET report_attempts=report_attempts+1,next_report=? WHERE id=?', (time.time() + 30, row['id']))
                self.store.event('writeback_pending', node=row['owner'], row=row['row_number'])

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
        if request.path.startswith('/worker/'):
            if worker_id() is None:
                return jsonify(error='节点认证失败'), 401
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
        store.event('control_' + str(action), node=data.get('node'))
        return jsonify(ok=True)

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
    threading.Thread(target=coordinator.background, daemon=True).start()
    serve(create_app(coordinator), config.get('bind', '0.0.0.0'), config.get('port', 8088),
          config['tls_certificate'], config['tls_key'])


if __name__ == '__main__':
    main()
