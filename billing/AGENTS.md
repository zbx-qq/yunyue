# 绑卡模块

先读取根目录 `AGENTS.md` 和 `docs/architecture.md`。本模块负责账单入口、位置/币种/企业资料、支付方式、卡片填入、Save/Done、默认卡及尾号核对接口和专用队列。

绑卡/换卡推送接口也由本模块负责：接收业务推送、字段校验、专用任务状态、调用绑卡流程及提供业务结果。设置默认卡与绑卡推送接口归同一对话维护，共用鉴权、解密及调度工具由队列对话维护。目前完整绑卡 HTTP 推送服务尚未实现，不能把手动入口或现有尾号核对接口描述成完整绑卡推送服务。

保持敏感字段不进入日志、返回文本、进度或 Git。只用虚构卡数据做测试。保存或确认后的不确定状态停止待核查，不重复提交。不得从邀请实现借用连接函数；使用 `shared.adspower`。接口鉴权与解密使用 `shared.webhook_access`。

尾号队列和审批数据库隔离。审批任务占用检查只读访问 `approval_tasks` 的既有字段；改变这个约定时同步队列模块。该检查并不保证所有独立进程之间互斥。

主要验证：`python -B -m unittest discover -s tests -p 'test_billing_*.py'` 和 `test_module_boundaries.py`。进度记录在 `docs/status/billing.md`。
