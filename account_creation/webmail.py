"""指定环境的邮箱登录、邀请注册及提交后的本人主页导航。"""
import argparse
from contextlib import nullcontext
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import SimpleNamespace
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, sync_playwright

from account_creation import profiles
from account_creation.api_diagnostics import attach_diagnostic
from account_creation.api_rate_limit import browser_start_slot
from account_creation.browser_permissions import (NotificationPermissionError, allow_facebook_notifications,
                                                  ensure_facebook_notifications_ready, FACEBOOK_ORIGINS)
from account_creation.avatar_files import AvatarError, AvatarReviewRequired, AvatarStore, DEFAULT_AVATAR_DIRECTORY
from account_creation.avatar_upload import upload_and_save_profile_picture
from account_creation.cover_files import CoverError, CoverReviewRequired, CoverStore, DEFAULT_BACKGROUND_DIRECTORY
from account_creation.cover_upload import upload_and_save_cover
from account_creation.mail_invitation import InvitationMailError, open_profile_invitation
from account_creation.profile_home import open_own_profile
from account_creation.profile_remark import ProfileRemarkReviewRequired, save_totp_key_to_remark
from account_creation.settings_navigation import SettingsNavigationReviewRequired, open_settings_page
from account_creation.totp_setup import TotpKeyReviewRequired, TotpSetupKey, read_totp_setup_key
from account_creation.totp_code import (
    TotpCodeReviewRequired, TotpNextReviewRequired, click_totp_code_next, fill_totp_setup_code,
)
from account_creation.totp_done import TotpDoneReviewRequired, click_totp_setup_done
from account_creation.return_home import ReturnHomeReviewRequired, return_to_facebook_home
from account_creation.security_navigation import (
    AuthenticationMethodReviewRequired, PasswordConfirmationReviewRequired,
    TwoFactorAccountReviewRequired, TwoFactorNavigationReviewRequired,
    click_two_factor_entry, confirm_two_factor_password, select_authentication_app_method, select_two_factor_account,
)
from account_creation.registration import (
    RegistrationError, RegistrationReviewRequired, RegistrationState,
    fill_and_submit_profile, registration_identity,
)
from account_creation.workflow import Workflow
from account_creation.page_creation import PageCreationReviewRequired
from shared.browser_control import bounded_browser_call
from shared.environment_lock import environment_lock, EnvironmentInUse


WEBMAIL_URL = "https://webmail.fatjie.com/"


class WebmailLoginError(RuntimeError):
    """固定的脱敏原因；不携带密码、网页内容或控制地址。"""


class BrowserConnectionError(WebmailLoginError):
    """浏览器业务开始前的控制连接失败。"""


class WebmailEnvironmentBusy(WebmailLoginError):
    """保持WebmailLoginError兼容，同时向批量入口区分环境锁占用。"""


@dataclass(frozen=True)
class WebmailCredentials:
    email: str = field(repr=False)
    password: str = field(repr=False)


@dataclass(frozen=True)
class WebmailLoginResult:
    environment_id: str
    status: str
    invitation_status: str | None = None
    registration_status: str | None = None
    profile_status: str | None = None
    avatar_status: str | None = None
    cover_status: str | None = None
    settings_status: str | None = None
    two_factor_status: str | None = None
    two_factor_account_status: str | None = None
    password_confirmation_status: str | None = None
    authentication_method_status: str | None = None
    totp_key_status: str | None = None
    totp_setup_key: TotpSetupKey | None = field(default=None, repr=False)
    remark_status: str | None = None
    totp_code_status: str | None = None
    totp_next_status: str | None = None
    totp_done_status: str | None = None
    facebook_home_status: str | None = None
    completed_on: str | None = None
    page_creation_status: str | None = None
    page_id: str | None = None
    page_creation_required: bool = False
    page_creation_restriction: str | None = None


