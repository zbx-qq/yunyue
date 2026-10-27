# 队列、邀请、绑卡拆分说明

2026-10-26账号三队列更新：原三机个人流程完成即尝试广告ID并关闭，主页和漏采ID独立排队；中央新增环境互斥、来源证明、实际产量限速及统一操作页，不改shared/邀请/绑卡接口。原三机和.201新版已安装但业务暂停，.13用户暂缓部署，Google主页结果接口待发布。当前合同见docs/account-pipeline.md。

2026-10-23三机账号部署更新：每机同时/每批最多3条，三机总上限9条；本机、192.168.10.78、192.168.10.19通过.78的独立HTTPS调度和SQLite归属库协作，每机整批结束后10秒、业务/关闭15秒追加3次及15秒开窗错峰保持。新任务统一Shifter美国SOCKS5独立sid/ttl1800，旧环境保留原机器/代理/断点。H5控制、日志、步骤、重试和只读截图见`docs/account-cluster.md`。部署只启基础服务，生产暂停且未设范围；下文旧四窗口说明为历史记录。

2026-10-23最新账号调度：每批/同时执行上限4，整批全部结束后仍等10秒；业务及关闭失败重试等待15秒、最多追加3次。原15秒开窗错峰、锁、环境和断点、Google网络读请求5/10/20秒重试均保持。生产Service、指定行手动入口复用batch常量；覆盖下文早期每批3条/业务20秒描述。修改不代表恢复生产，本次未启动任务。

2026-10-22 Create Page重试更正：仅本包显式批量重试上下文允许submit=attempting在未进入Step1/未明确拒绝且原任务表单复核通过时重新点击，每轮一次、首次加三次；实际点击调用与提交后失败均满足预算后才截图结束。原20秒间隔、环境锁、其他关键步骤保护、三条一批/十秒和补回填均不变。未改shared/Google协议或生产服务；覆盖后文Create Page只读续跑的早期说明。

拆分使用一个 Git 仓库、三个业务包和一个公共包，保留原有业务步骤及审批数据库格式。后续绑卡开发新增 `billing.server` 和独立加密绑卡队列；原手动入口及尾号队列仍保留，没有迁移生产数据。

生产部署更新（2026-10-13）：邀请接收、消费者和正式域名隧道均已迁到独立 Windows 主机，完整审批库位于 `C:\Yunyue\data\messages.sqlite3`。公网请求直接进入新机本地 80 端口，不经过原机器。本机网关、绑卡、SSH 转发、消费者和隧道全部暂停并禁用自动启动；原库保留历史。下文默认开发路径及早期部署描述以 `docs/deployment.md` 最新直连章节为准。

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

2026-10-14 新增独立 `account_creation/` 包，负责邮箱邀请注册前的 AdsPower 新建环境及后续账号创建流程。当前实现 `profiles.py` 的 V1 创建 API、独立代理网络检测、`webmail.py` 的手动邮箱登录、`mail_invitation.py` 的动态选信和入口打开，以及2026-10-15新增的 `registration.py` 注册资料填写/单次Submit及固定生日/提交检查点、`profile_home.py` 提交后经头像菜单核对姓名并进入本人主页。检测不触发创建；实际执行共用公共环境锁，已有环境模式不创建，只有显式 --create-and-login 创建新环境，--submit-profile 才提交注册并继续主页导航。主页未确认时保留提交状态待人工核查，所有非 prepared 状态均禁止重复提交；尚无消费者。不导入现有业务包，不改变邀请/绑卡任务及生产启动配置。进度和参数约定见 `docs/status/account_creation.md` 与 `account_creation/README.md`。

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

账号创建的头像分配独立位于 Git 忽略的 `work/account_creation/avatars.sqlite3`，由 `account_creation/avatar_files.py` 使用 SQLite 事务按数字文件名顺序分配，持久化环境/目录摘要、图片摘要、重传次数、视觉特征及保存状态，失败保留分配；version 1 原库事务升级至 version 2。`avatar_upload.py` 串联上传与保存，`avatar_save.py` 负责单次 Save、Cancel 和刷新后的核查，`avatar_verification.py` 仅在内存处理元素截图并提取非 AI 图像特征。常规缩略图无法确认时，`avatar_photo.py` 才经本人菜单的 See profile picture 动态入口核对大图内容，匹配后返回原主页；失败保留页面和 saving 检查点，不重复保存。最多首次加两次同图重传；Save 含糊时只核查，不自动重复保存。已接在 --submit-profile 末尾，另有只针对已有环境的独立手动入口，不重复注册。不接入消费者，也不修改公共模块接口。

