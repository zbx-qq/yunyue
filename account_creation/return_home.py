"""Done 后退出账号中心并经 Home 返回首页；不关闭浏览器或标签页。"""
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.profile_home import _facebook_page
from account_creation.settings_navigation import SettingsNavigationReviewRequired, _confirm_settings, _settings_url
from account_creation.totp_setup import _guard
from account_creation.two_factor_dom import active_elements
from account_creation.profile_navigation import profile_button
from shared.browser_control import bounded_browser_call
from account_creation.ui_diagnostics import diagnose, ui_checked


class ReturnHomeReviewRequired(SettingsNavigationReviewRequired):
    """退出账号中心或返回首页的结果需要人工核查。"""


def _home_url(url):
    return _facebook_page(url) and urlsplit(url).path == '/'


@ui_checked('home_back')
def return_to_facebook_home(page, *, settings_page=None, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """调用方传入进入账号中心前的页面；返回已确认首页的实际页面。"""
    if getattr(page, '_yunyue_return_home_attempted', False):
        raise ReturnHomeReviewRequired('本页已尝试返回首页，请核查保留页面；不会重复点击')
    if getattr(page, '_yunyue_totp_done_clicked', False) is not True:
        raise ReturnHomeReviewRequired('Done 尚未确认点击，未开始返回首页')
    stage = 'home_back'
    try:
        _guard(page)
        expect(active_elements(page.get_by_role('button', name='Done', exact=True))).to_have_count(0, timeout=timeout_ms)
        # 窗口尺寸已前移到环境创建/启动参数；Done后直接退出，不再临时缩放。
        back = active_elements(page.get_by_role('button', name='Back to Facebook Settings', exact=True))
        expect(back).to_have_count(1, timeout=timeout_ms)
        expect(back).to_be_enabled(timeout=timeout_ms)
        expect(active_elements(page.get_by_role('button', name='Done', exact=True))).to_have_count(0, timeout=timeout_ms)
        _guard(page)
        setattr(page, '_yunyue_return_home_attempted', True)
        back.click(timeout=timeout_ms)
        # 账号中心可能在当前标签页，也可能由页面自身关闭独立窗口。
        # 只使用调用方保留的原设置页，不扫描/猜测其他标签页，不主动 close。
        try:
            page.wait_for_url(_settings_url, wait_until='domcontentloaded', timeout=timeout_ms)
            target = page
        except PlaywrightError as error:
            if (not page.is_closed() or settings_page is None or settings_page is page
                    or settings_page.is_closed()):
                raise diagnose(ReturnHomeReviewRequired('尚未确认返回原 Facebook 设置页，请核查保留窗口'),
                               stage, source=error) from None
            target = settings_page
        _confirm_settings(target, timeout_ms)
        if target is not page:
            bounded_browser_call(target, 'bring_to_front', timeout=5)
        stage = 'home_entry'
        home = target.get_by_role('link', name='Home', exact=True).filter(visible=True)
        expect(home).to_have_count(1, timeout=timeout_ms)
        expect(home).to_be_enabled(timeout=timeout_ms)
        href = home.get_attribute('href')
        if (not _settings_url(target.url) or not href or not _home_url(urljoin(target.url, href))
                or home.get_attribute('target') not in (None, '', '_self')):
            raise ReturnHomeReviewRequired('Home 入口地址或打开方式不符，未点击')
        if getattr(target, '_yunyue_facebook_home_attempted', False):
            raise ReturnHomeReviewRequired('此设置页已尝试点击 Home，请先核查保留页面')
        setattr(target, '_yunyue_facebook_home_attempted', True)
        home.click(timeout=timeout_ms)
        stage = 'home_url'
        target.wait_for_url(_home_url, wait_until='domcontentloaded', timeout=timeout_ms)
        stage = 'home_main'
        expect(target.get_by_role('main').filter(visible=True)).to_have_count(1, timeout=timeout_ms)
        stage = 'home_avatar'
        expect(profile_button(target)).to_have_count(
            1, timeout=timeout_ms)
        stage = 'home_entry'
        expect(target.get_by_role('link', name='Home', exact=True).filter(visible=True)).to_have_count(1, timeout=timeout_ms)
        if not _home_url(target.url):
            raise ReturnHomeReviewRequired('首页地址已变化，请核查保留页面')
        return target
    except ReturnHomeReviewRequired as error:
        diagnose(error, stage)
        raise
    except (SettingsNavigationReviewRequired, PlaywrightError, AssertionError, ValueError) as error:
        raise diagnose(ReturnHomeReviewRequired('返回设置或首页未能确认，请查看保留页面；不会重复点击或关闭窗口'),
                       stage, source=error) from None
