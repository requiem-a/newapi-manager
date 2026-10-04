# R14：已确认结果、持久化与停止边界（F08）

- 日期：2026-10-01；前置：R12/R13
- 依据：修复执行方案 §8（R14）、后续方案 §1.1 F08/F09

## F08 正常查询成功后的最终 flush

**已确认事实（修复前）**：`query_site` 每个账号成功时 `committer.confirm(...)`，但成功路径没有任何 `_commit_pending`/`_flush_usage`（只有 `except BaseException` 分支有）。实测 HTTP 200/success、内存 `used=7/quota=42`，磁盘与新服务读回仍 `used=2/quota=100`、`dirty=true`。

**变更**（`backend/query.py`）：`except BaseException` 只置 `raised=True` 并原样重抛；`finally` 内层 `try/finally` 统一执行 `_commit_pending` + `_flush_usage`，三条路径（正常/取消/异常）共用同一提交点。放在内层 `finally` 的理由：健康结束态写盘抛错时仍提交并落盘已确认用量（外层 finally 的 health 写不会跳过用量责任）。批量语义保持：`confirm` 已在单项成功点认领，`commit_pending` 幂等，`UsageService.flush` 有 dirty 检查 → 一批一次写。

**验证**：`tests/test_r14_query_flush.py`（7 条：直调读盘+新实例读回；真实 app HTTP 成功后**退出 lifespan 前**读盘并用独立子进程读回；100 账号恰好 1 次用量写 + `used0` 稳定；两次同站查询 used/quota 更新且 `used0` 保持；取消路径已确认账号落盘 + 健康结束态含已完成列表；写失败明确抛出且无 `.tmp` 残留、可重试；健康写失败不跳过用量落盘）。修复前 6 failed / 1 passed；修复后 7 passed。独立复验：原 `query-success-flush` 探针 `target_passed=true`、`usage_dirty_after_success=false`。

## F09 跨线程确认与轮次编号（R14-b）

**变更**：`backend/infra/ledger.py` 增加显式 `CommitOutcome`（committed/rejected/failed/missing）与 `valid_run_token`；`backend/services/observations.py` 增加 `DatedUsageRecorder`（迟到观测按 `Observation.date` 落桶，日期非法/超窗/未来明确拒绝并留诊断，同站点同账号名换身份时重置 `used0`）、显式轮次 token 契约（空/未知 token 不再提交全部轮次，无法判定时记 `ambiguous_commits` 并拒绝）、`handoff_context()` / `make_repository_validator()`，并把 commits/dropped/failures/flush_failures 分列。

**接线（本轮完成）**：默认提交点显式传 `usage_service`（否则 lambda 无法识别实例）；`backend/app.py::_release_round_lease` 改用 `committer.handoff_context()`（带本轮 `persist_prefix`，延后清理只提交本轮登记项）；退出钩子加 `_monitor_service().shutdown_sends(SMTP_SHUTDOWN_TIMEOUT)`。

## SMTP 停止与关闭接管（R14-b）

**变更**：`backend/monitor.py` 增加 `SendTracker.submit`（提交+登记同一锁边界，消除「已提交未登记」缝隙）、`begin_stop` 对未开始项尝试 `raw.cancel()` 并报告事实、`MonitorService.shutdown_sends(timeout)`（关入口 + 有界等待，不取消 server task、不撤销在途发送）；`backend/infra/pool.py` 的独立设施改为带在途计数的 `TrackedPool`，新增 `independent_in_flight` / `drain_independent_pool`。

**验证**：`tests/test_r14b_identity_date.py`（19 条）与 `tests/test_r14b_smtp_stop.py`（4 条）。修复前 20 failed / 3 passed（3 条为回归守卫）；修复后 23 passed。

## 迁移的既有测试

`tests/test_remediation_cancellation.py::test_C05_跨日与换身份不继承已确认成功`：日期由硬编码 `2026-01-01/02` 改为相对当天（昨天/今天），并补「昨天按原日期落桶、当天换身份重置基线」断言。原硬编码日期在新语义下落在 90 天保留窗口外而被明确拒绝 —— 那是正确行为，不是本用例要验的跨日语义；用例目标（claim id 带日期与身份、跨日/换身份不互相顶掉、同日同身份幂等）**未削弱**。

## 未验证

跨午夜以「迟到观测 + 昨天日期」验证，未推进系统时钟；`checkin.py:990/627/1422` 的 `identity=name` 与 `checkin.py:1937` 绕过 committer 的直接记账**未在本批修复**（不属本批文件范围），登记为已知遗留（见 R16 §6）。
