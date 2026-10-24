"""公共主页创建逐步开发；最终创建须由调用方提供可靠的提交前检查点。"""
import re
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError, expect

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.api_diagnostics import attach_diagnostic
from account_creation.profile_home import _facebook_page
from account_creation.registration import RegistrationReviewRequired
from account_creation.two_factor_dom import active_elements
from account_creation.profile_navigation import profile_button, profile_menu, own_profile_links, valid_own_profile_link


class PageCreationReviewRequired(RegistrationReviewRequired):
    """公共主页步骤或点击结果需要核查。"""


_PAGE_NAME_LABEL = re.compile(
    r'^\s*(?:Page name \(required\)(?:\s*Input Page name \(required\) is valid\.)?'
    r'|Page name(?:\s*Input Page name is valid\.)?)\s*$')
_CATEGORY_LABEL = re.compile(r'^(?:Category \(required\)|Search category)$')
_CREATE_PAGE_BUTTON_NAME = re.compile(r'^(?:Create Page|Create a Page)$')


def _guard_home(page):
    if not _facebook_page(page.url) or urlsplit(page.url).path != '/':
        raise PageCreationReviewRequired('当前不是 Facebook 首页，未继续公共主页入口')


def open_profile_menu(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """仅确认首页并展开头像菜单，不点击后续入口或表示主页创建成功。

    后续装配须先完成原流程的本人首页核查，并继续核对菜单身份。
    此函数尚未接入 workflow/批量/队列，不保存业务完成状态。
    """
    _guard_home(page)
    try:
        avatar = profile_button(page)
        expect(avatar).to_have_count(1, timeout=timeout_ms)
        expect(avatar).to_be_enabled(timeout=timeout_ms)
        if avatar.get_attribute('aria-haspopup') != 'dialog':
            raise PageCreationReviewRequired('头像入口类型不符，未点击')
        expanded = avatar.get_attribute('aria-expanded')
        if expanded not in {'true', 'false'}:
            raise PageCreationReviewRequired('头像菜单展开状态不明，未点击')
        _guard_home(page)
        if expanded == 'true':
            return 'expanded'
        # 菜单已展开时底层 main 可能被遮蔽，只在需要点击时确认首页主体。
        expect(active_elements(page.get_by_role('main'))).to_have_count(1, timeout=timeout_ms)
        if getattr(page, '_yunyue_page_creation_avatar_attempted', False):
            raise PageCreationReviewRequired('前次头像点击结果未确认，未重复点击')
        _guard_home(page)
        setattr(page, '_yunyue_page_creation_avatar_attempted', True)
        avatar.click(timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        _guard_home(page)
        return 'expanded'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('首页头像入口或展开结果未确认，请保留页面核查') from None


def click_see_all_profiles(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """核对本人头像菜单后单次点击，返回 clicked；不推断后续页面已就绪。"""
    if not isinstance(full_name, str) or not full_name.strip():
        raise PageCreationReviewRequired('缺少当前个人账号姓名，未点击全部个人档案入口')
    if getattr(page, '_yunyue_page_creation_profiles_attempted', False):
        raise PageCreationReviewRequired('本页已尝试全部个人档案入口，未重复点击')
    _guard_home(page)
    try:
        avatar = profile_button(page)
        expect(avatar).to_have_count(1, timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-haspopup', 'dialog', timeout=timeout_ms)
        expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        menu = profile_menu(page)
        expect(menu).to_have_count(1, timeout=timeout_ms)
        identity = own_profile_links(page, scope=menu)
        expect(identity).to_have_count(1, timeout=timeout_ms)
        if (' '.join(identity.inner_text().split()).casefold() != ' '.join(full_name.split()).casefold()
                or not valid_own_profile_link(page, identity)):
            raise PageCreationReviewRequired('头像菜单中的个人账号姓名不符，未继续')
        button = active_elements(menu.get_by_role('button', name='See all profiles', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _guard_home(page)
        # 不点击内部 span；保留 Playwright 对按钮可见性、遮挡和启用状态的检查。
        setattr(page, '_yunyue_page_creation_profiles_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('本人头像菜单或全部个人档案入口未能核对，请保留页面') from None


def _confirm_selected_person(panel, full_name, timeout_ms):
    selected = active_elements(panel.get_by_role(
        'button', name=re.compile(r',\s*currently selected\s*$', re.I)))
    expect(selected).to_have_count(1, timeout=timeout_ms)
    label = ' '.join((selected.get_attribute('aria-label') or '').split()).casefold()
    expected = ' '.join(full_name.split()) + ', currently selected'
    if label != expected.casefold():
        raise PageCreationReviewRequired('档案选择中的当前个人账号不符，未打开主页创建入口')


def click_create_page_entry(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """在本人 Select profile 面板点击 Create Page 入口，不提交创建表单。"""
    if not isinstance(full_name, str) or not full_name.strip():
        raise PageCreationReviewRequired('缺少当前个人账号姓名，未打开主页创建入口')
    if getattr(page, '_yunyue_page_creation_create_entry_attempted', False):
        raise PageCreationReviewRequired('本页已尝试主页创建入口，未重复点击')
    _guard_home(page)
    try:
        title = active_elements(page.get_by_role('heading', name='Select profile', exact=True))
        expect(title).to_have_count(1, timeout=timeout_ms)
        # 附件面板没有独立 dialog 角色；只取该标题最近的含档案列表的 div。
        panel = active_elements(title.locator('xpath=ancestor::div[.//*[@role="list"]][1]'))
        expect(panel).to_have_count(1, timeout=timeout_ms)
        back = active_elements(panel.get_by_role('button', name='Back to previous menu', exact=True))
        expect(back).to_have_count(1, timeout=timeout_ms)
        _confirm_selected_person(panel, full_name, timeout_ms)
        button = active_elements(panel.get_by_role('button', name='Create Page', exact=True)).and_(
            panel.locator('[role="list"] [role="listitem"] [role="button"]'))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _guard_home(page)
        _confirm_selected_person(panel, full_name, timeout_ms)
        setattr(page, '_yunyue_page_creation_create_entry_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('档案选择面板或主页创建入口未能核对，请保留页面') from None


def _public_page_controls(page, timeout_ms):
    """只读识别创建类型窗口，供选择与Next各自核对；不改变选项。"""
    _guard_home(page)
    dialogs = active_elements(page.get_by_role('dialog'))
    expect(dialogs).to_have_count(1, timeout=timeout_ms)
    dialog = active_elements(page.get_by_role('dialog', name='Create', exact=True))
    expect(dialog).to_have_count(1, timeout=timeout_ms)
    expect(dialog).to_have_attribute('aria-modal', 'true', timeout=timeout_ms)
    expect(active_elements(dialog.get_by_role(
        'heading', name='Which option is best for you?', exact=True))).to_have_count(1, timeout=timeout_ms)
    public = active_elements(dialog.locator('label').filter(
        has=page.get_by_text('Public Page', exact=True)))
    upgrade = active_elements(dialog.locator('label').filter(
        has=page.get_by_text('Upgrade your existing profile', exact=True)))
    expect(public).to_have_count(1, timeout=timeout_ms)
    expect(upgrade).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(public.get_by_text(
        'Grow as a business, creator or organization.', exact=True))).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(dialog.locator('input[type="radio"]'))).to_have_count(2, timeout=timeout_ms)
    radio = active_elements(public.locator('input[type="radio"]'))
    other = active_elements(upgrade.locator('input[type="radio"]'))
    for control in (radio, other):
        expect(control).to_have_count(1, timeout=timeout_ms)
        state = control.get_attribute('aria-checked')
        if state not in {'true', 'false'} or (state == 'true') != control.is_checked():
            raise PageCreationReviewRequired('创建类型单选状态不一致，未继续')
    return dialog, radio, other


def _confirm_public_selected(radio, other, timeout_ms):
    expect(radio).to_be_checked(timeout=timeout_ms)
    expect(radio).to_have_attribute('aria-checked', 'true', timeout=timeout_ms)
    expect(other).not_to_be_checked(timeout=timeout_ms)
    expect(other).to_have_attribute('aria-checked', 'false', timeout=timeout_ms)


def select_public_page(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """按选项文字和原生单选框核对 Public Page，选中后停止，不点 Next。"""
    try:
        _, radio, other = _public_page_controls(page, timeout_ms)
        if not radio.is_checked():
            if getattr(page, '_yunyue_page_creation_public_attempted', False):
                raise PageCreationReviewRequired('前次Public Page选择结果未确认，未重复选择')
            expect(radio).to_be_enabled(timeout=timeout_ms)
            _guard_home(page)
            setattr(page, '_yunyue_page_creation_public_attempted', True)
            radio.check(timeout=timeout_ms)
        _confirm_public_selected(radio, other, timeout_ms)
        _guard_home(page)
        return 'selected'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('Public Page选项或选中结果未能核对，请保留页面') from None


def click_public_page_next(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Public Page已选中才单次点击当前窗口Next；不自动选择或处理下一页。"""
    if getattr(page, '_yunyue_page_creation_public_next_attempted', False):
        raise PageCreationReviewRequired('本页已尝试Public Page后的Next，未重复点击')
    try:
        dialog, radio, other = _public_page_controls(page, timeout_ms)
        _confirm_public_selected(radio, other, timeout_ms)
        button = active_elements(dialog.get_by_role('button', name='Next', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        # 等待Next就绪期间选项或窗口可能变化，点击前只读复核，不自动改选。
        _, radio, other = _public_page_controls(page, timeout_ms)
        _confirm_public_selected(radio, other, timeout_ms)
        _guard_home(page)
        setattr(page, '_yunyue_page_creation_public_next_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('Public Page选中状态或Next未能核对，请保留页面') from None


def _get_started_link(page, timeout_ms):
    _guard_home(page)
    title = active_elements(page.get_by_role('heading', name='Create new Page', exact=True))
    expect(title).to_have_count(1, timeout=timeout_ms)
    panel = active_elements(title.locator('xpath=ancestor::div[.//a[@aria-label="Get started"]][1]'))
    expect(panel).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(panel.get_by_text(
        'Create a Page to engage new customers and fans', exact=True))).to_have_count(1, timeout=timeout_ms)
    for name in ('Back', 'Close'):
        expect(active_elements(panel.get_by_role('button', name=name, exact=True))).to_have_count(1, timeout=timeout_ms)
    terms = active_elements(panel.get_by_role('link', name='Facebook Page Terms', exact=True))
    expect(terms).to_have_count(1, timeout=timeout_ms)
    terms_url = urljoin(page.url, terms.get_attribute('href') or '')
    if not _facebook_page(terms_url) or urlsplit(terms_url).path != '/policies_center/pages_groups_events':
        raise PageCreationReviewRequired('主页创建介绍中的条款入口不符，未继续')
    link = active_elements(panel.get_by_role('link', name='Get started', exact=True))
    expect(link).to_have_count(1, timeout=timeout_ms)
    href = link.get_attribute('href')
    target = urljoin(page.url, href or '')
    if (not href or not _facebook_page(target) or urlsplit(target).path.rstrip('/') != '/pages/creation'
            or link.get_attribute('target') not in (None, '', '_self')
            or link.get_attribute('download') is not None):
        raise PageCreationReviewRequired('Get started链接地址或打开方式不符，未点击')
    return link


def click_get_started(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """在已知创建介绍区单次点击合法Get started链接，不填写或提交主页资料。"""
    if getattr(page, '_yunyue_page_creation_get_started_attempted', False):
        raise PageCreationReviewRequired('本页已尝试Get started，未重复点击')
    try:
        link = _get_started_link(page, timeout_ms)
        expect(link).to_be_enabled(timeout=timeout_ms)
        # 等待启用后重新核对当前介绍区及真实目标，避免沿用已变化的链接。
        link = _get_started_link(page, timeout_ms)
        setattr(page, '_yunyue_page_creation_get_started_attempted', True)
        link.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError, ValueError):
        raise PageCreationReviewRequired('主页创建介绍或Get started未能核对，请保留页面') from None


def _creation_form(page, timeout_ms):
    if not _facebook_page(page.url) or urlsplit(page.url).path.rstrip('/') != '/pages/creation':
        raise PageCreationReviewRequired('当前不是Facebook主页创建表单，未填写或提交')
    main = active_elements(page.get_by_role('main', name='Page creation form', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_role('heading', name='Create a Page', exact=True))).to_have_count(1, timeout=timeout_ms)
    fields = active_elements(main.get_by_role('form', name='Pages', exact=True))
    expect(fields).to_have_count(1, timeout=timeout_ms)
    # Facebook adds this known validation message inside the same label after typing.
    # Keep the match anchored to the field and its exact optional success message.
    name = active_elements(fields.get_by_label(_PAGE_NAME_LABEL)).and_(
        fields.locator('input[type="text"]'))
    category = active_elements(fields.get_by_role('combobox', name=_CATEGORY_LABEL))
    bio = active_elements(fields.get_by_label('Bio (optional)', exact=True)).and_(fields.locator('textarea'))
    for control in (name, category):
        expect(control).to_have_count(1, timeout=timeout_ms)
    # 用户提供的Search category新版没有Bio；旧版仍要求原Bio字段存在。
    if category.get_attribute('aria-label') == 'Search category' and bio.count() == 0:
        expect(active_elements(fields.locator('textarea'))).to_have_count(0, timeout=timeout_ms)
        bio = None
    else:
        expect(bio).to_have_count(1, timeout=timeout_ms)
    area = active_elements(category.locator('xpath=ancestor::div[@role="presentation"][1]'))
    expect(area).to_have_count(1, timeout=timeout_ms)
    return main, name, category, bio, area


def _bio_value(bio):
    return '' if bio is None else bio.input_value()


def _creation_prepared_only(page, status):
    if status != 'prepared' or getattr(page, '_yunyue_page_creation_submit_attempted', False):
        raise PageCreationReviewRequired('主页创建已尝试或状态未确认，未重新填写或提交')


def _page_name(full_name):
    if not isinstance(full_name, str) or not full_name.strip():
        raise PageCreationReviewRequired('缺少当前个人账号姓名，未填写主页名称')
    return ' '.join(full_name.split())


def _brand_is_selected(area, category):
    if category.input_value() or category.get_attribute('aria-expanded') != 'false':
        return False
    values = active_elements(area.get_by_role('list', name='Selected values', exact=True))
    if values.count() != 1:
        return False
    item = active_elements(values.get_by_role('listitem'))
    if item.count() != 1:
        return False
    remove = active_elements(item.get_by_role('button', name=re.compile(r'^Remove\s+Brand\s*$')))
    # 实际已选项的显示文字故意 aria-hidden，身份由活动列表项及Remove Brand共同限定。
    # 仅在该项内只读CSS可见文字；不放开其他隐藏控件，也不点击删除按钮。
    brand = item.get_by_text('Brand', exact=True).filter(visible=True)
    # 外围区域还含Brand added和输入有效性提示，不能拿整区文本判断类别数量。
    text = ' '.join(item.inner_text().split())
    return remove.count() == 1 and brand.count() == 1 and text == 'Brand'


def _category_has_unselected_content(area, category):
    # 不把已选项或损坏的已选列表当成空输入，也不清除其他类别。
    if (active_elements(area.get_by_role('list')).count()
            or active_elements(area.get_by_role('listitem')).count()):
        return True
    text = area.evaluate(r'''(root,value)=>{
        const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
        const parts=[];let node;
        while(node=walker.nextNode()){
            const parent=node.parentElement;
            if(!parent?.getClientRects().length || getComputedStyle(parent).visibility!=='visible')continue;
            // 新版用隐藏于辅助技术的span镜像当前输入，以计算输入框宽度。
            const echo=parent.closest('span[aria-hidden="true"]');
            if(value && echo && !echo.closest('[role="list"],[role="listitem"]')
                    && echo.textContent.trim()===value)continue;
            parts.push(node.textContent);
        }
        return parts.join(' ').replace(/\s+/g,' ').trim();
    }''', category.input_value())
    return bool(text.replace('Category (required)', '', 1).replace('Search category', '', 1).strip())


def _confirm_page_form_ready(page, full_name, timeout_ms):
    main, name, category, bio, area = _creation_form(page, timeout_ms)
    expect(name).to_be_editable(timeout=timeout_ms)
    expect(name).to_have_value(full_name, timeout=timeout_ms)
    expect(category).to_have_value('', timeout=timeout_ms)
    expect(category).to_have_attribute('aria-expanded', 'false', timeout=timeout_ms)
    values = active_elements(area.get_by_role('list', name='Selected values', exact=True))
    expect(values).to_have_count(1, timeout=timeout_ms)
    item = active_elements(values.get_by_role('listitem'))
    expect(item).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(item.get_by_role('button', name=re.compile(r'^Remove\s+Brand\s*$')))).to_have_count(1, timeout=timeout_ms)
    expect(item.get_by_text('Brand', exact=True).filter(visible=True)).to_have_count(1, timeout=timeout_ms)
    if not _brand_is_selected(area, category) or _bio_value(bio):
        raise PageCreationReviewRequired('已选类别或空白简介未能核对，未提交主页创建')
    if active_elements(main.locator('[aria-invalid="true"]')).count():
        raise PageCreationReviewRequired('主页创建资料存在无效字段，未提交')
    controls = [control for control in (name, category, bio) if control is not None]
    for control in controls:
        if not control.evaluate('(e)=>!e.willValidate || e.checkValidity()'):
            raise PageCreationReviewRequired('主页创建资料未通过必填校验，未提交')
    button = active_elements(main.get_by_role('button', name=_CREATE_PAGE_BUTTON_NAME))
    expect(button).to_have_count(1, timeout=timeout_ms)
    expect(button).to_be_enabled(timeout=timeout_ms)
    # 按钮等待期间用户可能改动资料，因此再次核对全部实际值。
    if (name.input_value() != full_name or not _brand_is_selected(area, category) or _bio_value(bio)
            or active_elements(main.locator('[aria-invalid="true"]')).count()
            or any(not control.evaluate('(e)=>!e.willValidate || e.checkValidity()')
                   for control in controls)):
        raise PageCreationReviewRequired('等待创建按钮时资料已变化，未提交')
    return button


def prepare_page_creation_form(page, full_name, *, status, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """填写姓名，选择下拉中的准确Brand并核查已选标签；不点击Create Page。"""
    _creation_prepared_only(page, status)
    full_name = _page_name(full_name)
    try:
        _, name, category, bio, area = _creation_form(page, timeout_ms)
        if name.input_value() not in ('', full_name) or _bio_value(bio):
            raise PageCreationReviewRequired('现有主页名称或简介与任务不符，未覆盖')
        expect(name).to_be_editable(timeout=timeout_ms)
        if not name.input_value():
            name.fill(full_name, timeout=timeout_ms)
        expect(name).to_have_value(full_name, timeout=timeout_ms)
        if not _brand_is_selected(area, category):
            if (getattr(page, '_yunyue_page_creation_brand_attempted', False)
                    or category.input_value() not in ('', 'Brand')
                    or _category_has_unselected_content(area, category)):
                raise PageCreationReviewRequired('类别已有其他内容或前次选择待核查，未覆盖或重复选择')
            expect(category).to_be_editable(timeout=timeout_ms)
            if category.input_value() != 'Brand':
                category.fill('Brand', timeout=timeout_ms)
            category.focus(timeout=timeout_ms)
            expect(category).to_have_value('Brand', timeout=timeout_ms)
            expect(category).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
            lists = active_elements(page.get_by_role('listbox'))
            expect(lists).to_have_count(1, timeout=timeout_ms)
            expect(lists).to_have_attribute('aria-label', re.compile(r'^[1-9][0-9]* suggested searches$'), timeout=timeout_ms)
            controls = category.get_attribute('aria-controls')
            if ((controls and controls != lists.get_attribute('id'))
                    or not category.evaluate('(e)=>document.activeElement===e')):
                raise PageCreationReviewRequired('类别下拉框与当前输入未能关联，未选择')
            option = active_elements(lists.get_by_role('option', name='Brand', exact=True))
            expect(option).to_have_count(1, timeout=timeout_ms)
            expect(option).to_be_enabled(timeout=timeout_ms)
            _creation_form(page, timeout_ms)
            if category.input_value() != 'Brand' or not category.evaluate('(e)=>document.activeElement===e'):
                raise PageCreationReviewRequired('类别输入已变化，未选择下拉项')
            setattr(page, '_yunyue_page_creation_brand_attempted', True)
            option.click(timeout=timeout_ms)
        _confirm_page_form_ready(page, full_name, timeout_ms)
        return 'ready'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('主页资料或Brand已选结果未能核对，请保留页面') from None


def submit_page_creation(page, full_name, *, status, checkpoint, timeout_ms=PAGE_READY_TIMEOUT_MS,
                         trace=None, retry=False):
    """提交已核查表单；显式批量重试可在预算内重新点击Create Page。

    调用方须持有环境锁并从原记录传入status；page_workflow提供可选trace固定事件记录。
    """
    if retry:
        from account_creation.page_submit_fallback import submission_retry_allowed
        if status != 'submitting' or not submission_retry_allowed():
            raise PageCreationReviewRequired('缺少本次Create Page重新点击预算，未提交')
    else:
        _creation_prepared_only(page, status)
    full_name = _page_name(full_name)
    if not callable(checkpoint):
        raise PageCreationReviewRequired('缺少主页创建持久化检查点，未提交')
    emit = trace if trace is not None else lambda event: None
    phase = 'precheck'
    try:
        emit('precheck_started')
        _confirm_page_form_ready(page, full_name, timeout_ms)
        emit('precheck_passed')
        setattr(page, '_yunyue_page_creation_submit_attempted', True)
        phase = 'checkpoint'
        emit('checkpoint_started')
        try:
            checkpoint('submitting')
        except Exception:
            raise PageCreationReviewRequired('主页创建提交前检查点未确认保存，未点击') from None
        emit('checkpoint_saved')
        phase = 'recheck'
        emit('recheck_started')
        button = _confirm_page_form_ready(page, full_name, timeout_ms)
        emit('recheck_passed')
        phase = 'click'
        from account_creation.page_submit_fallback import record_submission_click
        record_submission_click()
        emit('click_started')
        button.click(timeout=timeout_ms)
        emit('click_returned')
        return 'submitted_needs_review'
    except (PlaywrightError, AssertionError, PageCreationReviewRequired) as error:
        emit(phase + '_failed')
        if phase == 'click':
            if 'intercepts pointer events' in str(error).casefold():
                emit('click_obscured')
            emit('click_timeout' if isinstance(error, PlaywrightTimeoutError) else 'click_control_error')
        reason = 'page_submit_click_uncertain' if phase == 'click' else 'page_submit_' + phase
        existing = getattr(error, 'diagnostic', None)
        if existing and existing.stage == 'page_submit':
            reason = existing.reason
        raise attach_diagnostic(PageCreationReviewRequired(
            '主页创建点击结果待核查，将按本次剩余重试预算处理' if phase == 'click'
            else '主页创建' + {'precheck':'提交前复核未通过','checkpoint':'提交检查点未确认保存',
                               'recheck':'点击前最终复核未通过'}[phase] + '，未点击Create Page'),
            'page_submit', reason) from None


def _contact_setup_controls(page, full_name, timeout_ms):
    """按Step 1及原任务成功提示核对；不依赖可选资料字段或Hours文案。"""
    if not _facebook_page(page.url):
        raise PageCreationReviewRequired('当前不是Facebook页面，未继续主页设置')
    main = active_elements(page.get_by_role('main', name='Page creation form', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_text('Step 1 of 5', exact=True))).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_role(
        'heading', name='Finish setting up your Page', exact=True))).to_have_count(1, timeout=timeout_ms)
    expected = (r"^Success!\s+You've created\s+" + r'\s+'.join(re.escape(p) for p in full_name.split())
                + r'\.\s+Now add more details to help people connect with you\.$')
    expect(active_elements(main.get_by_text(re.compile(expected)))).to_have_count(1, timeout=timeout_ms)
    return main, None


def _dismiss_created_page_toast(page, full_name, timeout_ms):
    """只关闭当前主页创建成功提示；消失后才允许调用方继续Next。"""
    message = (r'^' + r'\s+'.join(re.escape(p) for p in full_name.split())
               + r'\s+was created\.\s+Now you can add images or go to your Page to add more details\.$')
    toast = active_elements(page.get_by_text(re.compile(message)))
    if toast.count() == 0:
        return
    try:
        expect(toast).to_have_count(1, timeout=timeout_ms)
        # 只向上定位含局部关闭控件的最近容器；禁止扩大到整个向导/页面。
        container = toast.locator('xpath=ancestor-or-self::*[.//*['
            '(@role="button" or self::button) and ('
            '@aria-label="Close" or @aria-label="Dismiss" or '
            '@aria-label="Dismiss notification" or @aria-label="关闭" or '
            'normalize-space(.)="Close" or normalize-space(.)="Dismiss")]][1]')
        expect(container).to_have_count(1, timeout=timeout_ms)
        if container.evaluate('(e)=>e.matches("html,body,main,[role=main]") '
                              '|| !!e.querySelector("main,[role=main]")'):
            raise attach_diagnostic(PageCreationReviewRequired('创建成功提示条缺少局部关闭按钮，未点击Next'),
                                    'page_created_toast', 'ui_structure')
        if active_elements(container.get_by_text('Step 1 of 5', exact=True)).count():
            raise attach_diagnostic(PageCreationReviewRequired('创建成功提示条关闭区域不明确，未点击Next'),
                                    'page_created_toast', 'ui_structure')
        close = active_elements(container.get_by_role(
            'button', name=re.compile(r'^(Close|Dismiss(?: notification)?|关闭)$', re.I)))
        expect(close).to_have_count(1, timeout=timeout_ms)
        expect(close).to_be_enabled(timeout=timeout_ms)
        if not getattr(page, '_yunyue_created_page_toast_close_attempted', False):
            _contact_setup_controls(page, full_name, timeout_ms)
            setattr(page, '_yunyue_created_page_toast_close_attempted', True)
            try:
                close.click(timeout=timeout_ms)
            except PlaywrightError:
                # 关闭已送达但响应超时，只等待消失，不重发关闭动作。
                pass
        expect(toast).to_have_count(0, timeout=timeout_ms)
    except (PlaywrightError, AssertionError):
        raise attach_diagnostic(PageCreationReviewRequired('创建成功提示条未能关闭或未确认消失，未点击Next'),
                                'page_created_toast', 'ui_obscured') from None


def click_contact_setup_next(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """确认Step 1后单次Next，不检查或修改可选联系资料/营业时间。"""
    full_name = _page_name(full_name)
    if getattr(page, '_yunyue_page_creation_contact_next_attempted', False):
        raise PageCreationReviewRequired('本页已尝试联系方式步骤Next，未重复点击')
    try:
        main, _ = _contact_setup_controls(page, full_name, timeout_ms)
        button = active_elements(main.get_by_role('button', name='Next', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _dismiss_created_page_toast(page, full_name, timeout_ms)
        _contact_setup_controls(page, full_name, timeout_ms)
        setattr(page, '_yunyue_page_creation_contact_next_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('主页创建后第一步或Next未能核对，请保留页面') from None


def _customize_setup_main(page, timeout_ms):
    """Step 2没有主页姓名标识，调用方须沿用前序已核对的创建任务身份。"""
    if not _facebook_page(page.url):
        raise PageCreationReviewRequired('当前不是Facebook页面，未继续主页自定义设置')
    main = active_elements(page.get_by_role('main', name='Page creation form', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_text('Step 2 of 5', exact=True))).to_have_count(1, timeout=timeout_ms)
    return main


def click_customize_setup_next(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Step 2跳过主页头像和封面，不触发上传、拖放或行动按钮，单次Next。"""
    if getattr(page, '_yunyue_page_creation_customize_next_attempted', False):
        raise PageCreationReviewRequired('本页已尝试自定义主页步骤Next，未重复点击')
    try:
        main = _customize_setup_main(page, timeout_ms)
        button = active_elements(main.get_by_role('button', name='Next', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _customize_setup_main(page, timeout_ms)
        setattr(page, '_yunyue_page_creation_customize_next_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('自定义主页步骤或Next未能核对，请保留页面') from None


def _whatsapp_setup_controls(page, timeout_ms):
    """按Step 3核对跳过步骤，身份沿用前序已创建记录。"""
    if not _facebook_page(page.url):
        raise PageCreationReviewRequired('当前不是Facebook页面，未继续WhatsApp跳过步骤')
    main = active_elements(page.get_by_role('main', name='Page creation form', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_text('Step 3 of 5', exact=True))).to_have_count(1, timeout=timeout_ms)
    return main, None


def click_whatsapp_setup_skip(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Step 3不填写号码、不发送验证码、不绑定WhatsApp，单次点击Skip。"""
    if getattr(page, '_yunyue_page_creation_whatsapp_skip_attempted', False):
        raise PageCreationReviewRequired('本页已尝试WhatsApp步骤Skip，未重复点击')
    try:
        main, _ = _whatsapp_setup_controls(page, timeout_ms)
        button = active_elements(main.get_by_role('button', name='Skip', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _whatsapp_setup_controls(page, timeout_ms)
        setattr(page, '_yunyue_page_creation_whatsapp_skip_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('WhatsApp步骤或Skip未能核对，请保留页面') from None


def _audience_setup_main(page, full_name, timeout_ms):
    """按Step 4核对受众步骤，保留full_name参数兼容原调用方。"""
    if not _facebook_page(page.url):
        raise PageCreationReviewRequired('当前不是Facebook页面，未继续主页受众设置')
    main = active_elements(page.get_by_role('main', name='Page creation form', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_text('Step 4 of 5', exact=True))).to_have_count(1, timeout=timeout_ms)
    return main


def click_audience_setup_next(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Step 4不邀请好友，按步骤编号单次点击Next。"""
    if getattr(page, '_yunyue_page_creation_audience_next_attempted', False):
        raise PageCreationReviewRequired('本页已尝试主页受众步骤Next，未重复点击')
    try:
        main = _audience_setup_main(page, full_name, timeout_ms)
        button = active_elements(main.get_by_role('button', name='Next', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _audience_setup_main(page, full_name, timeout_ms)
        setattr(page, '_yunyue_page_creation_audience_next_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('主页受众步骤或Next未能核对，请保留页面') from None


def _notification_setup_controls(page, full_name, timeout_ms):
    """按Step 5核对通知步骤，不读取或更改可选开关。"""
    if not _facebook_page(page.url):
        raise PageCreationReviewRequired('当前不是Facebook页面，未继续主页通知设置')
    main = active_elements(page.get_by_role('main', name='Page creation form', exact=True))
    expect(main).to_have_count(1, timeout=timeout_ms)
    expect(active_elements(main.get_by_text('Step 5 of 5', exact=True))).to_have_count(1, timeout=timeout_ms)
    return main, None


def click_notification_setup_done(page, full_name, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """Step 5保持选项原样，按步骤编号单次点击Done。"""
    if getattr(page, '_yunyue_page_creation_notification_done_attempted', False):
        raise PageCreationReviewRequired('本页已尝试主页通知步骤Done，未重复点击')
    try:
        main, _ = _notification_setup_controls(page, full_name, timeout_ms)
        button = active_elements(main.get_by_role('button', name='Done', exact=True))
        expect(button).to_have_count(1, timeout=timeout_ms)
        expect(button).to_be_enabled(timeout=timeout_ms)
        _notification_setup_controls(page, full_name, timeout_ms)
        setattr(page, '_yunyue_page_creation_notification_done_attempted', True)
        button.click(timeout=timeout_ms)
        return 'clicked'
    except (PlaywrightError, AssertionError):
        raise PageCreationReviewRequired('主页通知步骤或Done未能核对，请保留页面') from None