def _validate_credentials(credentials):
    if not isinstance(credentials, WebmailCredentials):
        raise profiles.ProfileValidationError("须提供邮箱登录资料")
    email, password = credentials.email, credentials.password
    if (not isinstance(email, str) or email.count("@") != 1 or "|" in email
            or any(char.isspace() for char in email) or not all(email.split("@"))):
        raise profiles.ProfileValidationError("remark 只填写邮箱地址，不要包含密码或空格")
    if not isinstance(password, str) or not password.strip():
        raise profiles.ProfileValidationError("请填写邮箱密码 email_password")
    return credentials


def credentials_from_config(config=None):
    config = profiles.PROFILE_CONFIG if config is None else config
    if not isinstance(config, Mapping):
        raise profiles.ProfileValidationError("邮箱配置必须为字典")
    email = config.get("remark")
    return _validate_credentials(WebmailCredentials(
        email=email.strip() if isinstance(email, str) else email,
        password=config.get("email_password"),
    ))


# Roundcube 邮箱页面的状态标识。只读取任务、账号及布尔状态，不读取邮件内容。
PAGE_STATE = r"""() => {
    const visible = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    const env = window.rcmail && window.rcmail.env || {};
    const form = document.querySelector('#login-form');
    const mailbox = !!document.querySelector('#messagelist, #mailboxlist') &&
        (env.task === 'mail' || document.body.classList.contains('task-mail')) && !visible(form);
    const errors = document.querySelectorAll('#login-form .error, #message .error, #message .alert-danger, .messagestack .error');
    // Elastic模板把当前账号放在侧栏页眉；窄窗口可能仅由CSS隐藏，仍是服务器渲染的账号区。
    // 不扫描邮件列表、正文、标题或发件人中的邮箱，也不靠浏览器标签名判断账号。
    const identities = [];
    const add = value => { if (typeof value === 'string' && value.trim()) identities.push(value.trim().toLowerCase()); };
    add(env.username);
    const sidebar = document.getElementById('layout-sidebar');
    if (sidebar && !sidebar.closest('#messagebody, #messagelist, #layout-content')) {
        sidebar.querySelectorAll(':scope > .header > .username').forEach(node => add(node.textContent));
    }
    const accounts = [...new Set(identities)];
    return {mailbox, form: visible(form), account: accounts.length === 1 ? accounts[0] : '',
        account_conflict: accounts.length > 1,
        failed: visible(form) && [...errors].some(visible)};
}"""
WAIT_FOR_OUTCOME = "() => { const s = (" + PAGE_STATE + ")(); return s.mailbox || s.failed ? s : false; }"


