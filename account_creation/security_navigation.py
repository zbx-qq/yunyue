"""账号中心导航、双重验证账号选择及密码复核；不进行2FA绑定。"""
import re
import time
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation.settings_navigation import SettingsNavigationReviewRequired, _settings_url
from account_creation.two_factor_dom import active_elements
from shared.browser_control import bounded_browser_call


class TwoFactorNavigationReviewRequired(SettingsNavigationReviewRequired):
    """仅表示入口导航待核查，不表示双重验证已启用。"""


class TwoFactorAccountReviewRequired(TwoFactorNavigationReviewRequired):
    """账号弹窗或选择结果需要人工核查。"""


class PasswordConfirmationReviewRequired(TwoFactorNavigationReviewRequired):
    """密码复核表单或单次 Continue 结果需要人工核查。"""


class AuthenticationMethodReviewRequired(TwoFactorNavigationReviewRequired):
    """验证方式或本阶段 Continue 结果需要人工核查。"""


def _center_url(url, path=None):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and parsed.hostname == 'accountscenter.facebook.com'
                and parsed.port in (None, 443) and not parsed.username and not parsed.password
                and (path is None or parsed.path.rstrip('/') == path))
    except ValueError:
        return False


def _security_link(page):
    return page.get_by_role('link', name='Password and security', exact=True).filter(visible=True)


def _open_accounts_center(page, timeout_ms):
    # 入口的可访问名称还包含下方说明文字，因此用名称前缀匹配，再核对目标域名和路径。
    link = page.get_by_role('link', name=re.compile(r'^Accounts Center(?:\s|$)')).filter(visible=True)
    expect(link).to_have_count(1, timeout=timeout_ms)
    href = link.get_attribute('href')
    if (not _settings_url(page.url) or not href or not _center_url(urljoin(page.url, href), '')
            or link.get_attribute('target') not in (None, '', '_self', '_blank')):
        raise TwoFactorNavigationReviewRequired('账号中心入口或当前页面不符，未点击')
    popups = []
    listener = lambda popup: popups.append(popup)
    page.on('popup', listener)
    try:
        link.click(timeout=timeout_ms)
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            if len(popups) > 1:
                raise TwoFactorNavigationReviewRequired('账号中心打开了多个窗口，已停止供核查')
            target = popups[0] if popups else page
            if target.is_closed():
                raise TwoFactorNavigationReviewRequired('账号中心窗口已关闭，已停止')
            if _center_url(target.url):
                if urlsplit(target.url).path.rstrip('/') not in {'', '/password_and_security'}:
                    raise TwoFactorNavigationReviewRequired('账号中心跳转路径不符，已停止供核查')
                count = _security_link(target).count()
                if count > 1:
                    raise TwoFactorNavigationReviewRequired('密码与安全入口不唯一，未继续点击')
                if count == 1:
                    if target is not page:
                        bounded_browser_call(target, 'bring_to_front', timeout=5)
                    return target
            elif target.url != 'about:blank' and (popups or not _settings_url(target.url)):
                raise TwoFactorNavigationReviewRequired('账号中心跳转到了其他页面，请查看保留窗口')
            target.wait_for_timeout(50)
        raise TwoFactorNavigationReviewRequired('账号中心或密码与安全入口未就绪，请查看保留页面')
    finally:
        page.remove_listener('popup', listener)


def click_two_factor_entry(page, *, timeout_ms=30000, before_action=None):
    """从 Settings 连续导航；返回点击 2FA 的页面，后续页面完全交给用户核对。"""
    if getattr(page, '_yunyue_two_factor_entry_clicked', False):
        raise TwoFactorNavigationReviewRequired('本页已尝试点击双重验证入口，请先核查保留页面')
    try:
        if not _settings_url(page.url) and not _center_url(page.url):
            raise TwoFactorNavigationReviewRequired('尚未处于预期 Settings 页面，未开始双重验证导航')
        target = page if _center_url(page.url) else _open_accounts_center(page, timeout_ms)
        security = _security_link(target)
        href = security.get_attribute('href')
        if (not _center_url(target.url) or not href
                or not _center_url(urljoin(target.url, href), '/password_and_security')
                or security.get_attribute('target') not in (None, '', '_self')):
            raise TwoFactorNavigationReviewRequired('密码与安全入口地址或打开方式不符，未点击')
        security.click(timeout=timeout_ms)
        target.wait_for_url(lambda url: _center_url(url, '/password_and_security'), timeout=timeout_ms)
        button = target.get_by_role('button', name='Two-factor authentication', exact=True).filter(visible=True)
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        if not _center_url(target.url, '/password_and_security'):
            raise TwoFactorNavigationReviewRequired('密码与安全页面已变化，未点击双重验证入口')
        # 点击超时也可能已经送达；先标记，不自动再次点击。此处不读取密钥或填写下一步。
        if before_action:
            before_action()
        page._yunyue_two_factor_entry_clicked = True
        target._yunyue_two_factor_entry_clicked = True
        button.click(timeout=timeout_ms)
        return target
    except (PlaywrightError, AssertionError, ValueError):
        raise TwoFactorNavigationReviewRequired(
            '账号中心或双重验证入口操作未能确认，请查看保留页面；不会自动重复点击或绑定') from None


