"""个人主页封面图上传、单次 Save changes 与刷新核查。"""
import argparse
import io
import time
from contextlib import contextmanager

from PIL import Image
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, expect, sync_playwright

from account_creation import profiles
from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.api_diagnostics import ApiDiagnostic, attach_diagnostic, error_diagnostic
from account_creation.browser_permissions import allow_facebook_notifications, ensure_facebook_notifications_ready
from account_creation.avatar_save import _same_profile
from account_creation.avatar_verification import image_signature, parse_signature, signatures_match
from account_creation.cover_files import CoverError, CoverReviewRequired, CoverStore, DEFAULT_BACKGROUND_DIRECTORY
from account_creation.profile_home import open_own_profile
from account_creation.page_scroll import find_with_top_retry, keep_profile_at_top
from account_creation.two_factor_dom import active_elements
from account_creation.registration import RegistrationReviewRequired
from shared.browser_control import bounded_browser_call
from shared.environment_lock import EnvironmentInUse, environment_lock


COVER_RECT = r'''e => {
    const box=e.getBoundingClientRect();
    let left=box.left, right=box.right, top=box.top, bottom=box.bottom;
    for (let p=e.parentElement;p && !['BODY','HTML'].includes(p.tagName);p=p.parentElement) {
        const s=getComputedStyle(p), r=p.getBoundingClientRect();
        if (['hidden','clip','auto','scroll'].includes(s.overflowX)) {
            left=Math.max(left,r.left);right=Math.min(right,r.right);
        }
        if (['hidden','clip','auto','scroll'].includes(s.overflowY)) {
            top=Math.max(top,r.top);bottom=Math.min(bottom,r.bottom);
        }
    }
    const area=Math.max(0,right-left)*Math.max(0,bottom-top);
    left=Math.max(0,left);right=Math.min(innerWidth,right);
    top=Math.max(0,top);bottom=Math.min(innerHeight,bottom);
    const width=Math.max(0,right-left), height=Math.max(0,bottom-top);
    return {x:left,y:top,width,height,inside:area>0?width*height/area:0};
}'''
COVER_SCREENSHOT_STYLE = '''
    [role="application"]:has(img[data-imgperflogname="profileCoverPhoto"])
    + div:not(:has(img)) { visibility: hidden !important; }
'''


def _failure(message, stage, reason):
    return attach_diagnostic(CoverReviewRequired(message), stage, reason)


@contextmanager
def _phase(stage, *, timeout_reason='cover_control_timeout', data_reason='cover_data_error'):
    try:
        yield
    except CoverError as exc:
        if not error_diagnostic(exc):
            attach_diagnostic(exc, stage, data_reason if stage == 'cover_checkpoint' else 'cover_unconfirmed')
        raise
    except PlaywrightTimeout:
        raise _failure('背景图核查等待超时，保留原记录，不重复上传或保存', stage, timeout_reason) from None
    except (PlaywrightError, AssertionError):
        raise _failure('背景图页面控制核查未完成，保留原记录', stage,
                       'cover_save_not_ready' if stage == 'cover_save_ready' else 'cover_control_error') from None
    except (ValueError, OSError):
        raise _failure('背景图核查数据未确认，保留原记录', stage, data_reason) from None


def cover_signature(content):
    """横幅按统一比例提取特征，不将封面按圆形头像裁剪。"""
    with Image.open(io.BytesIO(content)) as source:
        picture = source.convert('RGB')
    width, height = picture.size
    if width < 400 or height < 100 or not 1.7 <= width / height <= 8:
        raise ValueError('封面截图尺寸无法核对')
    buffer = io.BytesIO()
    picture.resize((256, 256), Image.Resampling.LANCZOS).save(buffer, format='PNG')
    return image_signature(buffer.getvalue())


