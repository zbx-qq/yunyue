"""只读核对创建向导后的公共主页；仅在需要时展开当前头像菜单。

调用方仍须以原持久化创建记录关联任务。本模块不提交创建、不保存完成状态，
也不把当前主页验证结果当作整个账号任务的completed结果。
"""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.page_creation import PageCreationReviewRequired, _page_name
from account_creation.profile_home import _facebook_page
from account_creation.two_factor_dom import active_elements
from account_creation.profile_navigation import profile_button, profile_menu, own_profile_links, valid_own_profile_link


def _numeric_page_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]*', value):
        raise PageCreationReviewRequired('主页ID不是准确的数字字符串，待核查')
    return value


def _profile_link_id(href, base_url, *, section=None):
    if not isinstance(href, str) or not href:
        raise PageCreationReviewRequired('主页资料链接缺失，待核查')
    url = urljoin(base_url, href)
    if not _facebook_page(url):
        raise PageCreationReviewRequired('主页资料链接域名不符，待核查')
    parsed = urlsplit(url)
    values = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.path != '/profile.php' or parsed.fragment or len(values.get('id', [])) != 1
            or (section is not None and values.get('sk', []) != [section])):
        raise PageCreationReviewRequired('主页资料链接或ID参数不明确，待核查')
    return _numeric_page_id(values['id'][0])


def _name_pattern(full_name):
    return re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in full_name.split()) + r'\s*$', re.I)


