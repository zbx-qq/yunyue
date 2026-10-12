"""AdsPower API 与可恢复的 CDP 连接；不包含审批、绑卡或回传业务。"""
import os
import time
from urllib.parse import urlsplit
import requests
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout
from shared.errors import ReviewRequired, RetryableTaskError
from shared.runtime import LOGGER, TASK_RUNTIME

ADSPOWER_BASE_URL = "http://local.adspower.net:50325"
CONNECT_DELAYS = (0, 3, 8)
ADSPOWER_HEADERS = {}
if os.getenv("ADSPOWER_API_KEY"):
    ADSPOWER_HEADERS["Authorization"] = f"Bearer {os.environ['ADSPOWER_API_KEY']}"

def adspower_get(path, params):
    response = requests.get(
        f"{ADSPOWER_BASE_URL}{path}",
        params=params, headers=ADSPOWER_HEADERS, timeout=(10, 60),
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("code") != 0:
        message = payload.get("msg") if isinstance(payload, dict) else payload
        raise ValueError(f"AdsPower 接口 {path} 失败: {message}")
    data = payload.get("data")
    # 某些 AdsPower 版本的 stop 成功响应没有 data，以 code=0 为准。
    if path == "/api/v1/browser/stop" and data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"AdsPower 接口 {path} 未返回有效 data")
    return data

def connect_environment(playwright, environment_id, environments_to_close):
    state, save = TASK_RUNTIME.get() or ({'restarted_environments': []}, lambda _: None)
    restarted = state.setdefault('restarted_environments', [])
    last_error, endpoint, cdp_faults = None, None, 0

    def connect_once():
        nonlocal endpoint, cdp_faults
        data = adspower_get('/api/v1/browser/start', {'user_id': environment_id, 'ip_tab': 0})
        environments_to_close.add(environment_id)
        ws = data.get('ws')
        endpoint = ws.get('puppeteer') if isinstance(ws, dict) else None
        if not endpoint:
            raise RetryableTaskError(f'环境 {environment_id} 暂未返回浏览器控制地址')
        try:
            browser = playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
        except PlaywrightError as exc:
            if any(text in str(exc) for text in ('response: 401', 'response: 403')):
                raise ReviewRequired(f'环境 {environment_id} 控制通道拒绝授权，需要核查') from None
            if not isinstance(exc, PlaywrightTimeout) and not any(text in str(exc) for text in
                ('ECONNREFUSED', 'ECONNRESET', 'WebSocket error', 'Browser closed', 'browser has been closed', 'Target closed')):
                raise ReviewRequired(f'环境 {environment_id} 控制协议异常，需要核查：{exc}') from None
            cdp_faults += 1
            raise RetryableTaskError(f'环境 {environment_id} 浏览器控制通道连接失败：{exc}') from None
        if not browser.contexts:
            raise RetryableTaskError(f'环境 {environment_id} 没有可用的浏览器上下文')
        return browser, browser.contexts[0]

    for attempt, delay in enumerate(CONNECT_DELAYS, 1):
        if delay:
            time.sleep(delay)
        try:
            return connect_once()
        except (RetryableTaskError, requests.ConnectionError, requests.Timeout) as exc:
            last_error = exc
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code < 500:
                raise
            last_error = exc
        LOGGER.warning('环境 %s 第 %s/3 次连接失败，将重新获取控制地址：%s', environment_id, attempt, last_error)

    # 连续三次 CDP 故障可确认控制通道不可用；API 自身失败不重启环境。
    local_control = urlsplit(endpoint or '').hostname in ('127.0.0.1', 'localhost', '::1')
    if cdp_faults == 3 and local_control and environment_id not in restarted:
        restarted.append(environment_id)
        save(state)  # 在关闭环境前持久化，异常退出后也不会再次自动重启。
        LOGGER.warning('环境 %s 连续三次控制通道失败，执行本任务中该环境唯一一次重启', environment_id)
        try:
            adspower_get('/api/v1/browser/stop', {'user_id': environment_id})
            # 等旧控制端口停止，避免 stop 的异步关闭过程返回旧地址。
            wait_control_closed(endpoint)
            for attempt in range(3):
                time.sleep(2)
                try:
                    result = connect_once()
                    LOGGER.info('环境 %s 重启后控制连接已恢复', environment_id)
                    return result
                except (RetryableTaskError, requests.ConnectionError, requests.Timeout) as exc:
                    last_error = exc
        except (requests.RequestException, ValueError, RetryableTaskError) as exc:
            last_error = exc
    raise RetryableTaskError(f'环境 {environment_id} 本轮连接未恢复：{last_error}') from None

def wait_control_closed(endpoint, timeout=15):
    import socket
    location = urlsplit(endpoint or '')
    if location.hostname not in ('127.0.0.1', 'localhost', '::1') or not location.port:
        raise RetryableTaskError('无法确认旧控制端口已停止，暂不重新打开环境')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((location.hostname, location.port), timeout=1):
                pass
        except OSError:
            return
        time.sleep(0.3)
    raise RetryableTaskError('旧浏览器控制端口尚未停止，延后重试')

def get_environment_remark(environment_id):
    data = adspower_get("/api/v1/user/list", {"user_id": environment_id, "page_size": 100})
    rows = data.get("list")
    matches = [row for row in rows if isinstance(row, dict) and row.get("user_id") == environment_id] if isinstance(rows, list) else []
    if len(matches) != 1 or not isinstance(matches[0].get("remark"), str):
        raise ValueError("AdsPower 未返回当前环境唯一的备注信息")
    return matches[0]["remark"]
