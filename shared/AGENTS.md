# 公共能力

先读取根目录 `AGENTS.md`。此目录只放跨模块共用的路径、错误信号、运行上下文、控制通道、页面生命周期、AdsPower 连接、任务字段规范和接收鉴权/解密。

禁止导入 `task_queue`、`invitation` 或 `billing`。保持异常和 ContextVar 的对象身份一致，不能在各模块重新定义同名副本。修改公共接口必须检查调用方并运行 `test_module_boundaries.py` 和相关业务测试；接口影响覆盖多个模块时运行完整测试。
