"""Dedicated Page completion node; deployment defaults to a non-executing standby."""
import argparse
from dataclasses import fields, replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from playwright.sync_api import sync_playwright

from account_creation.batch import BatchClient
from account_creation.api_rate_limit import browser_start_slot
from account_creation.page_completion import CompletionJob, CompletionState, execute_with_retries
from account_creation.profile_home import _facebook_page
from shared.environment_lock import environment_lock
from task_queue.account_secrets import AccountCipher


class NodeReviewRequired(RuntimeError):
    pass


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class CompletionNode:
    def __init__(self, config, *, session=None):
        if (config.get('node_id') != 'node13' or config.get('max_workers', 1) != 1
                or config.get('bind', '127.0.0.1') != '127.0.0.1'
                or type(config.get('execution_enabled', False)) is not bool
                or type(config.get('integration_ready', False)) is not bool):
            raise NodeReviewRequired('补建节点配置无效，未启动业务')
        self.config = config
        self.root = Path(config['data_directory'])
        self.root.mkdir(parents=True, exist_ok=True)
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.active, self.last_check, self.checks = False, 0, {}
        self.last_error = ''
        self.started = time.time()
        self.stop = threading.Event()
        self.cipher = AccountCipher()

    def execution_allowed(self):
        c = self.config
        url = urlsplit(c.get('coordinator', ''))
        return (c.get('execution_enabled') is True and c.get('integration_ready') is True
                and self.checks.get('adspower_api') is True
                and url.scheme == 'https' and url.hostname == '192.168.10.78'
                and not url.username and not url.password and not url.query and not url.fragment
                and Path(c.get('tls_certificate', '')).is_file()
                and Path(c.get('node_token_file', '')).is_file()
                and not self.unresolved_jobs() and not self.blocked_windows())

    def unresolved_jobs(self):
        return any((self.root / 'jobs').glob('*.dpapi'))

    def blocked_windows(self):
        return any((self.root / 'blocked-windows').glob('*.json'))

    def preflight(self):
        checks = {'runtime_imports': True, 'api_key_file': False, 'adspower_api': False}
        try:
            key_path = Path(self.config['api_key_file'])
            key = key_path.read_text(encoding='utf-8-sig').strip()
            if not key or '\n' in key or '\r' in key:
                raise ValueError
            checks['api_key_file'] = True
            os.environ['ADSPOWER_API_KEY'] = key
            self.client = BatchClient(self.config.get('base_url', 'http://127.0.0.1:50325'))
            data = self.client._remark_request('GET', '/api/v1/group/list', params={'page': 1, 'page_size': 1})
            checks['adspower_api'] = isinstance(data, dict) and isinstance(data.get('list'), list)
        except Exception:
            pass  # Raw API responses and credentials are never logged.
        self.checks, self.last_check = checks, time.monotonic()
        return self.status()

    def status(self):
        return {'service': 'page-completion-node', 'node_id': 'node13', 'pid': os.getpid(),
                'started': self.started, 'phase': 'ready' if self.execution_allowed() else 'standby',
                'execution_enabled': self.execution_allowed(), 'active': self.active,
                'integration_ready': self.config.get('integration_ready', False),
                'checks': self.checks, 'unresolved_jobs': self.unresolved_jobs(),
                'blocked_windows': self.blocked_windows(),
                'outbox_pending': len(list((self.root / 'outbox').glob('*.dpapi'))),
                'last_error': self.last_error}

    def call(self, path, payload):
        token = Path(self.config['node_token_file']).read_text(encoding='utf-8').strip()
        r = self.session.post(self.config['coordinator'].rstrip('/') + path, json=payload,
            headers={'Authorization': 'Bearer ' + token}, verify=self.config['tls_certificate'],
            timeout=(5, 25), allow_redirects=False)
        if r.status_code != 200:
            raise NodeReviewRequired('中央补建接口尚未确认操作')
        data = r.json()
        if not isinstance(data, dict):
            raise NodeReviewRequired('中央补建响应无效')
        return data

    def lease(self, job, lease_id):
        data = self.call('/page-worker/lease', {'job_id': job.job_id, 'environment': job.environment,
                                              'lease_id': lease_id})
        return (data.get('owned') is True and data.get('node_id') == 'node13'
                and data.get('job_id') == job.job_id and data.get('environment') == job.environment
                and data.get('lease_id') == lease_id)

    def flush_outbox(self):
        # Delivery never starts a browser, even after a restart or lost response.
        if not self.config.get('integration_ready'):
            return
        for path in (self.root / 'outbox').glob('*.dpapi'):
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,160}', path.stem):
                raise NodeReviewRequired('结果文件名无效')
            result = self.cipher.open(path.read_bytes(), path.stem)
            response = self.call('/page-worker/result', result)
            if response.get('accepted') is not True:
                raise NodeReviewRequired('中央尚未确认补建结果，保留本机结果')
            path.unlink()
            journal = self.root / 'jobs' / path.name
            if journal.exists():
                archive = self.root / 'completed' / path.name
                atomic_bytes(archive, journal.read_bytes())
                journal.unlink()

    def execute(self, payload):
        if not self.execution_allowed():
            raise NodeReviewRequired('补建执行尚未启用或存在中断记录')
        spec = payload.get('job')
        if not isinstance(spec, dict) or set(spec) - {f.name for f in fields(CompletionJob)}:
            raise NodeReviewRequired('补建任务结构无效')
        job = CompletionJob(**spec)
        job.validate(require_sync=False)
        lease_id = payload.get('lease_id')
        if not isinstance(lease_id, str) or not re.fullmatch(r'[a-f0-9]{32,128}', lease_id) or not self.lease(job, lease_id):
            raise NodeReviewRequired('跨机器环境占用未确认')
        state = CompletionState(job, self.root / 'workflows') if job.sync_confirmed else None
        journal = self.root / 'jobs' / (job.job_id + '.dpapi')
        atomic_bytes(journal, self.cipher.seal(payload, job.job_id))
        result = {'job_id': job.job_id, 'lease_id': lease_id, 'environment': job.environment,
                  'outcome': 'review', 'window_closed': None, 'page_id': None}
        opened = False
        open_requested = False
        evidence_saved = False
        guard = environment_lock(job.environment, self.root / 'locks')
        guard.__enter__()
        self.active = True
        try:
            p = state.record['page_creation'] if state else {}
            if state and state.record['completed_on']:
                result.update(outcome='unavailable' if p['restriction'] else 'completed',
                              restriction=p['restriction'], page_id=p['page_id'],
                              completed_on=state.record['completed_on'])
                activity=self.client._remark_request('GET','/api/v1/browser/active',params={'user_id':job.environment})
                result['window_closed']=activity.get('status')=='Inactive'
            else:
                if payload.get('email'):
                    from task_queue.sheet_accounts import email_key
                    if email_key(self.client.get_remark(job.environment).split('|',1)[0]) != email_key(payload['email']):
                        raise NodeReviewRequired('目标环境邮箱与原账号不匹配')
                data = self.client._remark_request('GET', '/api/v1/browser/active', params={'user_id': job.environment})
                if not isinstance(data, dict) or data.get('status') != 'Inactive':
                    raise NodeReviewRequired('原环境仍在运行或关闭状态不明')
                if not self.lease(job, lease_id):
                    raise NodeReviewRequired('跨机器占用已失效')
                with browser_start_slot(self.client.base_url):
                    open_requested = True
                    endpoint = self.client.start_environment(job.environment)
                opened = True
                with sync_playwright() as driver:
                    browser = driver.chromium.connect_over_cdp(endpoint, timeout=30000)
                    pages = [p for context in browser.contexts for p in context.pages if _facebook_page(p.url)]
                    if len(pages) != 1:
                        raise NodeReviewRequired('原账号Facebook页面未唯一匹配，未新建或导航')
                    if not job.sync_confirmed:
                        from account_creation.ad_account_id import confirm_personal_session
                        if not confirm_personal_session(pages[0].context,job.account_name):
                            raise NodeReviewRequired('目标机器尚未确认原账号登录同步，未创建主页')
                        job=replace(job,sync_confirmed=True)
                        state=CompletionState(job,self.root/'workflows')
                    try:
                        result.update(execute_with_retries(pages[0], job, state,
                                      check_lease=lambda current: self.lease(current, lease_id)))
                    except Exception:
                        identity = uuid4().hex
                        folder = self.root / 'evidence' / identity
                        saved = {'job_id': job.job_id, 'checkpoint': state.record if state else None,
                                 'screenshot_available': False}
                        atomic_bytes(folder / 'record.json', json.dumps(saved).encode())
                        evidence_saved = True
                        try:
                            pages[0].screenshot(path=str(folder / 'screen.png'), timeout=15000)
                            saved['screenshot_available'] = True
                        except Exception:
                            pass
                        atomic_bytes(folder / 'record.json', json.dumps(saved).encode())
                        result['evidence'] = identity
                        raise
        except Exception:
            result['reason'] = '补建结果需核查，保留原环境、原任务及补建断点'
            if not evidence_saved:
                try:
                    identity = uuid4().hex
                    atomic_bytes(self.root / 'evidence' / identity / 'record.json',
                        json.dumps({'job_id': job.job_id, 'checkpoint': state.record if state else None,
                                    'screenshot_available': False}).encode())
                    result['evidence'] = identity
                    evidence_saved = True
                except Exception:
                    result['reason'] = '失败证据未能确认保存，保留原窗口等待人工核查'
        finally:
            try:
                if opened and (evidence_saved or result['outcome'] in {'completed', 'unavailable'}):
                    try:
                        self.client.close_completed(job.environment)
                        result['window_closed'] = True
                    except Exception:
                        result['window_closed'] = False
                if open_requested and result['window_closed'] is not True:
                    marker = hashlib.sha256(job.environment.encode()).hexdigest() + '.json'
                    atomic_bytes(self.root / 'blocked-windows' / marker,
                                 json.dumps({'job_id': job.job_id, 'closed': False}).encode())
                atomic_bytes(self.root / 'outbox' / (job.job_id + '.dpapi'), self.cipher.seal(result, job.job_id))
            finally:
                self.active = False
                guard.__exit__(None, None, None)

    def tick(self):
        if time.monotonic() - self.last_check > 60:
            self.preflight()
        self.flush_outbox()
        if self.config.get('integration_ready'):
            from task_queue.pipeline_cleanup import cleanup_requested
            cleanup_requested(self.call,self.client,'/page-worker',self.root)
            self.call('/page-worker/heartbeat',{'ready':self.checks.get('adspower_api') is True,
                                              'blocked':self.blocked_windows()})
        if self.execution_allowed():
            data = self.call('/page-worker/claim', {'node_id': 'node13'})
            if data.get('task'):
                self.execute(data['task'])

    def loop(self):
        while not self.stop.is_set():
            try:
                self.tick()
                self.last_error = ''
            except Exception:
                self.last_error = '补建节点等待配置、来源或人工核查，原任务不受控制'
            self.stop.wait(5)


def serve(node):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/health':
                self.send_error(404)
                return
            body = json.dumps(node.status()).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', node.config.get('port', 8091)), Handler)
    threading.Thread(target=node.loop, daemon=True).start()
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    node = CompletionNode(config)
    report = node.preflight()
    if args.check:
        print(json.dumps(report))
        return
    # Serving standby is allowed; real execution still requires both explicit gates.
    serve(node)


if __name__ == '__main__':
    main()
