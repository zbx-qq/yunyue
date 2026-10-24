"""固定的页面步骤诊断；不保存第三方异常、页面正文或账号配置。"""
from contextlib import contextmanager
from functools import wraps

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from account_creation.api_diagnostics import ApiDiagnostic


def diagnose(error, stage, *, source=None, reason=None):
    existing = getattr(source if source is not None else error, 'diagnostic', None)
    if isinstance(existing, ApiDiagnostic):
        error.diagnostic = existing
        return error
    cause = source if source is not None else error
    if reason is None:
        if isinstance(cause, PlaywrightTimeout):
            reason = 'ui_timeout'
        elif isinstance(cause, AssertionError):
            # Playwright expect 的超时异常是 AssertionError；只分类，不记录原文。
            reason = 'ui_timeout' if 'timeout' in str(cause).casefold() else 'ui_mismatch'
        elif isinstance(cause, PlaywrightError):
            reason = 'ui_control'
        else:
            reason = 'ui_unconfirmed'
    error.diagnostic = ApiDiagnostic(stage, reason)
    return error


@contextmanager
def ui_step(stage):
    try:
        yield
    except Exception as error:
        diagnose(error, stage)
        raise


def ui_checked(stage):
    def decorate(operation):
        @wraps(operation)
        def checked(*args, **kwargs):
            with ui_step(stage):
                return operation(*args, **kwargs)
        return checked
    return decorate
