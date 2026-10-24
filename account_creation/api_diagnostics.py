"""只允许固定阶段、原因和数值状态码进入终端/批量索引。"""
import json
from dataclasses import dataclass, replace


STAGES = {
    'api_gate': 'API统一限速', 'remark_read': '读取原备注',
    'remark_recheck': '写入前再次核对备注', 'remark_write': '写入备注',
    'remark_verify': '写后回读确认', 'remark_restore': '续跑只读确认备注',
    'browser_active': '查询环境开关状态', 'browser_stop': '关闭原环境',
    'browser_connect': '连接浏览器控制通道',
    'browser_start_gate': '窗口启动间隔排队',
    'browser_start': '打开原浏览器环境',
    'recovery_restore': '恢复原页面与断点',
    'completion_window': 'Done后调整窗口尺寸',  # 仅兼容旧索引诊断；当前流程已移除后置缩放。
    'totp_stage': '识别2FA当前弹窗', 'totp_success': '核查2FA成功页',
    'cover_file': '读取背景图及原检查点', 'cover_entry': '查找背景图入口',
    'cover_upload': '选择背景图文件', 'cover_preview': '核查背景图预览',
    'cover_save_ready': '核查背景图保存按钮', 'cover_save_wait': '等待背景图保存结束',
    'cover_before_refresh': '刷新前核查背景图', 'cover_refresh': '刷新背景图主页',
    'cover_refresh_wait': '刷新后核查背景图编辑栏',
    'cover_verify': '刷新后核对背景图', 'cover_checkpoint': '保存背景图检查点',
    'cover_scroll': '保持背景图主页顶部',
    'workflow': '账号创建流程', 'remember_locate': '识别记住密码提示',
    'remember_identity': '记住密码前核对当前账号', 'remember_accept': '点击记住密码OK',
    'remember_dismiss': '等待记住密码提示消失',
    'settings_url': '等待设置页地址', 'settings_layout': '核查设置页布局',
    'settings_menu': '打开设置菜单', 'settings_identity': '设置页核对当前账号',
    'home_back': '退出账号中心返回设置页', 'home_entry': '核查并点击Home入口',
    'home_url': '等待返回首页地址', 'home_main': '核查首页主区域',
    'home_avatar': '核查首页头像按钮', 'home_identity': '首页菜单核对当前账号',
    'profile_entry': '注册后进入本人主页', 'profile_identity': '核查本人主页身份',
    'notification_native': '处理当前浏览器原生通知请求',
    'notification_permission': '回读Facebook通知权限',
    'notification_overlay': '关闭并核查通知授权遮罩',
    'page_created_toast': '关闭并核查Step1主页创建成功提示条',
    'page_submit': 'Create Page提交与结果核查',
}
CAUSES = {
    'page_submit_prepare': '主页表单准备未通过，尚未调用提交',
    'page_submit_observer': '提交结果监视初始化或启用失败，尚未调用点击',
    'page_submit_precheck': '提交前复核未通过，尚未调用点击',
    'page_submit_checkpoint': '提交尝试检查点保存未确认，尚未调用点击',
    'page_submit_recheck': '点击前最终复核未通过，尚未调用点击',
    'page_submit_click_unobserved': '点击调用失败，本页未观察到点击事件，未确认请求送达',
    'page_submit_click_uncertain': '点击调用异常或观测丢失，送达结果不明',
    'page_submit_no_transition': '点击调用已返回，但等待后仍未确认Step 1或明确拒绝',
    'page_submit_platform_error': '观察到平台主页创建错误，未确认创建成功',
    'page_submit_unconfirmed': '原提交结果仍未确认，缺少足够的历史点击证据',
    'page_submit_result_mismatch': '已看到后续步骤，但原任务创建成功证据复核未通过',
    'page_submit_result_save': '创建结果页面证据通过，但结果状态保存未确认',
    'page_submit_screenshot': 'Step1未确认且截图保存失败，保留失败不回填完成',
    'unconfirmed': '操作未确认', 'rate_limited': '接口明确限流',
    'authentication': '接口认证被拒绝', 'http_error': 'HTTP状态异常',
    'timeout': '请求超时', 'connection': '连接失败', 'transport': '请求传输失败',
    'invalid_json': '响应无法解析为JSON', 'invalid_response': '响应结构无效',
    'api_rejected': '接口返回失败码', 'not_unique': '指定环境或备注字段未唯一匹配',
    'invalid_input': '参数无效', 'too_long': '备注超过长度限制',
    'remark_changed': '写入前备注已变化，未覆盖',
    'content_mismatch': '回读内容与完整预期摘要不同，未重发写入',
    'key_missing': '备注末段没有可核对的密钥', 'key_mismatch': '备注密钥摘要不匹配',
    'separator_missing': '已有密钥缺少末尾分隔符，保留只读核查，不重写',
    'checkpoint_missing': '缺少核查摘要',
    'gate_timeout': '等待其他进程释放API限速槽超时，未发请求',
    'gate_state': 'API限速记录无法可靠读写，未发请求',
    'gate_clock': '系统时间与限速记录冲突，未发请求',
    'start_cooldown_state': '启动后的冷却记录未确认，保留环境且不重发启动',
    'cdp_connect_timeout': '浏览器控制连接建立超时，未执行业务',
    'cdp_initialize_timeout': 'WebSocket已连接，但现有标签页初始化超时，未执行业务',
    'cdp_connection_failed': '浏览器控制连接失败，未执行业务',
    'context_missing': '浏览器没有可用上下文，未执行业务',
    'window_size': '窗口未能确认达到853×925，未点击返回入口',
    'modal_not_unique': '活动模态窗口不唯一或不是模态窗口，未点击',
    'phase_not_ready': '活动步骤尚未唯一就绪，未重复提交',
    'account_not_ready': '当前步骤账号标识尚未唯一就绪，未点击',
    'account_mismatch': '当前步骤账号或平台与本任务不符，未点击',
    'success_copy': '成功页完整说明尚未确认，未点击Done',
    'prior_controls': '成功页仍有活动验证码或密码控件，未点击Done',
    'done_not_ready': '成功页Done尚未唯一可用，未点击',
    'stage_timeout': '限时等待仍未确认后续步骤，未重复提交',
    'page_changed': '页面地址或控制读取未确认，未点击',
    'cover_page_changed': '已离开原个人主页，未确认背景图结果',
    'cover_control_timeout': '背景图页面控件读取或等待超时',
    'cover_control_error': '背景图页面控制读取失败',
    'cover_data_error': '背景图文件或核查数据无法读取',
    'cover_unconfirmed': '背景图当前步骤未确认，保留原记录',
    'cover_save_visible': 'Save changes仍未消失，保存结果未确认',
    'cover_save_not_ready': 'Save changes未能唯一可用，未开始保存',
    'cover_main_missing': '未找到背景图所在的main区域',
    'cover_main_ambiguous': '背景图所在的main区域不唯一',
    'cover_image_missing': '未找到可核查的背景图节点',
    'cover_image_hidden': '明确背景图节点存在，但当前不可见',
    'cover_image_loading': '背景图尚未加载或无法解码',
    'cover_image_geometry': '背景图可视宽度不足400px、高度不足100px或宽高比不在1.7至8之间',
    'cover_image_viewport': '背景图可视覆盖不足80%或顶部未进入窗口上方65%范围',
    'cover_image_ambiguous': '存在多个背景图候选，无法唯一确认',
    'cover_image_unchanged': '预览图仍是上传前的图片来源',
    'cover_capture_invalid': '背景图截图尺寸或图像数据无法提取特征',
    'cover_capture_timeout': '截取背景图可视区域超时',
    'cover_capture_failed': '截取背景图可视区域失败',
    'cover_signature_invalid': '原背景图核查特征缺失或损坏',
    'cover_signature_mismatch': '当前背景图特征与保存前预览不匹配',
    'cover_source_mismatch': '背景图预览与本环境分配的原图不匹配',
    'cover_page_rejected': '页面明确提示背景图上传或保存失败',
    'cover_checkpoint_write': '背景图检查点写入未确认，不重复保存',
    'cover_scroll_failed': '图片处理期间无法确认主页保持在顶部',
    'ui_timeout': '页面控件或导航等待超时，不能据此确定网络故障',
    'ui_mismatch': '页面控件数量、状态或预期内容核对未通过',
    'ui_control': '浏览器页面控制调用失败',
    'ui_obscured': '提示存在但仍被标记隐藏或遮挡，未跳过或强行点击',
    'ui_structure': '提示的说明文字或局部按钮结构不匹配',
    'ui_duplicate': '存在多个活动提示或入口，无法唯一确认',
    'ui_unconfirmed': '当前步骤结果未能确认，保留原进度',
    'settings_main': '等待结束后设置主区域仍不唯一',
    'settings_sidebar': '等待结束后设置侧栏或命名主区域仍不唯一',
    'settings_title': '等待结束后设置标题仍未唯一出现',
    'settings_search': '等待结束后设置搜索框仍未唯一出现',
    'settings_center': '等待结束后账号中心入口仍不唯一或目标地址不符',
    'notification_browser': '无法唯一核实当前环境的浏览器进程',
    'notification_native_unavailable': '无法可靠检查当前浏览器的原生通知请求',
    'notification_native_mismatch': '原生请求的域名、权限类型或按钮未能唯一核对',
    'notification_native_action': '原生Allow调用结果未确认，未重复调用',
    'notification_native_pending': '已处理Allow但原生通知请求仍未消失',
    'notification_not_granted': '等待结束后Facebook通知权限仍未确认为允许',
    'notification_overlay_mismatch': '通知遮罩名称、说明或关闭入口未能唯一核对',
    'notification_overlay_pending': '通知遮罩或页面隐藏标记仍未解除',
}


