"""缩略图无法确认时，经本人头像菜单打开大图做补充核查。"""
import time
from urllib.parse import parse_qs, urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, expect

from account_creation.avatar_files import AvatarReviewRequired
from account_creation.avatar_verification import photo_matches_signature
from account_creation.profile_home import _facebook_page
from account_creation import PAGE_READY_TIMEOUT_MS


def _photo_id(url):
    if not _facebook_page(url):
        return None
    parsed = urlsplit(url)
    if parsed.path.rstrip('/') not in {'/photo', '/photo.php'}:
        return None
    values = parse_qs(parsed.query, keep_blank_values=True).get('fbid', [])
    if len(values) != 1 or not values[0].isascii() or not values[0].isdigit() or int(values[0]) <= 0:
        return None
    return values[0]


def _photo_candidate(page):
    # 大图查看器可能是覆盖式 dialog，也可能是独立 main；不扫描整页或隐藏图库。
    roots = page.get_by_role('dialog')
    if roots.count() == 0:
        roots = page.get_by_role('main')
    if roots.count() != 1:
        return None
    images = roots.locator('img:visible')
    candidates = images.evaluate_all('''images => images.map((e, index) => {
        const r=e.getBoundingClientRect();
        const inside=Math.max(0,Math.min(r.right,innerWidth)-Math.max(r.left,0))*
            Math.max(0,Math.min(r.bottom,innerHeight)-Math.max(r.top,0));
        return {index, source:e.currentSrc || e.src, area:r.width*r.height,
            valid:e.complete && e.naturalWidth>=160 && e.naturalHeight>=160 &&
                r.width>=160 && r.height>=160 && inside>=r.width*r.height*.8};
    }).filter(e=>e.valid).sort((a,b)=>b.area-a.area)''')
    if not candidates:
        return None
    first = candidates[0]
    if any(other['source'] != first['source'] and other['area'] >= first['area'] * .8 for other in candidates[1:]):
        raise AvatarReviewRequired('头像大图区域存在多个相近大小的图片，无法唯一核对')
    return images.nth(first['index'])


def verify_full_profile_picture(page, expected, original_url, *, timeout_ms=PAGE_READY_TIMEOUT_MS):
    """仅在刷新后的缩略图未确认时调用；打开大图本身不代表核查成功。"""
    try:
        if not _facebook_page(page.url) or not _facebook_page(original_url):
            raise AvatarReviewRequired('当前不是本人主页，未打开头像大图')
        actions = page.get_by_role('button', name='Profile picture actions', exact=True)
        actions.wait_for(state='visible', timeout=timeout_ms)
        if actions.count() != 1 or actions.get_attribute('aria-expanded') not in {'true', 'false'}:
            raise AvatarReviewRequired('头像菜单状态不明确，无法补充核查')
        if actions.get_attribute('aria-expanded') == 'false':
            actions.click(timeout=timeout_ms)
        expect(actions).to_have_attribute('aria-expanded', 'true', timeout=timeout_ms)
        menu = page.get_by_role('menu', name='Profile picture options for viewing and editing your photo', exact=True)
        link = menu.get_by_role('menuitem', name='See profile picture', exact=True)
        link.wait_for(state='visible', timeout=timeout_ms)
        if link.count() != 1:
            raise AvatarReviewRequired('查看头像大图入口不唯一，无法补充核查')
        identifier = _photo_id(urljoin(page.url, link.get_attribute('href') or ''))
        if identifier is None:
            raise AvatarReviewRequired('查看头像大图链接不符合预期，未点击')
        link.click(timeout=timeout_ms)
        page.wait_for_url(lambda url: _photo_id(url) == identifier, wait_until='domcontentloaded', timeout=timeout_ms)
        deadline = time.monotonic() + timeout_ms / 1000
        matched = False
        while time.monotonic() < deadline:
            if _photo_id(page.url) != identifier:
                raise AvatarReviewRequired('头像大图已跳转到其他照片或页面，停止核查')
            picture = _photo_candidate(page)
            if picture is not None and photo_matches_signature(
                    expected, picture.screenshot(timeout=min(timeout_ms, 3000), animations='disabled')):
                if _photo_id(page.url) != identifier:
                    raise AvatarReviewRequired('核对过程中已切换其他照片，停止核查')
                matched = True
                break
            page.wait_for_timeout(100)
        if not matched:
            raise AvatarReviewRequired('头像大图内容仍无法与本次预览对应，保存结果待人工核查')
        response = page.goto(original_url, wait_until='domcontentloaded', timeout=timeout_ms)
        if response is not None and response.status >= 400:
            raise AvatarReviewRequired('大图内容已核对，但返回本人主页失败，请人工核查')
        page.get_by_role('button', name='Profile picture actions', exact=True).wait_for(state='visible', timeout=timeout_ms)
    except (PlaywrightError, AssertionError, ValueError, OSError):
        raise AvatarReviewRequired('头像大图核查未完成，请查看保留页面；不会重新上传或保存') from None