`shared.paths.PROJECT_ROOT` 固定为仓库根目录。迁移源码到包后，数据不会落到包的子目录：

账号创建封面由 `cover_files.py` 复用本模块文件分配工具但独立保存在 `work/account_creation/covers.sqlite3`，与头像互不消耗。`cover_upload.py` 在头像 saved 后处理 Add cover photo、Upload photo、单次 Save changes 及刷新核查；另有只处理已有环境背景图的独立手动入口。完整流程预检查/分配两类图片，保存状态含糊只核查，不重新注册或保存；不使用隐藏/禁用的 Cancel。未修改 shared 接口或生产消费者。

完整账号创建流程在封面 saved 后由 `settings_navigation.py` 经 Your profile → Settings & privacy → Settings 进入设置页，核对 Facebook /settings 地址和 main 内设置标题，返回可选 settings_status。`security_navigation.py` 随后经 Accounts Center → Password and security → Two-factor authentication，支持账号中心当前页/新标签页，校验独立域名及密码与安全路径，返回 two_factor_status=clicked。继续在用户提供的 Two factor 模态弹窗内按配置姓名及可见 Facebook 标识选唯一账号行，返回 two_factor_account_status=clicked。再在唯一密码确认模态窗口按 Password 标签填写原注册密码并单次 Continue，返回 password_confirmation_status=clicked。随后核对 Authentication app 原生单选项 twoFactorMethod/TOTP，已选中不重复点击，未选中才选择，确认状态后单次 Continue，返回 authentication_method_status=clicked。所有点击各自保护，含糊不自动重试；独立图片入口保持原行为，没有公共接口或生产消费者变更。

`totp_setup.py` 在方法 Continue 后只读核对 Instructions for setup 弹窗及当前姓名/Facebook 标识，按 Copy key 相邻文本行读取并校验唯一 Base32 密钥，返回 totp_key_status=read 与默认展示隐藏的 TotpSetupKey 内存对象。完整流程随后按用户明确要求，由 `profile_remark.py` 在同一环境锁内按精确环境 ID 查询原备注、补分隔符并追加密钥及结尾 |，只更新 user_id/remark；写前比较、写后完整回读，确认后 remark_status=verified。用户明确授权持久化到该 AdsPower 备注，CLI 不打印内容，不新增本机凭据文件/日志。写入含糊只回读不重发，失败保留页面和此前检查点，不重复业务操作。

用户最新授权备注核对后由 `totp_code.py` 再核对账号及同一密钥，单次点击 Enter code，在正确账号验证码模态窗口按标签核对输入框，用本模块标准库RFC6238 SHA-1/30秒生成六位码；临近过期等待下一轮。填入一次并回读核对、确认仍在验证码页面及同一有效期后返回 totp_code_status=filled，底层填写函数至此返回。完整流程随后调用独立 click_totp_code_next：要求本页填写成功周期标记，重新核对账号、输入值/有效性与同窗口唯一启用Next，等待后核对仍在原周期且至少3秒余量；单次点击后返回末尾可选totp_next_status=clicked，底层Next函数至此返回。点击前独立标记防超时重发，点击等待不跨有效期余量；过期不重填。完整流程在Next成功后由totp_done.py核对同页成功标记、唯一可见模态弹窗中Two-factor authentication is on标题、当前姓名/Facebook及验证器说明，确认无前序输入/按钮，再单次点击唯一启用Done并返回末尾可选totp_done_status=clicked。Done点击前独立防重标记，含糊不重发，底层Done函数至此返回并设置同页成功标记。完整流程随后由return_home.py单次点击Back to Facebook Settings，核对Facebook设置地址/main/标题，再核对并单次点击目标为根路径的Home链接；以根路径、唯一main及Your profile/Home控件确认首页后返回实际页面及末尾可选facebook_home_status=opened并停止。账号中心窗口若自行关闭，只接回进入前保留的原设置页，不主动关闭或扫描其他标签页。点击前各自标记防重发；不继续操作或宣称2FA最终启用结果。页面单次标记保护超时/结果含糊时不重复操作；验证码只在内存中，不返回/输出/持久化。没有新增共享TOTP接口、其他业务依赖或生产变更，真实页面/备注更新与系统时间仍待用户手动联调。

