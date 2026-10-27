"""Interactive Windows worker. Only explicit central claims execute account business."""
import argparse
from contextlib import ExitStack
import ctypes
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import replace

from flask import Flask, jsonify, request
import requests

from account_creation import batch
from account_creation.avatar_files import coordinated_images
from shared.environment_lock import environment_lock, EnvironmentInUse
from shared.paths import PROJECT_ROOT
from task_queue.account_cluster import serve
from task_queue.account_secrets import AccountCipher
from task_queue.account_worker import load_adapter, _read_api_key_file


class NodeError(RuntimeError):
    pass


class ExistingJob:
    """Reconnect to an owned job after an agent restart; never adopt a reused PID."""
    def __init__(self, pid):
        from ctypes import wintypes
        self.pid = pid
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        self.kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not self.handle:
            if ctypes.get_last_error() == 87:
                raise ProcessLookupError(pid)
            raise NodeError('原执行进程身份暂时无法核查，保留任务归属')
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.kernel.GetProcessTimes(self.handle, *[ctypes.byref(t) for t in times]):
            self.close()
            raise NodeError('原执行进程时间无法核查')
        self.created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def poll(self):
        code = ctypes.c_ulong()
        if not self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            raise NodeError('原执行进程状态无法核查')
        return None if code.value == 259 else code.value

    def wait(self, timeout):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            code = self.poll()
            if code is not None:
                return code
            time.sleep(.1)
        raise subprocess.TimeoutExpired('owned-cluster-job', timeout)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def __del__(self):
        self.close()


class NodeClient:
    def __init__(self, config):
        self.config = config

    def call(self, path, data=None):
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.request('POST' if data is not None else 'GET', self.config['coordinator'] + path,
                    json=data, headers={'Authorization': 'Bearer ' + self.config['token']},
                    verify=self.config['tls_certificate'], timeout=(5, 90))
            if response.status_code != 200:
                raise NodeError('调度服务暂未确认操作，保留原任务')
            return response.json()
        except (requests.RequestException, ValueError):
            raise NodeError('调度服务连接暂不可用，保留原任务') from None

    def update(self, task, **values):
        return self.call('/worker/update', {'task_id': task, **values})

    def allocator(self, task):
        def reserve(kind, environment):
            self.update(task, environment=environment, stage='分配头像或背景')
            return self.call('/worker/image', {'environment': environment, 'kind': kind})
        return reserve


def config_file():
    return json.loads(Path(os.environ['YUNYUE_CLUSTER_NODE_CONFIG']).read_text(encoding='utf-8-sig'))


def cluster_execute(account, options, database, token, workers=None, *, on_window_opened=None):
    config = config_file()
    task = 'account-' + hashlib.sha256((config['source'] + '\0' + account.config['remark'].casefold()).encode()).hexdigest()
    client = NodeClient(config)
    from account_creation import recovery
    job = os.environ.get('YUNYUE_CLUSTER_JOB')
    tasks = AccountCipher().open(Path(job).read_bytes(), Path(job).stem)['tasks'] if job else []
    original = next((t for t in tasks if t['task_id'] == task), {})
    if original.get('recovery_mode') and recovery.safe_plan(account, options, database)[0] == 'manual':
        result = batch.BatchResult(account.row, original.get('environment'), 'review', 'recovery_manual')
    else:
        with coordinated_images(client.allocator(task)), recovery.reopening(bool(original.get('recovery_mode'))):
            result = batch.execute_with_retries(account, options, database, token, workers,
                                              on_window_opened=on_window_opened)
    if result.outcome == 'completed':
        return result
    try:
        return recovery.finalize_failure(account, options, database, result,
            Path(config['data_directory']) / 'evidence',
            capture=lambda env: capture_environment(batch.BatchClient(options.base_url), env, evidence=True))
    except Exception:
        # Failure to save evidence must never trigger another business execution or an unsafe stop.
        return replace(result, recovery={'mode': 'manual', 'note': '失败证据保存未确认，原环境未关闭',
                                        'window_closed': False if result.environment else None, 'evidence': ''})


