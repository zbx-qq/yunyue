"""本人主页头像上传、单次保存、核查与有界同图重传。"""
import argparse

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, expect, sync_playwright

from account_creation import profiles
from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.browser_permissions import allow_facebook_notifications, ensure_facebook_notifications_ready
from account_creation.avatar_files import (
    AvatarError, AvatarReviewRequired, AvatarStore, DEFAULT_AVATAR_DIRECTORY,
    MAX_UPLOAD_ATTEMPTS,
)
from account_creation.avatar_save import avatar_dialog, cancel_failed_upload, save_preview_and_verify, verify_saved_avatar, EXPLICIT_FAILURE
from account_creation.profile_home import _facebook_page, open_own_profile
from account_creation.page_scroll import keep_profile_at_top
from account_creation.registration import RegistrationReviewRequired
from shared.browser_control import bounded_browser_call
from shared.environment_lock import EnvironmentInUse, environment_lock


PREVIEW_READY = r'''() => {
    const visible = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(visible);
    return dialogs.filter(dialog => {
        const save = [...dialog.querySelectorAll('button,[role="button"]')].some(e =>
            visible(e) && !e.disabled && e.getAttribute('aria-disabled') !== 'true' &&
            /^(Save|保存)$/i.test((e.getAttribute('aria-label') || e.textContent).trim()));
        const picture = [...dialog.querySelectorAll('img,canvas')].some(e => visible(e) &&
            (e.tagName === 'IMG' ? e.complete && e.naturalWidth > 0 : e.width > 0 && e.height > 0));
        const upload = [...dialog.querySelectorAll('button,[role="button"]')].some(e =>
            visible(e) && /^(Upload photo)$/i.test((e.getAttribute('aria-label') || e.textContent).trim()));
        const failed = /(?:upload failed|save failed|couldn['’]t (?:upload|save)|unable to (?:upload|save)|上传失败|保存失败)/i.test(dialog.innerText);
        const busy = dialog.getAttribute('aria-busy') === 'true' || [...dialog.querySelectorAll('[role="progressbar"]')].some(visible);
        return save && picture && !upload && !failed && !busy;
    }).length === 1;
}'''


