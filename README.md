# 云跃 / yunyue

Python 项目：通过 AdsPower 与 Playwright 处理 Facebook 业务审批、账单绑卡以及银行卡尾号核对。

## 三个模块

| 对话 | 实现目录 | 职责 |
| --- | --- | --- |
| 队列 | `task_queue/` | 现有审批推送、审批队列和回传、公共调度与集成 |
| 邀请 | `invitation/` | 请求筛选、审批、2FA 和审批结果核查 |
| 绑卡 | `billing/` | 绑卡业务推送接口、账单、绑卡、默认卡和尾号核对服务 |

绑卡推送和设置默认卡的业务接口统一由绑卡对话负责。队列对话维护公共鉴权、解密和调度工具。当前已实现 `billing.server` 统一接收与顺序消费，手动入口和原尾号/默认卡服务保留；已完成服务部署及公网连通验证，实际业务由后续推送联调确认，见 [部署说明](docs/deployment.md)。

连接、鉴权、运行上下文与控制通道共用 `shared/`。根目录原脚本保留兼容入口。完整依赖和文件映射见 [架构说明](docs/architecture.md)，协作约定见 [AGENTS.md](AGENTS.md)。

新增独立 [账号创建模块](account_creation/README.md)，目前实现 AdsPower 环境创建 API、独立代理网络检测、Playwright 邮箱登录、动态邀请入口打开、注册资料填写/单次提交和离线测试；提交结果待人工核查，后续接资料完善及 2FA 创建。真实流程由用户手动运行，网络检测不触发创建，未接入现有邀请消费者或生产部署。

本机新开发仓库为 `C:\Users\Admin\Documents\ChatGPT\云跃`。旧运行目录的源码保留原样。当前后台服务已从新目录启动，审批数据库沿用旧位置，部署前已备份；没有迁移到空库。

## 安装

在 Windows PowerShell 中运行：

```powershell
python -m venv .venv-webhook
.\.venv-webhook\Scripts\python.exe -m pip install -r requirements-webhook.txt
.\.venv-webhook\Scripts\python.exe -m playwright install chromium
```

## 配置

- `X_ACCESS_KEY`：审批结果回传接口密钥，必须通过进程环境变量提供，仓库没有默认密钥。
- `ACCESS_TOKEN`：可选的回传接口 Authorization 值，按服务约定提供完整值。
- `ADSPOWER_API_KEY`：可选的 AdsPower API 密钥。
- `PENDING_APPROVAL_URL`：仅供 `main.py` 的早期待审批接口示例使用。

`.env.example` 仅说明变量名称，程序不会自动加载 `.env`。请在 PowerShell 中设置进程环境变量或使用外部启动配置，避免将真实密钥写入代码及命令历史。

钉钉群异常通知使用独立只读程序，覆盖账号创建、邀请审批和绑卡队列；机器人创建、外部配置、历史基线和启动说明见 [钉钉通知说明](docs/dingtalk-notifications.md)。2026-10-20 已在本机及审批服务器启用通知监听，未恢复本机业务消费者，未设置通知开机自启。

接收服务默认从当前用户桌面的 `Webhook接口配置` 目录读取 `服务配置.json`、`调用密钥.txt`、`AES密钥.txt`、`访问白名单.txt`；可通过 `--config-dir` 指定另一目录。这些真实配置不在仓库中。

`服务配置.json` 示例（示意域名，不能直接作为实际部署配置）：

```json
{
  "tunnel_provider": "cloudflare",
  "public_base_url": "https://webhook.example.com",
  "ip_whitelist_enabled": true,
  "approval_queue_enabled": true
}
```

调用密钥须为至少 32 位 ASCII 非空白字符；AES 密钥须为 32 字节。白名单按行配置允许的 IP 或 CIDR，空白名单拒绝所有来源。实际公网域名、认证信息及隧道路由需在部署环境配置。

## 入口

