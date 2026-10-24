"""经用户菜单进入设置页，只导航，不修改设置。"""
import re
import time
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.profile_home import _facebook_page
from account_creation.two_factor_dom import active_elements
from account_creation.page_scroll import find_with_top_retry
from account_creation.ui_diagnostics import diagnose, ui_checked, ui_step
from account_creation.profile_navigation import profile_button, own_profile_links, valid_own_profile_link


class SettingsNavigationReviewRequired(RuntimeError):
    """导航结果需要核查，保留浏览器和此前业务检查点。"""


def _settings_url(url):
    return _facebook_page(url) and urlsplit(url).path.rstrip('/') == '/settings'


def _accounts_center_links(scope):
    """新卡片以aria-label命名，旧卡片名称包含下方说明；统一保留唯一性核对。"""
    return active_elements(scope.get_by_role('link', name=re.compile(
        r'^(?:Accounts Center(?:\s|$)|See more in Accounts Center$)')))


def _guard(page):
    if not _facebook_page(page.url):
        raise SettingsNavigationReviewRequired('当前不是预期 Facebook 页面，设置导航已停止')
    path = urlsplit(page.url).path.rstrip('/')
    if path in {'/login', '/login.php', '/recover', '/chinabusinesses/userprofile'} or path.startswith(
            ('/login/', '/checkpoint', '/challenge')):
        raise SettingsNavigationReviewRequired('当前页面需要登录或验证，未继续设置导航')


@ui_checked('settings_layout')
def _confirm_settings(page, timeout_ms):
    with ui_step('settings_url'):
        page.wait_for_url(_settings_url, wait_until='domcontentloaded', timeout=timeout_ms)
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if not _settings_url(page.url):
            raise SettingsNavigationReviewRequired('设置页地址已变化，请查看保留页面')
        main = page.get_by_role('main').filter(visible=True)
        if main.count() == 1:
            legacy = main.get_by_role('heading', name=re.compile(r'^Settings(?:\s*&\s*privacy)?$', re.I)).filter(visible=True)
            if legacy.count() == 1 or _sidebar_settings_ready(page, main):
                return
        page.wait_for_timeout(50)
    main = page.get_by_role('main').filter(visible=True)
    reason = 'settings_main' if main.count() != 1 else _sidebar_settings_problem(page, main)
    raise diagnose(SettingsNavigationReviewRequired('设置页地址已到达，但主区域或设置导航标识未能核对，请查看保留页面'),
                   'settings_layout', reason=reason or 'ui_timeout')


def _sidebar_settings_ready(page, main):
    """新版标题位于侧栏，主区域通过明确名称、标题与搜索框共同核对。"""
    return _sidebar_settings_problem(page, main) is None


def _sidebar_settings_problem(page, main):
    sidebar = page.get_by_role('navigation', name='Navigation within settings', exact=True).filter(visible=True)
    if sidebar.count() != 1 or page.get_by_role('main', name='Settings', exact=True).filter(visible=True).count() != 1:
        return 'settings_sidebar'
    title = sidebar.get_by_role('heading', name='Settings & privacy', exact=True, level=1).filter(visible=True)
    find = main.get_by_role('heading', name='Find the setting you need', exact=True).filter(visible=True)
    search = main.get_by_role('textbox', name='Settings search input box', exact=True).filter(visible=True)
    center = _accounts_center_links(sidebar)
    if title.count() != 1 or find.count() != 1:
        return 'settings_title'
    if search.count() != 1:
        return 'settings_search'
    if center.count() != 1:
        return 'settings_center'
    try:
        target = urlsplit(urljoin(page.url, center.get_attribute('href') or ''))
        valid = (target.scheme == 'https' and target.hostname == 'accountscenter.facebook.com'
                and target.path.rstrip('/') == '' and target.port in (None, 443)
                and not target.username and not target.password)
        return None if valid else 'settings_center'
    except ValueError:
        return 'settings_center'


@ui_checked('settings_identity')
def _confirm_settings_account(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """续跑设置页时只读本人菜单，不点击/me/或重新打开主页。"""
    _confirm_settings(page, timeout_ms)
    avatar = profile_button(page)
    try:
        find_with_top_retry(page, avatar, timeout_ms=timeout_ms)
    except ValueError:
        raise SettingsNavigationReviewRequired('设置页回顶查找条件不符，未继续导航') from None
    expect(avatar).to_have_count(1, timeout=timeout_ms)
    expanded = avatar.get_attribute('aria-expanded')
    if expanded not in {'true', 'false'}:
        raise SettingsNavigationReviewRequired('设置页头像菜单状态不明，未恢复后续操作')
    if expanded == 'false':
        avatar.click(timeout=timeout_ms)
    expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
    links = own_profile_links(page)
    links.first.wait_for(state='visible', timeout=timeout_ms)
    if (links.count() != 1 or ' '.join(links.inner_text().split()).casefold() != ' '.join(full_name.split()).casefold()
            or not valid_own_profile_link(page, links)):
        raise SettingsNavigationReviewRequired('设置页当前账号与配置不一致或本人入口不唯一，未恢复')
    if not _settings_url(page.url):
        raise SettingsNavigationReviewRequired('核对账号时设置页地址已变化，未恢复')
    avatar.click(timeout=timeout_ms)
    expect(avatar).to_have_attribute('aria-expanded', 'false', timeout=timeout_ms)


@ui_checked('settings_menu')
def open_settings_page(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Your profile → Settings & privacy → Settings；确认设置页后返回。"""
    try:
        _guard(page)
        if _settings_url(page.url):
            _confirm_settings(page, timeout_ms)
            return 'opened'
        avatar = profile_button(page)
        find_with_top_retry(page, avatar, timeout_ms=timeout_ms)
        expect(avatar).to_have_count(1, timeout=timeout_ms)
        expanded = avatar.get_attribute('aria-expanded')
        if expanded not in {'true', 'false'}:
            raise SettingsNavigationReviewRequired('头像菜单状态不明确，未继续设置导航')
        _guard(page)
        if expanded == 'false':
            avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        privacy = active_elements(page.get_by_role('button', name='Settings & privacy', exact=True))
        find_with_top_retry(page, privacy, timeout_ms=timeout_ms)
        expect(privacy).to_have_count(1, timeout=timeout_ms)
        _guard(page)
        privacy.click(timeout=timeout_ms)
        settings = active_elements(page.get_by_role('menuitem', name='Settings', exact=True))
        find_with_top_retry(page, settings, timeout_ms=timeout_ms)
        expect(settings).to_have_count(1, timeout=timeout_ms)
        href = settings.get_attribute('href')
        if (not href or not _settings_url(urljoin(page.url, href))
                or settings.get_attribute('target') not in (None, '', '_self')):
            raise SettingsNavigationReviewRequired('设置入口地址或打开方式不符，未点击')
        _guard(page)
        settings.click(timeout=timeout_ms)
        _confirm_settings(page, timeout_ms)
        return 'opened'
    except (PlaywrightError, AssertionError, ValueError) as error:
        raise diagnose(SettingsNavigationReviewRequired(
            '头像菜单或设置页未能确认，请查看保留页面；不会重复注册或图片保存'),
            'settings_menu', source=error) from None
