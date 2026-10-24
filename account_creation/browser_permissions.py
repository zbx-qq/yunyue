"""仅允许当前环境Facebook通知，确认原生请求和网页遮罩均已结束。"""
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from account_creation import PAGE_READY_TIMEOUT_MS
from account_creation.registration import RegistrationReviewRequired
from account_creation.notification_native import NativeNotificationError, NativeNotificationGuard
from account_creation.ui_diagnostics import diagnose
from account_creation.two_factor_dom import active_elements
from shared.browser_control import bounded_browser_call


FACEBOOK_ORIGINS = ('https://www.facebook.com', 'https://facebook.com',
                    'https://accountscenter.facebook.com')


class NotificationPermissionError(RegistrationReviewRequired):
    """通知权限设置未完成；不得默默忽略后继续网页业务。"""


def _failure_reason(error):
    """只输出预定义原因，不把CDP原始异常中的地址、会话或载荷带给日志。"""
    if isinstance(error, PlaywrightTimeout):
        return '等待超时'
    message = str(error).casefold()
    if any(text in message for text in ('-32601', "wasn't found", 'method not found', 'not supported')):
        return '协议方法不受支持'
    if any(text in message for text in ('failed to find browser context', 'browser context not found',
                                        'cannot find browser context', 'invalid browser context')):
        return '浏览器上下文未找到'
    if any(text in message for text in ('target closed', 'target page, context or browser has been closed',
                                        'session closed', 'no target with given id', 'not attached to an active page')):
        return '页面或控制会话已关闭'
    if any(text in message for text in ('connection closed', 'connection is closed', 'browser has disconnected',
                                        'websocket is not open', 'socket hang up')):
        return '浏览器控制连接已断开'
    if any(text in message for text in ('-32602', 'invalid parameters', 'invalid parameter', 'invalid permission')):
        return '协议参数被拒绝'
    if any(text in message for text in ('not allowed', 'permission denied', 'access denied')):
        return '浏览器拒绝此控制操作'
    if 'timed out' in message or 'timeout' in message:
        return '等待超时'
    return '协议调用失败'


def _confirm_default_context(context, session, info):
    """只有明确证明当前目标属于本连接默认上下文，才可省略该可选CDP参数。"""
    message = '无法确认当前环境对应默认浏览器上下文，未回退授权；请核查保留环境'
    browser = context.browser
    if browser is None or len(browser.contexts) != 1 or browser.contexts[0] is not context:
        raise NotificationPermissionError(message)
    data = bounded_browser_call(session, 'send', 'Target.getBrowserContexts', timeout=5)
    # 其他/隐身上下文存在时不推断其归属；不改变其权限。
    if not isinstance(data, dict) or data.get('browserContextIds') != []:
        raise NotificationPermissionError(message)
    context_id, target_id = info.get('browserContextId'), info.get('targetId')
    if not isinstance(target_id, str) or not target_id:
        raise NotificationPermissionError(message)
    result = bounded_browser_call(session, 'send', 'Target.getTargets', timeout=5)
    targets = result.get('targetInfos') if isinstance(result, dict) else None
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise NotificationPermissionError(message)
    pages = [t for t in targets if t.get('type') == 'page']
    if (sum(t.get('targetId') == target_id for t in pages) != 1
            or any(t.get('browserContextId') != context_id for t in pages)):
        raise NotificationPermissionError(message)
    if 'defaultBrowserContextId' in data:
        if data['defaultBrowserContextId'] != context_id:
            raise NotificationPermissionError(message)
        return
    # 老内核不返回defaultBrowserContextId。创建仅属于本次核对的默认空白页，
    # 回读其上下文与当前环境比较；绝不从缺少字段直接猜默认上下文。
    owned_target = None
    try:
        created = bounded_browser_call(session, 'send', 'Target.createTarget', {'url': 'about:blank'}, timeout=5)
        candidate = created.get('targetId') if isinstance(created, dict) else None
        if (not isinstance(candidate, str) or not candidate
                or any(t.get('targetId') == candidate for t in targets)):
            raise NotificationPermissionError(message)
        owned_target = candidate
        result = bounded_browser_call(session, 'send', 'Target.getTargetInfo', {'targetId': owned_target}, timeout=5)
        target = result.get('targetInfo') if isinstance(result, dict) else None
        if (not isinstance(target, dict) or target.get('targetId') != owned_target
                or target.get('type') != 'page' or target.get('browserContextId') != context_id):
            raise NotificationPermissionError(message)
    finally:
        if owned_target is not None:
            bounded_browser_call(session, 'send', 'Target.closeTarget', {'targetId': owned_target}, timeout=3)