- 审批数据库：`work/webhook/messages.sqlite3`。
- 尾号核对数据库：`work/billing_card_check/tasks.sqlite3`。
- 绑卡数据库：`work/billing_binding/tasks.sqlite3`；待执行载荷由 AES-GCM 加密，本机存储密钥由当前 Windows 用户 DPAPI 保护，终态清除载荷。
- 日志：`logs/automation.log`、`logs/bank-card-test.log` 及尾号服务日志。
- 审批诊断：`work/approval_diagnostics/`；2FA 截图：`work/approval_screenshots/`。截图从旧的桌面绝对路径改为仓库忽略目录。
- Webhook 密钥和配置：默认当前用户桌面的 `Webhook接口配置`，支持 `--config-dir`；不随源码上传。
- DPAPI 卡数据：原有 `%LOCALAPPDATA%/WeWallBillingTest/card_data.dpapi` 外部位置，未迁移。

绑卡的 `manual.ensure_environment_available` 和 `card_check_server.guard_environment` 继续只读查询审批库中的 `approval_tasks(payload, status)`。它们不会直接导入队列代码，但仍共享这份数据库约定。此次部署显式指定原审批数据库路径，未复制到新空库；普通开发默认路径和真实运行配置应区分，见 `docs/deployment.md`。

2026-10-20按用户要求，头像及背景图改为各自按数字顺序循环分配：新环境在末张后回到首张，同环境仍保留原分配、摘要、上传次数及保存状态。图片分配库v1/v2事务升级到v3，保留原记录并解除跨环境图片唯一约束，pool_cursors按目录保存最后一次新分配的位置，旧库以原最大编号接续；新分配与位置同事务提交，预检查及同环境续跑不推进位置。两类图片使用独立数据库和位置；坏图、空目录、原图改变及位置损坏仍停止。浏览器上传、保存、只读核查与环境防重流程保持原样；开发不执行真实任务或迁移真实库。

## 并发与运行边界

账号创建于2026-10-16增加手动批量入口`account_creation.batch`：整份外部文本先校验，按清单顺序串行创建和首次分配图片，默认2个独立spawn进程复用原`webmail`完整工作流。`batch_state`在忽略目录的SQLite中保存账号/配置摘要、环境ID和创建/执行/关闭状态，创建前先落盘、含糊不重发，重跑复用原环境。协调器/账号/执行槽使用公共环境锁的独立目录，实际环境仍由原公共锁保护；没有改shared接口或接入生产消费者。任务失败保留页面并继续其他账号；成功先记业务完成，再按ID关闭，关闭失败下次只关闭。详见模块README；实际批量执行继续由用户手动启动。

账号创建本地API请求另由`account_creation.api_rate_limit`在独立忽略目录按服务摘要进行跨进程串行限速，同服务默认启动间隔1.1秒；覆盖创建、启动、备注与关闭，不修改shared或其他业务请求。`api_diagnostics`仅容许固定阶段/原因和数值状态码，批量索引v2事务增加诊断字段、兼容v1环境/尝试记录。备注写入已尝试时只回读完整摘要核查，不重发更新；开发修改不会恢复用户已暂停的批量运行。

账号创建完整入口现支持同环境断点续跑：registration检查点永远保护Submit不重发，workflow/workflow_state在已有公共环境锁内持久化有序步骤。注册已尝试时先核对本人主页，不再重开邀请；已完成图片跳过，保存中交由原SQLite核查。2FA按当前已知弹窗恢复，关键点击前记录尝试；含糊请求只按后续页面或备注回读核查，无法确认停止。进度仅保存身份/密钥/预期备注摘要，不保存明文凭据或验证码。此为独立业务调度，不改变shared接口或生产入口，完整使用说明见account_creation/README.md。

