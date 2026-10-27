"""注册后持久化续跑。页面证据优先于点击返回值；含糊写入不重发。"""
import hmac
import os
import re
import time
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation.profile_home import _facebook_page, profile_is_confirmed
from account_creation.avatar_save import avatar_dialog, dismiss_idle_avatar_picker
from account_creation.cover_files import CoverReviewRequired
from account_creation.profile_remark import AdsPowerRemarkClient, ProfileRemarkReviewRequired
from account_creation.api_diagnostics import at_stage, attach_diagnostic
from account_creation.registration import RegistrationError, RegistrationReviewRequired, normalize_current_profile_name
from account_creation.security_navigation import _center_url
from account_creation.security_navigation import _authentication_app_controls
from account_creation.security_navigation import (AuthenticationMethodReviewRequired,
    PasswordConfirmationReviewRequired, TwoFactorNavigationReviewRequired)
from account_creation.settings_navigation import _confirm_settings, _confirm_settings_account, _settings_url
from account_creation.totp_code import _code_dialog, _code_modal, fill_current_totp_code, TotpCodeReviewRequired, TotpNextReviewRequired
from account_creation.totp_done import confirm_totp_success, TotpDoneReviewRequired
from account_creation.totp_setup import TotpKeyReviewRequired, TotpSetupKey
from account_creation.workflow_state import STEPS, WorkflowState, digest
from account_creation.two_factor_dom import active_elements
from account_creation.return_home import ReturnHomeReviewRequired
from account_creation.remember_password import accept_remember_password
from account_creation.totp_reauth import TITLE as REAUTH_TITLE, TotpReauthReviewRequired, confirm_totp_reauth
from shared.browser_control import bounded_browser_call
from account_creation.ui_diagnostics import diagnose, ui_checked, ui_step
from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.browser_permissions import ensure_facebook_notifications_ready
from account_creation.page_workflow import run_page_creation
from account_creation.profile_navigation import profile_button, own_profile_links, shortcuts_profile_links, valid_own_profile_link


def _name_pattern(name, platform=False):
    suffix = r'\s*[•·]\s*Facebook' if platform else ''
    return re.compile(r'^\s*' + r'\s+'.join(re.escape(p) for p in name.split()) + suffix + r'\s*$', re.I)


class CenterContentPending(RegistrationReviewRequired):
    """唯一模态窗口存在，但还没有可识别的阶段内容；只允许限时只读等待。"""


def center_stage(page, name, *, after_next=False):
    """只分类已知模态窗口，拒绝多个弹窗及其他账号；不点击/读取密钥。"""
    if not _center_url(page.url):
        return None
    dialogs = active_elements(page.get_by_role('dialog', include_hidden=True))
    if dialogs.count() == 0:
        return 'center'
    if dialogs.count() != 1 or dialogs.get_attribute('aria-modal') != 'true':
        raise attach_diagnostic(RegistrationReviewRequired('账号中心弹窗不唯一，不能恢复'),
                                'totp_stage', 'modal_not_unique')
    checks = {
        'success': dialogs.get_by_role('heading', name='Two-factor authentication is on', exact=True),
        'code': dialogs.get_by_role('heading', name='Get your code from your authentication app', exact=True),
        'setup': dialogs.get_by_text('Instructions for setup', exact=True),
        'method': dialogs.get_by_role('radio', name=re.compile(r'^Authentication app(?:\s|$)')),
        'password': dialogs.get_by_label('Password', exact=True),
        'account': dialogs.get_by_text('Choose an account to set up two-factor authentication.', exact=True),
    }
    matches = [k for k, v in checks.items() if active_elements(v).count() == 1]
    if len(matches) != 1:
        raise attach_diagnostic(CenterContentPending('当前2FA弹窗结构未能确认，请提供完整弹窗；未重复绑定'),
                                'totp_stage', 'phase_not_ready')
    stage = matches[0]
    # 同名密码弹窗也会在首次选择账号后出现；标题不能证明Next已经提交。
    # 阶段由本任务已落盘的Next记录区分，不能把早期密码误归额外复核。
    if (stage == 'password' and after_next
            and active_elements(dialogs.get_by_role('heading', name=REAUTH_TITLE, exact=True)).count() == 1):
        return 'reauth'
    if stage == 'account':
        rows = dialogs.get_by_role('button').filter(visible=True).filter(
            has=active_elements(page.get_by_text(_name_pattern(name)))).filter(
            has=active_elements(page.get_by_text('Facebook', exact=True)))
        if rows.count() != 1:
            if dialogs.get_by_role('button').filter(visible=True).filter(
                    has=active_elements(page.get_by_text('Facebook', exact=True))).count() == 0:
                raise CenterContentPending('双重验证账号行尚未就绪，未选择账号或重复点击入口')
            raise RegistrationReviewRequired('双重验证账号弹窗中的当前姓名或Facebook平台未能唯一核对，未恢复')
    identities = active_elements(dialogs.get_by_text(re.compile(r'^.+\s*[•·]\s*(?:Facebook|Instagram)\s*$', re.I)))
    if stage in ('success', 'code', 'setup') or (stage != 'account' and identities.count()):
        count = identities.count()
        matching = active_elements(dialogs.get_by_text(_name_pattern(name, True))).count()
        # React切换可能先出现标题，再出现账号，或短暂保留同账号的双份节点。
        # 这些状态只允许限时等待；完整核对前不确认成功/点击，异账号仍立即停止。
        if count == 0 or count > 1 and matching == count:
            raise attach_diagnostic(CenterContentPending('2FA账号标识尚未唯一就绪，未确认成功或重复提交'),
                                    'totp_stage', 'account_not_ready')
        if count != 1 or matching != 1:
            raise attach_diagnostic(RegistrationReviewRequired('2FA弹窗账号与配置不一致，未恢复'),
                                    'totp_stage', 'account_mismatch')
    return stage


