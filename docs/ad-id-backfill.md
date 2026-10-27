# 广告账户 ID 采集

新账号与历史补采复用 `account_creation.ad_account_id`。正常流程结束后、关闭环境前采集；已按规则判定“无法创建主页”的账号同样尝试读取。2026-10-26代码增加失败分支：已有注册提交记录时，在原环境锁内以独立临时标签打开本人主页，按原姓名及本人头像操作入口确认已注册、已登录，才读取广告账户；不改变失败页面或注册/2FA/主页检查点。未注册、身份不符、登录失效或人工中断不触发广告采集。读取失败不改原创建结果，保存固定原因。历史补采不执行注册、公共主页、广告账户创建、支付或广告操作。

采集打开 Ads Manager 的广告账户设置，读取当前账户选择控件或明确选中项的数字 ID，与地址栏 act 核对。取消 Your account、只有一个广告账户、设置页联系邮箱等固定文字要求；多个账户只读取明确选中的项，不从整页数字挑第一个。未选中项、隐藏项及多个含数字控件造成的歧义不作为当前账户。邮箱与原环境的匹配、环境锁、缓存邮箱摘要绑定保留。真实 Ads Manager DOM 尚未完成新版在线验证，不能声称每个账号都能采到。

## 新账号结果

在原环境锁内保存独立结果文件到 `work/account_creation/ad_account_ids/`，仅包含环境、邮箱摘要、状态、数字 ID 和固定原因。原批量指纹和工作流检查点不迁移。节点 outbox 附带 `ad_account`；中央库新增独立 `ad_account_results` 表。回填失败保留结果、只重试回填，不重新注册或采集。

三机失败/待核查任务的 verified ID 进入独立 `ad_account_writebacks` 队列，先按唯一邮箱读表，编号为空或与原环境编号相符才只写 accountId；不补造完成日期或编号，不改变原任务失败状态。回填失败30秒后仅重试写入，原图像、账号及创建流程不重跑。正常成功任务沿用原完成结果回填链。此规则目前仅完成开发与离线检查，尚未同步远端或重载服务；没有启动、重试或补采历史任务。

Google 接口保持 v5，新增 `update_ad_id` 动作，接受邮箱、表格编号的当前值（可为空）及字符串 ID。按唯一邮箱和编号当前值核对，仅补写动态表头对应的 `accountId` 列；不同已有 ID 拒绝覆盖。长 ID 按纯文本写入。原完成日期、Page、状态、编号和 cookies 不变。

## .201 独立程序

- 部署目录：`C:\YunyueAdId\app`。
- 私有配置：`C:\YunyueAdId\config\config.json`，密钥从文件读，不写日志。
- 进度库：`C:\YunyueAdId\data\progress.sqlite3`，邮箱及环境绑定载荷用执行用户 DPAPI 加密。
- 日志：`C:\YunyueAdId\logs\backfill.log`，仅阶段、行号、数量和固定原因。
- 与 .201 其他业务共用 `C:\Yunyue\app\work\environment_locks`。
- 独立计划任务：`YunyueAdIdBackfill`。必须在原登录用户的交互会话执行；SSH 会话 DPAPI 未通过，不用降低加密要求绕过。

按广告 ID 为空筛选，不要求已有编号、完成日期，也不查询原任务是否结束。以邮箱匹配 AdsPower 备注里的原邮箱，须唯一对应已有环境；环境不可见或不唯一分别统计。表格编号可以为空，补写 ID 不会顺带填写编号或日期。每次执行串行处理；已经打开或上锁的环境跳过。启动结果或关闭结果不明停止后续采集，保留进度。重启不会自动重复失败或中断的采集。

默认预览不打开环境；`--execute` 还必须配置 `execution_enabled=true`。用户当前明确要求做完停止，线上配置为 false，计划任务已禁用，没有恢复授权。`writeback_enabled=false` 时只采集保存；以后用户发布 Google 新脚本后，可以只运行 `--deliver-only` 交付已保存的 ID，不打开浏览器。

未来启动和回填命令仅供得到用户新授权后使用，不在本次运行：

```powershell
Set-Location C:\YunyueAdId\app
# 仅预览
& C:\Yunyue\app\.venv-webhook\Scripts\python.exe -B -m task_queue.ad_id_backfill --config C:\YunyueAdId\config\config.json
# 仅交付此前保存的 ID；必须在原交互用户会话中执行
& C:\Yunyue\app\.venv-webhook\Scripts\python.exe -B -m task_queue.ad_id_backfill --config C:\YunyueAdId\config\config.json --deliver-only
```

2026-10-24 旧版自定条件曾只读统计 795 个候选，用户已要求删除这些条件，此数不作为补采范围，未重新查询或执行。用户纠正后停止了误启动的单条验证；日志停在读取来源阶段，进度库 0 条，采集文件 0 个，尚未打开采集环境或回填 ID。Google 原接口仍返回 unsupported_action，用户表示稍后发布；不能认为回填已联通。

最新状态：2026-10-24T21:35:13+08:00 用户明确授权后，.201 补采已启动，执行及回填开关开启；Google 回填能力已确认可用。计划任务 Running，实际 Python 进程存在，正在读取表格。此前“保持停止”记录是历史状态；尚未据此确认采集成功。

最新状态：2026-10-24T22:06:55+08:00 用户已明确停止，补采任务 Disabled，执行/回填关闭，补采进程 0。本次仅更新上述三项页面识别逻辑并离线验证，已同步 .201，未启动真实采集。


生产部署最新状态：2026-10-24T22:42:01+08:00 本机、.78、.19 已安装新账号广告 ID 采集及中央回填链路，中央结果表已生效，三节点就绪。新任务及恢复均暂停，范围 1338–2361，Google 回填维护暂停已解除。仅部署和离线核验，尚未执行新版真实注册验证。


## 2026-10-26 统一队列更新（覆盖上文旧独立启动方式）

原三机现在完成个人步骤就尝试采ID，不再等待主页；个人创建后续步骤失败也会在本人登录核实后尝试。独立采集仍保留，在中央按注册证明、原环境关闭状态和已有ID分流。三个队列的操作、互斥和限速见[三队列说明](account-pipeline.md)。

.201已安装新的task_queue.pipeline_ad_node及YunyueAdIdPipeline，使用config/pipeline.json和data/pipeline加密进度，复用原data/collected中的已核实ID。新旧计划任务均Disabled、进程0，没有启动采集。旧config.json标记pipeline_managed，旧--execute入口拒绝绕过中央队列；既有结果的独立交付不打开环境。此更新只部署，不授权执行。