审批仍为单消费者；尾号核对保留原有专用队列。绑卡统一服务持有绑卡及尾号两个消费者锁，在一个线程中轮流执行两类任务；不能与旧尾号消费者共用数据库同时运行。自动消费者现通过 `shared.environment_lock` 对环境进行跨进程互斥；等待环境不消耗审批连接重试预算。手动脚本没有接入该公共锁时仍不能与自动业务并行操作同一环境。

拆分开发目录是 `C:\Users\Admin\Documents\ChatGPT\云跃`；旧运行目录 `C:\Users\Admin\PycharmProjects\test` 保持原样。当前运行日志和数据库没有复制过来。后续用户已授权部署，旧接收/审批消费者已切换为新进程，配置与数据库备份在 Git 外，审批数据继续使用旧路径。实际部署以 `docs/deployment.md` 为准。

公共 `shared.browser_control.bounded_browser_call` 在固定Playwright版本的同步事件循环中设置截止时间，并通过同步API的mapping.from_maybe_impl转换内部返回对象。new_page等返回可继续调用同步控制的Page/Handle；evaluate普通JSON与close的None保持兼容，超时取消和错误脱敏不变。tests/test_browser_control.py用实际离线Chromium覆盖对象转换、超时取消及账号创建已有环境衔接，修改此公共能力须同时运行完整离线套件。

## 验证与上下文恢复

2026-10-22公共主页新增用户指定例外：原账号/图片/2FA/首页已完成后，Create Page明确拒绝“账号太新”或“近期创建过多”时，workflow原子保存restriction及首次结束日期，保留submit=attempting、无虚构主页ID/verified；此任务不再创建主页，以completed/close_pending加page_creation_result传递。批量v4和账号队列v3持久化固定结果“无法创建主页”，Google按邮箱原子写F:H，E不动。短暂提示在提交checkpoint前后由临时MutationObserver门禁捕获，只认两种完整已知提示并保留首个原因；未知/网络/未确认结果仍走原错误路径。API回填只补写不重新执行业务，Google脚本需发布新版本，开发不启动或迁移真实任务。

2026-10-22账号创建将公共主页接入原Workflow：2FA后返回本人首页，再由本包page_workflow串联公共主页入口、Brand创建、五步向导和page_result最终身份/ID核查，沿用原公共环境锁。原workflow JSON增加page_required与有序page_creation步骤及数字主页ID，不新增真实账号索引或共享接口；关键点击先持久化attempting、目的页证据确认后done，重试只核查不重发不明创建。新完整任务在最终主页verified、ID及北京时间首次成功日原子保存后才允许批量完成/关闭。旧版home已完成或批量已完成任务不自动补建，保留历史日期/缺失。队列适配器、Google表格筛选/回填及status不变，开发不恢复本机生产或执行真实业务。

使用 README 中离线测试命令。`test_module_boundaries.py` 检查依赖方向、数据路径、公共对象身份和兼容入口；原业务测试继续覆盖浏览器步骤、队列恢复和接口行为。

每个对话独立维护 `docs/status/` 对应文件。上下文压缩或换新对话后，读取仓库约定、架构及模块状态，再核对 Git 和代码。不要依靠聊天历史记住真实卡数据或密钥。


2026-10-22账号创建手动批量调度改为每批最多3项：本批所有最终结果（含原20秒/追加3次自动重试及关闭重试）返回后等待10秒，再领取/准备下一批，不按空闲名额补下一批。同批原15秒开窗通知与公共窗口冷却保留，末批不足3项照常执行；显式workers仅1至3且不能绕过分批屏障。当前Google指定行入口直接复用该调度并显示批大小/间隔。没有shared接口、数据库或生产服务变更，开发不启动任务。


2026-10-22账号创建新增提交后Step1未确认结束例外：原execute_with_retries通过本包ContextVar为本次首次及3次自动续跑传递预算，page_workflow只对合格提交后失败累计检查；最后一次仍未进入Step1时，在原环境锁内先保存真实截图到用户工作日志目录，再原子保存workflow的step1_unconfirmed_after_retries、screenshot路径及首个结束日，返回既有unavailable/无法创建主页结果。前置错误/已到Step1不套用，截图失败仍失败。原workflow v1兼容缺省screenshot=None，无业务库迁移或shared/Google协议变更；不改变防重复提交、三条一批/十秒、20秒及关闭/补回填逻辑，开发不执行真实任务。
