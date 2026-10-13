# 绑卡模块

先读取根目录 `AGENTS.md` 和 `docs/architecture.md`。本模块负责账单入口、位置/币种/企业资料、支付方式、卡片填入、Save/Done、默认卡及尾号核对接口和专用队列。

绑卡/换卡推送接口也由本模块负责：接收业务推送、字段校验、专用任务状态、调用绑卡流程及提供业务结果。设置默认卡与绑卡推送接口归同一对话维护，共用鉴权、解密及调度工具由队列对话维护。当前统一 HTTP 服务是 `billing.server`，请求与响应结构见 `docs/billing-api.md` 和 OpenAPI 文档；已由队列对话完成部署及公网连通检查，运行方式见 `docs/deployment.md`；真实绑卡/默认卡结果仍须业务联调验证。

保持敏感字段不进入日志、返回文本、进度或 Git。只用虚构卡数据做测试。保存或确认后的不确定状态停止待核查，不重复提交。不得从邀请实现借用连接函数；使用 `shared.adspower`。接口鉴权与解密使用 `shared.webhook_access`。

尾号队列和审批数据库隔离。审批任务占用检查只读访问 `approval_tasks` 的既有字段；改变这个约定时同步队列模块。该检查并不保证所有独立进程之间互斥。

主要验证：`python -B -m unittest discover -s tests -p 'test_billing_*.py'` 和 `test_module_boundaries.py`。进度记录在 `docs/status/billing.md`。

## 2026-10-12 用户确认的推送协议

用户明确授权队列对话执行本次协议适配。任务仍放在解密信封的 `data`，保留 `request_id`；`type`、`account_id`、`account_demand_id`、`card_id`、`account_card_id` 原值原类型保存用于最终回传，不改变页面动作。`account_card_id` 可缺失或为空；`business_street2` 忽略。绑卡 `timezone` 缺失、null、空字符串或全空白时立即报错，不入队。默认卡使用 `last4`，支持脱敏 `card_no`，兼容原 `card_last4`。

最终结果主动回传成功为数字 `code: 200`，失败使用非 200 数字并在 `msg` 写固定原因。对方尚未提供回传 URL；终态与回传载荷在同一数据库事务保存至 `billing_result_outbox`，状态 `awaiting_endpoint`，不猜测地址、不发送、不因等待回传重新执行业务。最新任务协议文档为 `docs/绑卡业务推送接口文档.md`，仓库版本不得包含实际密钥。

## 2026-10-13 主动回传接通

用户明确授权队列对话实现及部署三种绑卡流程统一回传：POST JSON 到 `https://business.wewallmedia.com/api/cards/bind_callback`，现有 `X-Access-Key` 和可选 `Authorization`；成功、失败、待核查全部发送。接收方 HTTP 成功响应 JSON code=200 才确认送达。`billing.callback_delivery` 从两库 outbox 发送，持久租约、幂等标识和退避重试只作用于回传，不重跑浏览器业务。外部配置由 `--callback-config` 提供，启动器从部署 settings 的 billing_callback_config 传入。此前“URL 未提供”描述为历史状态。
