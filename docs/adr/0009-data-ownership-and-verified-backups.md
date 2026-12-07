# ADR 0009：数据目录独占与可校验备份

日期：2026-11-06。状态：已采纳并实现，当前由 Go 服务和备份工具使用。

## 背景

Go 与 Python 保留同一批 JSON 数据契约，但实例内互斥锁不能阻止两个进程同时修改数据。备份还必须覆盖动态站点账号、签到结果和脚本资产，不能只复制少数固定文件。术语以 [CONTEXT.md](../../CONTEXT.md) 为准。

## 决策

1. 数据根内固定 `.newapi-manager.lock`，永不通过删除文件释放锁。Windows 使用 LockFileEx 对偏移0、长度1加非阻塞独占锁；Unix 使用 flock。进程崩溃由操作系统释放句柄。
2. Go `server.Open` 在读取持久缓存前取得锁，CLI 在取得失败时退出；Close 等待请求、调度、监控、上游收尾后释放。原 Python 也使用同一锁协议，其源码保存在归档标签。
3. 旧版本和绕过服务入口的脚本可能不使用数据目录锁。迁移前先停止旧程序；不要在两处为同一账号同时开启自动任务。
4. 提供 `newapi-data backup/verify/restore`。备份固定业务 JSON、站点声明的根内相对账号/状态文件以及脚本资产；不包含 `.env`、源码、依赖目录。根外路径或链接拒绝处理，不自动改写配置。
5. 清单记录 schema_version、相对路径、文件大小、SHA-256 和顶层数据形状；恢复前完整校验。哈希只证明与清单一致，不是签名或可信来源认证。
6. 备份/恢复目标必须不存在，包括空目录。先写同父目录的私有 staging，成功后用不可覆盖的原子 rename 发布；失败和取消不发布。硬退出可能留下未发布 staging，不自动拾取恢复。
7. 备份包含原始凭据，属于恢复资料，不是诊断脱敏导出。CLI 仅输出数量、字节数和清单哈希。`.env` 及外部运行配置由用户单独保管。

## 验证与边界

Windows 已验证 Go/Python 双向互斥、跨进程争用、崩溃释锁、CLI 备份恢复逐字节一致、损坏与覆盖拒绝。Go 锁支持 Unix 编译，但 Unix 实机未验证；备份原子发布支持 Windows 和 Linux/amd64，其他平台明确返回不支持。普通 Windows 符号链接测试因权限跳过，junction 已实测。

当前实现见 [数据目录锁](../../go-backend/internal/datalock/lock.go) 与 [备份恢复](../../go-backend/internal/migration/migration.go)。原验证记录可用 `git show archive/pre-simplification:docs/reviews/go-management/20261106-followup/report.md` 查看。JSON 长期存储的选择见 [ADR 0014](0014-json-storage-and-server-browser.md)。
