# 独立管理域探针

2026-11-06，对既有 Go 管理实现做有界独立复验。探针只通过公开 Server/Repository API 构造虚构数据，临时目录由 `testing.T.TempDir()` 管理，没有访问真实账号、站点、邮件、代理或 8003 服务。

可运行源码：`go-backend/internal/auditprobe/management_test.go`；本目录保留同内容副本。

```powershell
cd go-backend
$env:GOTOOLCHAIN = 'local'
$env:GOPROXY = 'off'
$env:GOSUMDB = 'off'
go test -count=1 ./internal/auditprobe -timeout 15s
```

首次执行四项均失败，输出见 `management-before.jsonl`。问题归并为三类：

| 编号 | 问题 | 影响 | 修复前证据 |
| --- | --- | --- | --- |
| G-A01 | JSON 对象边界未拒绝 `null` | 配置 POST 可把已有账号配置覆盖为 `null`；健康 JSON 为 `null` 时正常查询触发 nil map panic | `TestNullConfigMustNotEraseSavedAccounts`、`TestNullHealthDocumentMustNotPanicQuery` |
| G-A02 | 签到状态读取错误被当成不存在 | 对损坏状态执行空确认即覆盖为全新 pending 状态，失去原始诊断/恢复材料 | `TestCheckinConfirmMustNotOverwriteCorruptState` |
| G-A03 | 停用账号仍接受浏览器确认 | `accepted=1` 且写入 signed，出现 `total=0`、`done=1` 的矛盾状态 | `TestDisabledAccountCannotReceiveBrowserConfirmation` |

审计代理不修改产品代码；修复由对应实现负责方完成，随后使用同一探针复验。源码副本 SHA-256：`304cde9d7155a76679561829b51076674c992576cbcac0e60401dd3f936a80a2`。

修复后独立复验：`go test -race -count=1 -json ./internal/auditprobe -timeout 30s` exit 0，原四项断言全部通过，无 race 报告；输出见 `management-after.jsonl`。两次复验使用相同探针源码，产品源码版本哈希见 `management-after-sources.json`。

G-A01、G-A02、G-A03 在这些场景上已关闭。现有 `cmd/newapi-manager/main_test.go` 已覆盖随机本机端口的真实 HTTP listener、取消退出与连接关闭，`internal/server/data_lock_test.go` 和 `internal/datalock/lock_test.go` 覆盖实例及跨进程互斥，本专项没有重复新增同类脚本。此专项结论不表示全量功能或生产切换通过。

## 备份恢复独立复验

新增 `go-backend/internal/auditprobe/migration_test.go`，副本为本目录 `migration_test.go`，SHA-256 为 `57b1774fd926c78587be64e9f0c42c8b3a314b13ab5c8e55b9c583a6ce2fb919`。

- G-A04：备份白名单遗漏 Go 实际写入的 `token_checkin_state.json`，导致备份与恢复均成功却丢失 PAT 账号签到历史。原探针稳定失败，见 `migration-before.jsonl`；实现方补齐 object 白名单后，原探针 race 复验通过，见 `migration-after.jsonl`。
- 同一独立探针验证内容篡改、额外文件、自定义根外路径、已取消上下文和已存在目标，五个子例均拒绝且不发布/覆盖目标。
- Windows 发布使用不替换目标的 `MoveFile`；已有实现方专项验证发布前目标竞态、空目录拒绝替换与取消/硬退出仅遗留未发布私有 staging。此处仅只读复核，不声称在其他平台执行了发布测试。

复验命令：`go test -race -count=1 -json ./internal/auditprobe -run TestMigration -timeout 30s`，exit 0。备份完整性针对清单所列字节和数据契约；清单本身不具备签名认证，不能把哈希核对描述为可鉴别同时重写清单和内容的恶意篡改。