def recover_page(context, name, *, need_center=False, pending_entry=False, returning_home=False, pending_next=False):
    """仅使用指定环境内唯一的已知页面；不会选其他环境或猜多个标签页。"""
    centers, facebook = [], []
    for page in context.pages:
        if page.is_closed():
            continue
        if _center_url(page.url):
            pending_route = (pending_entry or pending_next) and urlsplit(page.url).path.rstrip('/') in {
                '', '/password_and_security', '/password_and_security/two_factor'}
            try:
                stage = center_stage(page, name)
            except CenterContentPending:
                if not pending_route:
                    raise
                stage = 'center'
            except (PlaywrightError, AssertionError):
                raise attach_diagnostic(RegistrationReviewRequired('2FA页面控制读取未能确认，未恢复或重复提交'),
                                        'totp_stage', 'page_changed') from None
            if stage != 'center' or pending_route or returning_home:
                centers.append(page)
        elif _facebook_page(page.url) and urlsplit(page.url).path.rstrip('/') not in {
                '/chinabusinesses/userprofile', '/login', '/login.php'}:
            facebook.append(page)
    if len(centers) > 1:
        raise RegistrationReviewRequired('存在多个待恢复2FA窗口，请保留唯一当前窗口再重试')
    if centers:
        return centers[0]
    if need_center:
        # 绑定可能已经成功，丢失成功窗口时不能重新初始化绑定。
        raise RegistrationReviewRequired('2FA提交结果待核查，未找到原弹窗；不会重新绑定，请提供当前完整页面')
    if len(facebook) > 1:
        raise RegistrationReviewRequired('存在多个Facebook页面，无法唯一恢复，请保留当前任务页面')
    if facebook:
        return facebook[0]
    page = bounded_browser_call(context, 'new_page', timeout=10)
    page.goto('https://www.facebook.com/', wait_until='domcontentloaded', timeout=PAGE_READY_TIMEOUT_MS)
    return page


def confirm_profile(page, name, operations):
    if not _facebook_page(page.url):
        raise RegistrationReviewRequired('当前不是Facebook本人主页，注册结果仍待核查')
    # 已停留本人主页时只核对；其他登录后页面经 /me/ 菜单确认身份。
    if profile_is_confirmed(page, name, require_actions=True):
        return 'opened'
    return operations.open_own_profile(page, name)


