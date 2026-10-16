# 本机服务与推送测试

部署日期：2026-10-12。域名：`https://wewallautomate.com`。

## 未提交审批的人工检查失败回传（2026-10-16）

按用户要求，登录/验证页面等原因造成最终审批前 ReviewRequired 的任务，保存为 failed/result_status=2，并由既有邀请 approve 回传发送 status=2、remark=需人工检查。本地原 remark 与诊断路径保留，既有 execution_state 中的 manual_check_required 标识让重启和回传重试仍使用固定外发备注。无数据库字段迁移，不执行第二遍浏览器业务。已进入 confirming 的结果不明任务仍保留待核查，不能推断失败或重复提交。

本次只部署 task_queue/store.py，消费者在事务确认无执行中任务时切换；接收、监控、正式隧道不重启，心跳修复保留。本次历史补回传仅为用户示例同类的 5 条无法进入 Needs review 任务，另外 4 条不同原因的历史待核查先保留，后续按用户范围指示处理；操作前一致性备份在新机 work/deployment/backups。新机 Git 基线加生产单文件补丁的维护约定不变。

## 监护心跳文件占用修复（2026-10-16）

生产监护脚本写心跳时先生成同目录临时完整 JSON，再原子替换 invitation-heartbeat.json；最多尝试 3 次、间隔 150ms。文件被占用时保留上次完整心跳，记录固定阶段与异常类型，继续后续监护周期；记录日志失败同样不会导致退出。临时文件在结束时清理。长时间写入失败仍会由现有页面显示心跳过期，不伪造正常时间。

本次部署仅替换新机 tools/start_invitation.ps1（原文件已备份至 work/deployment/backups），重启现有监护计划任务。接收、消费者（含实际工作进程）、正式隧道和监控的 PID 及启动时间全部保持不变，连续心跳与五项健康检查通过；未重跑任务或修改数据库。本机生产保持暂停。新机仓库仍为原 424bbf9 基线加这份单文件生产补丁，没有同步其他尚未部署的项目代码；以后整体升级应核对已部署补丁，避免覆盖该修复。

Windows 实际文件锁回归及相关监控/启动器共 20 项测试通过，覆盖文件持续/短时占用、日志同时占用、旧心跳完整性和恢复写入。

## 邀请结果回传确认（2026-10-15）

按用户约定，POST 到现有邀请 approve 接口后，仅 HTTP 200 表示结果已送达，不检查或解密响应正文；其他状态和网络异常继续重试该结果，不重跑邀请。请求认证和 multipart 的 id/status/remark 不变。已有 pending 结果由消费者继续正常重试，在收到 HTTP 200 后自动更新为 reported；不会直接批量改库。此规则只适用于邀请回传。

## 服务器本机监控页面（2026-10-13）

2026-10-14 接收时间更新：邀请任务列表和详情新增“接收时间”，按 request_id 只读关联 messages.received_at，显示在“更新时间”之前；不会使用任务 created_at 或随重试变化的 updated_at 代替。一个推送内的多个任务共享该推送接收时间，历史导入任务没有推送记录时显示“无接收记录”。分页查询批量关联本页 request_id，避免逐条查询，保留筛选与计数语义。

本次 22 项监控、启动器和模块边界测试及桌面/手机浏览器验证通过；覆盖批量推送、历史导入、分页只读和回传重试不改变接收时间。上线核对 114 条任务的接收时间均与原消息一致，其中 10 条历史导入无对应接收记录。仅重启监控进程，其他生产服务 PID 保持不变。新服务器浏览器按 Ctrl+F5 加载新版页面。

2026-10-14 展示更新：用户要求邀请任务表新增“目标邮箱”和“执行原因”。页面从既有任务 payload 提取 temp_email，成功显示“成功”；失败/待核查显示经过敏感信息处理的实际原因，多环境的不同原因保留。未匹配请求显示“未找到与该邮箱匹配的 Removed-user 待审核请求”，不据此断言对方邮箱填写错误。历史邮箱缺失显示“—”，原因缺失明确标注历史记录未保存。原始 payload/remark 字段不直接返回，数据库结构和任务状态不改变。新机刷新页面即可看到；列表邮箱和原因可换行完整展示，详情也包含这两项。

