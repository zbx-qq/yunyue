# 邀请模块

先读取根目录 `AGENTS.md` 和 `docs/architecture.md`。本模块负责审批页面、目标请求筛选、2FA、结果核查与 `worker.py` 执行适配器。

保持 `execute_task(task, before_confirm, on_outcome)` 的调用约定及运行预算传递。最终确认前调用检查点；确认后有歧义时停止待核查，不能因为重试机制重复审批。成功结果应在页面清理之前持久化。

公共异常从 `shared.errors` 导入，AdsPower 和控制通道从 `shared` 导入，不导入队列存储或绑卡实现。不要在这里实现回传或 SQL 状态更新。

主要验证：`test_facebook_approval.py`、`test_automation_worker.py`、`test_totp_support.py` 和 `test_module_boundaries.py`。进度记录在 `docs/status/invitation.md`。
