"""处理 Facebook 的 Remember Password 卡片，不操作浏览器密码管理器。"""
import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.profile_home import _facebook_page
from account_creation.registration import RegistrationReviewRequired
from account_creation.two_factor_dom import active_elements
from account_creation.ui_diagnostics import diagnose, ui_checked
from account_creation.profile_navigation import profile_button, own_profile_links, valid_own_profile_link, shortcuts_profile_links


DESCRIPTION = 'Next time you log in on this browser, just click your profile picture instead of typing a password.'


def _guard(page):
    path = urlsplit(page.url).path.rstrip('/')
    if (not _facebook_page(page.url) or path in {'/login', '/login.php', '/recover', '/chinabusinesses/userprofile'}
            or path.startswith(('/checkpoint', '/challenge', '/login/'))):
        raise RegistrationReviewRequired('当前不是已登录的Facebook页面，未点击记住密码')


@ui_checked('remember_locate')
def _card(page, *, timeout_ms=0):
    candidates = page.get_by_text('Remember Password', exact=True).filter(visible=True)
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        if candidates.count() == 0:
            return None  # 可选提示确实不存在，不额外等待一分钟。
        title = active_elements(candidates)
        if title.count() > 1:
            raise diagnose(RegistrationReviewRequired('Remember Password 提示不唯一，未点击OK'),
                           'remember_locate', reason='ui_duplicate')
        obscured = title.count() == 0
        if not obscured:
            # 说明和按钮可能晚于标题渲染；只读等待完整的同一卡片。
            card = title
            for _ in range(6):
                card = card.locator('..')
                if card.count() != 1 or card.evaluate(
                        "e=>['MAIN','BODY','HTML','DIALOG'].includes(e.tagName) || "
                        "['main','dialog'].includes(e.getAttribute('role'))"):
                    break
                if (active_elements(card.get_by_text(DESCRIPTION, exact=True)).count() == 1
                        and active_elements(card.get_by_text('Remember Password', exact=True)).count() == 1
                        and active_elements(card.get_by_role('button')).count() == 3
                        and all(active_elements(card.get_by_role('button', name=label, exact=True)).count() == 1
                                for label in ('OK', 'Not Now', 'Close'))):
                    return card
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            message = ('Remember Password 提示存在但被遮挡，未跳过或点击' if obscured else
                       'Remember Password 卡片结构未能确认，未点击OK，请提供完整区域')
            raise diagnose(RegistrationReviewRequired(message), 'remember_locate',
                           reason='ui_obscured' if obscured else 'ui_structure')
        page.wait_for_timeout(min(50, max(1, remaining * 1000)))


@ui_checked('remember_locate')
def accept_remember_password(page, full_name, *, status=None, checkpoint=None,
                             wait_for_profile=False, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """提示存在才处理；点击前落盘，结果不明不重发，也不重复注册。"""
    stage = 'remember_locate'
    try:
        if wait_for_profile:
            profile_button(page).wait_for(state='visible', timeout=timeout_ms)
        card = _card(page, timeout_ms=timeout_ms)
        if card is None:
            return 'absent'
        _guard(page)
        if status in ('attempting', 'done') or getattr(page, '_yunyue_remember_password_attempted', False):
            raise RegistrationReviewRequired('已尝试点击Remember Password的OK，但提示仍在；未重复点击，请核查')
        if not isinstance(full_name, str) or not full_name.strip():
            raise RegistrationReviewRequired('缺少当前账号姓名，未点击记住密码')
        stage = 'remember_identity'
        avatar = profile_button(page)
        expect(avatar).to_have_count(1, timeout=timeout_ms)
        if avatar.get_attribute('aria-expanded') not in ('true', 'false'):
            raise RegistrationReviewRequired('当前账号菜单状态不明确，未点击记住密码')
        identity = shortcuts_profile_links(page)
        used_menu = identity.count() == 0
        if used_menu:
            if avatar.get_attribute('aria-expanded') == 'false':
                avatar.click(timeout=timeout_ms)
            expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
            identity = own_profile_links(page)
        expect(identity).to_have_count(1, timeout=timeout_ms)
        pattern = re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in full_name.split()) + r'\s*$', re.I)
        expect(identity).to_have_text(pattern, timeout=timeout_ms)
        if not valid_own_profile_link(page, identity):
            raise RegistrationReviewRequired('本人主页入口地址或打开方式不符，未点击记住密码')
        # 核对身份后关回菜单，避免菜单遮挡或把OK点击只用于关闭菜单。
        if used_menu or avatar.get_attribute('aria-expanded') == 'true':
            avatar.click(timeout=timeout_ms)
            expect(avatar).to_have_attribute('aria-expanded', 'false', timeout=timeout_ms)
        stage = 'remember_locate'
        card = _card(page, timeout_ms=timeout_ms)
        if card is None:
            return 'absent'
        stage = 'remember_accept'
        ok = active_elements(card.get_by_role('button', name='OK', exact=True))
        expect(ok).to_be_enabled(timeout=timeout_ms)
        _guard(page)
        card_handle = card.element_handle(timeout=timeout_ms)
        if checkpoint:
            checkpoint('attempting')
        page._yunyue_remember_password_attempted = True
        try:
            ok.click(timeout=timeout_ms)
            stage = 'remember_dismiss'
            card_handle.wait_for_element_state('hidden', timeout=timeout_ms)
        finally:
            try:
                card_handle.dispose()
            except PlaywrightError:
                pass
        _guard(page)
        if checkpoint:
            checkpoint('done')
        return 'accepted'
    except RegistrationReviewRequired as error:
        diagnose(error, stage)
        raise
    except (PlaywrightError, AssertionError, ValueError) as error:
        raise diagnose(RegistrationReviewRequired('Remember Password 的OK或提示消失未能确认，未重复点击，请核查保留页面'),
                       stage, source=error) from None
