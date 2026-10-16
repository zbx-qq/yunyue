"""处理 Facebook 的 Remember Password 卡片，不操作浏览器密码管理器。"""
import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation.profile_home import _facebook_page
from account_creation.registration import RegistrationReviewRequired
from account_creation.two_factor_dom import active_elements


DESCRIPTION = 'Next time you log in on this browser, just click your profile picture instead of typing a password.'


def _guard(page):
    path = urlsplit(page.url).path.rstrip('/')
    if (not _facebook_page(page.url) or path in {'/login', '/login.php', '/recover', '/chinabusinesses/userprofile'}
            or path.startswith(('/checkpoint', '/challenge', '/login/'))):
        raise RegistrationReviewRequired('当前不是已登录的Facebook页面，未点击记住密码')


def _card(page):
    title = page.get_by_role('heading', name='Remember Password', exact=True).filter(visible=True)
    if title.count() == 0:
        return None
    if title.count() != 1:
        raise RegistrationReviewRequired('Remember Password 提示不唯一，未点击OK')
    # 完整HTML中最近共同容器包含标题、原说明及Close/OK/Not Now三个按钮。
    # 不扩大到main或整页，不使用动态CSS，不从其他卡片借一个OK。
    card = title
    for _ in range(6):
        card = card.locator('..')
        if card.count() != 1 or card.evaluate(
                "e=>['MAIN','BODY','HTML','DIALOG'].includes(e.tagName) || "
                "['main','dialog'].includes(e.getAttribute('role'))"):
            break
        if (active_elements(card.get_by_text(DESCRIPTION, exact=True)).count() == 1
                and card.get_by_role('heading').count() == 1
                and card.get_by_role('button').filter(visible=True).count() == 3
                and all(card.get_by_role('button', name=label, exact=True).filter(visible=True).count() == 1
                        for label in ('OK', 'Not Now', 'Close'))):
            return card
    raise RegistrationReviewRequired('Remember Password 卡片结构未能确认，未点击OK，请提供完整区域')


def accept_remember_password(page, full_name, *, status=None, checkpoint=None,
                             wait_for_profile=False, timeout_ms=30000):
    """提示存在才处理；点击前落盘，结果不明不重发，也不重复注册。"""
    try:
        if wait_for_profile:
            page.get_by_role('button', name='Your profile', exact=True).wait_for(state='visible', timeout=timeout_ms)
        card = _card(page)
        if card is None:
            return 'absent'
        _guard(page)
        if status in ('attempting', 'done') or getattr(page, '_yunyue_remember_password_attempted', False):
            raise RegistrationReviewRequired('已尝试点击Remember Password的OK，但提示仍在；未重复点击，请核查')
        if not isinstance(full_name, str) or not full_name.strip():
            raise RegistrationReviewRequired('缺少当前账号姓名，未点击记住密码')
        avatar = page.get_by_role('button', name='Your profile', exact=True).filter(visible=True)
        expect(avatar).to_have_count(1, timeout=timeout_ms)
        if avatar.get_attribute('aria-expanded') not in ('true', 'false'):
            raise RegistrationReviewRequired('当前账号菜单状态不明确，未点击记住密码')
        if avatar.get_attribute('aria-expanded') == 'false':
            avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        identity = active_elements(page.locator(
            'a[href="/me/"], a[href="https://www.facebook.com/me/"], a[href="https://facebook.com/me/"]'))
        expect(identity).to_have_count(1, timeout=timeout_ms)
        pattern = re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in full_name.split()) + r'\s*$', re.I)
        expect(identity).to_have_text(pattern, timeout=timeout_ms)
        # 核对身份后关回菜单，避免菜单遮挡或把OK点击只用于关闭菜单。
        avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'false', timeout=timeout_ms)
        card = _card(page)
        if card is None:
            return 'absent'
        ok = card.get_by_role('button', name='OK', exact=True).filter(visible=True)
        expect(ok).to_be_enabled(timeout=timeout_ms)
        _guard(page)
        if checkpoint:
            checkpoint('attempting')
        page._yunyue_remember_password_attempted = True
        ok.click(timeout=timeout_ms)
        expect(page.get_by_role('heading', name='Remember Password', exact=True)
               .filter(visible=True)).to_have_count(0, timeout=timeout_ms)
        _guard(page)
        if checkpoint:
            checkpoint('done')
        return 'accepted'
    except (PlaywrightError, AssertionError, ValueError):
        raise RegistrationReviewRequired('Remember Password 的OK或提示消失未能确认，未重复点击，请核查保留页面') from None