def allow_facebook_notifications(context):
    """调用方持有环境锁，CDP连接后、进入Facebook前调用；每次连接重新应用。"""
    probe = None
    anchor = None
    created = False
    stage = '选择当前环境页面'
    try:
        anchor = next((page for page in context.pages if not page.is_closed()), None)
        if anchor is None:
            stage = '创建临时探测页'
            anchor = bounded_browser_call(context, 'new_page', timeout=5)
            created = True
        # 公共截止时间工具调用内部接口，因此页面参数需与公开同步API一样转为impl对象。
        stage = '连接页面控制会话'
        probe = bounded_browser_call(context, 'new_cdp_session', anchor._impl_obj, timeout=5)
        stage = '读取页面所属上下文'
        result = bounded_browser_call(probe, 'send', 'Target.getTargetInfo', timeout=5)
        info = result.get('targetInfo') if isinstance(result, dict) else None
        if not isinstance(info, dict) or info.get('type') != 'page':
            raise NotificationPermissionError('无法确认当前环境的浏览器上下文，未继续Facebook操作')
        context_id = info.get('browserContextId')
        if not isinstance(context_id, str) or not context_id:
            raise NotificationPermissionError('当前环境浏览器上下文标识无效，未继续Facebook操作')
        stage = '连接浏览器级控制会话'
        session = vars(context).get('_yunyue_notification_permissions_session')
        if session is None:
            if context.browser is None:
                raise NotificationPermissionError('没有可用的Chromium浏览器连接，未继续Facebook操作')
            session = bounded_browser_call(context.browser, 'new_browser_cdp_session', timeout=5)
            # CDP权限覆盖在所属会话断开后会失效。保留浏览器级会话至连接结束，
            # 不绑定IP页或临时空白页的生命周期，也不增加文件/跨进程凭据。
            context._yunyue_notification_permissions_session = session
        verified_default = False
        for index, origin in enumerate(FACEBOOK_ORIGINS):
            stage = {'https://www.facebook.com': '允许Facebook www通知',
                     'https://facebook.com': '允许Facebook根域通知',
                     'https://accountscenter.facebook.com': '允许账号中心通知'}[origin]
            params = {'permission': {'name': 'notifications'}, 'setting': 'granted',
                      'origin': origin, 'browserContextId': context_id}
            if verified_default:
                del params['browserContextId']
            try:
                bounded_browser_call(session, 'send', 'Browser.setPermission', params, timeout=5)
            except PlaywrightError as error:
                # 仅首个授权明确报告上下文不存在时走兼容分支。超时或其他未知失败不重发。
                if index != 0 or _failure_reason(error) != '浏览器上下文未找到':
                    raise
                stage = '核对当前环境的默认上下文归属'
                _confirm_default_context(context, session, info)
                verified_default = True
                params = {k: v for k, v in params.items() if k != 'browserContextId'}
                stage = '允许Facebook www通知（已核实默认上下文）'
                bounded_browser_call(session, 'send', 'Browser.setPermission', params, timeout=5)
    except PlaywrightError as error:
        raise NotificationPermissionError(
            f'自动允许通知失败（阶段：{stage}；原因：{_failure_reason(error)}）；'
            '已保留进度，未继续注册；请使用已有环境ID核查，不要再次创建') from None
    finally:
        if probe is not None:
            try:
                bounded_browser_call(probe, 'detach', timeout=3)
            except PlaywrightError:
                pass
        if created and anchor is not None:
            try:
                bounded_browser_call(anchor, 'close', timeout=3)
            except PlaywrightError:
                pass


NOTIFICATION_COPY = 'To allow or block browser notifications from Facebook, go to your browser settings.'


def _native_guard(context):
    guard = vars(context).get('_yunyue_native_notification_guard')
    if guard is not None:
        return guard
    session = vars(context).get('_yunyue_notification_permissions_session')
    if session is None or context.browser is None or len(context.browser.contexts) != 1:
        raise NativeNotificationError('notification_browser')
    data = bounded_browser_call(session, 'send', 'SystemInfo.getProcessInfo', timeout=5)
    ids = [item.get('id') for item in data.get('processInfo', []) if item.get('type') == 'browser']
    if len(ids) != 1 or type(ids[0]) not in (int, float) or not float(ids[0]).is_integer() or ids[0] <= 0:
        raise NativeNotificationError('notification_browser')
    guard = NativeNotificationGuard(int(ids[0]))
    context._yunyue_native_notification_guard = guard
    return guard


