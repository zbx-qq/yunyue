"""单个后台消费者顺序处理推送产生的 SQLite 审批队列并独立重试结果回传。"""

import argparse
import json
import logging
import os
import sys
import sqlite3
import time
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from facebook_approval import normalize_email, run_approval, verify_approval_result
from browser_control import bounded_browser_call

from approval_queue import (DEFAULT_DB, QueueWorker, ReviewRequired, RetryableTaskError, WorkerLock, connection, finish_task,
                            import_legacy_results, prepare_database, recover_interrupted, task_environment_ids)


REPORT_URL = "https://business.wewallmedia.com/api/busine_invites/approve"
LOG_FILE = Path(__file__).resolve().parent / "logs" / "automation.log"
LOGGER = logging.getLogger("automation")
LOG_TASK_ID = ContextVar("automation_task_id", default="-")
TASK_RUNTIME = ContextVar('task_runtime', default=None)
HEADERS = {
    "X-Access-Key": os.getenv("X_ACCESS_KEY", ""),
    "Accept-Language": "zh_CN",
    "Accept": "application/json",
}
# 沿用 main.py 的鉴权方式；配置实际 token 时才发送 Authorization。
if os.getenv("ACCESS_TOKEN"):
    HEADERS["Authorization"] = os.environ["ACCESS_TOKEN"]

ADSPOWER_BASE_URL = "http://local.adspower.net:50325"
FACEBOOK_REQUESTS_URL = "https://business.facebook.com/latest/settings/requests"
CONFIRM_BUTTON_SELECTOR = '[role="button"][data-surface$="approve-request-modal-confirm-button"]'
ACTION_TIMEOUT = 30000
# 关闭任务页面，正常情况下保留环境；只在控制通道异常时重启环境。
KEEP_BROWSER_OPEN = True
CONNECT_DELAYS = (0, 3, 8)
NAVIGATION_DELAYS = (0, 3, 8)
ADSPOWER_HEADERS = {}
if os.getenv("ADSPOWER_API_KEY"):
    ADSPOWER_HEADERS["Authorization"] = f"Bearer {os.environ['ADSPOWER_API_KEY']}"


class TaskLogFilter(logging.Filter):
    def filter(self, record):
        record.task_id = LOG_TASK_ID.get()
        return True


def setup_logging(level="INFO"):
    """UTF-8 控制台和文件日志，单个文件最多 5 MB，保留 5 份历史文件。"""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    console_handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | task=%(task_id)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S +08:00",
    )
    # 使用 Asia/Shanghai 对应的 UTC+08:00，避免日志受主机时区设置影响。
    formatter.converter = lambda timestamp: time.gmtime(timestamp + 8 * 60 * 60)
    for handler in LOGGER.handlers[:]:
        LOGGER.removeHandler(handler)
        handler.close()
    LOGGER.filters.clear()
    LOGGER.addFilter(TaskLogFilter())
    LOGGER.setLevel(level)
    LOGGER.propagate = False
    for handler in (console_handler, file_handler):
        handler.setFormatter(formatter)
        LOGGER.addHandler(handler)


