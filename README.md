# 云跃 / yunyue

Python 项目：通过 AdsPower 与 Playwright 处理 Facebook 业务审批、账单绑卡以及银行卡尾号核对。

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
.\.venv-webhook\Scripts\python.exe webhook_server.py
# 启动审批消费者，会执行真实审批并回传结果
.\.venv-webhook\Scripts\python.exe automation.py
# Cloudflare 的本机 80 端口启动脚本，已从 work/ 移至 tools/
.\.venv-webhook\Scripts\python.exe tools/cloudflare_origin.py
# 独立尾号核对服务，会执行设置默认卡的流程
.\.venv-webhook\Scripts\python.exe billing_card_check_server.py
```

绑卡与尾号核对手动入口为 `run_bank_card_test.py`、`run_bank_card_check.py`，也可使用对应 PowerShell 启动脚本。仓库中的环境 ID 为 `example-environment`，账户和卡片字段留空，不能直接连接实际账户。运行前通过参数或仅在本机配置真实账户及环境，不要将真实卡号、CVV、有效期提交到 Git。

测试卡可由 `修改测试卡信息.ps1` 隐藏输入并使用 Windows 当前用户 DPAPI 存于 `%LOCALAPPDATA%/WeWallBillingTest/card_data.dpapi`。手动入口仅在 `TEST_PUSH` 中完全移除 `card_no`、`cvv`、`expired_at` 三项时读取该加密存储，三项留空会停止运行。

## 离线测试

```powershell
.\.venv-webhook\Scripts\python.exe -B -m unittest discover -s tests
```

测试使用模拟接口、本地 HTML 页面及虚构卡片数据；不连接生产 AdsPower 环境。请勿将测试命令与实际业务入口混用。

## 上传范围

仓库包含源码、离线测试、启动脚本及说明。日志、任务数据库及其 WAL/SHM、备份、页面截图、运行诊断、虚拟环境、IDE 配置、本机密钥和加密卡文件均不上传；`.gitignore` 已排除这些内容。

原 Webhook 接收服务会记录解密后的推送数据，因此运行后的 `logs/`、`work/` 必须继续保留在 Git 外。尾号核对接口细节见 `尾号核对接口说明.txt`。