def _account_page_guard(page):
    if not _center_url(page.url):
        raise TwoFactorAccountReviewRequired('当前不是预期账号中心页面，未选择双重验证账号')
    path = urlsplit(page.url).path.rstrip('/')
    if path in {'/login', '/login.php', '/recover'} or path.startswith(('/login/', '/checkpoint', '/challenge')):
        raise TwoFactorAccountReviewRequired('当前页面需要登录或验证，未选择双重验证账号')


def select_two_factor_account(page, full_name, *, timeout_ms=30000, before_action=None):
    """仅点击 Two factor 弹窗中姓名和 Facebook 均匹配的唯一账号行。"""
    if not isinstance(full_name, str) or not full_name.strip():
        raise TwoFactorAccountReviewRequired('缺少账号核对姓名，未选择双重验证账号')
    if getattr(page, '_yunyue_two_factor_account_clicked', False):
        raise TwoFactorAccountReviewRequired('本页已尝试选择双重验证账号，请先核查保留页面')
    try:
        _account_page_guard(page)
        dialog = page.get_by_role('dialog', name='Two factor', exact=True).filter(visible=True)
        expect(dialog).to_have_count(1, timeout=timeout_ms)
        expect(dialog).to_have_attribute('aria-modal', 'true', timeout=timeout_ms)
        dialog.get_by_role('heading', name='Two-factor authentication', exact=True).wait_for(
            state='visible', timeout=timeout_ms)
        active_elements(dialog.get_by_text('Choose an account to set up two-factor authentication.', exact=True)).wait_for(
            state='visible', timeout=timeout_ms)
        name = re.compile(r'^\s*' + r'\s+'.join(re.escape(part) for part in full_name.split()) + r'\s*$', re.I)
        rows = dialog.get_by_role('button').filter(visible=True).filter(
            has=active_elements(page.get_by_text(name))).filter(
            has=active_elements(page.get_by_text('Facebook', exact=True)))
        expect(rows).to_have_count(1, timeout=timeout_ms)
        expect(rows).to_be_enabled(timeout=timeout_ms)
        _account_page_guard(page)
        # 点击后不猜测下一页，也不自动重试可能已送达的点击。
        if before_action:
            before_action()
        page._yunyue_two_factor_account_clicked = True
        rows.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError, ValueError):
        raise TwoFactorAccountReviewRequired(
            '双重验证账号弹窗、姓名或 Facebook 标识未能唯一确认，请查看保留页面；不会自动重选或绑定') from None


def _password_page_guard(page):
    if not _center_url(page.url):
        raise PasswordConfirmationReviewRequired('当前不是预期账号中心页面，密码复核已停止')
    path = urlsplit(page.url).path.rstrip('/')
    if path in {'/login', '/login.php', '/recover'} or path.startswith(('/login/', '/checkpoint', '/challenge')):
        raise PasswordConfirmationReviewRequired('当前页面需要其他登录或验证，密码复核已停止')