def _cover_candidate(page, previous_sources=None, *, diagnostics=None):
    diagnostics = diagnostics if diagnostics is not None else {}
    main = page.get_by_role('main')
    if main.count() != 1:
        diagnostics['reason'] = 'cover_main_missing' if main.count() == 0 else 'cover_main_ambiguous'
        return None
    # 已有完整DOM中的语义标识优先于尺寸启发，避免将同图装饰层当作另一封面。
    marked = main.locator('img[data-imgperflogname="profileCoverPhoto"]')
    images = main.locator('img:visible')
    if marked.count():
        images = main.locator('img[data-imgperflogname="profileCoverPhoto"]:visible')
        if images.count() > 1:
            raise _failure('主页存在多个明确封面图节点，未选择或保存', 'cover_preview', 'cover_image_ambiguous')
    observed = images.evaluate_all('''images=>images.map((e,index)=>{
        const r=(''' + COVER_RECT + ''')(e);
        const loaded=e.complete && e.naturalWidth>0 && e.naturalHeight>0;
        const geometry=r.width>=400 && r.height>=100 && r.width/r.height>=1.7 && r.width/r.height<=8;
        const viewport=r.y<innerHeight*.65 && r.inside>=.8;
        return {index, source:e.currentSrc||e.src, area:r.width*r.height,
            valid:loaded && geometry && viewport,
            reason:!loaded?'cover_image_loading':!viewport?'cover_image_viewport':!geometry?'cover_image_geometry':null};
    })''')
    candidates = sorted((c for c in observed if c['valid']), key=lambda c: c['area'], reverse=True)
    diagnostics['reason'] = (observed[0]['reason'] if observed else
                             'cover_image_hidden' if marked.count() else 'cover_image_missing')
    if previous_sources is not None:
        if candidates and all(c['source'] in previous_sources for c in candidates):
            diagnostics['reason'] = 'cover_image_unchanged'
        candidates = [c for c in candidates if c['source'] not in previous_sources]
    if not candidates:
        return None
    first = candidates[0]
    if any(c['source'] != first['source'] and c['area'] >= first['area']*.8 for c in candidates[1:]):
        raise _failure('主页横幅区域有多个相近图片，无法唯一确认背景图', 'cover_preview', 'cover_image_ambiguous')
    return images.nth(first['index'])


def _wait_cover(page, original_url, timeout_ms, expected=None, previous_sources=None, *, diagnostics=None,
                stage='cover_preview'):
    diagnostics = diagnostics if diagnostics is not None else {}
    page.evaluate('window.scrollTo(0,0)')
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if not _same_profile(page, original_url):
            raise _failure('背景图操作后离开了本人主页，停止核查', stage, 'cover_page_changed')
        try:
            candidate = _cover_candidate(page, previous_sources, diagnostics=diagnostics)
        except CoverError as exc:
            if error_diagnostic(exc):
                exc.diagnostic = ApiDiagnostic(stage, exc.diagnostic.reason)
            raise
        if candidate is not None:
            try:
                rect = candidate.evaluate(COVER_RECT)
                clip = {k: rect[k] for k in ('x', 'y', 'width', 'height')}
                signature = cover_signature(page.screenshot(clip=clip, timeout=min(timeout_ms, 3000),
                                                           animations='disabled', style=COVER_SCREENSHOT_STYLE))
                if expected is None or signatures_match(expected, signature):
                    return signature
                diagnostics['reason'] = 'cover_signature_mismatch'
            except ValueError:
                diagnostics['reason'] = 'cover_capture_invalid'
            except PlaywrightTimeout:
                raise _failure('背景图截图超时，未确认保存结果', stage, 'cover_capture_timeout') from None
            except PlaywrightError:
                raise _failure('背景图截图失败，未确认保存结果', stage, 'cover_capture_failed') from None
        page.wait_for_timeout(100)
    return None


def _matches_source(page, expected, payload):
    """以当前可见横幅比例核对原图的有限裁剪位置，不放宽特征阈值。"""
    candidate = _cover_candidate(page)
    if candidate is None:
        return False
    rect = candidate.evaluate(COVER_RECT)
    ratio = rect['width'] / rect['height']
    with Image.open(io.BytesIO(payload['buffer'])) as source:
        picture = source.convert('RGB')
    width, height = picture.size
    crop_width, crop_height = min(width, height * ratio), min(height, width / ratio)
    for fraction in (.5, 0, .25, .75, 1):
        left, top = (width-crop_width)*fraction, (height-crop_height)*fraction
        cropped = picture.crop((round(left), round(top), round(left+crop_width), round(top+crop_height)))
        buffer = io.BytesIO()
        cropped.resize((800, round(800/ratio)), Image.Resampling.LANCZOS).save(buffer, format='PNG')
        if signatures_match(expected, cover_signature(buffer.getvalue())):
            return True
    return False


