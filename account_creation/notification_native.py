"""当前CDP浏览器进程的原生通知请求；不按桌面坐标或当前焦点操作。"""
import re
import sys


class NativeNotificationError(RuntimeError):
    """固定原因码，禁止把窗口标题或底层UIA异常写入日志。"""
    def __init__(self, reason):
        self.reason = reason
        super().__init__('原生通知请求未能确认')


REQUEST = re.compile(r'^(www\.facebook\.com|facebook\.com|accountscenter\.facebook\.com) wants to: Show notifications$')
REQUEST_CONTAINER = re.compile(r'^(www\.facebook\.com|facebook\.com|accountscenter\.facebook\.com) wants to:?$')


def _identity(node):
    value = node.element_info.runtime_id
    if not isinstance(value, (list, tuple)) or not value or any(type(item) is not int for item in value):
        raise NativeNotificationError('notification_native_unavailable')
    return tuple(value)


class NativeNotificationGuard:
    def __init__(self, process_id, *, desktop=None):
        if type(process_id) is not int or process_id <= 0:
            raise NativeNotificationError('notification_browser')
        if desktop is None:
            if sys.platform != 'win32':
                raise NativeNotificationError('notification_native_unavailable')
            try:
                from pywinauto import Desktop
                desktop = Desktop(backend='uia')
            except Exception:
                raise NativeNotificationError('notification_native_unavailable') from None
        self.pid, self.desktop = process_id, desktop

    def snapshot(self):
        """只返回已核实的原生请求；网页Document里的仿造内容不能成为候选。"""
        try:
            windows = self.desktop.windows(process=self.pid, class_name='Chrome_WidgetWin_1', visible_only=True)
            if not windows:
                raise NativeNotificationError('notification_native_unavailable')
            prompts = {}
            for window in windows:
                window_identity = _identity(window)
                if window.element_info.process_id != self.pid:
                    raise NativeNotificationError('notification_browser')
                for node in window.descendants():
                    name = node.element_info.name or ''
                    if ' wants to' not in name or not node.is_visible():
                        continue
                    ancestor = node
                    native = False
                    for _ in range(50):
                        if ancestor.element_info.control_type == 'Document':
                            break
                        if _identity(ancestor) == window_identity:
                            native = True
                            break
                        ancestor = ancestor.parent()
                        if ancestor is None:
                            break
                    if not native:
                        continue
                    children = node.descendants()
                    notification_text = any(child.element_info.name == 'Show notifications' for child in children)
                    valid_request = bool(REQUEST.fullmatch(name) or REQUEST_CONTAINER.fullmatch(name) and notification_text)
                    if not valid_request or node.element_info.process_id != self.pid:
                        raise NativeNotificationError('notification_native_mismatch')
                    buttons = node.descendants(control_type='Button')
                    allow = [b for b in buttons if b.element_info.name == 'Allow' and b.is_visible()]
                    block = [b for b in buttons if b.element_info.name == 'Block' and b.is_visible()]
                    if len(allow) != 1 or len(block) != 1 or not allow[0].is_enabled() or not block[0].is_enabled():
                        raise NativeNotificationError('notification_native_mismatch')
                    # 原生外层Pane和内层Alert可能重复暴露同一请求，以Allow控件去重。
                    _identity(node)
                    key = _identity(allow[0])
                    prompts[key] = (node, allow[0])
            if len(prompts) > 1:
                raise NativeNotificationError('notification_native_mismatch')
            return list(prompts.values())
        except NativeNotificationError:
            raise
        except Exception:
            raise NativeNotificationError('notification_native_unavailable') from None

    def allow(self, prompt):
        try:
            current = self.snapshot()
            if len(current) != 1 or _identity(current[0][0]) != _identity(prompt[0]):
                raise NativeNotificationError('notification_native_mismatch')
            # InvokePattern不抢焦点、不发全局鼠标输入；调用后只核查，不重复发起。
            current[0][1].invoke()
        except NativeNotificationError:
            raise
        except Exception:
            raise NativeNotificationError('notification_native_action') from None
