"""任务自建标签页的打开、重试与有界清理。"""
import time
from playwright.sync_api import Error as PlaywrightError
from shared.browser_control import bounded_browser_call
from shared.errors import RetryableTaskError
from shared.runtime import LOGGER

ACTION_TIMEOUT = 30000
NAVIGATION_DELAYS = (0, 3, 8)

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
