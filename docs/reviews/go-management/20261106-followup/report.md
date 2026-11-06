# Go 迁移准备与独立复验

日期：2026-11-06。状态：本轮开发及列示离线验收完成；生产切换未执行。

## 本轮结果

承接上一轮 [Go 管理兼容交付](../20261106/report.md)，用户要求继续完成。本轮补齐跨进程数据目录独占、可校验备份恢复、独立审计发现的持久化错误，并将现有成果整理到 `codex/go-management-readiness` 分支。主工作区与真实 8003 服务未修改。

| 项目 | 结果 |
| --- | --- |
| Go/Python 数据目录互斥 | Go 服务、备份工具与升级后的 Python lifespan 使用同一 OS 锁；双向争用实测拒绝，退出释放，Python 延后清理期间保留锁 |
| 备份/恢复 CLI | 固定及动态站点数据、PAT 签到历史、脚本资产清单化备份；先全量校验再恢复到新目录；不覆盖、拒绝根外路径及链接 |
| 原子发布 | 正常失败/取消清理私有 staging；硬退出只留下未发布目录；目标出现竞态不替换已有目录 |
| 独立审计修复 | JSON null 覆盖配置/导致 panic、损坏签到状态被覆盖、停用账号接受确认、备份遗漏 PAT 签到文件均关闭 |
| 错误展示 | 损坏签到状态在正式状态 API 返回业务错误，不能被外层 success:true 隐藏 |

## 验证证据

- **Go：172 个顶层测试、53 个子用例、17 个包通过 race 检测，0 失败。** 原始记录：[go-test-race.jsonl](go-test-race.jsonl)。两个跳过项：仅供子进程运行的锁 helper；无 Windows 符号链接创建权限的文件 symlink 场景。helper 已由跨进程测试实际执行；junction 场景通过。
- `go vet ./...`、`go build ./...`、`gofmt` 和 `git diff --check` 通过。
- **Python：隔离源码全量 794 passed、1 skipped**，R01 文件/网络/子进程守卫通过，见 [python-summary.json](python-summary.json)。跳过项为故意强杀子进程：R01 要求每个子进程 finish 记录，因此另行运行并通过该场景。定向运行含强杀测试共35项通过；Ruff 通过。
- [跨语言互斥](lock-interop.json)：Python 阻止 Go、Go 阻止 Python、释放后重新获取均通过。
- [真实 CLI 离线演练](cli-backup-drill.json)：虚构源目录备份、verify、restore 三次清单哈希一致，文件逐字节相同；活动 Python 锁、重复恢复、篡改内容均拒绝，目标没有部分发布。
- [独立探针](probes/README.md)：同一断言的修复前失败与修复后 race 通过；备份遗漏也有成对证据。

两项旧 Python 登录态隔离测试原先让多个 app 同时使用同一数据根；接入独占协议后改为独立临时根，原登录态隔离断言保持不变。新增测试单独验证同根并发被拒绝。没有关闭守卫或放行真实网络来获得通过。

## 使用与回退

参见 [Go README](../../../../go-backend/README.md) 和 [ADR 0009](../../../adr/0009-data-ownership-and-verified-backups.md)。在停止旧写入方后，对显式数据目录运行：

```powershell
go run ./cmd/newapi-data backup --source C:\newapi\data --target C:\newapi\backup-before-go
go run ./cmd/newapi-data verify --source C:\newapi\backup-before-go
go run ./cmd/newapi-data restore --source C:\newapi\backup-before-go --target C:\newapi\trial-data
```

目标和源目录不得互相嵌套，目标必须不存在。示例路径不代表已操作用户真实数据。先在 `trial-data` 手动核对；启动命令默认不启用自动任务。回退使用原 Python 程序和保留的原数据，或将验证过的备份恢复到另一个新目录；备份后的业务增量不会自动合并。

备份包含凭据，不能当作脱敏诊断分享；`.env` 和数据根外配置不在包内。单文件64MiB、总计512MiB。SHA-256 是完整性检查，不提供签名认证。

## 仍未执行

真实账号、上游/WAF/Turnstile、真实邮件、真实代理及实际生产切换未验证。旧 Python 版本不会主动使用新锁，必须停止；绕过 app lifespan 的脚本和自定义根外数据文件也不能靠此锁防冲突。Unix 仅交叉编译；备份发布在非 Windows/Linux-amd64 平台明确拒绝。

M2、M3、UX-02、SQLite 和聚合转发不在本批实现范围。生产仍为 Python；本报告不将迁移准备通过写成整个 M6 已完成。
