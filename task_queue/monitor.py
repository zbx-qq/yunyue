"""Local-only invitation monitoring and read-only database metadata."""
import argparse
import ctypes
import ipaddress
import json
import os
import re
import sqlite3
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests
from flask import Flask, jsonify, request, send_from_directory

from shared.webhook_access import read_access_files

STATES = ('pending', 'processing', 'success', 'failed', 'needs_review')
REPORTS = ('not_ready', 'pending', 'reported')
TASK_FIELDS = ('queue_id', 'task_id', 'request_id', 'status', 'phase', 'result_status',
               'report_status', 'report_attempts', 'retry_count', 'created_at', 'updated_at')
MESSAGE_FIELDS = ('receipt_id', 'request_id', 'received_at')
ASSETS = Path(__file__).parent / 'monitor_assets'


def task_display(row):
    """Expose requested task fields and explanation, never the complete payload."""
    item = {field: row[field] for field in TASK_FIELDS}
    try:
        payload = json.loads(row['payload'])
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, TypeError):
        payload = {}
    email = payload.get('temp_email')
    item['temp_email'] = email if isinstance(email, str) and len(email) <= 320 else None
    business = payload.get('bm_code')
    item['bm_code'] = str(business) if type(business) in (str, int) and str(business).strip() else None
    business_name = payload.get('busine_name')
    item['busine_name'] = business_name if isinstance(business_name, str) and business_name.strip() else None
    state = row['status']
    remark = (row['remark'] or '').strip()
    if state == 'success':
        reason = '成功'
    elif state == 'processing':
        reason = '执行中'
    elif remark:
        reason = remark.removeprefix('所有环境均未完成审批；')
        for text in ('未找到匹配 Removed-user 类型和 temp_email 的待审核请求',
                     '未找到匹配 Removed-user 类型和目标邮箱的请求'):
            reason = reason.replace(text, '未找到与该邮箱匹配的 Removed-user 待审核请求')
        environments = payload.get('environment_ids', [])
        if not isinstance(environments, list):
            environments = []
        environments = environments + [payload.get('environment_id')]
        for environment in environments:
            if isinstance(environment, str) and environment:
                reason = reason.replace(environment, '[环境]')
        reason = re.sub(r'环境\s*\[环境\]\s*[:：]', '', reason)
        reason = re.sub(r'(?i)\b(?:bearer|authorization|x-access-key|access[_-]?token|api[_-]?key|password|passwd|secret)\s*[:= ]\s*[^\s;,，；]+',
                        '[敏感信息已隐藏]', reason)
        reason = reason[:1500]
    else:
        reason = {'pending': '等待执行', 'needs_review': '结果需要人工核查，历史记录未保存具体原因',
                  'failed': '执行未完成，历史记录未保存具体原因'}.get(state, '暂无执行说明')
    item['execution_reason'] = reason
    return item


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def process_alive(pid, name):
    """Check both the PID and executable name without exposing command lines."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or os.name != 'nt':
        return False
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259 and
                    kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) and
                    Path(buffer.value).name.lower() == name)
    finally:
        kernel.CloseHandle(handle)


class HealthSampler:
    def __init__(self, config_dir, runtime_dir, database):
        self.config_dir, self.runtime_dir, self.database = map(Path, (config_dir, runtime_dir, database))
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.history = deque(maxlen=120)
        self.current = dict(checked_at=None, components={}, history=[])

    def probe(self):
        components = {}
        try:
            heartbeat = json.loads((self.runtime_dir / 'invitation-heartbeat.json').read_text(encoding='utf-8-sig'))
            age = max(0, time.time() - datetime.fromisoformat(heartbeat['at'].replace('Z', '+00:00')).timestamp())
            components['supervisor'] = dict(ok=age < 30 and heartbeat.get('cycle_ok') is True,
                                            at=heartbeat['at'], age_seconds=round(age, 1))
        except (OSError, ValueError, KeyError, TypeError):
            components['supervisor'] = dict(ok=False, at=None, age_seconds=None)
        try:
            runtime = json.loads((self.database.parent / 'worker-runtime.json').read_text(encoding='utf-8-sig'))
            correct_database = Path(runtime.get('database', '')).resolve() == self.database.resolve()
            pid = runtime.get('pid')
            components['worker'] = dict(ok=correct_database and process_alive(pid, 'python.exe'), pid=pid if isinstance(pid, int) else None)
        except (OSError, ValueError, TypeError):
            components['worker'] = dict(ok=False, pid=None)
        with requests.Session() as session:
            session.trust_env = False
            for name, url in (('webhook', 'http://127.0.0.1:80/health'),
                              ('tunnel', 'http://127.0.0.1:20242/ready'),
                              ('adspower', 'http://127.0.0.1:50325/api/v1/user/list?page_size=1')):
                started = time.monotonic()
                try:
                    headers = {}
                    if name == 'webhook':
                        _, token, _, hostname, _ = read_access_files(self.config_dir)
                        headers = {'Host': hostname, 'Authorization': 'Bearer ' + token,
                                   'CF-Connecting-IP': '127.0.0.1'}
                    response = session.get(url, headers=headers, timeout=(1, 2), allow_redirects=False)
                    ok = response.status_code == 200
                    if name == 'adspower':
                        ok = ok and response.json().get('code') == 0
                    elif name == 'webhook':
                        ok = ok and response.json().get('code') == 'healthy'
                    components[name] = dict(ok=bool(ok), http_status=response.status_code,
                                            elapsed_ms=round((time.monotonic() - started) * 1000))
                except Exception:
                    # Never surface headers, payloads, credentials, third-party text or exception text.
                    components[name] = dict(ok=False, http_status=None,
                                            elapsed_ms=round((time.monotonic() - started) * 1000))
        at = utc_now()
        with self.lock:
            self.history.append(dict(at=at, ok=all(row['ok'] for row in components.values())))
            self.current = dict(checked_at=at, components=components, history=list(self.history))

    def snapshot(self):
        with self.lock:
            return dict(self.current)

    def start(self):
        def run():
            while not self.stop_event.is_set():
                self.probe()
                self.stop_event.wait(5)
        threading.Thread(target=run, name='local-health-monitor', daemon=True).start()


@contextmanager
def read_database(database):
    db = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        yield db
    finally:
        db.close()


def create_app(database, status_provider=None, port=8765):
    database = Path(database)
    app = Flask(__name__, static_folder=None)
    provider = status_provider or (lambda: dict(checked_at=None, components={}, history=[]))

    @app.before_request
    def local_access_only():
        try:
            local = ipaddress.ip_address(request.remote_addr).is_loopback
            host = urlsplit('http://' + request.host)
            valid_host = host.hostname in ('127.0.0.1', 'localhost', '::1') and host.port == port
            origin = request.headers.get('Origin')
            same_origin = not origin or origin.rstrip('/') == request.host_url.rstrip('/')
        except (ValueError, TypeError):
            local, valid_host, same_origin = False, False, False
        if (not local or not valid_host or not same_origin or request.headers.get('CF-Connecting-IP') or
                request.headers.get('Sec-Fetch-Site') == 'cross-site'):
            return jsonify(error='仅允许在服务器本机访问'), 403

    @app.after_request
    def protect_response(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    @app.errorhandler(sqlite3.Error)
    def database_error(_error):
        return jsonify(error='数据库暂不可读，请检查数据库服务'), 503

    @app.get('/')
    def index():
        return send_from_directory(ASSETS, 'index.html')

    @app.get('/assets/<name>')
    def asset(name):
        if name not in ('monitor.css', 'monitor.js'):
            return jsonify(error='页面资源不存在'), 404
        return send_from_directory(ASSETS, name)

    @app.get('/api/overview')
    def overview():
        health = provider()
        try:
            with read_database(database) as db:
                states = dict.fromkeys(STATES, 0)
                states.update({row[0]: row[1] for row in db.execute('SELECT status,COUNT(*) FROM approval_tasks GROUP BY status')})
                reports = dict.fromkeys(REPORTS, 0)
                reports.update({row[0]: row[1] for row in db.execute('SELECT report_status,COUNT(*) FROM approval_tasks GROUP BY report_status')})
                messages = db.execute('SELECT COUNT(*),MAX(received_at) FROM messages').fetchone()
                last_task = db.execute('SELECT MAX(updated_at) FROM approval_tasks').fetchone()[0]
        except sqlite3.Error:
            return jsonify(**health, database=dict(path=str(database), readable=False))
        return jsonify(**health, database=dict(path=str(database), readable=True, task_count=sum(states.values()),
                        states=states, reports=reports, message_count=messages[0], last_received_at=messages[1], last_task_update=last_task))

    def list_metadata(kind):
        try:
            page = int(request.args.get('page', '1'))
            size = int(request.args.get('page_size', '25'))
            if page < 1 or page > 1000000 or size < 1 or size > 100:
                raise ValueError()
        except ValueError:
            return jsonify(error='分页参数无效'), 400
        query = request.args.get('q', '').strip()
        if len(query) > 128:
            return jsonify(error='搜索内容过长'), 400
        clauses, values = [], []
        table = 'approval_tasks' if kind == 'tasks' else 'messages'
        fields = TASK_FIELDS if kind == 'tasks' else MESSAGE_FIELDS
        selected_fields = (*fields, 'payload', 'remark') if kind == 'tasks' else fields
        if kind == 'tasks':
            for argument, allowed in (('status', STATES), ('report_status', REPORTS)):
                value = request.args.get(argument, '')
                if value:
                    if value not in allowed:
                        return jsonify(error='状态筛选无效'), 400
                    clauses.append(argument + '=?')
                    values.append(value)
        if query:
            clauses.append('(request_id=? OR ' + ('CAST(task_id AS TEXT)' if kind == 'tasks' else 'receipt_id') + '=?)')
            values.extend((query, query))
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        order = 'queue_id DESC' if kind == 'tasks' else 'received_at DESC,receipt_id DESC'
        with read_database(database) as db:
            total = db.execute('SELECT COUNT(*) FROM ' + table + where, values).fetchone()[0]
            rows = db.execute('SELECT ' + ','.join(selected_fields) + ' FROM ' + table + where + ' ORDER BY ' + order +
                              ' LIMIT ? OFFSET ?', (*values, size, (page - 1) * size)).fetchall()
            received_times = {}
            if kind == 'tasks' and rows:
                request_ids = tuple({row['request_id'] for row in rows})
                received_times = dict(db.execute('SELECT request_id,received_at FROM messages WHERE request_id IN (' +
                                                ','.join('?' for _ in request_ids) + ')', request_ids))
        items = [dict(task_display(row), received_at=received_times.get(row['request_id']))
                 for row in rows] if kind == 'tasks' else [dict(row) for row in rows]
        return jsonify(items=items, total=total, page=page, page_size=size)

    @app.get('/api/tasks')
    def tasks():
        return list_metadata('tasks')

    @app.get('/api/messages')
    def messages():
        return list_metadata('messages')

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db-file', type=Path, required=True)
    parser.add_argument('--config-dir', type=Path, required=True)
    parser.add_argument('--runtime-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    sampler = HealthSampler(args.config_dir, args.runtime_dir, args.db_file)
    sampler.start()
    from waitress import serve
    try:
        serve(create_app(args.db_file, sampler.snapshot, args.port), host='127.0.0.1', port=args.port,
              threads=4, max_request_body_size=1024, channel_timeout=15, connection_limit=30)
    finally:
        sampler.stop_event.set()


if __name__ == '__main__':
    main()