def report_result(client, adapter, task, result, outbox):
    payload = {'task_id': task['task_id'], 'row': task['row'], 'outcome': result.outcome,
               'batch_id': task['batch_id'], 'recovery': result.recovery,
               'environment': result.environment, 'completed_on': result.completed_on,
               'page_result': result.page_creation_result, 'reason': result.reason}
    if result.environment:
        from dataclasses import asdict
        from account_creation.ad_account_id import load_result
        ad = load_result(result.environment, email=task.get('config', {}).get('remark'))
        if ad is not None:
            payload['ad_account'] = asdict(ad)
    payload['stage'] = current_stage(result.environment)
    if result.diagnostic:
        from account_creation.api_diagnostics import ApiDiagnostic
        payload['reason'] = ApiDiagnostic.decode(result.diagnostic).describe()
    if result.outcome in {'completed', 'close_pending'} or payload.get('ad_account', {}).get('status') == 'verified':
        try:
            payload['serial'] = adapter.query_environment(environment_id=result.environment)['serial_number']
        except Exception:
            payload['serial'] = None
    if result.environment:
        try:
            from account_creation.pipeline_proof import read_proof
            payload['pipeline_proof'] = read_proof({'environment':result.environment,
                'email':task['config']['remark'],'name':task['config']['full_name']},adapter.store.database)
            payload['pipeline_proof']['source_closed'] = (result.outcome == 'completed'
                or bool(result.recovery and result.recovery.get('window_closed') is True))
        except Exception:
            pass  # Missing proof leaves independent jobs blocked, never guessed.
    save_outbox(client, payload, outbox)


def save_outbox(client, payload, outbox):
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / (payload['task_id'] + '.json')
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)
    if payload.get('serial') is None and payload['outcome'] in {'completed', 'close_pending'}:
        return
    try:
        client.call('/worker/result', payload)
        path.unlink()
    except NodeError:
        pass


class JobBridge:
    def __init__(self, tasks, adapter, client, outbox):
        self.tasks, self.adapter, self.client, self.outbox = tasks, adapter, client, outbox
        self.by_row = {t['row']: t for t in tasks}
        self.by_account = {batch.account_from_config(t['config'], adapter.options).account: t for t in tasks}

    def __len__(self):
        return len(self.tasks)

    def __iter__(self):
        for task in self.tasks:
            self.client.update(task['task_id'], stage='准备原环境与账号流程')
            yield batch.account_from_config(task['config'], self.adapter.options, row=task['row'])

    def allocate(self, kind, environment):
        with sqlite3.connect(self.adapter.store.database.resolve().as_uri() + '?mode=ro', uri=True) as db:
            r = db.execute('SELECT account FROM tasks WHERE environment=?', (environment,)).fetchone()
        if r is None or r[0] not in self.by_account:
            raise NodeError('图片分配未匹配当前机器任务')
        return self.client.allocator(self.by_account[r[0]]['task_id'])(kind, environment)

    def announce(self, row, environment):
        self.client.update(self.by_row[row]['task_id'], environment=environment, stage='浏览器已绑定，继续账号流程')
        try:
            serial = self.adapter.query_environment(environment_id=environment)['serial_number']
            self.client.update(self.by_row[row]['task_id'], serial=serial)
        except Exception:
            pass  # A display-only metadata delay must not restart the account business.

    def report(self, result):
        if result.outcome != 'completed' and result.recovery is None:
            # Preparation can fail before a child worker exists (e.g. API creation rejection).
            # Those failures still enter the same durable recovery policy.
            from account_creation.recovery import finalize_failure
            account = batch.account_from_config(self.by_row[result.row]['config'], self.adapter.options, row=result.row)
            try:
                result = finalize_failure(account, self.adapter.options, self.adapter.store.database, result,
                    self.outbox.parent / 'evidence', capture=lambda env: capture_environment(self.adapter.client, env, evidence=True))
            except Exception:
                result = replace(result, recovery={'mode':'manual','note':'失败现场保存未确认，原环境及断点保留',
                    'window_closed':False if result.environment else None,'evidence':''})
        report_result(self.client, self.adapter, self.by_row[result.row], result, self.outbox)
        batch.print_result(result)


