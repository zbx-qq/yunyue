# 钉钉异常消息通知

账号创建、邀请审批、绑卡/换卡、默认卡及尾号核对发生失败或需要人工核查时，向指定钉钉群发送文本通知。成功、排队、正常执行及暂时重试不发送。通知程序独立于业务消费者，不启动 AdsPower、不调用业务执行器、不修改业务库或恢复已暂停服务。

## 创建机器人

1. 在需要接收消息的钉钉群打开群设置，进入机器人管理（部分客户端显示“智能群助手”），添加“自定义”机器人。
2. 名称可填“云跃异常通知”，安全设置选择“加签”，保存以 `SEC` 开头的密钥。
3. 完成添加，复制完整 Webhook，包含 `access_token`。如果同时勾选关键词，关键词使用“云跃异常通知”；程序每条消息都包含该文本。
4. Webhook 和密钥仅放到仓库外运行配置中，不放入源码、聊天进度、截图或 Git。

官方说明：[自定义机器人接入](https://open.dingtalk.com/document/orgapp/custom-robot-access)、[安全设置](https://open.dingtalk.com/document/robots/customize-robot-security-settings)、[发送群消息](https://open.dingtalk.com/document/orgapp/custom-robots-send-group-messages)。如果群内没有“自定义”入口，需要先确认组织是否允许添加此类机器人。

## 配置

以 `tools/dingtalk_notifications.example.json` 为结构示例，在仓库外创建 `dingtalk-notifications.json`，填入真实 Webhook/密钥及本机实际数据库绝对路径。示例路径不是部署发现结果，不能直接当作真实位置。

`database` 为通知程序独立 SQLite 文件，不能指向业务库。`sources` 只保留当前机器可读的数据源；每个源的 `id` 唯一且仅使用字母、数字、下划线及短横线，同一名称绑定原业务类型及绝对路径。变更来源请用新名称。`kind` 对应下表，不需要解密钥匙，也不读取业务载荷或浏览器配置。

| kind | 只读业务表 | 通知条件 |
| --- | --- | --- |
| account | account_tasks | failed、review；completed 但缺少可靠完成日期 |
| invitation | approval_tasks | failed、needs_review |
| binding | bindings | failed、needs_review |
| card_check | card_checks | not_matched、needs_review |

账号创建这里指 `task_queue.account_worker` 的独立账号队列，不监控早期手动批量索引或未入队的手动入口。绑卡手动入口同理，必须有队列记录才能观测。Google 回填临时重试不单独发送业务失败通知。

审批正式库位于新服务器，账号队列位于原本机；应分别在两台机器配置各自本地数据源，各使用独立通知库和唯一源名称，可以发送到同一个机器人。不要为了通知移动业务库、启动消费者或重新打开本机正式隧道。当前绑卡暂停；可保留现有本地业务库只读监控，不能据此宣称绑卡生产已经恢复。

默认 `include_existing=false`：每个源首次成功扫描只建立当前状态基线，避免首次接入发送大量历史失败。之后新发现的失败/核查会通知。若需要首次扫描也补发当前所有异常，首次运行前设为 `true`；以后切换此值不会补发已建立基线的历史记录。保留通知库，不要靠删库重置基线。

## 检查及启动

在当前项目根目录使用本仓库 Python，配置路径替换为实际仓库外文件：

```powershell
& .\.venv-webhook\Scripts\python.exe -B -m task_queue.dingtalk_notifications --config C:\Yunyue\config\dingtalk-notifications.json --check
```

`--check` 只验证配置格式及业务表可读性，不联网、不创建通知库、不迁移业务库。`unavailable_sources` 应为空；缺库、锁定或表结构不匹配时会列出来源名称，不会创建替代空库。

创建好机器人后，以下命令会真实发送一条无业务数据的接入测试消息：

```powershell
& .\.venv-webhook\Scripts\python.exe -B -m task_queue.dingtalk_notifications --config C:\Yunyue\config\dingtalk-notifications.json --test
```

持续通知的独立入口如下，只有显式启动后才会监控：

```powershell
& .\.venv-webhook\Scripts\python.exe -B -m task_queue.dingtalk_notifications --config C:\Yunyue\config\dingtalk-notifications.json --watch
```

`--once` 扫描一次并最多发送一条到期通知，其余留待以后启动处理。没有自动安装开机任务或接入原生产监护器。新服务器应使用该机部署虚拟环境，并先同步经验证的新代码；本文命令不表示已部署。

## 消息、去重和边界

消息包括固定业务类型、来源名称、任务编号（审批业务 ID、账号哈希任务 ID 或绑卡 receipt_id）、状态、北京时间的发现时间及稳定通知编号。不发送邮箱、姓名、密码、代理、2FA、卡片、完整载荷、原始错误或截图；不自动 @ 全群。非规范任务编号改用摘要引用，避免任意文本被带入群。

业务库通过 SQLite `mode=ro` 和 `query_only` 读取。通知库保存观测状态及待发送记录；同一异常状态不会因为回传重试更新业务记录时间而反复通知。观测到恢复为正常状态后，再次变成异常会生成新通知。

发送包含动态时间戳及 HMAC-SHA256 加签，禁用重定向；只有 HTTP 200 且 JSON 整数 `errcode=0` 才确认。失败以 60 秒起的退避重试，最长间隔一小时，不重跑任务。默认 10 秒轮询、每轮最多发一条；每个通知库另有持久化的最短 4 秒发送间隔。同一机器人由多个通知程序共用时，保持默认轮询间隔并控制实例数，避免总请求过密。

缺失数据源不会阻塞其他源的采集与发送，终端每轮显示不可读来源；它本身不会伪造业务失败或通过钉钉发可用性告警。单个通知库使用进程锁，禁止多个发送器共享运行。请保留程序终端或在部署时接入现有合适的日志监护。

这是轮询队列最终状态的通知器：两个扫描之间短暂出现后已被人工恢复的异常可能无法观测；退出的业务进程只有被业务系统标记 failed/review 后才会触发。没有业务库跨机复制、服务心跳告警、业务卡死检测或精确一次投递保证。网络已经接收但本机未收到确认、或成功响应后落盘前崩溃，可能产生重复，群内可按同一通知编号识别。

## 实际启用记录（2026-10-20）

用户提供机器人后，已在本机和审批服务器分别完成数据源只读检查及一条真实测试消息，两个请求均获钉钉成功确认。两机均运行独立 `--watch` 通知程序，保持默认 10 秒轮询和 `include_existing=false`，没有恢复本机已暂停业务。

| 位置 | 监控来源 | 仓库外配置与运行数据目录 |
| --- | --- | --- |
| 本机 | 原账号队列、绑卡库及默认卡/尾号核对库 | `%LOCALAPPDATA%/Yunyue/deployment/dingtalk/`，运行配置为 `config.json` |
| 新服务器 | `C:/Yunyue/data/messages.sqlite3` 的邀请审批队列 | `C:/Yunyue/notifications/`，运行配置为 `config.json` |

以上目录限制为当前用户和 SYSTEM 完全控制。密钥仅在仓库外配置中；本机同一受限目录的 `server-config.json` 是服务器配置副本。通知库、stdout.log、stderr.log 和 runtime.json 均位于各自对应目录，runtime 不含机器人密钥。

首次基线观测本机 7 条队列记录、服务器 291 条审批记录，没有生成历史通知；这是启用时快照，不代表业务成功率或当前动态数量。两机接入测试成功与只读采集已验证，尚未用真实新失败任务验证端到端业务事件，也没有造任务进行验证。

服务器原接收、消费者、隧道及监控进程均保持原 PID。只新增一个通知代码文件，没有整体同步未提交项目改动，也未重启原服务。初次 SSH 直接启动的通知进程随会话结束退出，改为 WMI 创建独立隐藏启动器；该次 PowerShell 进程使用 `-ExecutionPolicy Bypass` 执行专用 `C:/Yunyue/notifications/run.ps1`，没有更改系统执行策略。断开 SSH 后复核多个轮询周期正常、stderr 为空。

两机均未安装开机自启或自动重启监护。重启机器后需单独重新运行通知监听；恢复通知本身不要求恢复业务消费者或隧道。重启前应先按 runtime 和完整模块/配置路径确认没有仍在运行的同一通知程序，避免重复启动。服务器专用隐藏启动器的手动恢复方式如下：

```powershell
Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine = 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File C:\Yunyue\notifications\run.ps1'
  CurrentDirectory = 'C:\Yunyue\app'
}
```

本机使用上文 `--watch` 入口和本机外部配置路径。停止通知只终止 runtime 对应通知启动器及其通知 Python 子进程，不停止原业务或浏览器；保留通知库，以便重启后继续去重和重试。
