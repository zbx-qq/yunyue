"""在当前环境上下文中仅允许Facebook通知，不改变其他权限或页面代码。"""
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from account_creation.registration import RegistrationReviewRequired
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
