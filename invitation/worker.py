"""邀请审批执行适配器，通过检查点和结果回调与队列交互。"""
import time
import requests
from urllib.parse import urlencode
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, sync_playwright
from invitation.approval import normalize_email, run_approval, verify_approval_result
from shared.errors import ReviewRequired, RetryableTaskError
from shared.runtime import LOGGER, LOG_TASK_ID, TASK_RUNTIME
from shared.adspower import adspower_get, connect_environment, get_environment_remark, wait_control_closed
from shared.pages import open_task_page, close_task_pages
from shared.task_parameters import task_environment_ids

FACEBOOK_REQUESTS_URL = "https://business.facebook.com/latest/settings/requests"
CONFIRM_BUTTON_SELECTOR = '[role="button"][data-surface$="approve-request-modal-confirm-button"]'
ACTION_TIMEOUT = 30000
KEEP_BROWSER_OPEN = True

def build_requests_url(bm_code):
    bm_code = str(bm_code).strip() if bm_code is not None else ""
    if not bm_code or not bm_code.isascii() or not bm_code.isdecimal():
        raise ValueError(f"bm_code 必须为数字形式的业务 ID，当前值: {bm_code!r}")
    return f"{FACEBOOK_REQUESTS_URL}?{urlencode({'business_id': bm_code})}"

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
