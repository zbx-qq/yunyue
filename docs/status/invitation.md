# 邀请进度

更新日期：2026-10-12。

已从旧文件拆成 `invitation/approval.py`、`totp.py`、`worker.py`。审批筛选、2FA 和确认后核查逻辑来自已上传的脱敏源码；此次主要为迁移及依赖解耦。AdsPower 连接、页面生命周期、控制通道和公共异常由 `shared/` 提供。

入口由队列消费者装配，邀请包不直接读写 SQLite 或回传接口。旧 `facebook_approval.py`、`totp_support.py` 和 `automation.py` 保留兼容。

本次验证结果见 README。未连接真实账户验证线上页面；网页改版等实际行为仍须用户指定环境后验证。未部署到旧运行目录。

后续先按 `docs/handoffs/邀请对话交接.md` 接手，再处理用户新任务。不要从旧聊天绝对路径继续改旧运行项目。每次结束补充修改、测试、剩余问题及接口影响。
