# Google 表格账号创建队列

2026-10-23三机部署以`docs/account-cluster.md`为最新入口：每机3条、总9条，原15秒业务/关闭重试追加3次、整批结束10秒与15秒开窗错峰保持；新任务统一Shifter美国SOCKS5独立会话1800秒。三台统一从.78管理页选范围启动，历史原环境/断点保留；本次只启动基础服务且生产暂停。下文单机四条的说明是历史记录。

2026-10-23最新业务调度：每批及同时执行上限4，本批全部结束后等待10秒；业务失败及关闭核查重试等待改为15秒，首次加3次预算不变。生产服务与指定行入口同步选择4条，不因一条先结束提前补下一批。原15秒开窗错峰、原环境/断点和回填规则不变；下文早期3条/业务20秒描述以本段为准。此次未启动任务。

2026-10-23读取网络恢复：`SheetClient`的`read/read_pending`遇超时、连接/响应传输中断、HTTP429或5xx时，分别等待5/10/20秒追加至多3次相同页的只读请求。版本/来源、鉴权、非JSON、分页/资料异常及证书验证失败仍停止，不用旧缓存派发账号；`update`不在请求层自动重发，继续由原完成记录补回填。公共方法签名、Google请求及响应协议不变。

指定行手动入口在读取重试耗尽后记录`source_read_paused`，结束领取并让原调度器收齐在途账号的结果和原关闭重试，不再直接抛异常跳过这些结果；剩余账号保持pending。运行记录最终为`paused_source_unavailable`、退出码3，区别全部完成；网络恢复后用户手动执行剩余范围。首次预检查读取失败时不会入队或启动。每批3条/10秒、业务20秒/追加3次、环境和断点防重保持，改代码不启动任务。

线上E列由表格公式自动计算，接口不写status。2026-10-27已确认原公式按G列环境编号非空判DONE，因此单独补编号也会误标完成。仅补编号且保持NEW时，应将E2公式改为按H列完成日期判断：`=MAP(A2:A, H2:H, LAMBDA(a, d, IF(a="", "", IF(d<>"", "DONE", "NEW"))))`。这一公式需用户在原表修改；不能以客户端未写status就保证状态不变。

指定行未执行队列续接（2026-10-22）：原整批入队后退出，后续可用相同`--start-row/--count --execute`继续其中尚未开始的范围，不加`--retry-existing`。仅允许原记录为pending、环境为空、资料摘要一致、原加密载荷仍在且业务索引没有任何准备/创建记录；不会删除或重新入队替换原身份。已创建/失败/完成或其他running仍停止核查，失败原环境续跑仍用原`--retry-existing`，三条一批/十秒及重试策略不变。

2026-10-22用户澄清：Create Page的三次重试必须重新点击。原批量上下文每轮允许一次有效表单提交，首次加三次调用仍不进入Step1才截图结束；每次先检查已有Step1和明确拒绝，成功/拒绝即停止重提。原20秒、三条一批/十秒、原环境及F/G/H回填、E不动保持；Google脚本无需更新。覆盖下文三次仅核查的旧描述；开发不重跑任务。

2026-10-22新增完成例外：Create Page提交后的首次及3次自动续跑仍无法确认Step1时，业务在原环境锁内先截图到用户工作日志目录并保存路径，再返回原`unavailable`结果，Page仍写固定“无法创建主页”，同时写F编号/G日期，E不动。截图/状态写入失败仍失败，其他前置错误不套用。复用现有Google v5写接口及补回填机制，无需为本次规则修改Apps Script；开发不启动或重跑任务。

2026-10-22指定行手动批量入口调度更新：`work/run_sheet_batch.py`复用`account_creation.batch`，每批最多3条，本批全部结束后等10秒再领取/创建下一批；不会因一条先结束就补位。末批不足3条照常运行，原15秒开窗错峰及20秒/追加3次重试、原环境断点和补回填机制不变。该开发变更不启动任务或轮询服务；需要用户手动运行指定范围命令。

## 范围和当前状态

