"""提交后经头像菜单进入本人主页；不修改资料或重复提交。"""
import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.registration import RegistrationReviewRequired
from account_creation.ui_diagnostics import diagnose, ui_checked
from account_creation.profile_navigation import profile_button, own_profile_links, valid_own_profile_link, shortcuts_profile_links


def _facebook_page(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and parsed.hostname in {'facebook.com', 'www.facebook.com'}
                and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except ValueError:
        return False


def _name(text):
    return ' '.join(text.split()).casefold()


def profile_is_confirmed(page, full_name, *, require_actions=False, include_hidden=False):
    """兼容标题版及姓名按钮版主页；不从帖子、菜单或普通姓名文本猜身份。"""
    if not _facebook_page(page.url):
        return False
    path = urlsplit(page.url).path.rstrip('/')
    if path in {'', '/settings', '/login', '/login.php', '/checkpoint', '/challenge', '/recover',
                '/chinabusinesses/userprofile'} or path.startswith(('/checkpoint/', '/challenge/', '/login/')):
        return False
    pattern = re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in full_name.split()) + r'\s*$', re.I)
    actions = page.get_by_role('button', name='Profile picture actions', exact=True, include_hidden=include_hidden).filter(visible=True)
    if page.get_by_role('heading', name=pattern, include_hidden=include_hidden).filter(visible=True).count() == 1:
        return not require_actions or actions.count() == 1
    main = page.get_by_role('main', include_hidden=include_hidden).filter(visible=True)
    if main.count() != 1 or actions.count() != 1:
        return False
    local_actions = main.get_by_role('button', name='Profile picture actions', exact=True, include_hidden=include_hidden).filter(visible=True)
    if local_actions.count() != 1:
        return False
    # 用户提供的新结构：头像与姓名按钮、Edit profile 位于同一局部页头。
    # 限制祖先层数，不扩大到 main/整页，以免帖子或侧栏同名被误认。
    header = local_actions
    for _ in range(6):
        header = header.locator('..')
        if header.count() != 1 or header.evaluate(
                "e => ['MAIN', 'DIALOG', 'BODY', 'HTML'].includes(e.tagName) || "
                "['main', 'dialog', 'menu'].includes(e.getAttribute('role'))"):
            break
        names = header.get_by_role('button', name=pattern, include_hidden=include_hidden).filter(visible=True)
        edit = header.get_by_role('link', name='Edit profile', exact=True, include_hidden=include_hidden).filter(visible=True)
        if names.count() == 1 and edit.count() == 1 and edit.is_enabled():
            return True
    return False


@ui_checked('profile_entry')
def open_own_profile(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """核对菜单姓名后点击一次 /me/，等待同名主页证据。"""
    if not isinstance(full_name, str) or not full_name.strip():
        raise RegistrationReviewRequired('缺少主页核对姓名，请查看保留页面')
    stage = 'profile_entry'
    try:
        avatar = profile_button(page)
        avatar.wait_for(state='visible', timeout=timeout_ms)
        if not _facebook_page(page.url):
            raise RegistrationReviewRequired('当前不是预期 Facebook 页面，未点击头像')
        if avatar.count() != 1 or avatar.get_attribute('aria-expanded') not in {'true', 'false'}:
            raise RegistrationReviewRequired('头像菜单状态不明确，请查看保留页面')
        links = shortcuts_profile_links(page)
        if links.count() == 0:
            if avatar.get_attribute('aria-expanded') == 'false':
                avatar.click(timeout=timeout_ms)
            expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
            links = own_profile_links(page)
        links.first.wait_for(state='visible', timeout=timeout_ms)
        if (links.count() != 1 or _name(links.inner_text()) != _name(full_name)
                or not valid_own_profile_link(page, links)):
            raise RegistrationReviewRequired('头像菜单中的姓名不匹配或入口不唯一，未进入主页')
        if not _facebook_page(page.url):
            raise RegistrationReviewRequired('菜单页面已变化，未进入主页')
        links.click(timeout=timeout_ms)
        stage = 'profile_identity'
        # 姓名可能是标题，也可能是头像页头内的普通 span/按钮。
        deadline = time.monotonic() + timeout_ms / 1000
        while not profile_is_confirmed(page, full_name):
            if time.monotonic() >= deadline:
                raise diagnose(RegistrationReviewRequired('已点击本人主页入口，但姓名标题或头像页头未能核对；不会重复 Submit'),
                               stage, reason='ui_timeout')
            page.wait_for_timeout(50)
        if not _facebook_page(page.url):
            raise RegistrationReviewRequired('主页跳转到了其他网站，请查看保留页面')
        path = urlsplit(page.url).path.rstrip('/')
        if path in {'', '/login', '/login.php', '/checkpoint', '/challenge', '/recover',
                    '/chinabusinesses/userprofile'} or path.startswith(('/checkpoint/', '/challenge/', '/login/')):
            raise RegistrationReviewRequired('尚未确认进入个人主页，请查看保留页面')
        return 'opened'
    except (PlaywrightError, AssertionError, ValueError) as error:
        raise diagnose(RegistrationReviewRequired('提交后的头像菜单或个人主页未能确认，请查看保留页面；不会重复 Submit'),
                       stage, source=error) from None