def ensure_facebook_notifications_ready(page, *, timeout_ms=PAGE_READY_TIMEOUT_MS, native=None):
    """原生Allow最多一次；仅关闭准确通知遮罩，全部回读通过后才允许后续业务。"""
    stage = 'notification_native'
    try:
        parsed = urlsplit(page.url)
        origin = f'{parsed.scheme}://{parsed.netloc}'
        if origin not in FACEBOOK_ORIGINS:
            raise NativeNotificationError('notification_native_mismatch')
        guard = native if native is not None else _native_guard(page.context)
        deadline = time.monotonic() + timeout_ms / 1000
        native_sent = False
        close_sent = False
        saw_overlay = False
        while True:
            stage = 'notification_native'
            if f'{urlsplit(page.url).scheme}://{urlsplit(page.url).netloc}' != origin:
                raise NativeNotificationError('notification_native_mismatch')
            prompts = guard.snapshot()
            if prompts and not native_sent:
                native_sent = True
                guard.allow(prompts[0])
                prompts = guard.snapshot()
            stage = 'notification_permission'
            permission = bounded_browser_call(page, 'evaluate',
                                             "() => typeof Notification === 'undefined' ? null : Notification.permission", timeout=5)
            stage = 'notification_overlay'
            mask = active_elements(page.get_by_role('alertdialog', name='Push notifications request', exact=True))
            alerts = active_elements(page.get_by_role('alertdialog'))
            for index in range(alerts.count()):
                label = alerts.nth(index).get_attribute('aria-label') or ''
                if ('notification' in label.casefold() or '通知' in label) and label != 'Push notifications request':
                    raise NativeNotificationError('notification_overlay_mismatch')
            if mask.count() > 1:
                raise NativeNotificationError('notification_overlay_mismatch')
            saw_overlay = saw_overlay or mask.count() > 0
            overlay_unready = False
            if not prompts and permission == 'granted' and mask.count() == 1 and not close_sent:
                close = active_elements(mask.get_by_role('button', name='Close', exact=True))
                copy_count = mask.get_by_text(NOTIFICATION_COPY, exact=True).count()
                close_count = close.count()
                if mask.get_attribute('aria-modal') != 'true' or copy_count > 1 or close_count > 1:
                    raise NativeNotificationError('notification_overlay_mismatch')
                overlay_unready = copy_count != 1 or close_count != 1 or not close.is_enabled()
                if not overlay_unready:
                    close_sent = True
                    close.click(timeout=max(1, min(5000, int((deadline-time.monotonic())*1000))))
            clear = bounded_browser_call(page, 'evaluate', '''() => {
                const visible = e => !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
                const markers = [...document.querySelectorAll('[role="main"],main,[role="dialog"][aria-modal="true"]')]
                    .filter(visible).filter(e=>!e.closest('[aria-hidden="true"],[inert]'));
                if (!markers.length) return false;
                return markers.some(e => {
                    const r=e.getBoundingClientRect();
                    const x=Math.max(0,Math.min(innerWidth-1,r.left+r.width/2));
                    const y=Math.max(0,Math.min(innerHeight-1,r.top+Math.min(r.height/2,100)));
                    const top=document.elementFromPoint(x,y);
                    return top && (e===top || e.contains(top));
                });
            }''', timeout=5)
            if not prompts and permission == 'granted' and mask.count() == 0 and (clear or not saw_overlay):
                prompts = guard.snapshot()
                if not prompts:
                    return 'ready'
            if time.monotonic() >= deadline:
                stage = ('notification_native' if prompts else 'notification_permission'
                         if permission != 'granted' else 'notification_overlay')
                reason = ('notification_native_pending' if prompts else 'notification_not_granted'
                          if permission != 'granted' else 'notification_overlay_mismatch' if overlay_unready
                          else 'notification_overlay_pending')
                raise NativeNotificationError(reason)
            page.wait_for_timeout(min(100, max(1, (deadline-time.monotonic())*1000)))
    except NativeNotificationError as error:
        raise diagnose(NotificationPermissionError('通知请求或遮罩未能确认结束，未继续后续业务'),
                       stage, reason=error.reason) from None
    except Exception as error:
        raise diagnose(NotificationPermissionError('通知处理结果未能确认，保留页面和原进度'),
                       stage, source=error) from None
