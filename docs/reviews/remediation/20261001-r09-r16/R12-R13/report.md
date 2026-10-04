# R12—R13：资源归属、取消收尾、恢复与共享回收（F03/F04/F05/F06）

- 日期：2026-10-01；前置：R11
- 依据：修复执行方案 §6（R12）、§7（R13）、独立复验 §2 F03—F06、难点修复交接

## 归属与状态

F03/F04/F05 的实现与证据由 2026-09-30 的难点修复交接批完成（`source-delivery`，691 passed），本轮**不重写**，只在修复后源码上重跑独立探针复核并补 F06。

## F03 真实操作所有权

探针 `lifecycle-probe/lifecycle_probe.py ownership`（真实 `newapi.request`，仅替换 Session 传输）：修复后 `app_in_flight=1 / default_in_flight=0`，`release` 报告 `drained=false / pending=true / timed_out=true`，worker 仍被 coordinator 持有 —— 修复前的缺陷断言（`app_in_flight=0 / default_in_flight=1` 且 `drained=true`）失败。

## F04 整轮出口责任

探针 `timeout`：worker 未放行时 `coordinator().wait_idle(2)` 返回 False（Job 仍持有 raw Future），修复前的「worker 未结束即 restore_start 且 coordinator 空闲」断言失败。

## F05 最后租约与共享回收

探针 `two-app-timeout`：A 超时收尾后 `B_lease_active=true / B_session_closed=false / shared_pool_destroyed=false / old_pool_shutdown=false`，`final_lease=false / global_reclaimed=false` —— 修复前「B 的 Session/pool 被回收」断言失败。

## F06 恢复失败的责任移交（本批修复）

**已确认事实（修复前）**：`_MihomoSwitcherBase.restore()` 返回的布尔结果在 `_reveal_accounts_impl` 的 finally 中被丢弃；轮换结束时 `RestorePlan.run_sync()` 只按恢复 PUT 的 HTTP 状态判成功，PUT 被接受但节点仍在 candidate 时 `plan.touched` 被清、不产生 RecoveryRecord、门禁仍开。实测：第一次 `keys_list` 返回后 `gate_record=None / gate_available=true / node=candidate`，第二次 `keys_list(refresh=True)` 直接在 candidate 上发业务 GET。

**变更**（`backend/services/keys.py`）：新增 `_MihomoSwitcherBase._plan_restore_call()` —— 只在「PUT original 且响应 <300」之后用同一次注入的控制器能力做一次 `GET` 核对，只有 `now == original` 才把成功响应交回 `run_sync()`，否则返回 `None`（`run_sync` 判失败 → `CleanupJob._mark_recovery` → `EgressGate.mark`）。整个恢复仍只发**一次** PUT，`RestorePlan.run_sync` 是唯一 PUT 发出点。`_select` 在托管轮换内把 `plan.controller_call` 换成该核对包装；`restore()` 在托管轮换下同步 `plan.touched`（成功才清）。

**验证**：`tests/test_r13b_restore_handoff.py`（5 条：失败恢复→门禁关闭+后续 egress 被拒+直连仍可用+`ensure_recovered` 清门禁；无 touched 无记录；恢复成功无记录且只一次 PUT；先不可核对→GET/PUT/GET 清门禁；重复取消+worker 阻塞仍留责任）。独立复验：原 `keys-restore-probe.py` 的第二次请求现在抛 `EgressRecoveryRequired: previous rotation requires recovery`。

## 未验证

真实 mihomo 控制器未访问；「PUT 2xx 但节点未切回」用虚构控制器模拟；R13 的其余必验矩阵（最后租约与新 acquire/submit 竞争等）由交接批的 `test_hard_ownership` / `test_hard_cleanup` / `test_remediation_resource_lease` 覆盖，本轮以全量回归确认未被本轮改动破坏。
