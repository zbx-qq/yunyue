# 绑卡、换卡与设置默认卡接口

实现位于 `billing/server.py`，两个 POST 路由共用一个 HTTP 服务、一个顺序消费者。绑卡/换卡由页面自动判断；第三种设置默认卡使用单独路由。此文档中的 ID、环境和卡片全部为虚构示例，不代表可执行任务。

服务已部署。2026-10-12 用户确认了新的任务字段和最终主动回传协议；最新对外任务文档见 `docs/绑卡业务推送接口文档.md`。2026-10-13 已确认统一回传地址 bind_callback、POST JSON 和现有鉴权，成功及失败/待核查均发送；真实网站表现仍待业务联调。本文保留旧兼容接口说明。

## 地址和调用顺序

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | `/api/bind-card` | 绑卡/换卡任务；第一、二种由程序判断 |
| GET | `/api/bind-card/{receipt_id}` | 查询对应绑卡任务 |
| POST | `/api/card-check` | 第三种：按尾号定位已有卡并设置默认 |
| GET | `/api/card-check/{receipt_id}` | 查询对应默认卡任务 |
| GET | `/health` | 检查两个数据库是否可读；也需鉴权 |

POST 先校验和持久化，立即返回 HTTP 202。随后后台消费；调用方用返回的 `result_url` 查询。202、`success: true`、`code: accepted` 都表示接口接收成功，不能当作绑卡或默认卡设置成功。重复提交同一路由、同一个 `request_id` 和同样的规范化业务数据，返回原任务，终态也不会再次执行；同一个 ID 换了业务数据返回 409。两类接口的 ID 分别去重。

用户要求最终主动回传；三种流程均 POST 到 https://business.wewallmedia.com/api/cards/bind_callback，终态回传数据保存在业务库的 billing_result_outbox，成功 code=200；对方响应 code=200 才标记送达。失败、待核查也发送；仅重试回传，不重跑业务。旧 GET 查询保留兼容，但不是用户要求的结果交付方式。结果只包含状态字段，不返回银行卡明文。新任务请使用新的 `request_id`；不要给待核查任务换 ID 自动重试。

## HTTP 与加密

所有请求通过已配置的 HTTPS 域名访问。请求头：

```text
Authorization: Bearer <调用方 TOKEN>
Content-Type: application/json
```

接收服务还校验 Host、来源 IP 和访问白名单，只监听回环地址。公网隧道需要转发真实 `CF-Connecting-IP`；程序不接受其他来源的直接连接。HTTP 请求体最大 1 MiB，必须未压缩。

POST 必须加密整个下面所述的业务信封。算法为 AES-256-GCM，密钥来自外部 `AES密钥.txt`：UTF-8 编码后必须正好 32 字节，不进行 hex/Base64 解码。每个请求使用随机 12 字节 IV，AAD 为空，tag 为 16 字节。

```text
明文 = UTF8(JSON.stringify({request_id, event?, sent_at?, data: 业务数据}))
packed = IV(12) || ciphertext || tag(16)
HTTP JSON = {"data": Base64(packed)}
```

外层只能有 `data` 字符串。这里的外层 `data` 与解密后信封中的 `data` 对象不是同一层。GET 结果为普通 JSON，通过 HTTPS 和 Bearer 保护，没有额外 AES 响应封装。

Python 加密示例（参数由本机安全配置提供，不把密钥和卡片写在源码、终端参数或日志中）：

```python
import base64, json, os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def encrypted_request(envelope: dict, aes_key: bytes) -> dict:
    iv = os.urandom(12)
    plaintext = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
    ciphertext_and_tag = AESGCM(aes_key).encrypt(iv, plaintext, b"")
    return {"data": base64.b64encode(iv + ciphertext_and_tag).decode("ascii")}
```

共同信封结构：