def validate_original_binding(adapter, task):
    original = batch.account_from_config(task['config'], adapter.options)
    with environment_lock(original.account, adapter.store.locks):
        old = adapter.store.get(original.account)
        if task.get('environment') and (not old or old['environment'] != task['environment']):
            raise NodeError('原环境不在当前机器，禁止重新创建')
        if old and old['fingerprint'] != original.fingerprint:
            if task.get('environment') or old['environment']:
                raise NodeError('原环境资料与任务不一致，禁止重新创建')
            # Only the existing uncreated-state validator may refresh Shifter inputs.
            adapter.store.refresh_uncreated(original.account, old['fingerprint'], original.fingerprint)


def run_job(config, job_file):
    os.environ['YUNYUE_CLUSTER_JOB'] = str(job_file)
    if config.get('personal_only') is True:
        os.environ['YUNYUE_PERSONAL_ONLY'] = '1'
    os.environ['ADSPOWER_API_KEY'] = _read_api_key_file(config['execution']['api_key_file'])
    adapter = load_adapter(config['adapter'], config['execution'])
    adapter._require_original_store()
    tasks = AccountCipher().open(job_file.read_bytes(), job_file.stem)['tasks']
    if not 1 <= len(tasks) <= 3:
        raise NodeError('单机批次必须为1至3条')
    for task in tasks:
        task['config']['group_id'] = config['group_id']
        validate_original_binding(adapter, task)
        if task.get('known_ad_account_id') and task.get('environment'):
            from account_creation.ad_account_id import AdAccountResult,load_result,save_result,account_id
            previous=load_result(task['environment'],email=task['config']['remark'])
            value=account_id(task['known_ad_account_id'])
            if previous and previous.status=='verified' and previous.account_id!=value:
                raise NodeError('原广告ID与中央已核实结果不一致')
            if not previous or previous.status!='verified':
                save_result(task['environment'],task['config']['remark'],AdAccountResult('verified',value))
    client = NodeClient(config)
    remaining = []
    for task in tasks:
        if task.get('recovery_mode') != 'close':
            if task.get('recovery_mode'):
                from account_creation.recovery import safe_plan
                account = batch.account_from_config(task['config'], adapter.options, row=task['row'])
                if safe_plan(account, adapter.options, adapter.store.database)[0] == 'manual':
                    # Check before run_batch prepares anything: an ambiguous creation must not
                    # reach another create request, even if the browser has never opened.
                    bridge = JobBridge([task], adapter, client, Path(config['data_directory']) / 'outbox')
                    bridge.report(batch.BatchResult(task['row'], task.get('environment'), 'review', 'recovery_manual'))
                    continue
            remaining.append(task)
            continue
        # Close-only bypasses run_batch/prepare and never opens a browser or executes page business.
        from account_creation.recovery import close_only
        closed = False
        for attempt in range(batch.AUTO_RETRY_LIMIT + 1):
            try:
                close_only(task, adapter)
                closed = True
                break
            except Exception:
                if attempt < batch.AUTO_RETRY_LIMIT:
                    time.sleep(batch.AUTO_RETRY_DELAY)
        payload = {'task_id': task['task_id'], 'row': task['row'], 'batch_id': task['batch_id'],
                   'outcome': 'failed', 'cleanup_only': True, 'window_closed': closed,
                   'environment': task['environment']}
        save_outbox(client, payload, Path(config['data_directory']) / 'outbox')
    if not remaining:
        return
    bridge = JobBridge(remaining, adapter, client, Path(config['data_directory']) / 'outbox')
    with coordinated_images(bridge.allocate):
        batch.run_batch(bridge, adapter.options, store=adapter.store, client=adapter.client,
                        worker=cluster_execute, announce=bridge.announce, report=bridge.report)


STAGES = {'profile': '注册与本人主页', 'avatar': '上传头像', 'cover': '上传背景', 'settings': '进入设置',
          'entry': '进入账号中心', 'account': '选择2FA账号', 'password': '确认密码', 'method': '选择验证器',
          'key': '读取2FA密钥', 'remark': '保存备注', 'code': '填写验证码', 'next': '提交2FA',
          'done': '完成2FA', 'home': '返回首页'}


