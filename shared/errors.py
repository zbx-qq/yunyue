"""跨业务共用的停止与重试信号。"""

class ReviewRequired(RuntimeError):
    """页面、账号验证或审批结果需要人工确认，不能自动重复提交。"""

class RetryableTaskError(RuntimeError):
    """最终审批提交前的暂时连接/加载故障，可以延后重试。"""

class TaskDeferred(RetryableTaskError):
    """环境资源暂时被占用；等待不消耗浏览器连接故障的重试预算。"""

class TaskValidationError(ValueError):
    pass