| 字段 | 类型 | 必填 | 规则 |
| --- | --- | --- | --- |
| `request_id` | string | 是 | 1–128 位字母、数字或 `_.:-`；用于去重 |
| `event` | string | 否 | 默认 `message`；1–64 位字母、数字或 `_.:-` |
| `sent_at` | string | 否 | 带时区的 ISO 8601 日期时间 |
| `data` | object | 是 | 以下两种业务结构之一 |

## 绑卡/换卡结构

下面是**加密前**的完整信封，不能直接作为 HTTP 请求体发送：

```json
{
  "request_id": "binding-example-001",
  "event": "bind_card",
  "data": {
    "id": "1",
    "code": "123",
    "bm_code": "456",
    "environment_ids": ["example-environment"],
    "timezone": "GMT +8:00",
    "currency_name": "USD",
    "business_country_code": "US",
    "business_street": "Example street",
    "business_city": "Example city",
    "business_state": "FL",
    "business_zip": "00123",
    "card_no": "4111111111111111",
    "cvv": "000",
    "expired_at": "12/31"
  }
}
```

| 字段 | 类型 | 必填 | 规则 |
| --- | --- | --- | --- |
| `code` | string | 是 | 1–32 位正整数账户 ID；用于 `asset_id` 和 `payment_account_id` |
| `bm_code` | string | 是 | 1–32 位正整数 BM ID；用于 `business_id` |
| `environment_ids` | string[] | 是 | 1–100 个不重复的有效环境 ID，按顺序尝试 |
| `timezone` | string | 是 | GMT/UTC 偏移或页面完整时区名称；偏移相同即可，不限制城市 |
| `card_no` | string | 是 | 12–19 位数字，可带空格、短横线；会规范化 |
| `cvv` | string | 是 | 3 或 4 位数字，必须保留前导零 |
| `expired_at` | string | 是 | `MM/YY`，月份 01–12 |
| `business_street` | string | 是 | 非空单行地址 1 |
| `business_city` | string | 是 | 非空单行城市 |
| `business_state` | string | 是 | 非空单行州/省；`FL` 转换成 `Florida` |
| `business_zip` | string | 是 | 非空单行邮编，保留前导零 |
| `business_country_code` | string | 否 | 兼容原推送；页面操作固定为美国 |
| `currency_name` | string | 否 | 兼容原推送；页面操作固定为美元 |
| `id` | string/integer | 否 | 1–32 位正整数业务任务标识 |

拒绝未知绑卡字段；不要发送模式开关、`name_on_card`、登录备注或 2FA 信息。姓名从当前环境选中的 Facebook 资料读取。国家、货币固定规则只用于第一种地区设置；第二种不会改已有地区/地址。

打开地址由程序拼接：

```text
https://business.facebook.com/latest/billing_hub/accounts/details/?payment_account_id=<code>&asset_id=<code>&business_id=<bm_code>
```

第一种：Get started → 地区/货币/时区 → Next → 企业地址 → Save → Debit or credit card → Next → 填卡 → Save → Done → 进入当前账户 Payment methods，唯一核对卡尾号及有效期。第一种不会额外切换默认卡。

第二种：稳定缺失 Get started → 当前账户 Payment methods → Add payment method → Debit or credit card → Next → 填卡 → Save → Done → 唯一核对卡尾号及有效期 → 设置默认 → 确认 → Done → 核查目标 Default、其他卡默认标记消失。目标卡已是唯一 Default 时跳过重复设置。

Save 和 Done 点击前持久化检查点；Save 后处理及 Done 就绪等待上限各为 120 秒，卡片和最终默认状态核查等待上限也为 120 秒，**不是整个任务总时限**。不重复 Save。仅连接或页面加载失败且尚未开始页面操作时可以尝试下一个环境；开始读取头像或执行后续流程后出现不确定状态则停止待核查。

### 接收响应

```json
{
  "success": true,
  "code": "accepted",
  "message": "已入队；accepted 不表示绑卡成功",
  "receipt_id": "00000000-0000-4000-8000-000000000001",
  "request_id": "binding-example-001",
  "duplicate": false,
  "status": "pending",
  "result_url": "/api/bind-card/00000000-0000-4000-8000-000000000001"
}
```