队列由 `task_queue.sheet_accounts`、`account_store`、`account_worker` 负责，独立于邀请和绑卡。
本轮完成表格适配、加密持久化、防重复导入、执行协调及独立编号和完成日期回填。
账号创建对话已提供下文的业务适配器，队列侧已完成离线集成检查。
2026-10-20 Google v5/来源/鉴权、AdsPower、原业务库和循环图片预检查通过，曾启动并完成空轮询。
用户随后明确要求“不要启动，等我命令”，已停止独立账号队列，当前不会自动消费新数据；再次启动必须有用户新的明确命令。真实账号创建及回填尚未发生。
队列对话没有修改 `test.py`、其他本机测试脚本、账号创建业务流程或任何生产启动配置。

| 表格列 | 用途 |
| --- | --- |
| A email | 任务邮箱，去首尾空白、不区分大小写，必须唯一 |
| B password | 邮箱及注册密码，作为 `config.email_password` |
| C name | 两个词的名、姓，作为 `config.full_name` |
| D ip | 用户确认的 SOCKS5 `主机:端口:用户名:密码`，凭据可同时为空 |
| E status | 只筛选严格等于 `NEW`，从不修改 |
| F accountId | 广告账户ID，本次适配只读，不采集或回填 |
| G adsPower编号 | 只有空白才入队；全流程完成后写 AdsPower `serial_number` |
| H 完成时间 | 首次全流程完成日期，显示为 `2026年10月20日`，无时分秒 |
| I Page | 明确拒绝结束时填写`无法创建主页`，同时回填编号/日期；E不动 |
| J cookies | 本接口不返回、不修改 |

## Google 接口升级

完整脚本为 `tools/google_sheet_accounts.gs`，将 `SPREADSHEET_ID` 换成原表 ID。
沿用原 Apps Script 项目的 Script Properties `API_KEY`，不重新生成密钥。
替换原代码、保存后编辑原部署，选择新版本发布；地址可继续沿用。

