"""头像 Save、明确失败后的 Cancel，以及刷新后的图像核查。"""
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, expect
from account_creation import PAGE_READY_TIMEOUT_MS

from account_creation.avatar_files import AvatarError, AvatarReviewRequired
from account_creation.avatar_photo import verify_full_profile_picture
from account_creation.avatar_verification import image_signature, parse_signature, photo_matches_signature, signatures_match
from account_creation.profile_home import _facebook_page, profile_is_confirmed
from account_creation.page_scroll import keep_profile_at_top
from account_creation.ui_diagnostics import diagnose, ui_checked


DIALOG_NAME = 'Choose profile picture'
EXPLICIT_FAILURE = r'''() => {
    const visible = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    const dialogs = [...document.querySelectorAll('[role="dialog"][aria-label="Choose profile picture"]')].filter(visible);
    if (dialogs.length !== 1) return false;
    const dialog = dialogs[0];
    if (dialog.getAttribute('aria-busy') === 'true' || [...dialog.querySelectorAll('[role="progressbar"]')].some(visible)) return false;
    return /(?:upload failed|save failed|couldn['’]t (?:upload|save)|unable to (?:upload|save)|上传失败|保存失败)/i.test(dialog.innerText);
}'''
SAVE_OUTCOME = r'''() => {
    const visible = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    const dialogs = [...document.querySelectorAll('[role="dialog"][aria-label="Choose profile picture"]')].filter(visible);
    if (dialogs.length === 0) return 'closed';
    return (''' + EXPLICIT_FAILURE + r''')() ? 'failed' : false;
}'''


def avatar_dialog(page, *, include_hidden=False):
    return page.get_by_role('dialog', name=DIALOG_NAME, exact=True, include_hidden=include_hidden)


def _finish_avatar_cancel(page, *, timeout_ms):
    """aria-hidden不等于关闭；必要时确认原头像取消产生的Discard Changes。"""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        picker = avatar_dialog(page, include_hidden=True).filter(visible=True)
        discard = page.get_by_role('dialog', name='Discard Changes', exact=True,
                                   include_hidden=True).filter(visible=True)
        if picker.count() == 0 and discard.count() == 0:
            page._yunyue_avatar_discard_attempted = False
            page._yunyue_avatar_cancel_close_attempted = False
            return
        if discard.count():
            if (discard.count() != 1 or picker.count() != 1
                    or page.get_by_role('dialog', include_hidden=True).filter(visible=True).count() != 2
                    or discard.get_attribute('aria-modal') != 'true'
                    or discard.get_by_text('Are you sure you want to discard your changes?', exact=True).count() != 1):
                raise AvatarReviewRequired('头像取消确认窗口未能唯一核对，未放弃其他操作')
            button = discard.get_by_role('button', name='Discard', exact=True)
            if button.count() != 1 or not button.is_enabled():
                raise AvatarReviewRequired('头像Discard按钮未能唯一核对，未继续上传')
            if not getattr(page, '_yunyue_avatar_discard_attempted', False):
                page._yunyue_avatar_discard_attempted = True
                button.click(timeout=max(1, int((deadline-time.monotonic())*1000)))
        elif picker.count() == 1:
            control = picker.locator('input[type="file"]')
            close = picker.get_by_role('button', name='Close', exact=True)
            idle = (page.get_by_role('dialog', include_hidden=True).filter(visible=True).count() == 1
                    and picker.get_by_role('button', name='Upload photo', exact=True).count() == 1
                    and close.count() == 1 and close.is_enabled() and control.count() == 1
                    and control.evaluate('e=>e.files.length') == 0
                    and picker.get_by_role('button', name='Save', exact=True).count() == 0
                    and picker.get_by_role('button', name='Cancel', exact=True).count() == 0
                    and picker.locator('img,canvas,[role="progressbar"]').filter(visible=True).count() == 0
                    and picker.get_attribute('aria-busy') != 'true')
            if idle and not getattr(page, '_yunyue_avatar_cancel_close_attempted', False):
                page._yunyue_avatar_cancel_close_attempted = True
                close.click(timeout=max(1, int((deadline-time.monotonic())*1000)))
        if time.monotonic() >= deadline:
            raise AvatarReviewRequired('头像取消窗口或Discard确认尚未消失，未记录已取消或重传')
        page.wait_for_timeout(50)