def normalize_task_id(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("任务缺少有效的整数 id，无法回传结果")
    text = str(value).strip()
    if not text.isascii() or not text.isdecimal() or int(text) <= 0:
        raise ValueError(f"任务 id 无效: {value!r}")
    return int(text)


def report_result(task_id, status, remark):
    """按截图提交 multipart/form-data；不手写 Content-Type 的 boundary。"""
    if status not in ("1", "2"):
        raise ValueError("回传 status 只能为字符串 1 或 2")
    response = requests.post(
        REPORT_URL,
        headers=HEADERS,
        files={
            "id": (None, str(normalize_task_id(task_id))),
            "status": (None, status),
            "remark": (None, "" if status == "1" else remark),
        },
        timeout=(10, 30),
        allow_redirects=False,
    )
    LOGGER.info(f'任务 {task_id} 回传 HTTP 状态码: {response.status_code}')
    response.raise_for_status()
    if not 200 <= response.status_code < 300:
        raise ValueError(f"回传接口返回非成功状态 {response.status_code}")
    if response.status_code == 204:
        return
    try:
        payload = response.json()
    except requests.exceptions.JSONDecodeError as exc:
        raise ValueError("回传接口未返回有效 JSON，无法确认回传成功") from exc
    if not isinstance(payload, dict):
        raise ValueError("回传接口返回结构异常")
    code = payload.get("code")
    api_status = str(payload.get("status", "")).lower()
    if (
        payload.get("success") is False
        or (code is not None and str(code) not in ("0", "200"))
        or api_status in ("error", "failed", "failure", "fail")
    ):
        raise ValueError(f"回传被拒绝: {payload.get('message') or payload.get('msg') or payload}")
    if not (
        payload.get("success") is True
        or api_status == "success"
        or (code is not None and str(code) in ("0", "200"))
    ):
        raise ValueError(f"回传响应未包含明确成功标志: {payload}")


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


def build_requests_url(bm_code):
    bm_code = str(bm_code).strip() if bm_code is not None else ""
    if not bm_code or not bm_code.isascii() or not bm_code.isdecimal():
        raise ValueError(f"bm_code 必须为数字形式的业务 ID，当前值: {bm_code!r}")
    return f"{FACEBOOK_REQUESTS_URL}?{urlencode({'business_id': bm_code})}"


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


def track_task_page(page, owned_pages):
    if page not in owned_pages:
        owned_pages.append(page)
        page.on('popup', lambda popup: track_task_page(popup, owned_pages))


def close_task_pages(owned_pages):
    for page in reversed(owned_pages):
        try:
            if not page.is_closed():
                bounded_browser_call(page, 'close', timeout=5)
        except PlaywrightError:
            LOGGER.warning('任务标签页关闭失败，保留环境等待连接恢复')


def open_task_page(context, url, owned_pages=None):
    last_error = None
    for attempt, delay in enumerate(NAVIGATION_DELAYS, 1):
        if delay:
            time.sleep(delay)
        page, opened = None, False
        try:
            page = context.new_page()
            if owned_pages is not None:
                track_task_page(page, owned_pages)
            page.set_default_timeout(ACTION_TIMEOUT)
            response = page.goto(url, wait_until='domcontentloaded', timeout=45000)
            if response is not None and response.status >= 500:
                raise RetryableTaskError(f'目标页面返回 HTTP {response.status}')
            if response is not None and response.status >= 400:
                raise ValueError(f'目标页面返回 HTTP {response.status}')
            opened = True
            return page
        except (PlaywrightError, RetryableTaskError) as exc:
            last_error = exc
            LOGGER.warning('任务页面第 %s/3 次打开失败：%s', attempt, exc)
        finally:
            if not opened and page is not None:
                try:
                    bounded_browser_call(page, 'close', timeout=5)
                    if owned_pages is not None and page in owned_pages:
                        owned_pages.remove(page)
                except PlaywrightError:
                    pass
    raise RetryableTaskError(f'任务页面连接或加载失败：{last_error}') from None


def get_environment_remark(environment_id):
    data = adspower_get("/api/v1/user/list", {"user_id": environment_id, "page_size": 100})
    rows = data.get("list")
    matches = [row for row in rows if isinstance(row, dict) and row.get("user_id") == environment_id] if isinstance(rows, list) else []
    if len(matches) != 1 or not isinstance(matches[0].get("remark"), str):
        raise ValueError("AdsPower 未返回当前环境唯一的备注信息")
    return matches[0]["remark"]


def approve_pending_request(page, before_confirm, task, remark_provider, attempt_budget=None, environment_id=None):
    return run_approval(page, task, before_confirm, remark_provider,
                        CONFIRM_BUTTON_SELECTOR, build_requests_url(task["bm_code"]),
                        timeout=ACTION_TIMEOUT / 1000, attempt_budget=attempt_budget, environment_id=environment_id)


def execute_environment(playwright, task, environment_id, before_confirm, on_outcome, attempt_budget=None):
    """尝试一个环境；成功结果在清理前保存，失败由外层统一汇总。"""
    page = None
    owned_pages = []
    environments_to_close = set()
    url = build_requests_url(task["bm_code"])
    LOGGER.info("尝试环境：environment_id=%s business_id=%s temp_email=%s 请求地址=%s",
                environment_id, task["bm_code"], task["temp_email"], url)
    try:
        _, context = connect_environment(playwright, environment_id, environments_to_close)
        page = open_task_page(context, url, owned_pages)
        result = approve_pending_request(page, before_confirm, task, lambda: get_environment_remark(environment_id),
                                         attempt_budget=attempt_budget, environment_id=environment_id)
        if result == "completed":
            on_outcome("1", "")
        elif result == "no_match":
            LOGGER.error("环境 %s 审批筛选失败：原因=未找到匹配 Removed-user 类型和 temp_email 的待审核请求；目标邮箱=%s；当前页面=%s",
                         environment_id, task["temp_email"], page.url)
        else:
            raise ReviewRequired("执行环境未返回明确的审批结果")
        return result
    finally:
        close_task_pages(owned_pages)
        LOGGER.info('环境 %s 本次任务标签页已清理，保留环境=%s', environment_id, KEEP_BROWSER_OPEN)
        if not KEEP_BROWSER_OPEN:
            for environment in sorted(environments_to_close):
                try:
                    adspower_get("/api/v1/browser/stop", {"user_id": environment})
                    LOGGER.info("环境 %s 已关闭", environment)
                except (requests.RequestException, ValueError):
                    LOGGER.exception("环境 %s 关闭失败，请检查窗口状态", environment)


def execute_task(task, before_confirm, on_outcome):
    """同一业务任务顺序尝试各环境，首个成功停止，只保存一个最终结果。"""
    task_token = LOG_TASK_ID.set(str(task["id"]))
    try:
        normalize_email(task.get("temp_email"))
        build_requests_url(task["bm_code"])
        environments = task_environment_ids(task)
        failures, requires_review, transient = [], False, False
        runtime = dict(getattr(task, 'execution_state', {}))
        save = getattr(task, 'save_execution_state', lambda _: None)
        runtime_token = TASK_RUNTIME.set((runtime, save))
        def persist_otp(count):
            runtime['otp_attempts'] = count
            save(runtime)
        attempt_budget = {"attempts": runtime.get('otp_attempts', 0), 'persist': persist_otp}
        LOGGER.info("队列任务开始：environment_ids=%s，按顺序尝试，成功即停止", environments)
        with sync_playwright() as playwright:
            for index, environment in enumerate(environments, 1):
                confirming = False
                def confirm():
                    nonlocal confirming
                    # 在调用持久化检查点前就停止允许回退，数据库异常时也不能重复审批。
                    confirming = True
                    before_confirm()
                LOGGER.info("第 %s/%s 个环境：%s", index, len(environments), environment)
                try:
                    result = execute_environment(playwright, task, environment, confirm, on_outcome,
                                                 attempt_budget=attempt_budget)
                except Exception as exc:
                    if confirming:
                        LOGGER.warning('环境 %s 最终审批已开始，仅恢复连接核查结果，不重新提交', environment)
                        try:
                            _, context = connect_environment(playwright, environment, set())
                            check_pages = []
                            try:
                                check_page = open_task_page(context, build_requests_url(task['bm_code']), check_pages)
                                verified = verify_approval_result(check_page, task,
                                    lambda: get_environment_remark(environment), CONFIRM_BUTTON_SELECTOR,
                                    build_requests_url(task['bm_code']), timeout=ACTION_TIMEOUT/1000,
                                    attempt_budget=attempt_budget, environment_id=environment)
                            finally:
                                close_task_pages(check_pages)
                            if verified:
                                on_outcome('1', '')
                                LOGGER.info('环境 %s 恢复连接后核查确认审批完成', environment)
                                return
                        except Exception:
                            LOGGER.warning('环境 %s 恢复连接后仍无法确认最终审批结果', environment)
                        raise ReviewRequired(f"环境 {environment} 最终审批已开始，结果不确定，停止重复审批：{exc}") from None
                    failures.append(f"环境 {environment}：{exc}")
                    requires_review = requires_review or isinstance(exc, ReviewRequired)
                    transient = transient or isinstance(exc, RetryableTaskError)
                    LOGGER.error("环境 %s 本次未完成：原因=%s；最终审批尚未开始，可以尝试下一个环境", environment, str(exc))
                else:
                    if result == "completed":
                        LOGGER.info("环境 %s 已确认审批成功，停止尝试后续环境", environment)
                        return
                    if confirming:
                        raise ReviewRequired(f"环境 {environment} 最终审批已开始但未确认成功，停止切换环境")
                    failures.append(f"环境 {environment}：未找到匹配 Removed-user 类型和 temp_email 的待审核请求")
        reason = "所有环境均未完成审批；" + "；".join(failures)
        if requires_review:
            raise ReviewRequired(reason) from None
        if transient:
            raise RetryableTaskError(reason) from None
        on_outcome("2", reason)
    finally:
        if 'runtime_token' in locals():
            TASK_RUNTIME.reset(runtime_token)
        LOG_TASK_ID.reset(task_token)


def deliver_result(identifier, status, remark):
    task_token = LOG_TASK_ID.set(str(identifier))
    try:
        report_result(identifier, status, remark)
    finally:
        LOG_TASK_ID.reset(task_token)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="仅处理一个消费周期；默认持续等待推送队列")
    parser.add_argument("--db-file", type=Path, default=DEFAULT_DB)
    parser.add_argument("--list", action="store_true", help="查看最近 100 条任务状态")
    parser.add_argument("--resolve-task", type=int, help="人工核查后确认 needs_review 任务的业务 ID")
    parser.add_argument("--status", choices=("1", "2"), help="人工确认 1 成功或 2 失败")
    parser.add_argument("--remark", default="", help="人工确认失败的原因")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")
    args = parser.parse_args()
    if args.resolve_task is not None and (args.status is None or (args.status == "2" and not args.remark.strip())):
        parser.error("人工核查需要 --status；确认失败时还需要 --remark")
    setup_logging(args.log_level)
    try:
        prepare_database(args.db_file)
        if args.list:
            with connection(args.db_file) as db:
                rows = db.execute("SELECT task_id,status,phase,retry_count,retry_next_at,report_status,remark FROM approval_tasks ORDER BY queue_id DESC LIMIT 100").fetchall()
            for row in rows:
                print(json.dumps(dict(row), ensure_ascii=False))
            return 0
        if args.resolve_task is not None:
            with connection(args.db_file) as db:
                row = db.execute("SELECT queue_id FROM approval_tasks WHERE task_id=? AND status='needs_review'", (args.resolve_task,)).fetchone()
            if row is None:
                raise ValueError("未找到该任务，或任务不处于 needs_review 状态")
            finish_task(args.db_file, row["queue_id"], args.status, args.remark, expected="needs_review")
            LOGGER.info("任务 %s 已人工确认，等待结果回传", args.resolve_task)
            return 0
        with WorkerLock(args.db_file):
            imported = import_legacy_results(args.db_file, Path(__file__).resolve().parent / "work" / "approval_results.json")
            interrupted = recover_interrupted(args.db_file)
            runtime = {"pid": os.getpid(), "service": "approval_queue_worker", "database": str(args.db_file)}
            runtime_path = args.db_file.parent / "worker-runtime.json"
            runtime_path.write_text(json.dumps(runtime, indent=2), encoding="utf-8")
            LOGGER.info("队列消费者启动：数据库=%s 旧结果迁移=%s 中断待核查=%s", args.db_file, imported, interrupted)
            LOGGER.info("任务结束保留浏览器窗口：%s", KEEP_BROWSER_OPEN)
            worker = QueueWorker(args.db_file, execute_task, deliver_result, LOGGER)
            while True:
                worked = worker.step()
                if args.once:
                    return 0
                if not worked:
                    time.sleep(1)
    except KeyboardInterrupt:
        LOGGER.info("审批消费者已停止，未处理任务保留在 SQLite 中")
        return 0
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        LOGGER.exception("审批消费者停止，请检查数据库、状态或重复启动")
        return 1
    finally:
        LOGGER.info("程序结束")


if __name__ == "__main__":
    raise SystemExit(main())