@keep_profile_at_top(AvatarReviewRequired)
def upload_profile_picture(page, reservation, store, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """文件来自持久化分配；只发送一次文件选择，确认预览后返回。"""
    payload = store.payload(reservation)  # 在网页操作前重新验证原图，避免中途换图。
    started = False
    try:
        if not _facebook_page(page.url):
            raise AvatarError('当前不是预期 Facebook 页面，未上传头像')
        if page.evaluate(PREVIEW_READY):
            raise AvatarReviewRequired('当前已有头像预览，请人工核对，未重新选择图片')
        actions = page.get_by_role('button', name='Profile picture actions', exact=True)
        actions.wait_for(state='visible', timeout=timeout_ms)
        if actions.count() != 1 or actions.get_attribute('aria-expanded') not in {'true', 'false'}:
            raise AvatarError('头像操作入口不唯一或状态不明确，未上传')
        if actions.get_attribute('aria-expanded') == 'false':
            actions.click(timeout=timeout_ms)
        expect(actions).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        menu = page.get_by_role('menu', name='Profile picture options for viewing and editing your photo', exact=True)
        menu.wait_for(state='visible', timeout=timeout_ms)
        choose = menu.get_by_role('menuitem', name='Choose profile picture', exact=True)
        choose.click(timeout=timeout_ms)
        upload = page.get_by_role('button', name='Upload photo', exact=True)
        upload.wait_for(state='visible', timeout=timeout_ms)
        # 用户提供的结构中 input 与 Upload photo 是同一父节点的子元素。
        control = upload.locator('..').locator('input[type="file"]')
        if upload.count() != 1 or control.count() != 1:
            raise AvatarError('上传头像文件控件缺失或不唯一，未上传')
        if not upload.is_enabled() or control.is_disabled():
            raise AvatarError('头像上传控件尚未启用，未上传')
        if 'image/' not in (control.get_attribute('accept') or '').lower():
            raise AvatarError('文件控件不是图片上传入口，未上传')
        if not _facebook_page(page.url):
            raise AvatarError('上传页面已跳转，未选择文件')
        store.checkpoint(reservation, 'uploading')
        started = True
        control.set_input_files(payload, timeout=timeout_ms)
        page.wait_for_function(PREVIEW_READY, timeout=timeout_ms)
        if not _facebook_page(page.url):
            raise AvatarReviewRequired('文件选择后页面跳转，头像结果需要人工核查')
        store.checkpoint(reservation, 'preview_ready')
        return 'preview_ready'
    except (PlaywrightError, AssertionError):
        if started:
            raise AvatarReviewRequired('头像文件已开始选择，但预览未确认；请查看保留页面，不会自动换图或保存') from None
        raise AvatarError('头像菜单或上传入口未确认，请查看保留页面；原分配不变') from None
    except AvatarError:
        if started:
            raise AvatarReviewRequired('头像文件已开始选择，后续结果或检查点需要核查；原分配不变') from None
        raise


def upload_avatar_in_environment(environment_id, config=None, *, directory=DEFAULT_AVATAR_DIRECTORY,
                                 base_url=profiles.DEFAULT_BASE_URL, api_key=None):
    """独立手动重试入口：不登录邮箱、不创建环境、不提交注册。"""
    config = profiles.PROFILE_CONFIG if config is None else config
    name = config.get('full_name') if isinstance(config, dict) else None
    if not isinstance(name, str) or len(name.split()) != 2:
        raise profiles.ProfileValidationError('请填写 full_name，用于核对当前个人主页')
    if not isinstance(environment_id, str) or not environment_id.strip():
        raise profiles.ProfileValidationError('请提供已有环境 ID')
    environment_id = environment_id.strip()
    try:
        with environment_lock(environment_id):
            store = AvatarStore(directory)
            reservation = store.reserve(environment_id)
            endpoint = profiles.AdsPowerProfileClient(base_url, api_key=api_key).start_environment(environment_id)
            with sync_playwright() as playwright:
                try:
                    browser = playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
                    if not browser.contexts:
                        raise AvatarError('浏览器没有可用上下文，未上传头像')
                    allow_facebook_notifications(browser.contexts[0])
                    page = bounded_browser_call(browser.contexts[0], 'new_page', timeout=10)
                    bounded_browser_call(page, 'bring_to_front', timeout=5)
                    page.goto('https://www.facebook.com/', wait_until='domcontentloaded', timeout=30000)
                    ensure_facebook_notifications_ready(page)
                    open_own_profile(page, name)
                    return upload_and_save_profile_picture(page, reservation, store)
                except PlaywrightError:
                    raise AvatarReviewRequired('头像浏览器连接或页面操作失败，请查看保留页面') from None
    except EnvironmentInUse:
        raise AvatarError('环境正被其他业务占用，未执行头像上传') from None


@keep_profile_at_top(AvatarReviewRequired)
def upload_and_save_profile_picture(page, reservation, store, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """失败后 Cancel 并重传同图；首次加两次重传的预算跨进程保存。"""
    store.payload(reservation)
    original_url = page.url
    try:
        state = store.state(reservation)
        if state['status'] in {'saving', 'saved'}:
            verify_saved_avatar(page, state['expected_signature'], original_url, timeout_ms=timeout_ms)
            try:
                store.checkpoint(reservation, 'saved')
            except AvatarError:
                raise AvatarReviewRequired('头像核查已通过，但保存记录写入失败；不会再次保存') from None
            return 'saved'
        if state['status'] in {'uploading', 'preview_ready'} and avatar_dialog(page).filter(visible=True).count():
            if state['status'] == 'uploading':
                # 已发送的文件选择在途：只等原预览，即使次数已到上限也不丢弃原结果。
                try:
                    page.wait_for_function(PREVIEW_READY, timeout=timeout_ms)
                except PlaywrightTimeout:
                    raise AvatarReviewRequired('原头像上传预览仍未就绪，保留在途记录，不取消或重新选择文件') from None
                store.checkpoint(reservation, 'preview_ready')
            if not page.evaluate(PREVIEW_READY):
                raise AvatarReviewRequired('现有头像预览尚未就绪，未保存或重新上传')
            result = save_preview_and_verify(page, reservation, store, original_url,
                                             timeout_ms=timeout_ms, verify_source=True)
            if result == 'saved':
                return result
            cancel_failed_upload(page, reservation, store, after_save=True, timeout_ms=timeout_ms)
            state = store.state(reservation)
        while state['attempts'] < MAX_UPLOAD_ATTEMPTS:
            before = state['attempts']
            try:
                upload_profile_picture(page, reservation, store, timeout_ms=timeout_ms)
            except AvatarError:
                state = store.state(reservation)
                if state['attempts'] == before or state['status'] not in {'uploading', 'preview_ready'}:
                    raise
                # 临界超时后先再读原上传结果，避免将刚就绪的预览取消掉。
                if page.url == original_url and not page.evaluate(EXPLICIT_FAILURE):
                    try:
                        page.wait_for_function(PREVIEW_READY, timeout=min(timeout_ms, 15000))
                    except PlaywrightTimeout:
                        pass
                    else:
                        if state['status'] == 'uploading':
                            store.checkpoint(reservation, 'preview_ready')
                        result = save_preview_and_verify(page, reservation, store, original_url,
                                                         timeout_ms=timeout_ms, verify_source=True)
                        if result == 'saved':
                            return result
                        cancel_failed_upload(page, reservation, store, after_save=True, timeout_ms=timeout_ms)
                        state = store.state(reservation)
                        continue
                cancel_failed_upload(page, reservation, store, timeout_ms=timeout_ms)
            else:
                result = save_preview_and_verify(page, reservation, store, original_url, timeout_ms=timeout_ms)
                if result == 'saved':
                    return result
                cancel_failed_upload(page, reservation, store, after_save=True, timeout_ms=timeout_ms)
            state = store.state(reservation)
        raise AvatarError('同一头像已完成首次及两次重传，仍未成功，已停止；原分配保留')
    except (PlaywrightError, AssertionError, ValueError, OSError):
        raise AvatarReviewRequired('头像保存或核查未完成，请查看保留页面；不会在结果不明时重复保存') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description='仅在已有环境核对本人主页，上传并保存已分配头像，再刷新核查，不重复注册')
    parser.add_argument('--environment-id', required=True, help='已有环境 ID')
    parser.add_argument('--avatar-directory', default=str(DEFAULT_AVATAR_DIRECTORY), help='数字文件名头像目录')
    parser.add_argument('--base-url', default=profiles.DEFAULT_BASE_URL)
    args = parser.parse_args(argv)
    try:
        upload_avatar_in_environment(args.environment_id, directory=args.avatar_directory, base_url=args.base_url)
    except profiles.ProfileValidationError as exc:
        print(f'配置错误：{exc}')
        return 2
    except (AvatarReviewRequired, RegistrationReviewRequired) as exc:
        print(f'头像结果需要核查：{exc}')
        return 6
    except (AvatarError, profiles.EnvironmentOpenError) as exc:
        print(f'头像步骤停止：{exc}')
        return 7
    print('头像已保存，刷新后图像核对通过；浏览器和页面已保留')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