### 绑卡结果

```json
{
  "success": true,
  "code": "binding_result",
  "receipt_id": "00000000-0000-4000-8000-000000000001",
  "request_id": "binding-example-001",
  "status": "binding_verified",
  "stage": "set_default",
  "result": {
    "status": "binding_verified",
    "flow": "second",
    "card_verified": true,
    "default_confirmed": true
  }
}
```

| `status` | 含义 |
| --- | --- |
| `pending` | 已接收，尚未执行或因审批占用延后 |
| `processing` | 执行中，`result` 为 null |
| `binding_verified` | 第一种卡位核对通过；第二种还包括唯一默认卡核查通过 |
| `needs_review` | 流程、提交或恢复状态不确定，禁止自动重跑 |
| `failed` | 所有候选环境都在开始页面操作前连接/加载失败 |

`stage` 取值：`claimed`、`connecting`、`workflow_started`、`card_save`、`card_done`、`verify_card`、`set_default`。它表示最后持久化的阶段；`card_save` 不代表提交已成功。

固定 `reason`：`environments_unavailable`、`workflow_unconfirmed`、`execution_unconfirmed`、`execution_interrupted`。重启时所有遗留 `processing` 任务转为 `needs_review`，即使没有 Save 记录也不猜测是否已发生页面动作；未开始的 `pending` 任务继续消费。

## 设置默认卡结构（第三种）

同一份绑卡数据也可提交给第三种接口；它会丢弃 CVV、有效期、地址等无关字段。推荐只发送以下最小结构，避免再次传输不需要的卡片信息：

```json
{
  "request_id": "default-example-001",
  "event": "set_default_card",
  "data": {
    "code": "123",
    "bm_code": "456",
    "environment_ids": ["example-environment"],
    "card_last4": "1111"
  }
}
```

`code`、`bm_code`、`environment_ids` 必填。`card_last4` 是四位数字字符串，或提供 `card_no` 提取尾号；至少提供一项，同时提供时必须一致。`id` 可选。第三种只核对尾号，不要求有效期；尾号对应卡位必须唯一，重复尾号停止待核查。

流程：目标账户唯一尾号 → 该卡三个点 → 关联菜单 Set as default → 确认弹窗 Set as default → 成功提示 Done → 目标卡唯一 Default 且其他卡无 Default。每个点击前写入专用队列，结果不确定不重做。沿用原接口规则：目标已是默认卡或无法找到可操作菜单时不会假定本次设置成功，可能转为待核查。

接收响应同绑卡，但 `result_url` 为 `/api/card-check/{receipt_id}`。最终成功查询示例：

```json
{
  "success": true,
  "code": "check_result",
  "receipt_id": "00000000-0000-4000-8000-000000000002",
  "request_id": "default-example-001",
  "status": "default_verified",
  "result": {
    "status": "default_verified",
    "matched": true,
    "matching_card_count": 1,
    "done_clicked": true,
    "success_closed": true,
    "default_confirmed": true,
    "target_is_default": true,
    "default_count": 1,
    "other_default_count": 0
  }
}
```

只把 `default_verified` 作为业务成功。`not_matched` 表示加载核对后未匹配目标卡；`needs_review` 表示结果不确定；`pending`、`processing` 尚未完成。为兼容旧的分步骤调用/数据库，可能查询到历史 `matched`、`menu_opened`、`default_confirmation_ready`、`default_success_ready`、`default_done_closed`，这些都不能当作最终成功。

## 错误结构

```json
{"success": false, "code": "invalid_binding", "message": "绑卡字段缺失、格式无效或包含未知字段"}
```