@dataclass(frozen=True)
class ApiDiagnostic:
    stage: str
    reason: str
    http_status: int | None = None
    api_code: int | None = None

    def __post_init__(self):
        if (self.stage not in STAGES or self.reason not in CAUSES
                or self.http_status is not None and (type(self.http_status) is not int or not 100 <= self.http_status <= 599)
                or self.api_code is not None and (type(self.api_code) is not int or abs(self.api_code) > 10**9)):
            raise ValueError('API诊断字段无效')

    def describe(self):
        result = f'阶段：{STAGES[self.stage]}；原因：{CAUSES[self.reason]}'
        if self.http_status is not None:
            result += f'；HTTP={self.http_status}'
        if self.api_code is not None:
            result += f'；API code={self.api_code}'
        return result

    def encode(self):
        return json.dumps(vars(self), sort_keys=True, separators=(',', ':'))

    @classmethod
    def decode(cls, value):
        if not isinstance(value, str) or len(value) > 512:
            raise ValueError('API诊断记录无效')
        def unique(pairs):
            data = {}
            for key, item in pairs:
                if key in data:
                    raise ValueError('API诊断字段重复')
                data[key] = item
            return data
        data = json.loads(value, object_pairs_hook=unique)
        if not isinstance(data, dict) or set(data) != {'stage', 'reason', 'http_status', 'api_code'}:
            raise ValueError('API诊断记录字段无效')
        return cls(**data)


class ApiDiagnosticError(RuntimeError):
    def __init__(self, message=None, *, diagnostic=None):
        self.diagnostic = diagnostic or ApiDiagnostic('remark_read', 'unconfirmed')
        if not isinstance(self.diagnostic, ApiDiagnostic):
            raise ValueError('API诊断类型无效')
        super().__init__(message if message is not None else self.diagnostic.describe())


def error_diagnostic(exc):
    diagnostic = getattr(exc, 'diagnostic', None)
    # 不保存str(exc)、API原始msg或第三方异常文本。
    return diagnostic.encode() if isinstance(diagnostic, ApiDiagnostic) else ''


def at_stage(stage, operation):
    try:
        return operation()
    except ApiDiagnosticError as exc:
        raise type(exc)(diagnostic=replace(exc.diagnostic, stage=stage)) from None


def attach_diagnostic(exc, stage, reason):
    exc.diagnostic = ApiDiagnostic(stage, reason)
    return exc