def _save_current_preview(page, reservation, store, original_url, payload, timeout_ms, *, previous_sources=None):
    save = page.get_by_role('button', name='Save changes', exact=True).filter(visible=True)
    with _phase('cover_save_ready', timeout_reason='cover_save_not_ready'):
        save.wait_for(state='visible', timeout=timeout_ms)
        if save.count() != 1:
            raise _failure('背景图保存按钮不唯一，未点击 Save changes', 'cover_save_ready', 'cover_save_not_ready')
        expect(save).to_be_enabled(timeout=timeout_ms)
    diagnostics = {}
    with _phase('cover_preview'):
        expected = _wait_cover(page, original_url, timeout_ms, previous_sources=previous_sources, diagnostics=diagnostics)
    if expected is None:
        raise _failure('背景图预览未能确认，未点击 Save changes', 'cover_preview', diagnostics.get('reason') or 'cover_image_missing')
    with _phase('cover_preview'):
        if not _matches_source(page, expected, payload):
            raise _failure('背景图预览与本环境分配图片无法核对，未保存或重新上传', 'cover_preview', 'cover_source_mismatch')
        failed = page.get_by_role('alert').evaluate_all('''alerts=>alerts.some(e=>
            /(?:upload failed|save failed|couldn['’]t (?:upload|save)|上传失败|保存失败)/i.test(e.innerText))''')
    if failed or not _same_profile(page, original_url):
        raise _failure('背景图预览提示失败或主页已变化，未点击 Save changes', 'cover_preview',
                       'cover_page_rejected' if failed else 'cover_page_changed')
    with _phase('cover_checkpoint', data_reason='cover_checkpoint_write'):
        if store.state(reservation)['status'] == 'uploading':
            store.checkpoint(reservation, 'preview_ready')
        store.remember_preview(reservation, expected)
        store.checkpoint(reservation, 'saving')
    try:
        save.click(timeout=timeout_ms)
    except PlaywrightError:
        pass  # 可能已送达，只核查，不重复点击。
    verify_saved_cover(page, expected, original_url, timeout_ms=timeout_ms)
    with _phase('cover_checkpoint', data_reason='cover_checkpoint_write'):
        store.checkpoint(reservation, 'saved')
    return 'saved'