本次 20 项监控、启动器及模块边界测试通过；桌面/手机浏览器验证了新列、筛选分页、详情和推送记录切换，并验证不把邮箱中的 HTML 当成页面代码执行。新机真实数据核对通过；只重启监控进程，接收、消费者和隧道 PID 保持不变。本节此前“不显示邮箱”的范围已按本次用户要求扩展为显示目标邮箱及脱敏执行原因，访问仍仅限服务器本机。

在新服务器浏览器打开 **http://127.0.0.1:8765/**，或双击桌面“云跃邀请监控”快捷方式。地址只在新服务器本机有效，监控页面不经过正式域名。

页面每 5 秒刷新：监护心跳、邀请接口健康、隧道 readiness、消费者进程及 AdsPower API；显示最近 120 次健康检查、任务数量、业务状态和回传状态。健康探测在后台持续运行，关闭页面后仍继续；历史检查暂存内存，监控进程重启后重新积累。后台监护每轮写 invitation-heartbeat.json，30 秒未更新视为异常；消费者显示的是进程运行状态，不代表任务执行成功或浏览器没有卡住。页面提示异常，不发送外部通知，也不因为探测失败自动打断正在执行的业务。

数据库使用 SQLite mode=ro、query_only=ON，只读查看 approval_tasks 的状态/时间/标识、目标邮箱、执行原因，以及 messages 的状态元数据，支持任务状态、回传状态筛选、精确 ID 搜索及分页。无修改、删除、重跑或任意 SQL 入口；不返回原始 payload/remark 字段、执行上下文、浏览器环境或密钥。

外部 invitation-settings.json 的 monitor_enabled=true，`tools/start_invitation.ps1 -Watch` 监护 `task_queue.monitor`，端口仅监听 127.0.0.1:8765。服务拒绝非本机、非本机 Host、跨站 Origin 和隧道转发头；不开放公网或局域网访问。日志位于项目 work/deployment/monitor-stdout.log 与 monitor-stderr.log。

验证：监控、Windows 启动器及相关部署/模块边界共 25 项离线测试通过；桌面和手机视口验证了分页、筛选、详情和推送记录切换，没有 JavaScript 错误或页面横向溢出。部署后的五项服务检查均正常，数据库可读，后台探测时间持续更新，跨站与转发请求被拒绝；上线时任务 90 条、消息 96 条，数字随真实推送变化。邀请接收、消费者及隧道 PID 未变化，本机生产仍保持暂停。

## 当前生产：邀请域名直连新服务器（2026-10-13）

用户要求邀请完全不依赖本机，并暂停本机全部任务。当前链路为：**对方 → https://wewallautomate.com/api/push → 新服务器正式 Cloudflare 隧道 → 新机 127.0.0.1:80 邀请接收服务 → C:\Yunyue\data\messages.sqlite3 → 邀请消费者/AdsPower**。新服务器地址为 `192.168.10.201`，项目目录 `C:\Yunyue\app`。本机关闭或断网不影响这条推送链路。

正式隧道已迁到新机，沿用原隧道凭据、域名和云端 ingress 配置；调用密钥、AES 协议及邀请业务实现未修改。Cloudflare 官方说明同一隧道的多个连接器会共同接收流量，因此本机原连接器已停止，只保留新服务器连接器：[Cloudflare 连接器与副本说明](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/tunnel-useful-terms/)。

新机外部 invitation-settings.json 增加 `webhook_port=80`、`tunnel_enabled=true`、`tunnel_executable`、`tunnel_token_file`。cloudflared 位于 `C:\Yunyue\tunnel\cloudflared.exe`，令牌文件位于 `%LOCALAPPDATA%\Yunyue\deployment\named-tunnel-token.txt`，权限限制为当前用户、SYSTEM 和管理员，不进入 Git。`tools/start_invitation.ps1 -Watch` 同时监护接收服务、消费者及正式隧道；计划任务 `Yunyue Invitation` 登录后自动启动，当前 Running。服务器需保持用户已登录且 AdsPower 运行。

本机外部 settings.json 的 `services_enabled=false`；`tools/start_services.ps1` 直接提示已暂停，不再启动任何生产服务。网关、绑卡消费者及回传线程、SSH 转发、本机邀请消费者、正式隧道和后台监护均已停止。原数据库与配置保留，变更前 settings/runtime 备份在忽略目录 `work/deployment/backups/local-paused-direct-tunnel-20261013/`。本机 80、8002、18080 端口均已关闭，未发现残留项目服务进程。

