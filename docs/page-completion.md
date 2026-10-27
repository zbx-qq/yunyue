# 主页补建独立节点（第一阶段：待命部署）

新入口为 `task_queue.page_completion_node`；隐藏计划任务使用
`task_queue.page_completion_launcher`。原三机的账号入口不变。

`.13` 独立部署根为 `C:\YunyuePageCompletion`，子目录为 app、runtime、config、data、logs。
运行配置及密钥不在Git内。只读健康接口仅监听127.0.0.1:8091。

第一阶段 execution_enabled=false、integration_ready=false，同时关闭。
部署和启动待命服务不等于批准创建、关窗、迁移或重试账号。
--check仅进行模块导入、外部密钥文件及AdsPower只读分组查询；不打开环境。

业务代码在account_creation.page_completion，分create（直接/指定新名称创建）和resume
（已有创建证据，继续原向导）两类。原账号工作流、日期、图片和2FA记录不改。
个人账号名称和公共主页名称分开绑定；拒绝原因不明、等待条件不明、原窗口未确认关闭、
同步未确认或个人流程未完成时拒绝执行。已有主页的继续任务要求可信source_step，
页面丢失只转核查，不重新进入创建入口。终态断点只补交结果，不重新执行业务。

节点首次上线仅单窗口；原三机3/9窗口保持。轮内首次加最多3次、15秒间隔，
关键步骤含糊仅核查，Create Page遵守原有限真实点击预算。窗口未确认关闭及启动结果不明
保持占用标记并阻止继续领取，失败证据无法落盘时不主动关闭；中断日志不自动重跑。
结果及在途载荷由当前Windows用户DPAPI保存，结果先outbox、确认接收后归档日志。

## 第二阶段接入合同（当前未启用）

中央保持192.168.10.78，节点必须使用固定HTTPS证书及独立节点令牌。
现有中央服务尚未提供以下主页补建接口，不能只重启或打开执行开关就宣称集成完成：

- POST /page-worker/claim → {task: null 或 {job: CompletionJob全部字段, lease_id}}
- POST /page-worker/lease → {owned: true/false, node_id: node13, job_id, environment, lease_id}，须由中央核对并回传全部绑定字段。
- POST /page-worker/result → {accepted: true/false}，同job_id/lease_id结果必须幂等。

来源Job必须由中央从原任务、原机器断点及权威账号身份核验后签发，不能由节点自行猜测或
把source_closed/sync_confirmed/personal_complete直接强制设true。
create只接受明确原拒绝原因；名称拒绝要求指定不同名称，账号太新/频繁必须带真实等待条件。
原提交结果不明的任务不能直接作为create发放。

中央后续须准备两类列表、原环境跨机器互斥、来源关闭与同步核查、独立统计和结果回填。
原任务终态、归属及F/G/H首次结果保持。节点失联或租约通信失败不能直接释放占用并转派。
当前H5/中央写入/原节点来源接口尚未集成，须在用户允许的维护窗口加载并验证。
原中央服务重启会暂停新领取，重启前后必须核对范围、开关及原在途进程，不能当作热接入。

## 离线验证

使用仓库原虚拟环境Python，从隔离worktree运行：

    python -m unittest tests.test_page_completion -v

测试只使用虚构HTML、临时断点及假网络。真实账号创建和跨机器登录态验证尚未执行。


## 2026-10-26 集成更新（覆盖上文未实现中央接口的说明）

中央/page-worker领取、租约、结果、心跳及显式关闭接口、来源证明、跨机互斥、限速、独立H5和回填均已实现并安装.78；详见[三队列说明](account-pipeline.md)。来源不再由人工声明同步：sync_confirmed=false的任务必须在目标环境现场确认原本人登录后才创建CompletionState和执行Page。新账号原未尝试主页可进入create，历史含糊提交仍只核查。

.13当前网络不可达，用户要求暂缓，其本轮新版仅准备包，尚未安装。Google update_page/page_result代码已准备，但原/exec尚不具备此能力；发布前主页启动被能力检查阻止。所有业务队列暂停，未真实创建主页或回填。


2026-10-26后续：原.13改为.210，用户授权后已安装新版11个文件并核验哈希、重载原待命服务和核验中央心跳；三个业务队列仍暂停，无业务在途。AdsPower在安装前后均返回API Key mismatch，待更新原私有key文件后只读验收，不能称业务就绪；Google新Page能力仍待发布。