```powershell
# 接收审批推送，默认仅监听 127.0.0.1:8000
.\.venv-webhook\Scripts\python.exe -m task_queue.webhook
# 启动审批消费者，会执行真实审批并回传结果
.\.venv-webhook\Scripts\python.exe -m task_queue.worker
# Cloudflare 的本机 80 端口启动脚本，已从 work/ 移至 tools/
.\.venv-webhook\Scripts\python.exe tools/cloudflare_origin.py
# 独立尾号核对服务，会执行设置默认卡的流程
.\.venv-webhook\Scripts\python.exe -m billing.card_check_server
```

绑卡与尾号核对手动入口为 `run_bank_card_test.py`、`run_bank_card_check.py`，也可使用对应 PowerShell 启动脚本。仓库中的环境 ID 为 `example-environment`，账户和卡片字段留空，不能直接连接实际账户。运行前通过参数或仅在本机配置真实账户及环境，不要将真实卡号、CVV、有效期提交到 Git。

测试卡可由 `修改测试卡信息.ps1` 隐藏输入并使用 Windows 当前用户 DPAPI 存于 `%LOCALAPPDATA%/WeWallBillingTest/card_data.dpapi`。手动入口仅在 `TEST_PUSH` 中完全移除 `card_no`、`cvv`、`expired_at` 三项时读取该加密存储，三项留空会停止运行。

## 离线测试

新增绑卡/换卡及默认卡统一服务入口：`python -B -m billing.server`。接口、加密信封、请求/响应结构和部署前提见 [绑卡接口文档](docs/billing-api.md)；可导入的结构见 [OpenAPI 3.1](docs/billing-api.openapi.json)，Python 类型见 `billing/contracts.py`。服务已部署并接入跨业务环境锁，审批消费者和绑定服务共用已明确的审批库路径，见 [部署说明](docs/deployment.md)。

```powershell
.\.venv-webhook\Scripts\python.exe -B -m unittest discover -s tests
```

测试使用模拟接口、本地 HTML 页面及虚构卡片数据；不连接生产 AdsPower 环境。请勿将测试命令与实际业务入口混用。

拆分验证记录（2026-10-12）：使用本仓库独立虚拟环境运行全部 **534 项测试，全部通过**。含原有 529 项业务测试及新增 5 项模块依赖、兼容入口、路径与公共对象回归。此结果来自离线测试，未连接真实账户或部署服务。

后续绑卡推送开发验证（2026-10-12）：完整离线套件 **566 项通过**，包括新增 32 项加密队列、HTTP、结构化执行器、本地页面核查和提交前检查点测试。未部署公网服务、连接真实账户或写生产任务。

当前发布验证：任务字段适配和部署集成后的完整离线套件 **586 项通过**，记录见 `docs/status/queue.md`。最新对外任务结构见 [绑卡业务推送文档](docs/绑卡业务推送接口文档.md)，仓库内密钥均为占位符。

## 对话交接

给另外两个对话分别发送 [邀请交接文件](docs/handoffs/邀请对话交接.md) 和 [绑卡交接文件](docs/handoffs/绑卡对话交接.md)。每个对话读取根目录约定、架构及所属状态文件，核对当前 Git 后接手。

每次完成工作更新 `docs/status/queue.md`、`invitation.md` 或 `billing.md` 中对应文件。上下文压缩或新对话以这些文件和代码恢复进度。

现有三个对话共用开发目录，提交上传须串行进行；如果需要同时提交，使用独立 worktree 和分支。同一 AdsPower 环境不能同时执行审批和绑卡。

## 上传范围

仓库包含源码、离线测试、启动脚本及说明。日志、任务数据库及其 WAL/SHM、备份、页面截图、运行诊断、虚拟环境、IDE 配置、本机密钥和加密卡文件均不上传；`.gitignore` 已排除这些内容。

原 Webhook 接收服务会记录解密后的推送数据，因此运行后的 `logs/`、`work/` 必须继续保留在 Git 外。尾号核对接口细节见 `尾号核对接口说明.txt`。