def current_stage(environment):
    if not environment:
        return '准备环境 / 等待开窗'
    path = PROJECT_ROOT / 'work/account_creation/workflows' / (hashlib.sha256(environment.encode()).hexdigest() + '.json')
    if not path.exists():
        return '浏览器启动 / 邮箱与注册入口'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        steps = data.get('steps', {})
        if data.get('personal_completed_on') and steps.get('home')=='done':
            return '个人流程完成 / 广告ID采集与关闭环境'
        for step, label in STAGES.items():
            if steps.get(step) not in {'done', 'skipped'}:
                return label
        page = data.get('page_creation', {})
        if page.get('restriction'):
            return '无法创建主页，正在保存结果'
        for step in ('avatar', 'profiles', 'entry', 'public_select', 'public_next', 'started', 'submit', 'contact', 'customize', 'whatsapp', 'audience', 'notifications', 'verify'):
            if page.get('steps', {}).get(step) != 'done':
                return '公共主页：' + {'submit': 'Create Page', 'contact': 'Step 1', 'customize': 'Step 2',
                                  'whatsapp': 'Step 3', 'audience': 'Step 4', 'notifications': 'Step 5',
                                  'verify': '最终核查'}.get(step, '准备创建')
        return '业务完成 / 关闭浏览器'
    except (OSError, ValueError):
        return '步骤文件更新中'


