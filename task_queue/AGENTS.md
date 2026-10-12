# 队列模块

先读取根目录 `AGENTS.md` 和 `docs/architecture.md`。本模块负责接收、持久化、去重、单消费者、检查点、延迟重试、人工核查与结果回传。`worker.py` 装配邀请执行器，`store.py` 不直接依赖页面业务。

保持 SQLite 表结构和旧入口兼容；改变状态机、回调签名或公共异常时，检查邀请、绑卡占用检查和已有任务恢复。不要把卡片数据放进审批任务。

主要验证：`test_approval_queue.py`、`test_webhook_server.py`、`test_module_boundaries.py`。涉及装配或公共能力时再运行完整测试。进度记录在 `docs/status/queue.md`。
