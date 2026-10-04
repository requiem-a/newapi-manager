# 资源归属与取消收尾：DeepSeek 交接

日期：2026-09-30。范围：F03-F06、F09 的资源所有权、取消、出口恢复、跨 app 回收和线程持久化边界。术语及完整阶段门槛见 CONTEXT.md 与后续修复方案。

本轮修复已完成，但不等于 PY-08 通过。F01、F02、F07、F08 与 R09-R16 的其余门槛继续执行。

## 已完成

- backend/infra/lease.py：请求使用当前 app/lifecycle 的 lease；原始 Future 同时登记到 lease 和 app OperationRegistry；同名操作生成唯一编号；停止提交与登记在锁边界内完成；每轮 lifespan 重新创建 registry。
- backend/infra/cleanup.py：独立 coordinator 强持有 raw Future、恢复计划、ledger 和持久化回调。业务 raw 或恢复 raw 未完成时 Job 保持 pending；等待者取消、原 loop 退出、重复取消都不会丢失责任。
- 出口轮换：进程级 rotation scope 串行化跨 app 的控制器操作。恢复失败保留 recovery gate；恢复按 GET、最多一次 PUT、GET 核对；恢复完成前依赖代理的业务提交被拒绝，直连业务仍可运行。
- 共享回收：最后 lease 才能预留回收；A 退出不会关闭仍持有 lease 的 B 的 Session/pool。回收期间拒绝新 acquire/submit。
- backend/services/observations.py：运行编号绑定任务上下文；显式 app 的 committer 捕获本实例的 usage record/flush，清理线程不回读默认 app；ledger 合并失败会保留待处理观测。
- backend/infra/http.py：Session scope 带 app、lifecycle 和 lease 唯一编号，避免相同标签误共享。

## 证据

证据根：C:/Users/ytz/.codex/remediation/20260930-hard-parts。接手源码是 source-resumed；最终源码是 source-delivery；source-delta.json 列出 23 个变更文件；rollback/before-files 保存实际批前内容。

最终隔离全量：data/delivery-all/out/runner-summary.json，691 passed，退出码 0，guard pass。Ruff check --no-fix backend/ balance_server.py tests/ 退出 0，见 delivery-ruff-output.txt。8 个 Node 测试脚本显式 node --test 全部通过，见 delivery-node-output.txt。

回退副本 rollback/restored-source 与批前 manifest 完整匹配；data/rollback-smoke-v2/out/runner-summary.json 验证真实 create_app、lifespan、登录和 /api/sites HTTP，退出码 0，guard pass。回退演练不覆盖真实数据，也不代表旧版可安全部署。

最终源码中的测试新增覆盖：三类真实 provider、真实 HTTP 请求、后台 task、两 app、连续 lifespan、重复取消、原 loop 退出、恢复失败门禁、共享池回收竞争、普通线程延后落盘和相同标签 Session 隔离。

## 交给 DeepSeek

1. R10/F01：把 owner、revision、cache epoch 贯穿补取等待、代理重试、回写和输出，防止旧读取复活删除后的 key。
2. R11/F02/F07：完成显式 app 的 KeysService 四类账号接线和配置加载边界；保留本轮当前 lifecycle lease，不回退默认 lease。
3. R14/F08：修复正常 query 成功后的最终 flush，补身份、认证、日期、快照、健康、写盘失败和 SMTP 停止矩阵。
4. R15/R16：完成历史数据往返、逐批回退、hostile、路由、前端检查及 PY-08-A-F 最终裁定。

接续时保留本轮资源归属、coordinator、rotation scope、最后 lease 回收和实例 committer 修复。不要把 Git HEAD 当当前源码；产品命令继续使用隔离副本和虚构传输，不访问真实上游、邮件或 8003，不启动 Go/SQLite/Playwright。当前 PY-08 仍未通过。
