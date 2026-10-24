"""仅在本次自动续跑预算耗尽时，为Step1未确认保存截图并结束。"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from uuid import uuid4

from account_creation.api_diagnostics import attach_diagnostic
from account_creation.two_factor_dom import active_elements


EXHAUSTED_REASON = 'step1_unconfirmed_after_retries'
SCREENSHOT_DIRECTORY = Path(r'C:\Users\Admin\Desktop\工作日志')
ELIGIBLE_REASONS = {
    'page_submit_click_unobserved', 'page_submit_click_uncertain',
    'page_submit_no_transition', 'page_submit_platform_error', 'page_submit_unconfirmed',
}
_FINAL_ATTEMPT = ContextVar('account_creation_final_page_submit_attempt', default=None)


@contextmanager
def page_submission_attempt(attempt, retry_limit, budget=None):
    # 不把单账号入口、提前退出或缩短的预算当成已经追加三次续跑。
    context = {'last': attempt == retry_limit and retry_limit >= 3,
               'budget': budget if budget is not None else {'failed_checks': 0},
               'counted': False, 'clicked': False}
    token = _FINAL_ATTEMPT.set(context)
    try:
        yield
    finally:
        _FINAL_ATTEMPT.reset(token)


def submission_retry_allowed():
    context = _FINAL_ATTEMPT.get()
    return (context is not None and not context['clicked']
            and context['budget'].get('click_calls', 0) < 4)


def record_submission_click():
    """只计真正开始调用的点击；复核失败或只读检查不消耗点击预算。"""
    context = _FINAL_ATTEMPT.get()
    if context is not None:
        if not submission_retry_allowed():
            raise ValueError('Create Page点击预算已用完')
        context['budget']['click_calls'] = context['budget'].get('click_calls', 0) + 1
        context['clicked'] = True


def valid_screenshot_path(value, *, digest=None):
    if not isinstance(value, str) or not value:
        return False
    try:
        path = Path(value)
        prefix = 'create-page-step1-' + (digest[:16] + '-' if digest else '')
        return (path.is_absolute() and path.resolve().parent == SCREENSHOT_DIRECTORY.resolve()
                and path.name.startswith(prefix) and path.suffix.lower() == '.png')
    except (OSError, ValueError):
        return False


def valid_screenshot_file(value, *, digest=None):
    if not valid_screenshot_path(value, digest=digest):
        return False
    try:
        with Path(value).open('rb') as handle:
            header = handle.read(24)
        return (len(header) == 24 and header[:8] == b'\x89PNG\r\n\x1a\n'
                and header[12:16] == b'IHDR'
                and int.from_bytes(header[16:20], 'big') > 0
                and int.from_bytes(header[20:24], 'big') > 0)
    except OSError:
        return False


def finish_exhausted_submission(page, state, reason, log):
    """调用方仍持有原环境锁；不点击、刷新或再次创建。"""
    context = _FINAL_ATTEMPT.get()
    if context is None or reason not in ELIGIBLE_REASONS:
        return False
    progress = state.record['page_creation']
    if (not state.record['page_required'] or state.status('home') != 'done'
            or state.page_status('submit') != 'attempting' or progress['page_id'] is not None
            or progress['restriction'] or any(s in progress['steps'] for s in (
                'contact','customize','whatsapp','audience','notifications','verify'))):
        return False
    if not context['clicked']:
        return False
    if not context['counted']:
        context['budget']['failed_checks'] += 1
        context['counted'] = True
    if (not context['last'] or context['budget']['failed_checks'] < 4
            or context['budget'].get('click_calls', 0) < 4):
        return False
    from account_creation.page_creation import PageCreationReviewRequired
    try:
        if active_elements(page.get_by_text('Step 1 of 5', exact=True)).count():
            return False
        log('retry_budget_exhausted')
        log('screenshot_started')
        stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y%m%d-%H%M%S')
        filename = f'create-page-step1-{state.path.stem[:16]}-{stamp}-{uuid4().hex[:10]}.png'
        directory = SCREENSHOT_DIRECTORY.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / filename
        temporary = target.with_suffix('.partial.png')
        page.screenshot(path=str(temporary), type='png', full_page=True, timeout=15000)
        if not valid_screenshot_file(str(temporary), digest=state.path.stem):
            raise ValueError('Invalid screenshot')
        os.replace(temporary, target)
        log('screenshot_saved', screenshot=str(target))
    except Exception:
        log('screenshot_failed')
        raise attach_diagnostic(PageCreationReviewRequired('Step1未确认，截图保存失败，未按完成回填'),
                                'page_submit', 'page_submit_screenshot') from None
    try:
        state.finish_page_unavailable(EXHAUSTED_REASON, screenshot=str(target))
    except Exception:
        log('result_save_failed')
        raise attach_diagnostic(PageCreationReviewRequired('截图已保存，但结束状态保存未确认，未回填完成'),
                                'page_submit', 'page_submit_result_save') from None
    log('exhausted_recorded')
    return True