| HTTP | 常见 code | 含义 |
| --- | --- | --- |
| 400 | `invalid_binding` / `invalid_card_check` | 业务数据无效 |
| 400 | `invalid_encrypted_payload` / `encryption_required` | 密文无效或未加密 |
| 401 | `unauthorized` | Bearer 缺失或错误 |
| 403 | `host_not_allowed` / `ip_not_allowed` / `source_ip_missing` | 来源或 Host 不符合配置 |
| 404 | `not_found` | 查询回执不存在 |
| 409 | `request_id_conflict` | 同 ID 的业务数据冲突 |
| 413 | `http_error` | 请求过大 |
| 415 | `unsupported_media_type` / `unsupported_encoding` | 类型或压缩格式错误 |
| 500 | `internal_error` | 存储或内部处理失败；查询原 ID 后再判断，不盲目重发新 ID |
| 503 | `access_config_error` / `encryption_config_error` | 外部访问配置不可用 |

## 启动、存储与部署前提

新服务默认仅监听 `127.0.0.1:8002`。本仓库手动启动命令（**本文只是命令说明，没有实际运行**）：

```powershell
Set-Location 'C:\Users\Admin\Documents\ChatGPT\云跃'
$env:PYTHONUTF8 = '1'
& '.\.venv-webhook\Scripts\python.exe' -B -m billing.server --port 8002 --config-dir 'C:\BillingAccessConfig'
```

`C:\BillingAccessConfig` 为示例外部目录，包含 `服务配置.json`、`调用密钥.txt`、`AES密钥.txt`、`访问白名单.txt`，格式沿用 README；不能把真实文件放入仓库。不指定 `--config-dir` 时仍使用当前用户桌面外部配置目录。

- 绑卡任务库：仓库根目录 `work/billing_binding/tasks.sqlite3`；待执行载荷 AES-GCM 加密。独立随机密钥由当前 Windows 用户 DPAPI 保护，存储在相邻 `tasks.sqlite3.key.dpapi`，不使用网络 AES 密钥。需用同一 Windows 用户运行；不要删除或单独迁移该密钥文件。终态清除载荷，保留回执、状态和 HMAC 去重指纹。
- 默认卡库：`work/billing_card_check/tasks.sqlite3`，只持久化核对需要的账户、环境、尾号和动作状态，不保存 CVV/有效期。
- 两个库可通过 `--binding-database`、`--check-database` 指定外部位置，不能指向同一个文件或审批库。所有运行数据已被 Git 忽略。
- 一套服务在同一个线程中轮流执行绑卡和默认卡，避免两类推送在本服务内并发控制浏览器；持有两个队列消费者锁，不能与旧默认卡独立消费者同时消费相同数据库。不同数据库的另一个实例不受此锁约束。
- 日志：`logs/billing-service.log`，记录固定状态信息；不记录请求体、解密载荷、卡号、CVV、密钥或浏览器异常原文。
- 原审批库只读占用检查默认指向本仓库 `work/webhook/messages.sqlite3`；可在明确部署时用 `--approval-database '<实际审批库绝对路径>'` 指定现有审批库，两种消费者共用该只读检查。新开发仓库没有审批库时会停止浏览器任务待核查；程序不自动借用旧运行目录的数据库，也不复制该库。
- **部署前必须和队列模块确定跨业务原子环境锁及实际审批库位置**。现有只读检查存在检查与执行间的竞态，不能保证与另一个审批进程互斥；本次未修改公共调度接口或切换原生产服务。
- 公网隧道路由需要明确将上述两类路径和查询路由转发到新端口，并保留审批 `/api/push` 的原路由。不能把接收卡片的请求转发到记录完整 JSON 的原审批应用。

## 可交付结构文件

- `billing/contracts.py`：Python TypedDict 请求与响应结构。
- `docs/billing-api.openapi.json`：OpenAPI 3.1 文档，含加密 HTTP 结构、解密前业务信封和响应 Schema，可导入接口工具；`x-decrypted-request-schema` 指向加密前结构。

客户端只需明确选择 `bind-card` 或 `card-check`，发送新业务数据并保留回执。页面细节、第一/二种判断、姓名获取和最终核查由服务负责。