def _is_webmail_origin(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and parsed.hostname == "webmail.fatjie.com" and parsed.port in (None, 443)
    except ValueError:
        return False


def login_webmail_page(page, credentials, *, timeout_ms=30000):
    """填写真实网页表单并点击一次，返回 logged_in 或 already_logged_in。"""
    credentials = _validate_credentials(credentials)
    try:
        response = page.goto(WEBMAIL_URL, wait_until="domcontentloaded", timeout=timeout_ms)
        if response is not None and response.status >= 400:
            raise WebmailLoginError("邮箱网站返回错误状态，未提交登录")
        if not _is_webmail_origin(page.url):
            raise WebmailLoginError("邮箱页面跳转到了其他网站，未填写登录资料")
        state = page.evaluate(PAGE_STATE)
        if state["mailbox"]:
            if state['account_conflict']:
                raise WebmailLoginError("环境中已登录邮箱的账号信息存在冲突，请手动核对")
            if not state['account'].strip():
                raise WebmailLoginError("环境中已有邮箱会话，但未能读取当前账号标识，请手动核对")
            if state["account"].strip().casefold() != credentials.email.casefold():
                raise WebmailLoginError("环境中已登录邮箱的账号与配置不一致，请手动核对")
            return "already_logged_in"
        form = page.locator("#login-form")
        form.wait_for(state="visible", timeout=timeout_ms)
        action = form.get_attribute("action") or ""
        target = page.evaluate("action => new URL(action, location.href).href", action)
        if not _is_webmail_origin(target):
            raise WebmailLoginError("登录表单目标不是指定邮箱网站，未填写登录资料")
        form.locator("#rcmloginuser").fill(credentials.email, timeout=timeout_ms)
        form.locator("#rcmloginpwd").fill(credentials.password, timeout=timeout_ms)
        # 隐藏 token、时区等参数由网页生成；不硬编码，不重复提交。
        form.locator("#rcmloginsubmit").click(timeout=timeout_ms)
        state = page.wait_for_function(WAIT_FOR_OUTCOME, timeout=timeout_ms).json_value()
        if not _is_webmail_origin(page.url):
            raise WebmailLoginError("登录后页面跳转到了其他网站，结果需要核查")
        if state["failed"]:
            raise WebmailLoginError("邮箱登录被拒绝，请核对账号密码或页面提示")
        if state['account_conflict']:
            raise WebmailLoginError("登录后的邮箱账号信息存在冲突，请手动核对")
        if state["account"] and state["account"].strip().casefold() != credentials.email.casefold():
            raise WebmailLoginError("登录后的邮箱账号与配置不一致，请手动核对")
        return "logged_in"
    except PlaywrightTimeout:
        raise WebmailLoginError("邮箱页面或登录结果等待超时，请查看保留的浏览器页面") from None
    except PlaywrightError:
        raise WebmailLoginError("邮箱页面操作或浏览器连接失败，请查看保留的浏览器页面") from None


def run_profile_workflow(workflow, context, credentials, *, target_business=None):
    """Collect on verified personal sessions even after failure; never replace the original failure."""
    from account_creation.ad_account_id import collect, collect_after_failure
    try:
        allow_facebook_notifications(context)
        for existing in context.pages:
            parsed = urlsplit(existing.url)
            if f'{parsed.scheme}://{parsed.netloc}' in FACEBOOK_ORIGINS:
                ensure_facebook_notifications_ready(existing)
        result = workflow.run(context, login=lambda p: login_webmail_page(p, credentials),
                              target_business=target_business)
    except Exception:
        try:
            collect_after_failure(context, workflow.environment_id, credentials.email, workflow.name,
                                  workflow.registration.record['status'],
                                  restore_login=lambda page:workflow.restore_login_page(page,context))
        except Exception:
            # In particular, a secondary browser/disk error must not hide the failed business step.
            pass
        raise
    try:
        collect(context, workflow.environment_id, credentials.email, retry=True)
    except Exception:
        # Personal completion is independent of the optional read/durable ID delivery.
        # Any durable reading marker/verified ID remains available to the separate queue.
        pass
    return result


def login_webmail_in_environment(environment_id, config=None, *, base_url=profiles.DEFAULT_BASE_URL, api_key=None,
                                open_invitation=False, target_business=None, submit_profile=False,
                                avatar_directory=DEFAULT_AVATAR_DIRECTORY,
                                background_directory=DEFAULT_BACKGROUND_DIRECTORY, current_profile_name=None,
                                stagger_start=False, on_window_opened=None):
    """持有公共环境锁，打开用户指定环境一次，保留浏览器和页面供查看。"""
    if not isinstance(environment_id, str) or not environment_id.strip():
        raise profiles.ProfileValidationError("请提供已创建环境的 ID")
    environment_id = environment_id.strip()
    if current_profile_name is not None and not submit_profile:
        raise profiles.ProfileValidationError('当前页面姓名参数只支持完整流程的已有注册续跑')
    credentials = credentials_from_config(config)
    if submit_profile:
        registration_identity(config)
        open_invitation = True
    client = profiles.AdsPowerProfileClient(base_url, api_key=api_key)
    try:
        with environment_lock(environment_id):
            if submit_profile:
                registration_state = RegistrationState(environment_id)
                resume_options = {'require_submitted': True} if current_profile_name is not None else {}
                registration_data = registration_state.prepare(config, resume=True, **resume_options)
                avatar_store = AvatarStore(avatar_directory)
                cover_store = CoverStore(background_directory)
                operation_names = (
                    'WebmailLoginResult', 'open_profile_invitation', 'fill_and_submit_profile',
                    'open_own_profile', 'upload_and_save_profile_picture', 'upload_and_save_cover',
                    'open_settings_page', 'click_two_factor_entry', 'select_two_factor_account',
                    'confirm_two_factor_password', 'select_authentication_app_method', 'read_totp_setup_key',
                    'save_totp_key_to_remark', 'fill_totp_setup_code', 'click_totp_code_next',
                    'click_totp_setup_done', 'return_to_facebook_home')
                workflow = Workflow(environment_id, registration_state, registration_data,
                                    avatar_store, cover_store,
                                    SimpleNamespace(**{name: globals()[name] for name in operation_names}),
                                    base_url=base_url, api_key=api_key, current_profile_name=current_profile_name)
                workflow.fresh_registration()
                workflow.prepare_images()
            with browser_start_slot(base_url) if stagger_start else nullcontext():
                endpoint = client.start_environment(environment_id)
            if on_window_opened is not None:
                on_window_opened()
            with sync_playwright() as playwright:
                try:
                    try:
                        browser = playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
                    except PlaywrightTimeout as exc:
                        # 只在内存分类库的固定阶段标记，不输出/持久化异常或控制URL。
                        reason = ('cdp_initialize_timeout' if '<ws connected>' in str(exc).casefold()
                                  else 'cdp_connect_timeout')
                        raise attach_diagnostic(BrowserConnectionError('浏览器控制连接超时，未执行业务'),
                                                'browser_connect', reason) from None
                    except PlaywrightError:
                        raise attach_diagnostic(BrowserConnectionError('浏览器控制连接失败，未执行业务'),
                                                'browser_connect', 'cdp_connection_failed') from None
                    if not browser.contexts:
                        raise attach_diagnostic(BrowserConnectionError('浏览器没有可用上下文，未提交登录'),
                                                'browser_connect', 'context_missing')
                    if submit_profile:
                        return run_profile_workflow(workflow, browser.contexts[0], credentials,
                                                    target_business=target_business)
                    if open_invitation:
                        allow_facebook_notifications(browser.contexts[0])
                        for existing in browser.contexts[0].pages:
                            parsed = urlsplit(existing.url)
                            if f'{parsed.scheme}://{parsed.netloc}' in FACEBOOK_ORIGINS:
                                ensure_facebook_notifications_ready(existing)
                    page = bounded_browser_call(browser.contexts[0], "new_page", timeout=10)
                    bounded_browser_call(page, "bring_to_front", timeout=5)
                    status = login_webmail_page(page, credentials)
                    if open_invitation:
                        open_profile_invitation(page, target_business=target_business)
                except PlaywrightError:
                    raise WebmailLoginError("浏览器控制连接失败，未能确认登录结果") from None
            return WebmailLoginResult(environment_id, status, 'opened' if open_invitation else None)
    except EnvironmentInUse:
        raise WebmailEnvironmentBusy("环境正被其他业务占用，本次未打开浏览器或登录") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="在指定 AdsPower 环境登录邮箱，或明确创建一个新环境后登录")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--environment-id", help="只打开此已创建环境并登录，不创建新环境")
    mode.add_argument("--create-and-login", action="store_true", help="明确创建一个新环境，再打开本次返回的 ID 登录邮箱")
    parser.add_argument("--base-url", default=profiles.DEFAULT_BASE_URL, help="AdsPower 本地 API 地址")
    parser.add_argument("--open-invitation", action="store_true", help="登录后查找邀请，点击 Get started 并停在创建页面")
    parser.add_argument("--invitation-business", help="多封候选时按主题末尾业务名称精确筛选")
    parser.add_argument("--submit-profile", action="store_true", help="首次单次提交注册；再次运行按已有进度核查续跑，跳过完成步骤，最终返回首页")
    parser.add_argument("--avatar-directory", help="注册后上传头像的数字文件名目录，默认桌面 picture/Custom")
    parser.add_argument("--background-directory", help="背景图数字文件名目录，默认桌面 picture/background")
    args = parser.parse_args(argv)
    if args.avatar_directory is not None and (not args.submit_profile or not args.avatar_directory.strip()):
        parser.error('--avatar-directory 需和 --submit-profile 一起使用，目录不能留空')
    if args.background_directory is not None and (not args.submit_profile or not args.background_directory.strip()):
        parser.error('--background-directory 需和 --submit-profile 一起使用，目录不能留空')
    if args.invitation_business is not None and (not (args.open_invitation or args.submit_profile) or not args.invitation_business.strip()):
        parser.error("--invitation-business 需和 --open-invitation 或 --submit-profile 一起使用，业务名称不能留空")
    try:
        if args.submit_profile:
            registration_identity()
        environment_id = args.environment_id
        if args.create_and_login:
            # 先验证邮箱资料；创建后先打印 ID，后续登录失败也不能再次创建。
            credentials_from_config()
            if args.submit_profile:
                AvatarStore(args.avatar_directory or DEFAULT_AVATAR_DIRECTORY).check_available()
                CoverStore(args.background_directory or DEFAULT_BACKGROUND_DIRECTORY).check_available()
            created = profiles.create_profile_from_config(base_url=args.base_url)
            environment_id = created.environment_id
            print(f"环境创建成功，environment_id={environment_id}；后续失败请用此 ID 单独重试登录")
        options = {'base_url': args.base_url}
        if args.open_invitation or args.submit_profile:
            options.update(open_invitation=True, target_business=args.invitation_business)
        if args.submit_profile:
            options.update(submit_profile=True)
        if args.avatar_directory is not None:
            options.update(avatar_directory=args.avatar_directory)
        if args.background_directory is not None:
            options.update(background_directory=args.background_directory)
        result = login_webmail_in_environment(environment_id, **options)
    except profiles.ProfileValidationError as exc:
        print(f"配置错误：{exc}")
        return 2
    except profiles.ProfileCreationUncertain as exc:
        print(f"环境创建结果需要核查：{exc}，请先核查，避免重复创建")
        return 3
    except profiles.ProfileCreationError as exc:
        print(f"环境创建失败：{exc}")
        return 1
    except ProfileRemarkReviewRequired as exc:
        print(f"环境备注更新需要核查：{exc}")
        return 6
    except ReturnHomeReviewRequired as exc:
        print(f"返回首页需要核查：{exc}")
        return 6
    except TotpDoneReviewRequired as exc:
        print(f"Done 点击需要核查：{exc}")
        return 6
    except TotpNextReviewRequired as exc:
        print(f"验证码 Next 点击需要核查：{exc}")
        return 6
    except TotpCodeReviewRequired as exc:
        print(f"验证码填写需要核查：{exc}")
        return 6
    except TotpKeyReviewRequired as exc:
        print(f"设置密钥读取需要核查：{exc}")
        return 6
    except AuthenticationMethodReviewRequired as exc:
        print(f"验证器方式选择需要核查：{exc}")
        return 6
    except PasswordConfirmationReviewRequired as exc:
        print(f"密码复核需要核查：{exc}")
        return 6
    except TwoFactorAccountReviewRequired as exc:
        print(f"双重验证账号选择需要核查：{exc}")
        return 6
    except TwoFactorNavigationReviewRequired as exc:
        print(f"双重验证入口需要核查：{exc}")
        return 6
    except SettingsNavigationReviewRequired as exc:
        print(f"设置导航需要核查：{exc}")
        return 6
    except CoverReviewRequired as exc:
        print(f"背景图结果需要核查：{exc}")
        return 6
    except CoverError as exc:
        print(f"背景图步骤停止：{exc}")
        return 8
    except AvatarReviewRequired as exc:
        print(f"头像结果需要核查：{exc}")
        return 6
    except AvatarError as exc:
        print(f"头像步骤停止：{exc}")
        return 7
    except NotificationPermissionError as exc:
        print(f"通知权限设置停止：{exc}")
        return 6
    except PageCreationReviewRequired as exc:
        print(f"公共主页创建或核查停止：{exc}")
        return 6
    except RegistrationReviewRequired as exc:
        print(f"注册结果需要核查：{exc}")
        return 6
    except RegistrationError as exc:
        print(f"注册资料步骤停止：{exc}")
        return 5
    except InvitationMailError as exc:
        print(f"邀请入口未完成：{exc}")
        return 4
    except (profiles.EnvironmentOpenError, WebmailLoginError) as exc:
        print(f"邮箱登录未完成：{exc}")
        return 1
    if result.status == 'resumed':
        if result.page_creation_status == 'unavailable':
            print('个人账号已完成；无法创建主页（平台明确限制），不再重试主页创建；浏览器保持打开')
        elif result.page_creation_status == 'verified':
            print(f'已按原断点完成账号及公共主页核查；主页 ID={result.page_id}；浏览器保持打开')
        else:
            print('已核对保存进度并完成续跑，未重复提交注册；已返回首页，浏览器保持打开')
        return 0
    else:
        print("当前邮箱已登录，已确认账号" if result.status == "already_logged_in" else "邮箱登录成功")
    print("浏览器及邮箱标签页已保留")
    if result.page_creation_status == 'unavailable':
        print('个人账号已完成；无法创建主页（平台明确限制），不再重试主页创建；浏览器保持打开')
    elif result.page_creation_status == 'verified':
        print(f'个人账号及公共主页已完成核查；主页 ID={result.page_id}；浏览器保持打开')
    elif result.facebook_home_status == 'opened':
        print("已点击 Back to Facebook Settings 返回设置，再经 Home 确认回到首页并停止；浏览器保持打开")
    elif result.totp_done_status == 'clicked':
        print("已核对当前账号并单次点击 Done，已停止后续操作；2FA 启用结果尚待核查")
    elif result.totp_next_status == 'clicked':
        print("验证码已填写核对并单次点击 Next，已停止后续操作；2FA 绑定及启用结果尚待核查")
    elif result.totp_code_status == 'filled':
        print("设置密钥已保存并核对，六位验证码已填写并停止；未点击 Next，尚未完成 2FA 绑定。验证码有时效")
    elif result.remark_status == 'verified':
        print("设置密钥已追加到当前环境备注并回读核对；末尾保留 |，验证码尚未确认填写")
    elif result.totp_key_status == 'read':
        print("已核对账号并在内存读取设置密钥；未点击 Enter code，尚未完成 2FA 绑定")
    elif result.authentication_method_status == 'clicked':
        print("已确认 Authentication app 并点击一次 Continue，停在后续页面；尚未完成绑定或启用 2FA")
    elif result.password_confirmation_status == 'clicked':
        print("已填写注册密码并点击一次 Continue，停在后续页面；复核结果待确认，尚未启用 2FA")
    elif result.password_confirmation_status == 'not_required':
        print("已核对本次未要求密码复核，未填写或提交密码；后续验证器设置尚未确认完成")
    elif result.two_factor_account_status == 'clicked':
        print("已核对并点击当前 Facebook 账号，停在后续页面；尚未设置或启用 2FA")
    elif result.two_factor_status == 'clicked':
        print("已点击 Two-factor authentication 并停止；尚未设置或启用 2FA")
    elif result.settings_status == 'opened':
        print("已进入 Settings 设置页并停止，尚未修改设置")
    if result.cover_status == 'saved':
        print("头像与背景图均已保存，并在刷新后通过图像核对")
    elif result.avatar_status == 'saved':
        print("已进入本人主页，头像已保存并在刷新后通过图像核对")
    elif result.avatar_status == 'preview_ready':
        print("已进入本人主页，头像已进入预览/裁剪页面，尚未点击保存")
    elif result.profile_status == 'opened':
        print("已点击 Submit，并经头像菜单核对姓名后进入个人主页；页面已保留")
    elif result.registration_status == 'submitted_needs_review':
        print("已点击 Submit，注册结果待人工核查；不会自动重复提交")
    elif result.invitation_status == 'opened':
        print("已打开个人资料创建页面，尚未填写或提交注册")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
