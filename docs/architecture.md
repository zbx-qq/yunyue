# 队列、邀请、绑卡拆分说明

本次拆分使用一个 Git 仓库、三个业务包和一个公共包。保留原有业务步骤、任务状态与数据库格式；三个对话按目录接手。本次没有新增三套独立消息队列，也没有把手动绑卡改成自动队列。

## 接口归属

| 接口或能力 | 负责对话 | 当前状态 |
| --- | --- | --- |
| 现有审批推送 `/api/push`、审批队列和结果回传 | 队列 | 已有实现 |
| 邀请筛选、审批与 2FA 浏览器动作 | 邀请 | 由审批消费者调用 |
| 绑卡/换卡 HTTP 推送、字段规则和业务结果 | 绑卡 | 完整服务尚未实现，已有手动流程 |
| 尾号核对及设置默认卡 `/api/card-check`、核对结果查询 | 绑卡 | 已有独立接口和专用队列 |
| 共用鉴权解密、连接、控制通道及调度工具 | 队列维护，两个业务模块调用 | 位于 `shared/` 等公共实现 |

绑卡推送和默认卡接口归同一个对话负责完整链路，不因接口接收 HTTP 推送而划入审批接收服务。业务路由、字段校验、执行及结果属于绑卡模块；公共工具变更由队列对话集成。这里确定职责，不新增服务、路由或数据库，也不改变当前运行行为。

## 依赖关系

```text
task_queue.webhook → task_queue.store
task_queue.worker  → task_queue.store + task_queue.reporting + invitation.worker
invitation.worker → invitation.approval → invitation.totp
billing.manual    → billing.binding + 账单步骤模块
billing.card_check_server → billing.card_check_queue + billing.card_check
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
- 日志：`logs/automation.log`、`logs/bank-card-test.log` 及尾号服务日志。
- 审批诊断：`work/approval_diagnostics/`；2FA 截图：`work/approval_screenshots/`。截图从旧的桌面绝对路径改为仓库忽略目录。
- Webhook 密钥和配置：默认当前用户桌面的 `Webhook接口配置`，支持 `--config-dir`；不随源码上传。
- DPAPI 卡数据：原有 `%LOCALAPPDATA%/WeWallBillingTest/card_data.dpapi` 外部位置，未迁移。

绑卡的 `manual.ensure_environment_available` 和 `card_check_server.guard_environment` 继续只读查询审批库中的 `approval_tasks(payload, status)`。它们不会直接导入队列代码，但仍共享这份数据库约定。只有明确部署时才选择实际审批数据库；新开发目录不自动连接旧项目数据库。

## 并发与运行边界

审批仍为单消费者；尾号核对保留原有专用队列。没有新增跨业务统一锁。即使分成三个包或三个 Git worktree，也不能对同一个 AdsPower 环境同时进行审批和绑卡。

拆分开发目录是 `C:\Users\Admin\Documents\ChatGPT\云跃`；旧运行目录 `C:\Users\Admin\PycharmProjects\test` 保持原样。当前运行日志和数据库没有复制过来。上线前须另行决定服务停止/切换、外部配置、备份和数据库路径，本次上传不表示已经部署。

## 验证与上下文恢复

使用 README 中离线测试命令。`test_module_boundaries.py` 检查依赖方向、数据路径、公共对象身份和兼容入口；原业务测试继续覆盖浏览器步骤、队列恢复和接口行为。

每个对话独立维护 `docs/status/` 对应文件。上下文压缩或换新对话后，读取仓库约定、架构及模块状态，再核对 Git 和代码。不要依靠聊天历史记住真实卡数据或密钥。
