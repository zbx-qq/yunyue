"""账号创建模块所有本地AdsPower请求共用的跨进程限速槽。"""
import hashlib
import json
import math
import os
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from account_creation.api_diagnostics import ApiDiagnostic, ApiDiagnosticError
from shared.environment_lock import EnvironmentInUse, environment_lock
from shared.paths import PROJECT_ROOT


RATE_DIRECTORY = PROJECT_ROOT / 'work/account_creation/api_rate_limit'
MIN_INTERVAL = 1.1
WAIT_TIMEOUT = 90.0
BROWSER_START_INTERVAL = 15.0


class ApiRateLimitError(ApiDiagnosticError):
    """限速或启动冷却记录未确认；不会自动重发请求。"""


def service_key(base_url):
    parsed = urlsplit(base_url)
    host = (parsed.hostname or '').casefold()
    if host in {'local.adspower.net', 'localhost', '127.0.0.1', '::1'}:
        host = 'local-api'
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    return hashlib.sha256(f'{host}:{port}'.encode()).hexdigest()


def _failure(reason):
    return ApiRateLimitError(diagnostic=ApiDiagnostic('api_gate', reason))


def _write(path, deadline, monotonic_deadline):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
            temporary = handle.name
            json.dump({'version': 1, 'next_allowed': deadline, 'next_monotonic': monotonic_deadline}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def _request_slot(base_url, *, directory=None, interval=MIN_INTERVAL, timeout=WAIT_TIMEOUT):
    """持锁等待并先落盘请求时间，再发一次请求；不会自动重发HTTP。"""
    if not 0 < interval <= 60 or not 0 < timeout <= 180:
        raise ValueError('限速参数无效')
    directory = Path(directory) if directory is not None else RATE_DIRECTORY
    key = service_key(base_url)
    path = directory / (key + '.json')
    end = time.monotonic() + timeout
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(environment_lock(key, directory))
                break
            except EnvironmentInUse:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise _failure('gate_timeout') from None
                time.sleep(min(.05, remaining))
            except OSError:
                raise _failure('gate_state') from None
        try:
            if path.exists():
                record = json.loads(path.read_text(encoding='utf-8'))
                if (not isinstance(record, dict) or set(record) != {'version', 'next_allowed', 'next_monotonic'}
                        or type(record['version']) is not int or record['version'] != 1
                        or type(record['next_allowed']) not in (float, int)
                        or not math.isfinite(record['next_allowed']) or record['next_allowed'] < 0
                        or type(record['next_monotonic']) not in (float, int)
                        or not math.isfinite(record['next_monotonic']) or record['next_monotonic'] < 0):
                    raise ValueError
                delay = record['next_allowed'] - time.time()
                if delay > interval + 5:
                    raise _failure('gate_clock')
                monotonic_delay = record['next_monotonic'] - time.monotonic()
                if monotonic_delay > interval + 5:
                    # 系统重启可能重置单调时钟；旧墙钟已过期时至少再等一个完整间隔。
                    if delay > 0:
                        raise _failure('gate_clock')
                    monotonic_delay = interval
                delay = max(delay, monotonic_delay)
                if delay > 0:
                    if time.monotonic() + delay > end:
                        raise _failure('gate_timeout')
                    time.sleep(delay)
            # 即便进程随后被杀，下一进程仍须遵守已提交的冷却时间。
            _write(path, time.time() + interval, time.monotonic() + interval)
        except (OSError, ValueError, TypeError):
            raise _failure('gate_state') from None
        yield


@contextmanager
def api_slot(base_url, *, directory=None, interval=MIN_INTERVAL, timeout=WAIT_TIMEOUT):
    """所有API沿用原启动间隔，不受窗口专用冷却影响。"""
    if not 0 < interval <= 10:
        raise ValueError('限速参数无效')
    with _request_slot(base_url, directory=directory, interval=interval, timeout=timeout):
        yield


@contextmanager
def browser_start_slot(base_url, *, directory=None):
    """批量窗口单独排队；前次start返回后至少15秒再允许下一次start。"""
    directory = Path(directory) if directory is not None else RATE_DIRECTORY / 'browser_start'
    path = directory / (service_key(base_url) + '.json')
    try:
        with _request_slot(base_url, directory=directory, interval=BROWSER_START_INTERVAL, timeout=180):
            try:
                yield
            finally:
                # 启动可能在公共API槽排队或请求耗时较长；返回后重记冷却，
                # 不让后续窗口因之前预留时间已过而紧接着打开。异常也不重发。
                try:
                    _write(path, time.time() + BROWSER_START_INTERVAL,
                           time.monotonic() + BROWSER_START_INTERVAL)
                except (OSError, ValueError, TypeError):
                    raise ApiRateLimitError(diagnostic=ApiDiagnostic(
                        'browser_start_gate', 'start_cooldown_state')) from None
    except ApiRateLimitError as exc:
        raise ApiRateLimitError(diagnostic=replace(exc.diagnostic, stage='browser_start_gate')) from None
