"""图片处理期间保持主页顶部，以及导航入口缺失时回顶重查。"""
import time
from functools import wraps
from uuid import uuid4

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from account_creation.profile_home import _facebook_page
from account_creation.two_factor_dom import active_elements


SCROLL_TOP = r'''({main, reset}) => {
    if (main && !main.isConnected) return false;
    const containers = new Set([document.scrollingElement]);
    for (let parent = main; parent; parent = parent.parentElement) {
        if (['auto', 'scroll', 'overlay'].includes(getComputedStyle(parent).overflowY)
                && parent.scrollHeight > parent.clientHeight) containers.add(parent);
    }
    if (reset) {
        window.scrollTo({top: 0, left: window.scrollX, behavior: 'instant'});
        for (const container of containers) if (container)
            container.scrollTo({top: 0, left: container.scrollLeft, behavior: 'instant'});
    }
    return Math.abs(window.scrollY) <= 1 && [...containers].every(e => !e || Math.abs(e.scrollTop) <= 1);
}'''


PROFILE_TOP = r'''({key, profile, stop=false}) => {
    if (stop) {
        if (window[key]) { window[key].stop(); delete window[key]; }
        return true;
    }
    if (window[key]) return window[key].reset();
    const original = new URL(profile);
    let main = null, frame = null, timer = null, stopped = false;
    const sameProfile = () => location.origin === original.origin &&
        location.pathname.replace(/\/$/, '') === original.pathname.replace(/\/$/, '') &&
        (original.pathname !== '/profile.php' ||
            new URL(location.href).searchParams.get('id') === original.searchParams.get('id'));
    const reset = () => {
        // 查看头像大图时暂停；返回原主页后自动继续。弹窗内部不属于主页滚动容器。
        if (!sameProfile()) return true;
        if (!main || !main.isConnected || !main.getClientRects().length) {
            const mains = [...document.querySelectorAll('main,[role="main"]')].filter(e =>
                e.getClientRects().length && !e.closest('[role="dialog"],[aria-modal="true"]'));
            main = mains.length === 1 ? mains[0] : null;
        }
        const containers = new Set([document.scrollingElement]);
        for (let parent = main; parent; parent = parent.parentElement) {
            if (['auto', 'scroll', 'overlay'].includes(getComputedStyle(parent).overflowY)
                    && parent.scrollHeight > parent.clientHeight) containers.add(parent);
        }
        if (window.scrollY !== 0)
            window.scrollTo({top: 0, left: window.scrollX, behavior: 'instant'});
        for (const container of containers) if (container && container.scrollTop !== 0)
            container.scrollTo({top: 0, left: container.scrollLeft, behavior: 'instant'});
        return Math.abs(window.scrollY) <= 1 && [...containers].every(e => !e || Math.abs(e.scrollTop) <= 1);
    };
    const tick = () => { if (!stopped) { reset(); frame = requestAnimationFrame(tick); } };
    window.addEventListener('scroll', reset, true);
    // 非前台标签页的动画帧可能暂停，保留定时回查；只滚动主页容器。
    timer = setInterval(reset, 100);
    window[key] = {reset, stop: () => {
        stopped = true; cancelAnimationFrame(frame); clearInterval(timer);
        window.removeEventListener('scroll', reset, true);
    }};
    tick();
    return reset();
}'''


def keep_profile_at_top(error_factory=ValueError):
    """作用域内监听滚动/布局变化，刷新后重装；嵌套入口共享，返回或异常均清理。"""
    def decorate(operation):
        @wraps(operation)
        def guarded(page, *args, **kwargs):
            attribute = '_account_creation_profile_top'
            if getattr(page, attribute, None) is not None:
                return operation(page, *args, **kwargs)
            original_url = page.url
            if not _facebook_page(original_url):
                raise error_factory('当前不是预期 Facebook 主页，未开始图片操作')
            key = '__account_creation_profile_top_' + uuid4().hex
            failure = '图片处理期间未能保持主页顶部，保留原记录，不重复上传或保存'

            def install():
                return page.evaluate(PROFILE_TOP, {'key': key, 'profile': original_url})

            def loaded():
                try:
                    install()
                except PlaywrightError:
                    # 页面又在切换时允许原业务核查处理；成功返回前必须再次确认。
                    pass

            setattr(page, attribute, key)
            page.on('domcontentloaded', loaded)
            try:
                try:
                    ready = install()
                except PlaywrightError:
                    raise error_factory(failure) from None
                if not ready:
                    raise error_factory(failure)
                result = operation(page, *args, **kwargs)
                try:
                    ready = install()
                except PlaywrightError:
                    raise error_factory(failure) from None
                if not ready:
                    raise error_factory(failure)
                return result
            finally:
                page.remove_listener('domcontentloaded', loaded)
                delattr(page, attribute)
                try:
                    page.evaluate(PROFILE_TOP, {'key': key, 'profile': original_url, 'stop': True})
                except PlaywrightError:
                    pass  # 文档已销毁/页面关闭时，其监听及动画帧也随之释放。
        return guarded
    return decorate


def find_with_top_retry(page, target, *, timeout_ms=30000):
    """已找到（含重复）不滚动；缺失时限时等加载、回顶一次，再限时查找。"""
    if target.count():
        return target
    original_url = page.url
    deadline = time.monotonic() + timeout_ms / 1000
    try:
        target.first.wait_for(state='visible', timeout=max(1, min(1000, timeout_ms // 2)))
        return target
    except PlaywrightTimeout:
        if target.count():
            return target
    if not _facebook_page(original_url) or page.url != original_url:
        raise ValueError('导航入口缺失且页面变化，未回顶重查')
    main = active_elements(page.get_by_role('main'))
    if main.count() > 1:
        raise ValueError('主页滚动区域不唯一，未回顶重查')
    anchor = main.element_handle() if main.count() == 1 else None
    page.evaluate(SCROLL_TOP, {'main': anchor, 'reset': True})
    remaining = lambda: max(1, int((deadline - time.monotonic()) * 1000))
    page.wait_for_function(SCROLL_TOP, arg={'main': anchor, 'reset': False}, timeout=remaining())
    if page.url != original_url:
        raise ValueError('回顶时页面变化，未继续导航')
    target.first.wait_for(state='visible', timeout=remaining())
    return target