class Workflow:
    personal_only = False
    def __init__(self, environment_id, registration, data, avatar_store, cover_store, operations,
                 *, base_url, api_key, state=None, current_profile_name=None):
        self.environment_id, self.registration, self.data = environment_id, registration, data
        self.personal_only = os.environ.get('YUNYUE_PERSONAL_ONLY') == '1'
        self.avatar_store, self.cover_store, self.op = avatar_store, cover_store, operations
        self.name = f'{data.first_name} {data.last_name}'
        if current_profile_name is not None:
            self.name = normalize_current_profile_name(current_profile_name)
            if registration.record['status'] not in {'submitting', 'submitted_needs_review', 'profile_home_opened'}:
                raise RegistrationReviewRequired('当前页面姓名参数仅用于已有注册提交记录的续跑，未开始新注册')
        self.state = state if state is not None else WorkflowState(
            environment_id, registration.record['identity'], require_page_creation=True)
        self.api_options = {'base_url': base_url, 'api_key': api_key}
        self.key = None
        self.images_prepared = False

    def _before(self, step):
        def begin():
            # 后一个控件校验通过才证明前一次Continue/账号选择已完成。
            previous = {'account': 'entry', 'password': 'account', 'method': 'password'}.get(step)
            if previous and self.state.status(previous) == 'attempting':
                self.state.mark(previous)
            self.state.mark(step, 'attempting')
        return begin

    def _run(self, step, fn, *args, expected=None, action=False, **kwargs):
        if self.state.status(step) == 'done' or (step == 'password' and self.state.status(step) == 'skipped'):
            return expected
        if action:
            kwargs['before_action'] = self._before(step)
        else:
            self.state.mark(step, 'attempting')
        result = fn(*args, **kwargs)
        if expected is not None and result != expected:
            error = {'avatar': CoverReviewRequired, 'cover': TwoFactorNavigationReviewRequired,
                     'account': PasswordConfirmationReviewRequired, 'password': AuthenticationMethodReviewRequired,
                     'method': TotpKeyReviewRequired, 'code': TotpNextReviewRequired,
                     'settings': TwoFactorNavigationReviewRequired}.get(step, RegistrationReviewRequired)
            raise error('当前步骤未确认完成，已保留进度，未执行后续操作')
        if not action:
            self.state.mark(step)
        return result

    def fresh_registration(self):
        if self.registration.record['status'] == 'prepared':
            if self.state.record['steps']:
                raise RegistrationReviewRequired('注册检查点与后续进度冲突，禁止重新注册')
            return True
        return False

    def prepare_images(self):
        if self.images_prepared:
            return
        # 已完成图片不再读取本地文件，不重新分配；未知/保存中复用原记录核查。
        self.avatar = None if self.state.status('avatar') == 'done' else self.avatar_store.reserve(self.environment_id)
        self.cover = None if self.state.status('cover') == 'done' else self.cover_store.reserve(self.environment_id)
        self.images_prepared = True

    def restore_login_page(self,page,context):
        from account_creation.login_recovery import restore_login
        def saved_key():
            # This callback is only invoked on a verified authenticator-code login form.
            return self._saved_key() if self.state.status('remark')=='done' else None
        return restore_login(page,context,self.environment_id,self.data.email,self.data.password,self.name,
                             key_provider=saved_key)

    def _recover_registration(self, context):
        from account_creation.login_recovery import is_login_page
        logins=[p for p in context.pages if not p.is_closed() and is_login_page(p)]
        if len(logins)>1:
            raise RegistrationReviewRequired('存在多个原账号登录表单，未猜测或重复登录')
        if logins:
            page=self.restore_login_page(logins[0],context)
        else:
            page = recover_page(context, self.name, pending_entry=self.state.status('entry') == 'attempting',
                            returning_home=self.state.status('done') == 'done' and self.state.status('home') != 'done',
                            pending_next=self.state.status('next') == 'attempting')
            if is_login_page(page):page=self.restore_login_page(page,context)
        # A restarted browser may restore the home page rather than the profile/settings page.
        # Only non-submitting navigation is reconstructed, after checking this account first.
        from account_creation.recovery import is_reopening
        if (is_reopening() and self.state.status('profile') == 'done'
                and self.state.status('entry') is None and _facebook_page(page.url)
                and not _settings_url(page.url)
                and self.state.status('avatar') != 'attempting' and self.state.status('cover') != 'attempting'):
            confirm_profile(page, self.name, self.op)
        if _facebook_page(page.url):
            self._remember_password(page)
        if _center_url(page.url):
            # 只有有完整前序持久化证据才能在账号中心继续，不凭姓名跳过注册/图片。
            if self.state.status('cover') != 'done' or self.registration.record['status'] != 'profile_home_opened':
                raise RegistrationReviewRequired('历史注册/图片状态不足，不能从账号中心推断完成；请回本人主页核查')
        elif (_settings_url(page.url) and self.state.status('done') not in ('attempting', 'done')
              and self.state.status('home') != 'done'):
            if self.state.status('cover') != 'done' or self.registration.record['status'] != 'profile_home_opened':
                raise RegistrationReviewRequired('注册或图片核查记录不足，不能跳过前序步骤从设置页恢复')
            _confirm_settings_account(page, self.name)
        elif self.state.status('done') not in ('attempting', 'done') and self.state.status('home') != 'done':
            if (self.state.status('profile') == 'done'
                    and self.state.status('avatar') == 'attempting' and self.avatar is not None):
                dismiss_idle_avatar_picker(page, self.name, self.avatar, self.avatar_store)
            # 已确认主页上的已知未保存预览可能将背景标为aria-hidden。
            # 只有持久化步骤与图片预览状态一致时才核对其背景，后续还会对比原分配图片。
            preview = avatar_dialog(page).filter(visible=True)
            paused_avatar = (self.state.status('profile') == 'done'
                             and self.state.status('avatar') == 'attempting'
                             and self.avatar is not None
                             and self.avatar_store.state(self.avatar)['status'] in {'uploading', 'preview_ready'}
                             and preview.count() == 1 and preview.get_attribute('aria-modal') == 'true')
            if not (paused_avatar and profile_is_confirmed(page, self.name, require_actions=True, include_hidden=True)):
                confirm_profile(page, self.name, self.op)
            self.registration.confirm_existing_profile()
            if self.state.status('profile') != 'done':
                self.state.mark('profile')
        return page

    def _remember_password(self, page, *, wait_for_profile=False):
        ensure_facebook_notifications_ready(page)
        return accept_remember_password(
            page, self.name, status=self.state.optional_status('remember_password'),
            checkpoint=lambda status: self.state.mark_optional('remember_password', status),
            wait_for_profile=wait_for_profile)

    def _saved_key(self):
        expected = self.state.record['meta'].get('key_digest')
        if not expected:
            raise attach_diagnostic(RegistrationReviewRequired('缺少设置密钥核查摘要，不生成验证码'),
                                    'remark_restore', 'checkpoint_missing')
        remark = at_stage('remark_restore', lambda: AdsPowerRemarkClient(**self.api_options).get_remark(self.environment_id))
        parts = remark.rstrip('|').rsplit('|', 1)
        try:
            key = TotpSetupKey(parts[-1])
        except TotpKeyReviewRequired:
            raise attach_diagnostic(RegistrationReviewRequired('备注末尾没有可核对的设置密钥，未生成验证码'),
                                    'remark_restore', 'key_missing') from None
        if not hmac.compare_digest(digest(key.reveal()), expected):
            raise attach_diagnostic(RegistrationReviewRequired('备注设置密钥与本任务不一致，未生成验证码'),
                                    'remark_restore', 'key_mismatch')
        expected_remark = self.state.record['meta'].get('remark_digest')
        if self.state.status('remark') == 'attempting' and (not expected_remark or digest(remark) != expected_remark):
            raise attach_diagnostic(RegistrationReviewRequired('先前备注写入结果仍未核对，未重发写入'),
                                    'remark_restore', 'content_mismatch')
        return key

    def _remark(self):
        step = self.state.status('remark')
        if step in ('attempting', 'done'):
            self.key = self._saved_key()
            if step != 'done':
                self.state.mark('remark')
            return
        def before_write(expected):
            self.state.metadata('remark_digest', digest(expected))
            self.state.mark('remark', 'attempting')
        result = self.op.save_totp_key_to_remark(self.environment_id, self.key,
                                                **self.api_options, before_write=before_write)
        if result != 'verified':
            raise TotpCodeReviewRequired('备注尚未确认，未继续验证码')
        self.state.mark('remark')

    def _wait_stage(self, page, choices, timeout_ms=30000, *, wait_content=False):
        deadline = time.monotonic() + timeout_ms / 1000
        last_pending = None
        while time.monotonic() < deadline:
            try:
                stage = center_stage(page, self.name, after_next=self.state.status('next') is not None)
                last_pending = None
            except CenterContentPending as exc:
                if not wait_content:
                    raise
                last_pending = getattr(exc, 'diagnostic', None)
                stage = None
            except (PlaywrightError, AssertionError):
                raise attach_diagnostic(RegistrationReviewRequired('2FA页面控制读取未能确认，未重复提交'),
                                        'totp_stage', 'page_changed') from None
            if stage in choices:
                return stage
            page.wait_for_timeout(100)
        error = RegistrationReviewRequired('先前操作结果未能核查，请保留当前弹窗；不会重复提交')
        if last_pending is not None:
            error.diagnostic = last_pending
        else:
            attach_diagnostic(error, 'totp_stage', 'stage_timeout')
        raise error

    def _reconcile_center(self, page):
        """后续页面能证明先前操作完成；不能反向推断或重复不明的 Continue/Next。"""
        stage = (self._wait_stage(page, {'success', 'code', 'reauth'}, wait_content=True)
                 if self.state.status('next') == 'attempting' else
                 center_stage(page, self.name, after_next=self.state.status('next') is not None))
        if stage == 'reauth' and self.state.status('next') != 'attempting':
            raise TotpReauthReviewRequired('缺少本任务Next在途记录，未提交额外密码复核')
        order = {'account': 'entry', 'password': 'account', 'method': 'password',
                 'setup': 'method', 'code': 'code', 'success': 'next'}
        if stage not in order:
            return stage
        through = order[stage]
        if stage in ('code', 'success'):
            if self.state.status('remark') not in ('done', 'attempting'):
                raise RegistrationReviewRequired('验证码/成功窗口缺少本任务密钥备注记录，请人工核查')
            self.key = self._saved_key()
            if self.state.status('remark') != 'done':
                self.state.mark('remark')
        if stage == 'success':
            confirm_totp_success(page, self.name)
        # 必须已有尝试或完成记录，不能凭页面给缺失步骤补造执行证据。
        for step in STEPS[STEPS.index('entry'):STEPS.index(through) + 1]:
            if self.state.status(step) == 'done' or (step == 'password' and self.state.status(step) == 'skipped'):
                continue
            if step == 'password' and stage == 'method' and self.state.status(step) is None:
                # 只有前序账号选择已有证据、当前确为已知TOTP方式页且没有活动密码框，
                # 才记录本次无需复核；不伪造一次密码Continue点击。
                _authentication_app_controls(page, 30000)
                self.state.mark('password', 'skipped')
                continue
            if self.state.status(step) != 'attempting':
                raise RegistrationReviewRequired('页面超前于任务进度，无法确认属于本次操作')
            self.state.mark(step)
        if stage == 'success':
            setattr(page, '_yunyue_totp_next_clicked', True)
            if self.state.optional_status('totp_reauth') == 'attempting':
                self.state.mark_optional('totp_reauth', 'done')
        return stage

    def _code_rejection_confirmed(self, page):
        entry = _code_dialog(page, self.name, 30000)
        modal = _code_modal(page)
        error = active_elements(modal.get_by_text("This code isn't right. Please try again.", exact=True))
        button = active_elements(modal.get_by_role('button', name='Next', exact=True))
        return (error.count() == 1 and entry.get_attribute('aria-invalid') == 'true'
                and entry.get_attribute('aria-busy') != 'true'
                and button.count() == 1 and button.is_enabled())

    def _wait_next(self, page, *, allow_code=False):
        submitted_reauth = False
        stage = self._wait_stage(page, {'success', 'reauth'} | ({'code'} if allow_code else set()),
                                 wait_content=True)
        if stage == 'reauth':
            if (self.state.status('next') != 'attempting' or self.state.status('remark') != 'done'
                    or self.state.status('code') != 'done'):
                raise TotpReauthReviewRequired('额外密码复核缺少本任务提交证据，未继续')
            self.key = self._saved_key()
            if self.state.optional_status('totp_reauth') is not None:
                raise TotpReauthReviewRequired('额外密码Continue已尝试，未重复提交，请核查保留弹窗')
            confirm_totp_reauth(page, self.name, self.data.password,
                before_action=lambda: self.state.mark_optional('totp_reauth', 'attempting'))
            submitted_reauth = True
            try:
                stage = self._wait_stage(page, {'success', 'code'}, wait_content=True)
            except RegistrationReviewRequired:
                raise TotpReauthReviewRequired('额外密码提交后尚未确认2FA成功，未重发Continue或Next') from None
        if stage == 'success':
            # 此处前序已由有序检查点及本次备注核查确认；首次成功无需额外API回读。
            confirm_totp_success(page, self.name)
            if self.state.status('next') == 'attempting':
                self.state.mark('next')
            elif self.state.status('next') != 'done':
                raise TotpNextReviewRequired('成功页缺少本任务Next提交记录，未继续')
            setattr(page, '_yunyue_totp_next_clicked', True)
            if self.state.optional_status('totp_reauth') == 'attempting':
                self.state.mark_optional('totp_reauth', 'done')
        elif self.state.optional_status('totp_reauth') is not None:
            # 明确的当前验证码拒绝只允许下一次手动调用续跑新码；
            # 不把密码窗消失当成功，不重复Continue，也不在本次调用自动重试Next。
            if stage == 'code' and self._code_rejection_confirmed(page):
                if not allow_code or submitted_reauth:
                    raise TotpNextReviewRequired('密码复核后验证码被明确拒绝；下次手动续跑可生成新码，本次未重发Next')
            else:
                raise TotpReauthReviewRequired('额外密码提交结果仍待核查，未重发Continue或Next')
        return stage

    def run(self, context, *, login, target_business=None):
        try:
            return self._run_flow(context, login=login, target_business=target_business)
        except (AssertionError, PlaywrightError) as error:
            raise diagnose(RegistrationReviewRequired('续跑页面或操作结果未能核查，进度已保留；不会重复注册或重发不明提交'),
                           'workflow', source=error) from None

    def _run_flow(self, context, *, login, target_business=None):
        if self.personal_only and self.state.status('home') == 'done':
            self.state.finish_personal()
            return self.result('resumed')
        # 主页创建期间不能再用个人主页/2FA恢复器猜页面，也不能重开邀请或读取图片。
        if self.state.status('home') == 'done' and self.state.record['page_required']:
            if self.state.page_status('verify') == 'done' or self.state.record['page_creation']['restriction']:
                return self.result('resumed')
            pages = [p for p in context.pages if not p.is_closed() and _facebook_page(p.url)
                     and urlsplit(p.url).path.rstrip('/') in ('', '/pages/creation', '/profile.php')]
            if len(pages) != 1:
                raise RegistrationReviewRequired('未找到唯一公共主页待恢复页面，未新建或重开创建入口')
            return self._finish_page(pages[0], 'resumed')
        fresh = self.fresh_registration()
        self.prepare_images()
        if fresh:
            page = bounded_browser_call(context, 'new_page', timeout=10)
            bounded_browser_call(page, 'bring_to_front', timeout=5)
            status = login(page)
            page = self.op.open_profile_invitation(page, target_business=target_business)
            self.op.fill_and_submit_profile(page, self.data, self.registration.checkpoint)
            self._remember_password(page, wait_for_profile=True)
            self.op.open_own_profile(page, self.name)
            try:
                self.registration.checkpoint('profile_home_opened')
            except RegistrationError:
                raise RegistrationReviewRequired('主页已打开但检查点未保存，不会重复 Submit') from None
            self.state.mark('profile')
        else:
            status = 'resumed'
            page = self._recover_registration(context)
            bounded_browser_call(page, 'bring_to_front', timeout=5)
        if self.state.status('home') == 'done':
            self._confirm_home(page)
            return self.result(status)
        self._run('avatar', self.op.upload_and_save_profile_picture, page, self.avatar, self.avatar_store, expected='saved')
        self._run('cover', self.op.upload_and_save_cover, page, self.cover, self.cover_store, expected='saved')
        settings_page = page
        if _center_url(page.url):
            original_settings = [p for p in context.pages if not p.is_closed() and _settings_url(p.url)]
            settings_page = original_settings[0] if len(original_settings) == 1 else None
        if self.state.status('entry') != 'done' and not _center_url(page.url):
            if self.state.status('entry') == 'attempting':
                raise RegistrationReviewRequired('前次双重验证入口结果尚未确认，原账号中心页面已丢失；未重复点击')
            # 导航可重做，已保存图片不重做。若设置步骤已完成但页面丢失，只恢复导航。
            if self.state.status('settings') == 'done':
                self.op.open_settings_page(page)
            else:
                self._run('settings', self.op.open_settings_page, page, expected='opened')
            page = self.op.click_two_factor_entry(page, before_action=self._before('entry'))
        elif self.state.status('settings') != 'done':
            self._run('settings', self.op.open_settings_page, page, expected='opened')
        if self.state.status('entry') == 'attempting':
            # 点击返回不代表React弹窗已渲染；只能核查结果，不能再次导航/点击入口。
            self._wait_stage(page, {'account', 'password', 'method', 'setup', 'code', 'success'}, wait_content=True)
            self._reconcile_center(page)
        if not fresh:
            if not _center_url(page.url):
                # Done之后已返回设置/首页，不重开绑定。
                if self.state.status('done') in ('done', 'attempting'):
                    return self._finish(page, status)
                page = recover_page(context, self.name, need_center=True)
            stage = self._reconcile_center(page)
            if stage == 'center' and self.state.status('entry') != 'done':
                raise RegistrationReviewRequired('双重验证入口尚无可核查结果，未重复点击，请保留当前页面')
            if (self.state.status('done') == 'attempting' and stage == 'center'
                    and self.state.status('next') == 'done'
                    and page.get_by_role('button', name='Back to Facebook Settings', exact=True).filter(visible=True).count() == 1):
                self.state.mark('done')
        else:
            stage = None
        if self.state.status('account') == 'attempting':
            raise RegistrationReviewRequired('前次账号选择结果仍不明确，未重复提交，请核查弹窗')
        self._run('account', self.op.select_two_factor_account, page, self.name, expected='clicked', action=True)
        if self.state.status('account') == 'attempting':
            self._wait_stage(page, {'password', 'method'}, wait_content=True)
            self._reconcile_center(page)
        for step, fn, args in (
                ('password', self.op.confirm_two_factor_password, (page, self.data.password)),
                ('method', self.op.select_authentication_app_method, (page,))):
            if self.state.status(step) == 'attempting':
                raise RegistrationReviewRequired('前次账号选择或 Continue 结果仍不明确，未重复提交，请核查弹窗')
            self._run(step, fn, *args, expected='clicked', action=True)
        if self.state.status('key') != 'done':
            self.key = self.op.read_totp_setup_key(page, self.name)
            if self.state.status('method') == 'attempting':
                self.state.mark('method')
            self.state.metadata('key_digest', digest(self.key.reveal()))
            self.state.mark('key')
        elif self.key is None and self.state.status('remark') is None:
            self.key = self.op.read_totp_setup_key(page, self.name)
            if digest(self.key.reveal()) != self.state.record['meta'].get('key_digest'):
                raise RegistrationReviewRequired('当前设置密钥已变化，未更新备注')
        if self.state.status('next') != 'done':
            self._remark()
        if self.state.status('next') != 'done':
            if self.state.status('next') == 'attempting':
                # 页面未给出明确拒绝就不能假定请求失败；不再次 Next。
                stage = self._wait_next(page, allow_code=True)
                if stage != 'success':
                    if not self._code_rejection_confirmed(page):
                        raise RegistrationReviewRequired('验证码提交结果仍不明确，未重发 Next，请提供当前弹窗')
                    setattr(page, '_yunyue_totp_next_attempted', False)
            if self.state.status('next') != 'done':
                if fresh and self.state.status('code') is None:
                    self._run('code', self.op.fill_totp_setup_code, page, self.name, self.key, expected='filled')
                else:
                    stage = center_stage(page, self.name)
                    if stage == 'setup':
                        self._run('code', self.op.fill_totp_setup_code, page, self.name, self.key, expected='filled')
                    elif stage == 'code':
                        fill_current_totp_code(page, self.name, self.key, replace=True)
                        if self.state.status('code') != 'done':
                            self.state.mark('code')
                    else:
                        raise RegistrationReviewRequired('未找到可恢复的验证码输入页，未生成或提交')
                # 不因重跑恢复旧验证码周期；只允许刚刚生成的新码。
                result = self.op.click_totp_code_next(page, self.name, self.key, before_action=self._before('next'))
                if result != 'clicked':
                    raise TotpDoneReviewRequired('验证码Next未确认，未继续Done')
                self._wait_next(page)
        if self.state.status('done') != 'done':
            def before_done():
                # 该回调只在完整成功弹窗核对后运行。
                if self.state.status('next') != 'done':
                    self.state.mark('next')
                self.state.mark('done', 'attempting')
            if not fresh:
                confirm_totp_success(page, self.name)
                setattr(page, '_yunyue_totp_next_clicked', True)
            result = self.op.click_totp_setup_done(page, self.name, before_action=before_done)
            if result != 'clicked':
                raise ReturnHomeReviewRequired('Done 未确认，未返回首页')
            self.state.mark('done')
        return self._finish(page, status, settings_page=settings_page)

    @ui_checked('home_url')
    def _confirm_home(self, page, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
        if not _facebook_page(page.url) or urlsplit(page.url).path != '/':
            raise RegistrationReviewRequired('任务已完成，但当前不是首页；未重新执行业务')
        with ui_step('home_main'):
            expect(page.get_by_role('main').filter(visible=True)).to_have_count(1, timeout=timeout_ms)
        with ui_step('home_entry'):
            expect(page.get_by_role('link', name='Home', exact=True).filter(visible=True)).to_have_count(1, timeout=timeout_ms)
        # 经本人菜单再核对账号；只打开菜单，不再上传或注册。
        avatar = profile_button(page)
        with ui_step('home_avatar'):
            expect(avatar).to_have_count(1, timeout=timeout_ms)
        with ui_step('home_identity'):
            identity = shortcuts_profile_links(page)
            if identity.count() == 0:
                if avatar.get_attribute('aria-expanded') == 'false':
                    avatar.click(timeout=timeout_ms)
                expect(avatar).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
                identity = own_profile_links(page)
            expect(identity).to_have_count(1, timeout=timeout_ms)
            expect(identity).to_have_text(_name_pattern(self.name), timeout=timeout_ms)
            if not valid_own_profile_link(page, identity):
                raise RegistrationReviewRequired('首页本人入口地址不符，未确认完成')

    @ui_checked('home_back')
    def _finish(self, page, status, settings_page=None):
        if not self.state.status('done'):
            raise RegistrationReviewRequired('缺少2FA成功核查记录，未返回首页')
        if _facebook_page(page.url):
            # Back已送达后的跨进程恢复：不再次退出账号中心。
            if _settings_url(page.url):
                _confirm_settings(page, PAGE_READY_TIMEOUT_MS)
                with ui_step('home_entry'):
                    link = page.get_by_role('link', name='Home', exact=True).filter(visible=True)
                    expect(link).to_have_count(1, timeout=PAGE_READY_TIMEOUT_MS)
                    target = urljoin(page.url, link.get_attribute('href') or '')
                    if not _facebook_page(target) or urlsplit(target).path != '/' or link.get_attribute('target') not in (None, '', '_self'):
                        raise RegistrationReviewRequired('Home目标异常，未点击')
                    self.state.mark('done')
                    self.state.mark('home', 'attempting')
                    link.click(timeout=PAGE_READY_TIMEOUT_MS)
                with ui_step('home_url'):
                    page.wait_for_url(lambda u: _facebook_page(u) and urlsplit(u).path == '/',
                                      wait_until='domcontentloaded', timeout=PAGE_READY_TIMEOUT_MS)
            self._remember_password(page)
            self._confirm_home(page)
            self.state.mark('done')
        else:
            if self.state.status('done') != 'done':
                # 不凭弹窗消失宣称Done完成。
                raise RegistrationReviewRequired('Done结果尚未核查，请提供当前完整页面')
            setattr(page, '_yunyue_totp_done_clicked', True)
            self.state.mark('home', 'attempting')
            target = self.op.return_to_facebook_home(page, settings_page=settings_page)
            self._remember_password(target)
            page = target
        self.state.mark('home')
        return self._finish_page(page, status)

    def _finish_page(self, page, status):
        if self.personal_only:
            self.state.finish_personal()
            return self.result(status)
        if self.state.record['page_required']:
            run_page_creation(page, self.name, self.state)
        return self.result(status)

    def result(self, status):
        restriction = self.state.record['page_creation']['restriction']
        if not self.personal_only and self.state.record['page_required'] and self.state.page_status('verify') != 'done' and not restriction:
            raise RegistrationReviewRequired('公共主页尚未完成核查，不能返回完整成功结果')
        return self.op.WebmailLoginResult(
            self.environment_id, status, 'opened', 'submitted_needs_review', 'opened',
            'saved', 'saved', 'opened', 'clicked', 'clicked',
            'not_required' if self.state.status('password') == 'skipped' else 'clicked', 'clicked',
            'read', self.key, 'verified', 'filled', 'clicked', 'clicked', 'opened',
            completed_on=self.state.record.get('personal_completed_on') if self.personal_only else self.state.record.get('completed_on'),
            page_creation_status=('unavailable' if restriction else 'verified') if self.state.record['page_required'] and not self.personal_only else None,
            page_creation_restriction=restriction,
            page_id=self.state.record['page_creation']['page_id'],
            page_creation_required=self.state.record['page_required'] and not self.personal_only)
