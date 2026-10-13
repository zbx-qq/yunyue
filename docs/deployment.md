# 本机服务与推送测试

部署日期：2026-10-12。域名：`https://wewallautomate.com`。

## 2026-10-12 最新任务字段适配

绑卡和默认卡任务仍由对方向本服务推送，保留加密信封及 request_id。新关联字段原值原类型保留；绑卡 timezone 空或缺失立即拒绝入队，account_card_id 不要求非空，business_street2 忽略。默认卡支持 last4 和脱敏卡号。最新任务协议见 `docs/绑卡业务推送接口文档.md`。

最终结果按用户要求准备主动回传：成功数字 code=200，失败非 200 且 msg 说明原因。终态与回传载荷在业务库同一事务写入 billing_result_outbox；2026-10-13 已确认结果接收 URL 为 https://business.wewallmedia.com/api/cards/bind_callback，成功、失败和待核查结果均 POST JSON；对方成功响应 code=200 才确认送达，否则只重试回传。下文旧 GET 路径仅记录既有兼容能力，不能作为用户要求的结果交付方式。

此次修改已完成 586 项完整离线回归。确认业务队列为空并备份后更新了绑卡服务与网关；审批消费者及正式隧道继续原进程。公网新校验已验证，无真实业务任务产生。

## 对外地址

| 业务 | 方法 | 地址 |
| --- | --- | --- |
| 邀请审批推送 | POST | `https://wewallautomate.com/api/push` |
| 绑卡/换卡推送 | POST | `https://wewallautomate.com/api/bind-card` |
| 绑卡结果 | GET | `https://wewallautomate.com/api/bind-card/{receipt_id}` |
| 尾号定位并设为默认卡 | POST | `https://wewallautomate.com/api/card-check` |
| 默认卡结果 | GET | `https://wewallautomate.com/api/card-check/{receipt_id}` |
| 审批接收健康检查 | GET | `https://wewallautomate.com/health` |
| 绑卡服务健康检查 | GET | `https://wewallautomate.com/billing/health` |

使用现有 Bearer 调用密钥与 AES-256-GCM 配置，未生成或替换调用方密钥。配置在当前用户桌面的 `Webhook接口配置`；不要把其中值写入代码、聊天、Git 或命令行。绑卡/默认卡字段和加密信封详见 `docs/billing-api.md` 与 OpenAPI 文档。

绑卡/默认卡 POST 返回 202 表示已经保存入队；最终业务结果主动回传至 bind_callback；既有查询路径仅保留兼容。重复的同路由、同 request_id、同业务数据不会再次执行。新测试使用独立 request_id，不能给待核查任务换 ID 自动重跑。

## 路由与后台进程

保留现有 Cloudflare 正式隧道和整个域名到 `127.0.0.1:80` 的映射。在本机入口由 `task_queue.gateway` 按路径分流，保留 Host、认证头、来源 IP 和完整请求体：

- `/api/bind-card` 及其结果路径、`/api/card-check` 及其结果路径交给绑卡应用。
- `/billing/health` 在绑卡应用中映射为 `/health`。
- 原审批路径仍交给审批应用，绑卡请求不会经过审批完整 JSON 日志钩子。

网关仅负责 HTTP 路由；业务字段、解密鉴权和返回结构保留在各模块。绑卡独立服务监听 `127.0.0.1:8002`，由一个后台消费者顺序处理绑卡和默认卡任务。网关的绑卡应用实例只接收和查询，不启动第二个消费者。

来源参考：[Cloudflare 官方 ingress 规则说明](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/configuration-file/)；本次没有更换隧道令牌、DNS 或云端账号配置。

## 数据与环境互斥

审批沿用 `C:\Users\Admin\PycharmProjects\test\work\webhook\messages.sqlite3`，没有复制到新的空库。已先执行 SQLite 一致性备份，备份位于新项目忽略的 `work/deployment/backups/`。旧项目源码保持原样，旧接收/消费者进程已停止，新的消费者用同一审批库恢复状态；原待核查任务未重新入队。