绑卡没有迁到新机，`/api/bind-card` 与 `/api/card-check` 当前返回 404，不能继续向这两个地址推送业务任务。后续恢复绑卡需明确新的部署及路由方案；不要仅启用本机旧隧道，避免公网流量又回到本机。

验证：启动器及部署相关 17 项离线测试通过，覆盖真实 Windows PowerShell 5.1 的中文配置路径、端口 80、消费者/隧道启动、默认配置兼容及本机全停配置。新机隧道 ready=200；本机所有服务停止后，公网邀请健康及加密 connectivity_test 仍为 200，重复请求沿用原 receipt_id，未创建浏览器业务任务。该检查消息确认写入新库：当前 94 条消息、88 条任务，历史状态仍为成功 50、失败 34、待核查 4。74 条历史回传仍 pending，继续原重试机制，未宣称送达。此次切换未停止新机邀请消费者。

以下为迁移阶段及原本机部署历史，当前运行状态以上述直连方案为准。

## 迁移阶段：邀请经本机转发（2026-10-13，已替换）

邀请服务已部署到 Windows 主机 `192.168.10.201`，项目 `C:\Yunyue\app`，数据库 `C:\Yunyue\data\messages.sqlite3`。已迁移 92 条历史消息和 88 条任务（成功 50、失败 34、待核查 4），文件哈希与 SQLite 完整性校验通过，未重新入队历史任务。公网连通性检查后新库共 93 条消息，仍为 88 条任务；旧库保持 92 条消息、88 条任务。

公网 `/api/push` 地址与调用密钥、AES 加密协议保持现有配置。原机器保留正式 Cloudflare 隧道和公网网关，网关以 `--approval-upstream http://127.0.0.1:18080` 将邀请请求透传到 SSH 转发端口，再到新服务器 `127.0.0.1:8000`；绑卡路由继续本机处理。邀请服务不可用时返回 503，调用方必须使用原 request_id 重试，不回退到旧库。

原机器外部 settings.json 增加 `approval_worker_enabled=false`、`approval_upstream`、`invitation_ssh`（可执行文件、私钥/known_hosts 路径、destination、local_port、remote_port）。`tools/start_services.ps1` 监护 SSH 转发、网关和原绑卡服务。切换时需停止已在运行的旧邀请消费者；禁用配置只阻止以后启动。

新机器使用 `tools/start_invitation.ps1 -Watch`，只启动接收服务和邀请消费者。外部 `%LOCALAPPDATA%\Yunyue\deployment\invitation-settings.json` 指定 database、config_directory、consumer_enabled。接收器新增可选 `--db-file`，不提供时仍沿用旧默认路径。回传认证在新机器重新通过当前用户 DPAPI 加密，不能直接复制旧机器的 report.dpapi。浏览器动作及邀请结果回传协议未修改。

新机器使用用户登录触发的交互式计划任务；AdsPower 须在该用户桌面会话中登录并运行。用户已确认邀请与原机器绑卡各用各的浏览器环境；本地环境锁不能用于跨机器共享环境。完整 SQLite 数据库用一致性备份迁移，保留消息、去重和任务状态；旧库保留作为迁移前备份，不再消费。

该方案仍依赖原机器的域名入口及隧道，原机器关闭会影响两个业务的推送入口。它将邀请的接收、数据库和浏览器执行迁到新机器，没有迁移域名入口。

切换时原邀请消费者已停止，绑卡消费者和 Cloudflare 隧道 PID 保持不变。新机计划任务 `Yunyue Invitation` 为 Running；邀请消费者和 AdsPower 均处于已登录用户的同一桌面会话。两端监护自动重启退出的服务，计划任务在该用户登录时启动。

完整离线回归 604 项通过（179.378 秒），新增透传与原部署集成共 13 项通过；PowerShell 启动器显式按 UTF-8 读取配置，避免 Windows PowerShell 5.1 将中文路径误读。公网邀请/绑卡健康检查均 200，加密 connectivity_test 无业务任务且重复请求沿用 receipt_id；记录仅进入新服务器数据库。没有以真实浏览器任务验证部署。迁移时已有 74 条邀请结果处于 pending 回传状态，已保留并由新消费者继续原有回传重试；部署完成不表示这些历史回传已送达。

以下各节中的原审批数据库路径及消费者记录属于此前本机部署历史；邀请当前运行位置以本节为准。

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
