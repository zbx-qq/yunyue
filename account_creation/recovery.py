"""Cluster-only failure evidence and bounded recovery policy; never resets business checkpoints."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import secrets
import time

from account_creation import batch
from account_creation.registration import RegistrationState
from account_creation.workflow_state import WorkflowState
from shared.environment_lock import environment_lock

_reopening = ContextVar('cluster_reopening', default=False)


@contextmanager
def reopening(enabled=True):
    token = _reopening.set(enabled)
    try:
        yield
    finally:
        _reopening.reset(token)


def is_reopening():
    return _reopening.get()


def plan(record, workflow=None, registration=None):
    """Pure policy. Ambiguous writes require human review, never another submit."""
    if record.get('outcome') == 'completed':
        return 'close', '业务已完成，只确认关闭原环境'
    if record.get('creation') != 'ready' or not record.get('environment'):
        return 'manual', '环境创建记录未能确认，保留原记录待处理'
    if workflow is None:
        if registration and registration.get('status') not in {'prepared', 'profile_home_opened'}:
            return 'verify', '只核查原注册结果，不重复注册提交'
        return 'resume', '从原环境恢复，仍由原注册检查点防止重复提交'
    steps = workflow.get('steps', {})
    page = workflow.get('page_creation', {})
    if steps.get('entry') and steps.get('done') != 'done':
        return 'manual', '2FA弹窗可能无法随关窗恢复，保留密钥摘要及原断点待处理'
    if steps.get('home') == 'done':
        if page.get('restriction') or page.get('steps', {}).get('verify') == 'done':
            return 'verify', '仅核查原业务完成记录'
        if page.get('steps'):
            return 'manual', '公共主页向导中途退出，需核查原主页，不能重复创建'
    if any(value == 'attempting' for value in steps.values()):
        return 'verify', '先核查原步骤结果，已完成步骤不重复执行'
    return 'resume', '核对本人账号后，继续第一个未完成步骤'


def load_plan(account, options, database):
    store = batch.BatchStore(database)
    record = store.get(account.account, account.fingerprint)
    if not record:
        return ('manual', '原批量记录缺失，禁止重新创建'), None, None, None
    env = record.get('environment')
    if not env:
        return plan(record), record, None, None
    # Constructors validate identity and the original ordered state; never manufacture missing state.
    registration = RegistrationState(env)
    reg = None
    if registration.path.exists():
        registration.prepare(account.config, resume=True)
        reg = registration.record
    identity = reg['identity'] if reg else '0' * 64
    # If no registration exists there cannot be a trustworthy workflow identity.
    path = WorkflowState(env, identity).path
    workflow = WorkflowState(env, identity).record if path.exists() else None
    return plan(record, workflow, reg), record, workflow, reg


def safe_plan(account, options, database):
    try:
        return load_plan(account, options, database)[0]
    except Exception:
        return 'manual', '原断点或账号身份核查失败，未重建或清除记录'


def finalize_failure(account, options, database, result, directory, capture=None):
    """Persist evidence first, then close under original locks. Failure does not become success."""
    if result.outcome == 'completed':
        return result
    environment = result.environment
    root = Path(directory)
    identity = secrets.token_hex(16)
    folder = root / identity
    folder.mkdir(parents=True, exist_ok=False)
    mode, note = safe_plan(account, options, database)
    metadata = {'mode': mode, 'note': note, 'window_closed': None if not environment else False,
                'evidence': identity, 'stage': result.reason or 'workflow'}
    snapshot = {'version': 1, 'at': time.time(), 'environment': environment, 'row': account.row,
                'outcome': result.outcome, 'diagnostic': result.diagnostic, 'recovery': metadata}
    try:
        _, record, workflow, registration = load_plan(account, options, database)
        snapshot.update(batch=record, workflow=workflow, registration=registration)
    except Exception:
        snapshot['checkpoint_error'] = '原检查点无法读取，保留原文件'
    # Durable checkpoint copy must precede screenshot and stop. No credentials or raw API errors.
    def save():
        temporary = folder / 'record.tmp'
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(snapshot, stream, ensure_ascii=False)
            stream.flush()
            import os
            os.fsync(stream.fileno())
        temporary.replace(folder / 'record.json')
    save()
    if environment:
        with environment_lock(account.account, batch.BatchStore(database).locks):
            # Capture is read-only CDP, in the same environment, before stop.
            try:
                if capture:
                    pixels = capture(environment)
                    (folder / 'screen.png').write_bytes(pixels)
                    snapshot['screenshot'] = 'screen.png'
            except Exception:
                snapshot['screenshot_error'] = '当前环境画面不可读取，原断点已保存'
            save()
            if result.outcome == 'close_pending':
                # execute_with_retries already consumed this round's close budget.
                # Evidence finalization must not issue a fifth stop call.
                snapshot['close_error'] = '本轮关闭重试预算已用完，保留占用等待明确重试'
            else:
                try:
                    batch.BatchClient(options.base_url).close_completed(environment)
                    metadata['window_closed'] = True
                except Exception:
                    snapshot['close_error'] = '原环境关闭尚未确认，保留占用并仅重试关闭'
            save()
    return replace(result, recovery=metadata,
                   outcome='completed' if result.outcome == 'close_pending' and metadata['window_closed'] else result.outcome)


def close_only(task, adapter):
    """No prepare, start, login, upload or business execution is permitted here."""
    account = batch.account_from_config(task['config'], adapter.options, row=task['row'])
    with environment_lock(account.account, adapter.store.locks):
        record = adapter.store.get(account.account, account.fingerprint)
        if not record or record['environment'] != task['environment']:
            raise batch.BatchStateError('关闭任务未匹配原环境')
        adapter.client.close_completed(task['environment'])
        if record['outcome'] == 'completed':
            adapter.store.update(account.account, account.fingerprint, close_state='closed')
    return True