def _page_surface(page, full_name, timeout_ms):
    """管理侧栏、局部页头及资料标签交叉核对；不读取脚本中的账号ID。"""
    if not _facebook_page(page.url):
        raise PageCreationReviewRequired('当前不是Facebook主页结果页，待核查')
    if urlsplit(page.url).path != '/profile.php':
        raise PageCreationReviewRequired('当前不是已知主页资料地址，待核查')
    current_id = _profile_link_id(page.url, page.url)
    expect(active_elements(page.get_by_role('main', name='Page creation form', exact=True))).to_have_count(
        0, timeout=timeout_ms)
    main = active_elements(page.get_by_role('main', name='Page profile content', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    nav = active_elements(page.get_by_role('navigation', name='Page navigation', exact=True))
    expect(nav).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(nav.get_by_role('heading', name='Manage Page', exact=True))).to_have_count(
        1, timeout=timeout_ms)
    expect(active_elements(nav.get_by_role('heading', name=_name_pattern(full_name)))).to_have_count(
        1, timeout=timeout_ms)

    actions = active_elements(main.get_by_role('button', name='Profile picture actions', exact=True))
    expect(actions).to_have_count(1, timeout=timeout_ms)
    header = active_elements(actions.locator(
        'xpath=ancestor::div[.//*[@aria-label="Edit profile" '
        'and (self::a or self::button or @role="button")]][1]'))
    expect(header).to_have_count(1, timeout=timeout_ms)
    # 最近的局部页头须仍在具名main内，不能向上扩大到整页来凑同名资料。
    if (header.get_attribute('role') == 'main'
            or header.locator('xpath=ancestor::*[@role="main" and @aria-label="Page profile content"]').count() != 1):
        raise PageCreationReviewRequired('主页姓名与编辑入口未能关联至局部页头，待核查')
    name = active_elements(header.get_by_role('button', name=_name_pattern(full_name)).or_(
        header.get_by_role('heading', name=_name_pattern(full_name))))
    expect(name).to_have_count(1, timeout=timeout_ms)
    actual_name = ' '.join(name.inner_text().split())
    if actual_name.casefold() != full_name.casefold():
        raise PageCreationReviewRequired('主页页头名称与任务不符，待核查')
    edit = active_elements(header.get_by_role('link', name='Edit profile', exact=True).or_(
        header.get_by_role('button', name='Edit profile', exact=True)))
    expect(edit).to_have_count(1, timeout=timeout_ms)
    ids = [current_id]
    # 新版Edit是无href按钮，只读核对其存在；不点击编辑来取得ID。
    # 链接版或带href的控件仍须核对原about地址及ID，不能因兼容跳过坏链接。
    edit_href = edit.get_attribute('href')
    if edit_href is not None or edit.evaluate('(e)=>e.tagName==="A" || e.getAttribute("role")==="link"'):
        ids.append(_profile_link_id(edit_href, page.url, section='about'))

    root_tab = active_elements(main.get_by_role('tab', name='All', exact=True).or_(
        main.get_by_role('tab', name='Posts', exact=True)))
    expect(root_tab).to_have_count(1, timeout=timeout_ms)
    expect(root_tab).to_have_attribute('aria-selected', 'true', timeout=timeout_ms)
    ids.append(_profile_link_id(root_tab.get_attribute('href'), page.url))
    if 'sk' in parse_qs(urlsplit(urljoin(page.url, root_tab.get_attribute('href'))).query, keep_blank_values=True):
        raise PageCreationReviewRequired('主页All/Posts标签不是已知根资料入口，待核查')
    tabs = active_elements(root_tab.locator('xpath=ancestor::*[@role="tablist"][1]'))
    expect(tabs).to_have_count(1, timeout=timeout_ms)
    about = active_elements(tabs.get_by_role('tab', name='About', exact=True))
    expect(about).to_have_count(1, timeout=timeout_ms)
    ids.append(_profile_link_id(about.get_attribute('href'), page.url, section='about'))
    for tab in active_elements(tabs.get_by_role('tab').locator('xpath=self::a')).all():
        ids.append(_profile_link_id(tab.get_attribute('href'), page.url))

    ad_center = active_elements(nav.get_by_role('link', name='Ad Center', exact=True))
    expect(ad_center).to_have_count(1, timeout=timeout_ms)
    href = ad_center.get_attribute('href')
    if not href or not _facebook_page(urljoin(page.url, href)):
        raise PageCreationReviewRequired('主页管理入口地址不符，待核查')
    ad_url = urlsplit(urljoin(page.url, href))
    match = re.fullmatch(r'/([1-9][0-9]*)/ad_center/', ad_url.path)
    if not match or ad_url.fragment:
        raise PageCreationReviewRequired('主页管理入口未提供准确主页ID，待核查')
    ids.append(match.group(1))
    if len(set(ids)) != 1:
        raise PageCreationReviewRequired('主页地址、资料标签与管理入口ID不一致，待核查')
    return actual_name, current_id


def _page_avatar(page, timeout_ms):
    avatar = profile_button(page)
    expect(avatar).to_have_count(1, timeout=timeout_ms)
    expect(avatar).to_have_attribute('aria-haspopup', 'dialog', timeout=timeout_ms)
    if avatar.get_attribute('aria-expanded') not in {'true', 'false'}:
        raise PageCreationReviewRequired('主页头像展开状态不明，待核查')
    return avatar


def verify_created_page(page, full_name, *, expected_page_id=None, allow_avatar_click=True,
                        timeout_ms=PAGE_READY_TIMEOUT_MS):
    """核对当前公共主页，返回名称/数字ID/规范URL；不关闭窗口或标记业务完成。

    已展开的菜单只读核查；未展开最多点击头像一次。重启恢复可传原记录的
    expected_page_id，不能仅凭同名就替换已保存ID或重发Create Page/Done。
    """
    full_name = _page_name(full_name)
    if expected_page_id is not None:
        _numeric_page_id(expected_page_id)
    try:
        initial = _page_surface(page, full_name, timeout_ms)
        if expected_page_id is not None and initial[1] != expected_page_id:
            raise PageCreationReviewRequired('当前主页ID与原任务记录不符，待核查')
        avatar = _page_avatar(page, timeout_ms)
        if avatar.get_attribute('aria-expanded') == 'false':
            if not allow_avatar_click or getattr(page, '_yunyue_page_creation_result_avatar_attempted', False):
                raise PageCreationReviewRequired('前次主页结果头像展开未确认，未重复点击')
            expect(avatar).to_be_enabled(timeout=timeout_ms)
            if _page_surface(page, full_name, timeout_ms) != initial:
                raise PageCreationReviewRequired('等待头像时主页身份已变化，待核查')
            setattr(page, '_yunyue_page_creation_result_avatar_attempted', True)
            avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        menu = profile_menu(page)
        expect(menu).to_have_count(1, timeout=timeout_ms)
        identity = own_profile_links(page, scope=menu)
        expect(identity).to_have_count(1, timeout=timeout_ms)
        expect(identity).to_have_text(_name_pattern(full_name), timeout=timeout_ms)
        if not valid_own_profile_link(page, identity):
            raise PageCreationReviewRequired('主页菜单身份链接地址不符，待核查')
        identity_url=urlsplit(urljoin(page.url,identity.get_attribute('href')))
        if identity_url.path == '/profile.php' and parse_qs(identity_url.query).get('id') != [initial[1]]:
            raise PageCreationReviewRequired('主页菜单ID与原主页ID不一致，待核查')
        expect(active_elements(menu.get_by_role('button', name='See all profiles', exact=True))).to_have_count(
            1, timeout=timeout_ms)
        if _page_surface(page, full_name, timeout_ms) != initial:
            raise PageCreationReviewRequired('头像菜单展开后主页身份已变化，待核查')
        expect(_page_avatar(page, timeout_ms)).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        return {'page_creation_status': 'verified', 'page_name': initial[0], 'page_id': initial[1],
                'page_url': 'https://www.facebook.com/profile.php?id=' + initial[1]}
    except (PlaywrightError, AssertionError, ValueError):
        raise PageCreationReviewRequired('最终主页名称、管理身份或ID未能核对，请保留页面') from None