@keep_profile_at_top(lambda message: _failure(message, 'cover_scroll', 'cover_scroll_failed'))
def verify_saved_cover(page, expected, original_url, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    with _phase('cover_verify', data_reason='cover_signature_invalid'):
        parse_signature(expected)
    with _phase('cover_save_wait', timeout_reason='cover_save_visible'):
        page.get_by_role('button', name='Save changes', exact=True).wait_for(state='hidden', timeout=timeout_ms)
    with _phase('cover_before_refresh'):
        _wait_cover(page, original_url, max(100, timeout_ms//2), expected, stage='cover_before_refresh')
    if not _same_profile(page, original_url):
        raise _failure('背景图保存后不是原个人主页，停止核查', 'cover_before_refresh', 'cover_page_changed')
    with _phase('cover_refresh'):
        response = page.reload(wait_until='domcontentloaded', timeout=timeout_ms)
    if response is not None and response.status >= 400:
        failure = CoverReviewRequired('刷新背景图页面失败，保存结果需要核查')
        failure.diagnostic = ApiDiagnostic('cover_refresh', 'http_error', response.status)
        raise failure
    with _phase('cover_refresh_wait', timeout_reason='cover_save_visible'):
        page.get_by_role('button', name='Save changes', exact=True).wait_for(state='hidden', timeout=timeout_ms)
    diagnostics = {}
    with _phase('cover_verify'):
        result = _wait_cover(page, original_url, timeout_ms, expected, diagnostics=diagnostics, stage='cover_verify')
    if result is None:
        raise _failure('刷新后背景图与本次预览不符或未加载，保留保存中记录，不会重复保存',
                       'cover_verify', diagnostics.get('reason') or 'cover_image_missing')


def _blank_cover_ready(page, original_url):
    """仅明确的空白封面可重选原文件，缺少Save按钮本身不构成证据。"""
    if not _same_profile(page, original_url):
        return False
    main = page.get_by_role('main').filter(visible=True)
    add = page.get_by_role('button', name='Add cover photo', exact=True).filter(visible=True)
    if (main.count() != 1 or add.count() != 1 or not add.is_enabled()
            or add.get_attribute('aria-expanded') not in {'true', 'false'}
            or main.get_by_role('button', name='Add cover photo', exact=True).filter(visible=True).count() != 1):
        return False
    if (main.get_attribute('aria-busy') == 'true'
            or page.get_by_role('button', name='Save changes', exact=True).filter(visible=True).count()
            or main.locator('img[data-imgperflogname="profileCoverPhoto"]').count()
            or main.locator('[role="application"], [role="progressbar"], [aria-busy="true"]').filter(visible=True).count()):
        return False
    return _cover_candidate(page) is None


def _confirm_missing_unsaved_preview(page, original_url, timeout_ms):
    # 调用者已核对持久化状态是uploading/preview_ready，尚未写入saving。
    # 先检查当前已是空白页，再刷新确认，避免将未加载/已保存封面误判为可重传。
    if not _blank_cover_ready(page, original_url):
        raise CoverReviewRequired('原背景图预览未能恢复，当前不是可确认的空白封面；未重新上传或保存')
    response = page.reload(wait_until='domcontentloaded', timeout=timeout_ms)
    if response is not None and response.status >= 400:
        raise CoverReviewRequired('原背景图预览丢失后的刷新核查失败，未重新上传或保存')
    deadline = time.monotonic() + timeout_ms / 1000
    ready_since = None
    while time.monotonic() < deadline:
        if _blank_cover_ready(page, original_url):
            ready_since = time.monotonic() if ready_since is None else ready_since
            if time.monotonic() - ready_since >= .2:
                return
        else:
            ready_since = None
        page.wait_for_timeout(50)
    raise CoverReviewRequired('原背景图预览已丢失，刷新后未能确认空白封面，未重新上传或保存')


@keep_profile_at_top(lambda message: _failure(message, 'cover_scroll', 'cover_scroll_failed'))
def upload_and_save_cover(page, reservation, store, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """新封面只选择一次文件、只点一次保存；保存中/已保存仅核查。"""
    original_url = page.url
    started = False
    stage = 'cover_file'
    try:
        payload = store.payload(reservation)
        state = store.state(reservation)
        if state['status'] in {'saving', 'saved'}:
            started = True
            verify_saved_cover(page, state['expected_signature'], original_url, timeout_ms=timeout_ms)
            with _phase('cover_checkpoint', data_reason='cover_checkpoint_write'):
                store.checkpoint(reservation, 'saved')
            return 'saved'
        if state['status'] in {'uploading', 'preview_ready'}:
            stage = 'cover_preview'
            started = True
            saves = page.get_by_role('button', name='Save changes', exact=True).filter(visible=True).count()
            if saves == 1:
                return _save_current_preview(page, reservation, store, original_url, payload, timeout_ms)
            if saves > 1:
                raise CoverReviewRequired('原背景图预览未能唯一恢复，未重新上传或保存')
            _confirm_missing_unsaved_preview(page, original_url, timeout_ms)
        if page.get_by_role('button', name='Save changes', exact=True).filter(visible=True).count():
            raise CoverReviewRequired('当前已有未关联上传记录的背景图预览，未保存或重新上传')
        stage = 'cover_entry'
        add = active_elements(page.get_by_role('button', name='Add cover photo', exact=True))
        find_with_top_retry(page, add, timeout_ms=timeout_ms)
        expect(add).to_have_count(1, timeout=timeout_ms)
        add.scroll_into_view_if_needed(timeout=timeout_ms)
        if not _same_profile(page, original_url):
            raise CoverError('背景图入口不是本人主页，未上传')
        if add.count() != 1 or add.get_attribute('aria-expanded') not in {'true', 'false'}:
            raise CoverError('背景图入口不唯一或展开状态不明确，未上传')
        if add.get_attribute('aria-expanded') == 'false':
            add.click(timeout=timeout_ms)
        expect(add).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        main = page.get_by_role('main')
        if main.count() != 1:
            raise CoverError('背景图所在的主页区域不明确，未上传')
        previous_sources = set(main.locator('img').evaluate_all('images=>images.map(e=>e.currentSrc||e.src)'))
        stage = 'cover_upload'
        menu = page.get_by_role('menu')
        choice = menu.get_by_role('menuitem', name='Upload photo', exact=True)
        choice.wait_for(state='visible', timeout=timeout_ms)
        if choice.count() != 1:
            raise CoverError('背景图上传菜单项不唯一，未上传')
        store.checkpoint(reservation, 'uploading')
        started = True
        # 由当前菜单触发文件选择事件，不操作 Windows 文件选择窗口。
        with page.expect_file_chooser(timeout=timeout_ms) as event:
            choice.click(timeout=timeout_ms)
        chooser = event.value
        accept = (chooser.element.get_attribute('accept') or '').lower()
        if accept and 'image/' not in accept:
            raise CoverError('背景图控件不接受图片，未选择文件')
        if chooser.element.is_disabled() or not _same_profile(page, original_url):
            raise CoverError('背景图文件控件未启用或页面已变化，未选择文件')
        chooser.set_files(payload, timeout=timeout_ms)
        return _save_current_preview(page, reservation, store, original_url, payload, timeout_ms,
                                     previous_sources=previous_sources)
    except CoverReviewRequired as exc:
        if not error_diagnostic(exc):
            attach_diagnostic(exc, stage, 'cover_unconfirmed')
        raise
    except CoverError as exc:
        if not error_diagnostic(exc):
            attach_diagnostic(exc, stage, 'cover_unconfirmed')
        if started:
            failure = CoverReviewRequired('背景图步骤已开始，状态或检查点需要核查；原分配保留，不会换图或重复保存')
            failure.diagnostic = exc.diagnostic
            raise failure from None
        raise
    except (PlaywrightError, AssertionError, ValueError, OSError) as exc:
        reason = ('cover_control_timeout' if isinstance(exc, PlaywrightTimeout) else
                  'cover_control_error' if isinstance(exc, (PlaywrightError, AssertionError)) else 'cover_data_error')
        raise _failure('背景图上传、保存或核查未完成，请查看保留页面；不会强点隐藏 Cancel 或重复保存', stage, reason) from None


def upload_cover_in_environment(environment_id, config=None, *, directory=DEFAULT_BACKGROUND_DIRECTORY,
                                base_url=profiles.DEFAULT_BASE_URL, api_key=None):
    config = profiles.PROFILE_CONFIG if config is None else config
    name = config.get('full_name') if isinstance(config, dict) else None
    if not isinstance(name, str) or len(name.split()) != 2:
        raise profiles.ProfileValidationError('请填写 full_name，用于核对本人主页')
    if not isinstance(environment_id, str) or not environment_id.strip():
        raise profiles.ProfileValidationError('请提供已有环境 ID')
    environment_id = environment_id.strip()
    try:
        with environment_lock(environment_id):
            store = CoverStore(directory)
            reservation = store.reserve(environment_id)
            endpoint = profiles.AdsPowerProfileClient(base_url, api_key=api_key).start_environment(environment_id)
            with sync_playwright() as playwright:
                try:
                    browser = playwright.chromium.connect_over_cdp(endpoint, timeout=30000)
                    if not browser.contexts:
                        raise CoverError('浏览器没有可用上下文，未上传背景图')
                    allow_facebook_notifications(browser.contexts[0])
                    page = bounded_browser_call(browser.contexts[0], 'new_page', timeout=10)
                    bounded_browser_call(page, 'bring_to_front', timeout=5)
                    page.goto('https://www.facebook.com/', wait_until='domcontentloaded', timeout=30000)
                    ensure_facebook_notifications_ready(page)
                    open_own_profile(page, name)
                    return upload_and_save_cover(page, reservation, store)
                except PlaywrightError:
                    raise CoverReviewRequired('背景图浏览器连接或页面操作失败，请查看保留页面') from None
    except EnvironmentInUse:
        raise CoverError('环境正被其他业务占用，未上传背景图') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description='仅在已有环境上传并保存顺序背景图，不重复注册或上传头像')
    parser.add_argument('--environment-id', required=True)
    parser.add_argument('--background-directory', default=str(DEFAULT_BACKGROUND_DIRECTORY))
    parser.add_argument('--base-url', default=profiles.DEFAULT_BASE_URL)
    args = parser.parse_args(argv)
    try:
        upload_cover_in_environment(args.environment_id, directory=args.background_directory, base_url=args.base_url)
    except profiles.ProfileValidationError as exc:
        print(f'配置错误：{exc}')
        return 2
    except (CoverReviewRequired, RegistrationReviewRequired) as exc:
        print(f'背景图结果需要核查：{exc}')
        if error_diagnostic(exc):
            print(ApiDiagnostic.decode(error_diagnostic(exc)).describe())
        return 6
    except (CoverError, profiles.EnvironmentOpenError) as exc:
        print(f'背景图步骤停止：{exc}')
        if error_diagnostic(exc):
            print(ApiDiagnostic.decode(error_diagnostic(exc)).describe())
        return 8
    print('背景图已保存，刷新后图像核对通过；浏览器和页面已保留')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
