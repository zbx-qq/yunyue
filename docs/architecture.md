# 队列、邀请、绑卡拆分说明

拆分使用一个 Git 仓库、三个业务包和一个公共包，保留原有业务步骤及审批数据库格式。后续绑卡开发新增 `billing.server` 和独立加密绑卡队列；原手动入口及尾号队列仍保留，没有迁移生产数据。

生产部署更新（2026-10-13）：邀请接收和消费者已迁到独立 Windows 主机，完整审批库位于 `C:\Yunyue\data\messages.sqlite3`。原机器网关通过本机 SSH 转发连接新邀请接收服务；绑卡继续本机运行。原审批库保留历史，不再接收或消费；两台机器使用不同浏览器环境，环境锁只在各机器内有效。下文默认开发路径及早期部署描述以 `docs/deployment.md` 最新章节为准。

## 接口归属

| 接口或能力 | 负责对话 | 当前状态 |
| --- | --- | --- |
| 现有审批推送 `/api/push`、审批队列和结果回传 | 队列 | 已有实现 |
| 邀请筛选、审批与 2FA 浏览器动作 | 邀请 | 由审批消费者调用 |
| 绑卡/换卡 HTTP 推送、字段规则和业务结果 | 绑卡 | `/api/bind-card` 已实现并部署，真实业务待联调 |
| 尾号核对及设置默认卡 `/api/card-check`、核对结果查询 | 绑卡 | 已有独立接口和专用队列 |
| 共用鉴权解密、连接、控制通道及调度工具 | 队列维护，两个业务模块调用 | 位于 `shared/` 等公共实现 |

绑卡推送和默认卡接口归同一个对话负责完整链路，不因接口接收 HTTP 推送而划入审批接收服务。业务路由、字段校验、执行及结果属于绑卡模块；公共工具变更由队列对话集成。`billing.server` 复用原默认卡 HTTP 应用与公共鉴权解密，增加绑卡路由；同一消费者顺序执行两类任务。当前由 `task_queue.gateway` 装配公网路径分流，保留原审批协议和数据结构，运行说明见 `docs/deployment.md`。

## 依赖关系

```text
task_queue.webhook → task_queue.store
task_queue.worker  → task_queue.store + task_queue.reporting + invitation.worker
invitation.worker → invitation.approval → invitation.totp
billing.manual    → billing.binding + 账单步骤模块
billing.card_check_server → billing.card_check_queue + billing.card_check
billing.server → billing.binding_queue + billing.executor + billing.card_check_server
三个业务包 → shared
shared 不依赖业务包；invitation 和 billing 不相互导入
```

`task_queue.worker` 是程序装配层：把队列回调接到邀请执行器。队列存储本身通过执行和回传回调工作。邀请模块调用 `before_confirm()` 保存提交前检查点，以 `on_outcome(status, remark)` 交付结果。`ReviewRequired`、`RetryableTaskError` 和运行预算上下文共用同一份公共定义。

## 文件归属

| 原文件 | 当前实现 |
| --- | --- |
| `approval_queue.py` | `task_queue/store.py` |
| `webhook_server.py` | `task_queue/webhook.py`，共用鉴权在 `shared/webhook_access.py` |
| `automation.py` | CLI 在 `task_queue/worker.py`；执行器在 `invitation/worker.py`；回传在 `task_queue/reporting.py`；连接、页面、日志在 `shared/` |
| `facebook_approval.py` / `totp_support.py` | `invitation/approval.py` / `invitation/totp.py` |
| `browser_control.py` | `shared/browser_control.py` |
| `bank_card_binding_test.py` | `billing/binding.py` |
| `run_bank_card_test.py` / `run_bank_card_check.py` | `billing/manual.py` / `billing/manual_check.py` |
| `billing_*.py` | `billing/` 中去掉 `billing_` 前缀的同名模块 |

根目录这些旧文件是兼容转发入口。普通 import 指向当前实现模块，使旧调用方和测试 patch 仍然操作同一模块对象。`automation.py` 另外汇集旧执行/回传/CLI API；新代码应直接导入所属包，不依赖这个兼容汇集。

## 数据与配置路径

`shared.paths.PROJECT_ROOT` 固定为仓库根目录。迁移源码到包后，数据不会落到包的子目录：

- 审批数据库：`work/webhook/messages.sqlite3`。
- 尾号核对数据库：`work/billing_card_check/tasks.sqlite3`。
- 绑卡数据库：`work/billing_binding/tasks.sqlite3`；待执行载荷由 AES-GCM 加密，本机存储密钥由当前 Windows 用户 DPAPI 保护，终态清除载荷。
- 日志：`logs/automation.log`、`logs/bank-card-test.log` 及尾号服务日志。
- 审批诊断：`work/approval_diagnostics/`；2FA 截图：`work/approval_screenshots/`。截图从旧的桌面绝对路径改为仓库忽略目录。
- Webhook 密钥和配置：默认当前用户桌面的 `Webhook接口配置`，支持 `--config-dir`；不随源码上传。
- DPAPI 卡数据：原有 `%LOCALAPPDATA%/WeWallBillingTest/card_data.dpapi` 外部位置，未迁移。

绑卡的 `manual.ensure_environment_available` 和 `card_check_server.guard_environment` 继续只读查询审批库中的 `approval_tasks(payload, status)`。它们不会直接导入队列代码，但仍共享这份数据库约定。此次部署显式指定原审批数据库路径，未复制到新空库；普通开发默认路径和真实运行配置应区分，见 `docs/deployment.md`。

## 并发与运行边界

审批仍为单消费者；尾号核对保留原有专用队列。绑卡统一服务持有绑卡及尾号两个消费者锁，在一个线程中轮流执行两类任务；不能与旧尾号消费者共用数据库同时运行。自动消费者现通过 `shared.environment_lock` 对环境进行跨进程互斥；等待环境不消耗审批连接重试预算。手动脚本没有接入该公共锁时仍不能与自动业务并行操作同一环境。

拆分开发目录是 `C:\Users\Admin\Documents\ChatGPT\云跃`；旧运行目录 `C:\Users\Admin\PycharmProjects\test` 保持原样。当前运行日志和数据库没有复制过来。后续用户已授权部署，旧接收/审批消费者已切换为新进程，配置与数据库备份在 Git 外，审批数据继续使用旧路径。实际部署以 `docs/deployment.md` 为准。

## 验证与上下文恢复

使用 README 中离线测试命令。`test_module_boundaries.py` 检查依赖方向、数据路径、公共对象身份和兼容入口；原业务测试继续覆盖浏览器步骤、队列恢复和接口行为。

每个对话独立维护 `docs/status/` 对应文件。上下文压缩或换新对话后，读取仓库约定、架构及模块状态，再核对 Git 和代码。不要依靠聊天历史记住真实卡数据或密钥。