绑卡数据库位于新仓库 `work/billing_binding/tasks.sqlite3`，默认卡数据库在 `work/billing_card_check/tasks.sqlite3`。真实载荷按绑卡模块既有加密存储处理。

`shared.environment_lock` 提供 Windows 进程间环境锁：审批消费者执行任务时持有候选环境的锁；绑卡/默认卡执行器对当前环境持锁。文件名仅为环境标识哈希，操作系统在进程退出后释放锁。两个消费者不能同时操作同一环境。等待资源不消耗审批的连接故障重试预算，确认后有歧义仍转待核查。

跨业务环境锁以此次新服务的自动消费者为边界。不要另行启动旧消费者或对同一环境并行运行不经过这个锁的手动脚本。

## 启动和维护

开发及服务代码目录：`C:\Users\Admin\Documents\ChatGPT\云跃`。运行使用该目录独立 `.venv-webhook`。

- 外部部署配置：`%LOCALAPPDATA%/Yunyue/deployment/settings.json`。
- 回传认证：同目录 `report.dpapi`，由当前 Windows 用户 DPAPI 保护，审批消费者由 `tools/deployed_worker.py` 解密，绑卡回传线程按需解密用于 HTTP 认证；不写入源码或启动参数。
- 服务启动器：`tools/start_services.ps1`；`-Watch` 为后台监护模式，进程退出后重启，并受互斥锁保护。
- 当前用户启动文件夹已设置 `Yunyue Services.lnk`，登录 Windows 后自动启动监护。DPAPI 配置属于当前用户，其他账号不能直接接管。
- 原桌面 `启动Cloudflare正式隧道.ps1` 已转发到新启动器，原脚本先备份到忽略目录。
- 运行 PID 和后台输出：`work/deployment/runtime.json` 及该目录服务日志。业务日志在根目录 `logs/`。

手动检查/启动（如后台监护已经存在，会直接提示已受监护）：

```powershell
Set-Location 'C:\Users\Admin\Documents\ChatGPT\云跃'
& '.\tools\start_services.ps1'
```

服务从内存中运行已加载的代码，修改代码后须安排对应进程重启才能上线。重启前核对当前业务任务，不能在 Save/Done 或最终审批过程中随意停止进程。

## 已完成验证

- 完整离线套件 573 项通过，包括新增分流与跨进程锁测试。
- 最终环境等待预算调整后，审批队列 26 项、部署集成 8 项、模块边界 5 项再次通过，共 39 项。
- 本机与公网健康检查 200；新业务接口无认证返回 401。
- 公网用真实配置加密、但业务字段为空的请求返回预期 400，证明路由、鉴权与解密已接通；随机 receipt 查询返回 404。
- 原审批接口的加密 connectivity_test 返回 200、task_count=0。
- 以上检查未产生绑卡或默认卡任务，未执行真实浏览器业务。实际任务和页面表现由后续联调验证。

## 2026-10-13 绑卡主动回传

- 配置文件在 `%LOCALAPPDATA%/Yunyue/deployment/billing_callback.json`，部署 settings 的 `billing_callback_config` 指向此文件；包含固定 URL、POST、report_dpapi 鉴权、response_success_codes=[200]、send_failures=true，不保存明文密钥。
- `billing.server --callback-config` 启动独立回传线程，轮询绑卡与默认卡两库的 `billing_result_outbox`。网关不启动回传线程。
- 终态回传的状态依次为 awaiting_endpoint / sending / delivered；失败为 retry。attempts、next_attempt_at、locked_until、claim_token、last_error、delivered_at 用于发送恢复。原始业务字段和任务终态不修改。
- 每次发送以 receipt_id 作为 Idempotency-Key；租约过期可恢复，旧租约不能覆盖新发送状态。网络中断后可能重复送达，接收方应按该标识去重。
- 仅回传固定 JSON 字段与固定原因，不记录认证值、载荷、第三方响应体或异常原文；没有修改邀请流程或回传。
- 已在业务队列为空并备份后部署；认证健康检查本机、公网均为 200。完整离线回归 599 项通过，HTTP 状态记录调整后 13 项回传测试再次通过。上线时积存的 6 条结果收到接收方 HTTP 500，保留 retry 自动重试，尚未确认送达。