- `action=read`：兼容原公开字段分页，不返回 B/D。
- `action=read_pending`：鉴权后只返回 `NEW` 且编号为空的候选，包含 `email_password` 和 `proxy`，供创建使用。
- `action=update`：按邮箱接收 `updates.adsPowerId/completed_on`，可选`page_creation_result`只允许`无法创建主页`；不允许写status。编号必须为正整数串，日期为有效 `YYYY-MM-DD`。
- 三种响应均包含 `apiVersion=v5` 和 `source=表格ID/工作表名`，客户端核对来源后才导入；v4 不能替代 v5 完成日期确认。
- 按表头定位各字段并按邮箱唯一定位，不信任行号；当前普通结果写G:H，明确限制结果写G:H:I。协议仍v5，Python客户端无需修改。兼容旧布局和列调序；相同结果重试幂等，不同既有结果拒绝覆盖。表头缺失/重复停止，Page需明确表头，不再自动向旧H列添加或改名。accountId、cookies、status及其他资料不写；保留原项目自动DONE等其他逻辑。
- 完成时间列（当前H）写入真正日期值并仅显示年月日；按表格时区解析首次完成日，不用回填时钟推算。
  实现使用 Google 官方 [parseDate](https://developers.google.com/apps-script/reference/utilities/utilities#parsedatedate,-timezone,-format)
  及 [setNumberFormat](https://developers.google.com/apps-script/reference/spreadsheet/range#setnumberformatnumberformat)。
- 待创建邮箱与表中任意另一行重复时，整次候选读取拒绝，避免先创建后发现无法定位回填。
- ScriptLock 只串行化本脚本的写请求，不能阻止人工同时编辑或排序。执行和回填期间应避免人工修改目标行。

更新请求示意（虚构信息）：

```json
{"token":"YOUR_EXISTING_KEY","action":"update","email":"account@example.invalid","updates":{"adsPowerId":"2058","completed_on":"2026-10-20"}}
```

## 账号创建对话需要提供的接口

`account_creation/queue_adapter.py` 已实现，不导入 `task_queue`，通过普通字典和回调衔接。
以下是已对齐的调用约定；运行仍需 v5 Google 部署、真实外部配置及原业务索引。

```python
def create_adapter(runtime: dict):
    return Adapter(runtime)

class Adapter:
    def execute(self, *, task_id: str, config: dict,
                environment_id: str | None, on_environment_created):
        # Reuse existing batch.prepare_account / execute_with_retries and BatchStore.
        # After durably recording the original environment, before later business:
        # on_environment_created(actual_environment_id)
        return {"outcome": "completed", "environment_id": "actual-environment-id",
                "completed_on": "2026-10-20"}

    def query_environment(self, *, environment_id: str):
        # Exact user_id lookup; verify only one matching profile. No browser operations.
        return {"environment_id": environment_id, "serial_number": "2058"}
```

要求：

1. `execute` 接收已有字段 `remark/email_password/full_name/proxy/name/group_id`，不得修改全局 `PROFILE_CONFIG`。
   `proxy` 已解析为 host/port/username/password，协议固定沿用创建模块的 SOCKS5。
2. **复用原 BatchStore、账号邮箱摘要和原配置绑定/断点**。必须先查已有环境；不能只因表格 F 为空就新建。
   任务 ID 按来源和规范邮箱稳定生成，表格排序不改变。队列 task_id 与业务原账号摘要不同，需明确关联。
   旧手动批量记录配置不一致时停核查，不删除/重置原索引，也不能改指纹来绕过保护。
   队列自动环境名称已统一为原手动批量的 `batch-邮箱SHA256前20位`，避免仅名称不同造成不必要的摘要冲突；真正的密码/代理/运行绑定差异仍停止。
3. `environment_id` 已有时必须复用，未知创建仍核查。创建 ID 应先在业务索引可靠保存，再同步调用
   `on_environment_created`；回调写盘失败应立即停止后续操作，不能吞掉异常或重建环境。
4. 成功返回 `outcome=completed`；业务成功仅关闭待核查可返回 `close_pending`，两者都允许编号回填。
   2026-10-22补充：账号个人步骤已完成，且公共主页准确提示账号太新或近期创建过多时，也结束业务并可选返回`page_creation_result="无法创建主页"`。调用方将其与编号、首次记录日期一同持久化/回填；不继续创建或定时重试主页，普通失败不适用。表格脚本保持v5并扩展此可选字段，必须在原Apps Script项目发布新版本；旧部署不支持H列时只保留待回填，不重新创建。批量库v4、账号队列v3在首次原入口访问时事务升级，开发不迁移真实库。
   `failed/review` 不回填。成功条件仍是原完整注册、图片、2FA、Done 和本人首页核查，不以登录成功或退出码代替。
   不返回密码、TOTP 密钥对象、网页正文或整份详细业务结果。
   **2026-10-20 补充：成功返回必须增加 `completed_on`，格式 YYYY-MM-DD，按北京时间首次业务完成日记录。**
   业务模块应在首次完整成功时、关闭窗口前持久化该日期。已有完成项、跨日续跑、关闭重试必须返回原日期，不能使用今天。
   无法证实历史完成日时不要猜测；队列仍保留业务完成，只暂停回填，不因此重跑创建。
5. `query_environment` 必须按真实环境 ID 准确查询 AdsPower `/api/v1/user/list`，校验 `user_id` 后返回数字字符串
   `serial_number`，复用业务已有鉴权、限速。它不能创建/启动环境，也不能用表格行号或环境 ID 替代编号。
6. `execute` 返回前需结束/等待它启动的业务子进程，不把仍运行的浏览器任务留在后台后宣称结束。
   保持原业务的环境锁、断点、20秒/追加3次预算及必要窗口冷却。首版队列协调器逐项调用单任务入口，
   本轮未将原手动批量的“窗口打开后15秒派发下一项”并发调度接到 Google 队列，不能宣称已有该吞吐。

`runtime` 由外部配置的 `execution` 原样提供，原批量库、图片目录和 AdsPower 服务必须明确指定；
业务适配器需核对实际使用原状态库，不能另建一个空批量库来绕过已创建环境。

## 持久化和故障行为

- 独立 SQLite：默认 `work/account_queue/tasks.sqlite3`，可由外部配置覆盖；不使用 `approval_tasks`。
- 邮箱密码、姓名、代理和回填邮箱均以 Windows 当前用户 DPAPI 加密，task_id 作绑定熵；日志不输出账号原文。
- `pending → running → completed → reported`；失败/不明进入 `failed/review`。重复扫描不重置任何原任务。
- 可靠保存 `completed` 和首次 `completed_on` 后立即清除创建凭据，仅留加密邮箱用于回填；两字段均回读确认后清除邮箱。
- 编号查询或回填发生在次日、重启之后，也沿用原完成日期，不使用重试日期。
- 账号队列库升至版本2，仅增 `completed_on` 字段并保留原状态/环境。历史完成项无可证实日期时留空并标 `completion_date_required`，不猜今天、不主动补回填，需另行核实业务完成证据。
- 编号查询失败或 Google 回填失败，保留 `completed`，30秒起退避重试，上限1小时；只重试编号/回填，不重跑业务。
- 上次遗留 `running` 在下一次执行启动时转 `review`。已绑定原环境才可显式 `--resume TASK_ID`，环境不明须先人工核实业务索引。
- 数据库来源检查、初始化哨兵和协调器文件锁防止混库/丢库后误当新任务。**只支持一个权威数据库和同机一个协调器**，
  没有 Google 跨主机领取租约；不得在多个设备用不同队列库消费同一张表。
- 等待期间状态/编号/资料变化，会在派发前重新读表核对；配置变化进入核查，不覆盖原配置。
- 不删库、不清进度来重试。DPAPI 数据只可在原 Windows 用户解密；跨机迁移需另行处理，不能直接复制后宣称可用。

## 外部配置和手动命令

从 `tools/account_queue.example.json` 复制到仓库外，填写原 Google 地址/密钥/表格 ID、分组、原批量库及图片目录。
示例的 adapter 已实现；其中全部来源、目录、分组必须换成实际配置。batch_database 需指向当前项目原 `work/account_creation/batch/tasks.sqlite3`，适配器拒绝切换新空库。
程序不读取 `.env`、`test.py` 或 `test2.py`，也不自动恢复本机生产。填入 NEW 数据本身不会启动进程，需要明确手动启动入口。

AdsPower启用安全校验时，可在外部配置 `execution.api_key_file` 指定仅包含API Key的绝对文件路径。
显式执行或补查编号时，账号队列在装配适配器前将其加载到当前进程的 `ADSPOWER_API_KEY`，入口退出恢复原值；
不写入系统/用户环境变量或Git，不改变未配置该选项时的原环境变量行为。`--status`、`--sync-only`不读取此文件。

```powershell
# Only import eligible records; encrypted DB write, no creation or spreadsheet write.
.\.venv-webhook\Scripts\python.exe -m task_queue.account_worker --config 'C:\YourPrivateConfig\account-queue.json' --sync-only
# Local counts only.
.\.venv-webhook\Scripts\python.exe -m task_queue.account_worker --config 'C:\YourPrivateConfig\account-queue.json' --status
# After the Google deployment and actual configuration are ready, explicit business execution:
.\.venv-webhook\Scripts\python.exe -m task_queue.account_worker --config 'C:\YourPrivateConfig\account-queue.json' --run-once
# Retry result delivery only; never execute account creation.
.\.venv-webhook\Scripts\python.exe -m task_queue.account_worker --config 'C:\YourPrivateConfig\account-queue.json' --deliver-only
```

`--watch` 是显式持续执行模式，默认60秒。本机外部配置位于 `%LOCALAPPDATA%/Yunyue/deployment/account-queue.json`，
运行记录及脱敏输出位于 `work/account_queue/runtime.json` 和同目录 worker 日志。只启动独立账号队列，未恢复邀请/绑卡/原隧道，也未安装开机自启动。
头像和背景图按用户最新要求各自循环；同环境仍用原图。启动前已备份图片/批量索引，图片库v3预检查不新增分配、不推进位置。
离线验证：`test_sheet_accounts.py`、`test_account_queue.py`，Apps Script 隔离服务模拟在
`tests/google_sheet_accounts_test.cjs`，不访问真实 Google/AdsPower。

2026-10-22指定实际行号的手动批次（`work/run_sheet_batch.py`）沿用原`batch.run_batch(workers=None)`，同时执行上限为6；预检查输出和运行记录显示`max_active_tasks=6`。满额不领取下一行，已有任务最终结果释放名额，重试等待仍占用；15秒开窗节奏、失败20秒后最多追加3次、原环境断点及F/G回填保持。失败保留的闲置窗口不自动关闭。修改代码不代表启动批次或恢复持续队列，已运行旧进程不会自动应用新限制。

2026-10-23运营更新资料规则：未创建环境的pending及仅source_changed核查任务，执行前采用Google最新有效资料；原业务索引尚未发创建请求时同步摘要，保留任务身份，行号移动同步实际行号。已创建/创建不明环境不重建，继续原环境和断点；AccountStore.begin可选指纹条件防并发派发旧资料。此条覆盖早期资料变化一律停止的描述。