@ui_checked('profile_entry')
def dismiss_idle_avatar_picker(page, name, reservation, store, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """只关闭本任务尚无文件/预览的选择窗口，不取消未知上传或保存。"""
    dialog = avatar_dialog(page, include_hidden=True).filter(visible=True)
    if dialog.count() == 0:
        return False
    state = store.state(reservation)
    if state['status'] not in {'reserved', 'cancelled'}:
        return False
    discard = page.get_by_role('dialog', name='Discard Changes', exact=True).filter(visible=True)
    if discard.count():
        if (state['status'] != 'cancelled' or state.get('expected_signature') is not None
                or not profile_is_confirmed(page, name, require_actions=True, include_hidden=True)):
            raise AvatarReviewRequired('头像取消确认缺少原任务未保存证据，保留窗口')
        original_url = page.url
        _finish_avatar_cancel(page, timeout_ms=timeout_ms)
        if not _same_profile(page, original_url) or not profile_is_confirmed(page, name, require_actions=True):
            raise AvatarReviewRequired('头像取消确认结束后本人主页未核查通过')
        return True
    if (dialog.count() != 1 or page.get_by_role('dialog').filter(visible=True).count() != 1
            or dialog.get_attribute('aria-modal') != 'true'):
        raise AvatarReviewRequired('头像选择窗口不唯一或不是模态窗口，未自动关闭')
    if not profile_is_confirmed(page, name, require_actions=True, include_hidden=True):
        raise AvatarReviewRequired('头像选择窗口背景与本任务本人主页不符，未关闭')
    upload = dialog.get_by_role('button', name='Upload photo', exact=True)
    close = dialog.get_by_role('button', name='Close', exact=True)
    control = dialog.locator('input[type="file"]')
    if (upload.count() != 1 or close.count() != 1 or control.count() != 1
            or not upload.is_enabled() or not close.is_enabled()
            or dialog.get_by_role('button', name='Save', exact=True).count()
            or dialog.get_by_role('button', name='Cancel', exact=True).count()
            or dialog.locator('[role="slider"],img,canvas').filter(visible=True).count()
            or dialog.locator('[role="progressbar"]').filter(visible=True).count()
            or dialog.get_attribute('aria-busy') == 'true'
            or control.evaluate('e => e.files.length') != 0):
        raise AvatarReviewRequired('头像窗口不是明确空闲的文件选择页，保留窗口和原检查点')
    original_url = page.url
    try:
        if getattr(page, '_yunyue_idle_avatar_close_attempted', False):
            raise AvatarReviewRequired('前次头像选择窗口关闭尚未确认，未重复点击')
        page._yunyue_idle_avatar_close_attempted = True
        close.click(timeout=timeout_ms)
        dialog.wait_for(state='hidden', timeout=timeout_ms)
        if not _same_profile(page, original_url):
            raise AvatarReviewRequired('关闭头像选择窗口后页面已变化，未继续上传')
        deadline = time.monotonic() + timeout_ms / 1000
        while not profile_is_confirmed(page, name, require_actions=True):
            if time.monotonic() >= deadline:
                raise AvatarReviewRequired('头像选择窗口已关闭，但本人主页尚未核查通过')
            page.wait_for_timeout(50)
        return True
    except (PlaywrightError, AssertionError) as error:
        raise diagnose(AvatarReviewRequired('头像选择窗口关闭或消失未确认，保留原检查点'),
                       'profile_entry', source=error, reason='ui_obscured') from None


def _same_profile(page, original_url):
    if not _facebook_page(page.url):
        return False
    current, original = urlsplit(page.url), urlsplit(original_url)
    if current.path.rstrip('/') != original.path.rstrip('/'):
        return False
    return original.path != '/profile.php' or parse_qs(current.query).get('id') == parse_qs(original.query).get('id')


def preview_signature(page, timeout_ms):
    dialog = avatar_dialog(page)
    dialog.wait_for(state='visible', timeout=timeout_ms)
    save = dialog.get_by_role('button', name='Save', exact=True)
    expect(save).to_be_enabled(timeout=timeout_ms)
    slider = dialog.get_by_role('slider', name='Move crop area', exact=True)
    slider.wait_for(state='visible', timeout=timeout_ms)
    # slider还包含拖动提示层；实际视口是包含预览图片的直接div。
    surface = slider.locator(':scope > div').filter(has=page.locator('img'))
    if surface.count() != 1:
        raise AvatarReviewRequired('头像裁剪区域不明确，未点击 Save')
    page.wait_for_function('''e => {
        const images = [...e.querySelectorAll('img')];
        return images.length > 0 && images.every(i => i.complete && i.naturalWidth > 0 && i.naturalHeight > 0);
    }''', arg=surface.element_handle(), timeout=timeout_ms)
    bounds = surface.bounding_box()
    if not bounds or min(bounds['width'], bounds['height']) < 32 or not .95 < bounds['width'] / bounds['height'] < 1.05:
        raise AvatarReviewRequired('头像裁剪视口不是明确的正方形，未点击 Save')
    if page.evaluate(EXPLICIT_FAILURE):
        raise AvatarError('头像预览中有明确上传失败提示，未点击 Save')
    # 提示文字可能浮在裁剪视口上方，仅在截图期间隐藏无图片的提示层。
    return image_signature(surface.screenshot(timeout=timeout_ms, animations='disabled', style='''
        [role="dialog"][aria-label="Choose profile picture"]
        [role="slider"][aria-label="Move crop area"] > div:not(:has(img)) { visibility: hidden !important; }
    '''))


@ui_checked('profile_entry')
def cancel_failed_upload(page, reservation, store, *, after_save=False, timeout_ms=30000):
    if not _facebook_page(page.url):
        raise AvatarReviewRequired('头像页面已跳转，未自动取消或重传')
    if after_save and not page.evaluate(EXPLICIT_FAILURE):
        raise AvatarReviewRequired('保存结果尚未明确失败，未自动取消或重传')
    dialog = avatar_dialog(page)
    dialog.wait_for(state='visible', timeout=timeout_ms)
    cancel = dialog.get_by_role('button', name='Cancel', exact=True)
    expect(cancel).to_be_enabled(timeout=timeout_ms)
    cancel.click(timeout=timeout_ms)
    _finish_avatar_cancel(page, timeout_ms=timeout_ms)
    store.checkpoint(reservation, 'cancelled', confirmed_failure=after_save)


def _wait_matching_avatar(page, expected, original_url, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if not _same_profile(page, original_url):
            raise AvatarReviewRequired('保存后已离开当前个人主页，未确认头像结果')
        actions = page.get_by_role('button', name='Profile picture actions', exact=True)
        if actions.count() == 1 and actions.is_visible():
            picture = actions.locator('svg:visible, img:visible')
            if picture.count() == 1:
                try:
                    actual = image_signature(picture.screenshot(timeout=min(timeout_ms, 3000), animations='disabled'))
                    if signatures_match(expected, actual):
                        return True
                except ValueError:
                    pass
        page.wait_for_timeout(100)
    return False


@keep_profile_at_top(AvatarReviewRequired)
def verify_saved_avatar(page, expected, original_url, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """只读核查及刷新；不点击 Save，也不凭 URL 或弹窗关闭宣称成功。"""
    parse_signature(expected)
    avatar_dialog(page).wait_for(state='hidden', timeout=timeout_ms)
    _wait_matching_avatar(page, expected, original_url, max(100, timeout_ms // 2))
    if not _same_profile(page, original_url):
        raise AvatarReviewRequired('当前不是保存前的个人主页，请人工核查')
    response = page.reload(wait_until='domcontentloaded', timeout=timeout_ms)
    if response is not None and response.status >= 400:
        raise AvatarReviewRequired('刷新头像页面失败，保存结果待核查')
    avatar_dialog(page).wait_for(state='hidden', timeout=timeout_ms)
    if not _wait_matching_avatar(page, expected, original_url, timeout_ms):
        verify_full_profile_picture(page, expected, original_url, timeout_ms=timeout_ms)
        if not _same_profile(page, original_url):
            raise AvatarReviewRequired('大图核对后未能返回本人主页，请人工核查')


@keep_profile_at_top(AvatarReviewRequired)
def save_preview_and_verify(page, reservation, store, original_url, *, timeout_ms=PAGE_READY_TIMEOUT_MS, verify_source=False):
    """返回 saved 或明确的 failed；保存请求含糊时只核查，不重复点击。"""
    expected = preview_signature(page, timeout_ms)
    if verify_source and not photo_matches_signature(expected, store.payload(reservation)['buffer']):
        raise AvatarReviewRequired('现有头像预览与本环境分配图片无法核对，未点击 Save，也未重新上传')
    if not _same_profile(page, original_url):
        raise AvatarReviewRequired('点击 Save 前页面已变化，未保存头像')
    store.remember_preview(reservation, expected)
    store.checkpoint(reservation, 'saving')
    try:
        avatar_dialog(page).get_by_role('button', name='Save', exact=True).click(timeout=timeout_ms)
    except PlaywrightError:
        pass  # 点击可能已送达；后面仅核查，不再次点击。
    try:
        outcome = page.wait_for_function(SAVE_OUTCOME, timeout=timeout_ms).json_value()
    except PlaywrightTimeout:
        raise AvatarReviewRequired('Save 已开始执行，但完成状态未明确；保留保存中记录，不会重复点击') from None
    if outcome == 'failed':
        return 'failed'
    verify_saved_avatar(page, expected, original_url, timeout_ms=timeout_ms)
    try:
        store.checkpoint(reservation, 'saved')
    except AvatarError:
        raise AvatarReviewRequired('头像图像核查已通过，但保存检查点写入失败；不会重复保存') from None
    return 'saved'