class Agent:
    def __init__(self, config):
        self.config, self.client = config, NodeClient(config)
        self.root = Path(config['data_directory'])
        self.root.mkdir(parents=True, exist_ok=True)
        self.active_tasks, self.ip_checks = [], []
        self.last_error, self.checks, self.ready = '', {}, False
        self.child = None
        self.adapter = None
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.last_check = 0
        self.last_history = 0
        self.pending_claim = None
        self.ip_wakeup = threading.Event()
        self.restore_job()

    def restore_job(self):
        path = self.root / 'job-process.json'
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding='utf-8'))
        try:
            child = ExistingJob(data['pid'])
        except ProcessLookupError:
            return
        if child.created == data['created'] and child.poll() is None:
            self.child = child
            print('已接回原执行进程，保留原批次和环境', flush=True)
        else:
            child.close()

    def preflight(self):
        checks = {}
        try:
            os.environ['ADSPOWER_API_KEY'] = _read_api_key_file(self.config['execution']['api_key_file'])
            self.adapter = load_adapter(self.config['adapter'], self.config['execution'])
            self.adapter._require_original_store()
            checks['原批量索引'] = True
            data = self.adapter.client._remark_request('GET', '/api/v1/group/list', params={'page': 1, 'page_size': 2000})
            checks['AdsPower API'] = True
            groups = [g for g in data.get('list', []) if g.get('group_name') == '个人户']
            checks['个人户分组'] = len(groups) == 1 and str(groups[0].get('group_id')) == self.config['group_id']
        except Exception:
            checks.setdefault('原批量索引', False)
            checks['AdsPower API'] = False
            checks['个人户分组'] = False
        checks['头像目录'] = Path(self.config['execution']['avatar_directory']).is_dir()
        checks['背景目录'] = Path(self.config['execution']['background_directory']).is_dir()
        sid = ctypes.c_ulong()
        ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
        checks['交互桌面'] = sid.value > 0
        checks['单机上限为3'] = batch.MAX_ACTIVE_TASKS == 3
        self.checks, self.ready, self.last_check = checks, all(checks.values()), time.monotonic()

    def flush_outbox(self):
        for path in (self.root / 'outbox').glob('*.json'):
            try:
                payload = json.loads(path.read_text(encoding='utf-8'))
                if payload['outcome'] in {'completed', 'close_pending'} and payload.get('serial') is None:
                    if self.adapter is None:
                        continue
                    payload['serial'] = self.adapter.query_environment(environment_id=payload['environment'])['serial_number']
                self.client.call('/worker/result', payload)
                path.unlink()
            except Exception:
                continue

    def recover_stopped(self):
        if self.child is not None and self.child.poll() is None:
            return
        self.flush_outbox()
        tasks = self.client.call('/worker/active')['tasks']
        for task in tasks:
            if (self.root / 'outbox' / (task['task_id'] + '.json')).exists():
                raise NodeError('原结果仍在补报，保留原批次，不覆盖为中断')
            if task.get('recovery_mode') == 'close':
                self.client.call('/worker/result', {'task_id': task['task_id'], 'row': task['row'],
                    'batch_id': task['batch_id'], 'outcome': 'failed', 'cleanup_only': True,
                    'window_closed': False, 'environment': task.get('environment')})
                continue
            self.client.call('/worker/result', {'task_id': task['task_id'], 'row': task['row'],
                'outcome': 'interrupted', 'environment': task.get('environment'),
                'batch_id': task['batch_id'],
                'recovery': {'mode': 'manual', 'window_closed': False if task.get('environment') else None,
                             'note': '执行中断，原断点保留；先关闭原环境，再核查中断步骤'},
                'reason': '执行进程已停止，原环境与断点保留；仅原机器可续跑'})
        if tasks:
            self.client.call('/worker/batch-finished', {})
        self.active_tasks = []

    def stop_child(self):
        if self.child is not None and self.child.poll() is None:
            subprocess.run(['taskkill.exe', '/PID', str(self.child.pid), '/T', '/F'],
                           capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.child.wait(timeout=10)
        self.recover_stopped()

    def status(self):
        retries = {}
        paths = sorted(self.root.glob('batch-*.log'), key=lambda p: p.stat().st_mtime)
        if paths:
            with paths[-1].open('rb') as stream:
                stream.seek(max(0, paths[-1].stat().st_size - 48000))
                for row, attempt in re.findall(r'行\s+(\d+)：15秒后自动重试\s+(\d)/3', stream.read().decode('utf-8', errors='replace')):
                    retries[int(row)] = int(attempt)
        return {'ready': self.ready, 'checks': self.checks,
                'active': [{'task_id': t['task_id'], 'row': t['row'], 'environment': t.get('environment'),
                            'stage': '仅关闭原环境' if t.get('recovery_mode') == 'close' else current_stage(t.get('environment')),
                            'retry': retries.get(t['row'], 0)} for t in self.active_tasks],
                'last_error': self.last_error, 'session_id': '交互桌面', 'ip_checks': self.ip_checks}

    def launch(self, tasks):
        if not 1 <= len(tasks) <= 3:
            raise NodeError('单机领取数量超限')
        identity = tasks[0]['batch_id']
        if any(t['batch_id'] != identity for t in tasks):
            raise NodeError('任务批次不一致')
        directory = self.root / 'jobs'
        directory.mkdir(exist_ok=True)
        path = directory / (identity + '.dpapi')
        path.write_bytes(AccountCipher().seal({'tasks': tasks}, identity))
        logfile = self.root / ('batch-' + identity + '.log')
        with logfile.open('ab', buffering=0) as log:
            self.child = subprocess.Popen([sys.executable, '-X', 'utf8', '-B', '-u', '-m',
                'task_queue.account_cluster_node', '--config', os.environ['YUNYUE_CLUSTER_NODE_CONFIG'], '--job', str(path)],
                cwd=PROJECT_ROOT, stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        process = ExistingJob(self.child.pid)
        temporary = self.root / 'job-process.tmp'
        temporary.write_text(json.dumps({'pid': self.child.pid, 'created': process.created}), encoding='utf-8')
        temporary.replace(self.root / 'job-process.json')
        process.close()
        self.active_tasks = tasks
        self.ip_wakeup.set()
        print('已启动本批，行号：' + ','.join(str(t['row']) for t in tasks), flush=True)

    def heartbeat(self):
        status = self.status()
        legacy = self.config.get('legacy_database')
        if legacy and time.monotonic() - self.last_history > 60:
            scope = json.loads(Path(self.config['legacy_scope']).read_text(encoding='utf-8'))['positions']
            with sqlite3.connect(Path(legacy).resolve().as_uri() + '?mode=ro', uri=True) as db:
                db.row_factory = sqlite3.Row
                status['history'] = [{'id': r['task_id'], 'row_number': scope.get(r['task_id'], 0),
                    'environment': r['environment_id'], 'state': r['state'], 'serial': r['serial_number'],
                    'completed_on': r['completed_on'], 'page_result': r['page_creation_result']}
                    for r in db.execute('SELECT * FROM account_tasks WHERE environment_id IS NOT NULL')]
            self.last_history = time.monotonic()
        return self.client.call('/worker/heartbeat', status)

    def loop(self):
        recovered = False
        while not self.stop.is_set():
            try:
                if time.monotonic() - self.last_check > 60:
                    self.preflight()
                if not recovered:
                    self.recover_stopped()
                    recovered = True
                self.flush_outbox()
                if self.child is not None and self.child.poll() is not None:
                    self.recover_stopped()
                    try:
                        self.client.call('/worker/batch-finished', {})
                    except NodeError:
                        pass
                    self.child = None
                if self.child is not None:
                    self.active_tasks = self.client.call('/worker/active')['tasks']
                command = self.heartbeat()
                if command.get('stop_now'):
                    self.stop_child()
                elif self.child is None and self.ready and command.get('enabled') and command.get('production_enabled'):
                    # Original local coordinator lock also excludes old manual batch processes.
                    try:
                        with environment_lock('account-creation-batch-coordinator', self.adapter.store.locks):
                            pass
                    except EnvironmentInUse:
                        self.last_error = '原本机批次仍在执行，等待其结束'
                        self.stop.wait(5)
                        continue
                    request_id = self.pending_claim or secrets.token_hex(16)
                    self.pending_claim = request_id
                    tasks = self.client.call('/worker/claim', {'request_id': request_id})['tasks']
                    if tasks:
                        self.launch(tasks)
                    self.pending_claim = None
                self.last_error = ''
            except NodeError as error:
                self.last_error = str(error)
            except Exception:
                self.last_error = '节点操作待恢复，保留全部原任务和环境'
            self.stop.wait(5)

    def claim_keepalive(self):
        """Keep liveness independent of serialized, potentially slow source reads."""
        while not self.stop.wait(5):
            if self.pending_claim is None:
                continue
            try:
                self.client.call('/worker/heartbeat', self.status())
            except Exception:
                # The claim loop owns errors, stop commands and business execution.
                pass

    def monitor_ips(self):
        while not self.stop.is_set():
            self.ip_wakeup.wait(60)
            self.ip_wakeup.clear()
            if self.stop.is_set():
                return
            tasks = list(self.active_tasks)
            previous = {i['task_id']: i for i in self.ip_checks}
            results = []
            for task in tasks:
                if task.get('recovery_mode') == 'close':
                    continue
                proxy = task['config']['proxy']
                from urllib.parse import quote
                url = 'socks5h://' + quote(proxy['username'], safe='') + ':' + quote(proxy['password'], safe='') + '@' + proxy['host'] + ':' + str(proxy['port'])
                result = {'task_id': task['task_id'], 'row': task['row'], 'ip': '', 'changed': False, 'at': time.time()}
                try:
                    with requests.Session() as session:
                        session.trust_env = False
                        data = session.get('https://ipinfo.io/json', proxies={'http': url, 'https': url}, timeout=(5, 10)).json()
                    if isinstance(data, dict) and isinstance(data.get('ip'), str):
                        import ipaddress
                        result['ip'] = str(ipaddress.ip_address(data['ip']))
                        result['country'] = str(data.get('country', ''))[:2]
                        old = previous.get(task['task_id'])
                        changed = bool(old and old.get('ip') and old['ip'] != result['ip'])
                        result['changed'] = changed or bool(old and old.get('changed'))
                        if changed:
                            self.client.update(task['task_id'], reason='检测到代理出口IP变化，原任务继续，详情见节点记录')
                            self.client.call('/worker/ip-event', {'row': task['row']})
                            print(f"IP变化：第{task['row']}行 {old['ip']} -> {result['ip']}", flush=True)
                except Exception:
                    result['check_failed'] = True
                    result['ip'] = previous.get(task['task_id'], {}).get('ip', '')
                results.append(result)
            self.ip_checks = results

    def screenshot(self, task_id):
        task = next((t for t in self.client.call('/worker/active')['tasks'] if t['task_id'] == task_id), None)
        if not task or not task.get('environment') or self.adapter is None:
            raise NodeError('没有当前任务的活动环境')
        return capture_environment(self.adapter.client, task['environment'])


def capture_environment(client, environment, *, evidence=False):
        data = client._remark_request('GET', '/api/v1/browser/active', params={'user_id': environment})
        port = str(data.get('debug_port', ''))
        if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise NodeError('浏览器控制端口未就绪')
        import playwright
        node = Path(playwright.__file__).parent / 'driver/node.exe'
        result = subprocess.run([str(node), str(Path(__file__).with_name('account_cluster_snapshot.cjs')), port] +
                                (['--evidence'] if evidence else []),
                                capture_output=True, timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode != 0:
            raise NodeError('浏览器当前画面暂不可用')
        import base64
        return base64.b64decode(result.stdout)


def agent_app(agent):
    app = Flask(__name__)

    @app.before_request
    def authenticate():
        supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
        if not hmac.compare_digest(supplied, agent.config['token']):
            return jsonify(error='认证失败'), 401

    @app.get('/health')
    def health():
        return jsonify(agent.status())

    @app.post('/pipeline/proofs')
    def pipeline_proofs():
        from account_creation.pipeline_proof import read_proof
        items=(request.get_json() or {}).get('items')
        if not isinstance(items,list) or not 1<=len(items)<=100 or agent.adapter is None:
            return jsonify(error='原节点未就绪或请求无效'),409
        results=[]
        for item in items:
            try:
                proof=read_proof(item,agent.adapter.store.database)
                results.append({'id':item['id'],'proof':proof})
            except Exception:
                results.append({'id':item.get('id'),'error':'原账号、环境或断点未能核对'})
        return jsonify(results=results)

    @app.post('/pipeline/source-closed')
    def pipeline_source_closed():
        environment=(request.get_json() or {}).get('environment')
        if not isinstance(environment,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',environment) or agent.adapter is None:
            return jsonify(closed=False)
        try:
            data=agent.adapter.client._remark_request('GET','/api/v1/browser/active',params={'user_id':environment})
            return jsonify(closed=data.get('status')=='Inactive')
        except Exception:
            return jsonify(closed=False)

    @app.get('/logs')
    def logs():
        paths = [agent.root / 'agent.log'] + sorted(agent.root.glob('batch-*.log'), key=lambda p: p.stat().st_mtime)[-1:]
        lines = []
        for path in paths:
            if path.exists():
                with path.open('rb') as stream:
                    stream.seek(max(0, path.stat().st_size - 48000))
                    lines.extend(stream.read().decode('utf-8', errors='replace').splitlines()[-100:])
        return jsonify(lines=lines[-150:])

    @app.get('/screenshot/<task>')
    def screenshot(task):
        try:
            return agent.screenshot(task), 200, {'Content-Type': 'image/png', 'Cache-Control': 'no-store'}
        except Exception:
            return jsonify(error='当前画面暂不可用，未刷新或操作浏览器'), 409

    @app.get('/evidence/<identity>')
    def evidence(identity):
        if not re.fullmatch(r'[a-f0-9]{32}', identity):
            return jsonify(error='证据编号无效'), 404
        path = agent.root / 'evidence' / identity / 'screen.png'
        if not path.is_file():
            return jsonify(error='失败时画面不可读取，原断点已保存'), 404
        from flask import send_file
        return send_file(path, mimetype='image/png', max_age=0)

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--job', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    os.environ['YUNYUE_CLUSTER_NODE_CONFIG'] = str(args.config.resolve())
    os.environ['PYTHONUTF8'] = '1'
    if args.job:
        run_job(config, args.job)
        return
    with environment_lock('account-cluster-node-agent', Path(config['data_directory']) / 'locks'):
        agent = Agent(config)
        agent.preflight()
        if args.check:
            print(json.dumps(agent.status(), ensure_ascii=False))
            return
        print('节点基础服务已启动；单机最多3条，等待管理页面明确启动', flush=True)
        threading.Thread(target=agent.loop, daemon=True).start()
        threading.Thread(target=agent.claim_keepalive, daemon=True).start()
        threading.Thread(target=agent.monitor_ips, daemon=True).start()
        serve(agent_app(agent), config.get('bind', '0.0.0.0'), config.get('port', 8089),
              config['tls_certificate'], config['tls_key'])


if __name__ == '__main__':
    main()