def confirm_two_factor_password(page, password, *, timeout_ms=30000, before_action=None):
    """填写原注册密码并单次点击当前模态窗口的 Continue，随后停止。"""
    if not isinstance(password, str) or not password.strip():
        raise PasswordConfirmationReviewRequired('缺少注册密码，未提交密码复核')
    if getattr(page, '_yunyue_two_factor_password_submitted', False):
        raise PasswordConfirmationReviewRequired('本页已尝试提交密码复核，请先核查保留页面')
    try:
        _password_page_guard(page)
        password_fields = active_elements(page.get_by_label('Password', exact=True))
        dialog = page.get_by_role('dialog').filter(visible=True).filter(has=password_fields)
        expect(dialog).to_have_count(1, timeout=timeout_ms)
        expect(dialog).to_have_attribute('aria-modal', 'true', timeout=timeout_ms)
        field = active_elements(dialog.get_by_label('Password', exact=True))
        expect(field).to_have_count(1, timeout=timeout_ms)
        expect(field).to_have_attribute('type', 'password', timeout=timeout_ms)
        expect(field).to_be_editable(timeout=timeout_ms)
        button = dialog.get_by_role('button', name='Continue', exact=True).filter(visible=True)
        expect(button).to_have_count(1, timeout=timeout_ms)
        form_action = field.evaluate('e => e.form ? e.form.action : null')
        if form_action is not None and not _center_url(form_action):
            raise PasswordConfirmationReviewRequired('密码表单目标不符，未填写或提交')
        _password_page_guard(page)
        field.fill(password, timeout=timeout_ms)
        if (field.input_value() != password or field.get_attribute('aria-invalid') == 'true'
                or not field.evaluate('e => e.checkValidity()')):
            raise PasswordConfirmationReviewRequired('密码框内容或有效性未能确认，未点击 Continue')
        expect(button).to_be_enabled(timeout=timeout_ms)
        _password_page_guard(page)
        if before_action:
            before_action()
        page._yunyue_two_factor_password_submitted = True
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError, ValueError):
        raise PasswordConfirmationReviewRequired(
            '密码确认窗口或 Continue 操作未能确认，请查看保留页面；不会自动重复提交') from None


def _method_page_guard(page):
    if not _center_url(page.url):
        raise AuthenticationMethodReviewRequired('当前不是预期账号中心页面，验证器方式选择已停止')
    path = urlsplit(page.url).path.rstrip('/')
    if path in {'/login', '/login.php', '/recover'} or path.startswith(('/login/', '/checkpoint', '/challenge')):
        raise AuthenticationMethodReviewRequired('当前页面需要其他登录或验证，未继续选择验证方式')


def _authentication_app_controls(page, timeout_ms):
    """只读确认已进入验证方式页；也供续跑核查本次未要求密码复核。"""
    _method_page_guard(page)
    app_name = re.compile(r'^Authentication app(?:\s|$)')
    choices = page.get_by_role('radio', name=app_name).filter(visible=True)
    dialog = page.get_by_role('dialog').filter(visible=True).filter(has=choices)
    expect(dialog).to_have_count(1, timeout=timeout_ms)
    expect(dialog).to_have_attribute('aria-modal', 'true', timeout=timeout_ms)
    radio = dialog.get_by_role('radio', name=app_name).filter(visible=True)
    expect(radio).to_have_count(1, timeout=timeout_ms)
    expect(radio).to_have_attribute('type', 'radio', timeout=timeout_ms)
    expect(radio).to_have_attribute('name', 'twoFactorMethod', timeout=timeout_ms)
    expect(radio).to_have_attribute('value', 'TOTP', timeout=timeout_ms)
    expect(radio).to_be_enabled(timeout=timeout_ms)
    button = dialog.get_by_role('button', name='Continue', exact=True).filter(visible=True)
    expect(button).to_have_count(1, timeout=timeout_ms)
    if (active_elements(dialog.get_by_label('Password', exact=True)).count()
            or active_elements(dialog.locator('input[type="password"]')).count()):
        raise AuthenticationMethodReviewRequired('当前窗口仍包含密码复核，未提交验证器方式')
    _method_page_guard(page)
    return dialog, radio, button


def select_authentication_app_method(page, *, timeout_ms=30000, before_action=None):
    """核对并选择 Authentication app/TOTP，单次 Continue 后停止，不读取下一页密钥。"""
    if getattr(page, '_yunyue_authentication_method_submitted', False):
        raise AuthenticationMethodReviewRequired('本页已尝试提交验证器方式，请先核查保留页面')
    try:
        dialog, radio, button = _authentication_app_controls(page, timeout_ms)
        if not radio.is_checked():
            radio.check(timeout=timeout_ms)
        expect(radio).to_be_checked(timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _method_page_guard(page)
        if (not radio.is_checked() or radio.get_attribute('aria-checked') not in (None, 'true')
                or active_elements(dialog.locator('input[type="radio"][name="twoFactorMethod"]:checked')).count() != 1):
            raise AuthenticationMethodReviewRequired('验证器单选状态不明确，未点击 Continue')
        if before_action:
            before_action()
        page._yunyue_authentication_method_submitted = True
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError, ValueError):
        raise AuthenticationMethodReviewRequired(
            'Authentication app 单选项或 Continue 未能确认，请查看保留页面；不会自动重复提交或绑定') from None
