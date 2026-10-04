# R06 报告：保留已确认结果，等待真实线程结束后收尾

- 批次：R06（前置 R03、R05；R02/R04-b…f 保持）
- 日期：2026-09-29
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（未提交的 PY00—08 + R01—R05 即被测对象）
- Python：`<worktree>/.venv/Scripts/python.exe` = **3.12.11**（pytest 9.0.2，ruff 0.14.14）
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 工具，未改动）
- 已知 quirk（同前几批）：运行器默认虚构 mihomo 配置带 `external-controller`，会让密钥全量揭示路径真去读控制器并被守卫拦下；全部运行器命令都显式传 `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`。

## 0. 结论先行

- **R06 门槛通过**：
  - 独立取消探针（`zcode_cancel_probe.py`）**after = `usage_keys_after_cancel: ["zcode_cancel_site:a1"]`、
    `health_running: false`**（before 为 `[]` / `true`）；
  - S05 同场景复验（`s05_repro.py`）：`closed_while_running: [false]`（旧证据为 `[true]`），
    事件顺序从 `request-start → session-close` 变成 **`worker_start → worker_end → restore_start → session_close`**；
  - 全量套件 **654 passed / 0 failed**（批前 630），运行器与直连 venv 各一次，exit 0，`guard_verdict=pass`；
  - Ruff 两条 `--no-fix` 命令退出码均 **0**；
  - §R06.6 的 C01—C10 由 `tests/test_remediation_cancellation.py`（11 条）与
    `tests/test_remediation_resource_drain.py`（13 条）逐条覆盖。
- 未能满足的要求：**无**。有两处按计划允许的**较小等价实现**，逐条对照见 §7。
- 一处测试迁移：`tests/test_py07_lifecycle_resources.py` 的两条 PY07-E 断言编码的是 R06 明确要修掉的旧行为
  （超时后 `shutdown(wait=False)` + 无条件关 Session），按新契约重写（§5.3）。

---

## 1. 范围

按执行手册 §R06.1—§R06.6 实施。两条被本批闭合的缺陷：

| 编号 | 现象 | 本批结论 |
| --- | --- | --- |
| SPEC-S06 / PY06-D | 站点查询一个账号成功后取消：用量未落盘、健康停在 `running=true` | **已修**（探针 after 见 §4） |
| SPEC-S03 | fast/slow/预探测取消后运行态不收尾、原节点未恢复 | **已修**（C01/C02/C03 用例） |
| S05 [P2] | 超时后关闭仍在途请求使用的 Session | **已修**（S05 复验见 §4.2） |

---

## 2. 改动文件

产品代码（14 个改动 + 3 个新增）：

| 文件 | 改动 |
| --- | --- |
| `backend/infra/lease.py` | S05 修复（在途计数是唯一排空判据、超时绝不关 Session/池）、`submit_cleanup`（§R06.4 第 4 步）、`handoff_timeout`、`acquire` 的 `ensure_recovered` + 旧 generation draining 门禁、`attach_restore_plan` |
| `backend/infra/cleanup.py` | **新增**：`RestorePlan` / `RecoveryRecord` / `EgressGate` / `CleanupJob` / `CleanupCoordinator`（惰性非 daemon 线程 + Queue）/ `await_protected` / `drain_report` |
| `backend/infra/ledger.py` | **新增**：`Observation` / `CompletionLedger`（受锁登记 + 认领标记防重复记账） |
| `backend/infra/pool.py` | `TrackedPool`（在途计数）、`pool_in_flight()` |
| `backend/services/observations.py` | **新增**：`ObservationCommitter`（每轮 run token + 受锁提交 + `commit_pending`） |
| `backend/runtime.py` | `AppRuntime.observations`、`current_observations()`、`current_cleanup()` |
| `backend/query.py` | 单项确认钩子（`_confirmed` 在每个单项任务内确认）、`query_site` 的取消落盘与结束态、`rotator.start()` 纳入保护区、`_restore_rotator` 受保护恢复、`RestorePlan` 填写与 `retain_restore_responsibility` |
| `backend/checkin.py` | slow 收尾移入 `finally`（含 `finished_at`/`save`）、fast 收尾移入 `finally`、AnyRouter/通用站点预探测纳入保护区、单项 `_confirm_usage`、`_safe_flush`/`_report_flush_failure` |
| `backend/usage_schedule.py` | 快照逐桶单项确认 + 取消时 `commit_pending`/flush |
| `backend/monitor.py` | `SendTracker`（等待者结束与同步发送结束分别管理）、`monitor_stop` 关新发送入口 |
| `backend/app.py` | 退出顺序加「先停提交入口」、租约收尾上下文（`handoff_context`）、`release` 移交 |
| `backend/upstream.py` | `release_resources` 超时移交、报告 `pending` |
| `balance_server.py` | 确认提交点装配（`_observations`/`_configure_observations`）、三个域依赖集合补 `committer` |
| `tests/test_py07_lifecycle_resources.py` | 两条 PY07-E 断言按新契约重写（见 §5.3） |

测试新增：`tests/test_remediation_cancellation.py`（11）、`tests/test_remediation_resource_drain.py`（13）。

---

## 3. §R06.1 逐位置对照表

| 计划位置 | 迁移前缺口 | 本批改法 | 证据 |
| --- | --- | --- | --- |
| `query._run_with_rotation` / `login_accounts_balances` | 成功回调/记账在整批 `gather` 之后 | 批内每个单项任务内部做「await → 确认钩子（`_confirm_balance_row` → `completion ledger` + 受锁合并）」；`login_accounts_balances` 的 `finally` 提交尚未认领项并 flush | `test_C04`、`test_PY06A_账密余额入口…`、`test_PY06D_账密余额100账号批次用量只写一次` |
| `query.query_site` | `running=False` 只在 `gather` 成功后；取消丢已完成列表 | 单项成功点 `committer.confirm`；`finally` 里无论正常/取消/异常都写健康结束态（取消用已完成列表作为最终结论） | 探针 after、`test_C04_站点查询单项成功后取消…` |
| `usage_schedule.take_daily_snapshot` | 多桶确认在最后 | 逐桶 `_collect`（单项确认）+ 正常批尾 `_save_confirmed_snapshot` 一次落盘；取消时 `finally` 提交尚未认领项 | `test_C04_快照部分完成后取消…`、`test_PY06B_跨站同名与两次观测的used0基线` |
| checkin fast | `running=False`/`finished_at`/`save` 在 `finally` 之外 | `_cleanup_login_fast` 在 `finally` 内执行；单项成功点 `_confirm_usage` | `test_C01`、`test_PY05H_fast请求内await路径…` |
| checkin slow | 同上（`st['current']`/`next_at`/`finished_at` 在 finally 外，缩进 bug） | `_cleanup_login_checkin` 在 `finally` 内执行 | `test_C02`、`test_PY05F_慢速签到运行标记与重启复位` |
| checkin AnyRouter / 通用站点预探测 | 预探测在保护区外；`_finish()` 在保护区外 | 状态登记后立即 `try`，预探测与 `gather` 都在内；`finally` 调 `_finish()` | `test_PY05A`/`test_PY05B`、`test_C04` |
| `query.rotator.start` | prepare 已切出口的取消无恢复责任 | `start()` 与 `next_ip()` 同在一个 `try/finally`；恢复经 `await_protected`；`rotator_restore_pending` 置位直到恢复成功 | `test_C03_prepare后取消仍恢复原节点…`、`test_PY03E_*`（5 条） |
| `monitor` SMTP | 等待者结束与同步发送结束混在一起 | `SendTracker` 显式登记原始 Future；`stop` 关登记入口；`wait_for_sends(timeout)` 有界等待 | `test_C10_*`（2 条）、`test_PY06E_停止时SMTP已在途…` |

**completion ledger 的输入约束**：只接收 `Observation`（已解码、带 `provider`/`name`/`used`/`quota`/
`date`/`identity`/`auth`）。所有确认点都在**既有业务解码之后**调用（`r['used']`/`r['quota']` 已经
是 round 过的领域值），因此不存在「凭 HTTP 200 编造成功」的路径；无法确认的原始响应不登记，
沿用既有失败/错误语义（未新增持久化 `unknown` 枚举）。worker 迟到返回的观测按
`date`/`identity` 参与 claim id（`claim_id_for`），跨日/换身份不继承。

**认领标记防重复记账**：`CompletionLedger.confirm` 登记 → `commit` **认领并取走**后才调受锁合并方法。
正常协程在单项成功点提交后条目已不在 `pending()` 里，延后清理只提交尚未被认领的项。
`used0` 仍由用量服务按「当天第一次观测」确定（`test_C05_used0固定为当天首次观测`）。

**同日同身份 signed/already 不被降级**：该规则在既有 `_confirmed_checkin` / `_persist_checkin_confirmations`
路径上，本批未改动；R06 的 claim id 也只影响用量观测，不参与签到状态。

---

## 4. 独立探针 before / after

### 4.1 取消探针（SPEC-S06 / PY06-D）

探针：`C:/Users/ytz/.codex/remediation/20260928/zcode-verify/zcode_cancel_probe.py`（**未改动，只读**）。
环境：虚构 `AUTH_USERNAME`/`AUTH_PASSWORD`、绝对 `NEWAPI_DATA_DIR`、虚构 `MIHOMO_CONFIG`、
`PYTHONPATH` = 源码根（与运行器同一环境契约）。

| 字段 | before（`data/zcode-cancel-r06-before-result.json`） | after（`data/zcode-cancel-r06-after2-result.json`） | after（运行器，`data/zc-r06-probe/out/zcode-cancel-result.json`） |
| --- | --- | --- | --- |
| `usage_keys_after_cancel` | `[]` | `["zcode_cancel_site:a1"]` | `["zcode_cancel_site:a1"]` |
| `health_running` | `true` | `false` | `false` |
| `health_total` | 2 | 2 | 2 |
| `health_results_count` | 1 | 1 | 1 |

> 门槛要求「成功账号的用量已持久化且 `health_running: false`」—— 三条 after 观测全部满足。

### 4.2 S05 同场景复验（本批新建的对照探针）

探针：`C:/Users/ytz/.codex/remediation/20260928/zcode-verify-r06/s05_repro.py`（本批新增，独立于产品代码）。
复现原审查证据 `probes/lifecycle/probe-final-resources-timeout.json` 的场景（受控同步请求 → 取消等待者 → 收尾），
并补「恢复是否晚于 worker 结束」的屏障观察。

| 观察点 | 旧证据（`probe-final-resources-timeout.json`） | 本批（`data/zc-r06-s05/out/s05-result.json`） |
| --- | --- | --- |
| `thread_future_running` | `true` | `true`（不变：取消协程不等于线程结束） |
| `closed_while_running` | `[true]` | **`[false]`** |
| `events` | `request-start → session-close` | `request-start`（收尾时不关）；放行后 `request-done → session-close` |
| `release_report.sessions` | `closed: 1`（在途时关） | `closed: 0, skipped_reason: raw-in-flight` |
| `release_report.pending` | 未区分 | `true` + `handoff` |
| 恢复顺序 | 不适用 | `worker_start → worker_end → restore_start → session_close`（`restore_after_worker_end: true`） |

`resources-normal` 场景（放行在超时前）：`drained: true`、`sessions.closed: 1`、`closed_while_running: [false]`，
即正常路径的「关池 → 关 Session」顺序逐字保留。

**S05 新旧分类**：审查要求「只有补同场景 baseline 对照后才能更改新旧分类」。本批提供的是**修复后**
同场景对照（旧证据 vs 本批），证明缺陷已闭合；**本报告不改 S05 的「可能为新增问题」分类**，
只记录闭合事实（旧证据本身没有 baseline 执行级对照，无法据此重判新旧）。

---

## 5. §R06.2—§R06.5 落点

### 5.1 §R06.2 清理边界

| 条 | 落点 |
| --- | --- |
| 1. 取得运行编号/操作权后立即 `try/finally`，prepare/preflight/首个 await 都在内 | `query._run_with_rotation`（`rotator.start()` 进 `try`）、`checkin.run_login_checkin`、`login_checkin_fast`、`run_anyrouter_checkin`、`run_newapi_checkin`（预探测进 `try`） |
| 2. 普通异常与 `CancelledError` 都清理；取消在登记/清理移交后重抛；守卫异常不被吞成账号失败 | 各处 `finally` 不 `return`/不 `except Exception`；`run_newapi_checkin` 的 `isinstance(r, BaseException)` 分支保留（守卫异常继续 `raise`） |
| 3. 只清本运行编号的 running/task/current/next_at，按原结构设 `finished_at`，内存+磁盘，不改五种状态 | `_cleanup_login_checkin` / `_cleanup_login_fast` / `_finish()`（站点/AnyRouter）；`task` 仍不落盘（`checkin_state.save` 剔除） |
| 4. 写盘失败明确报告；某步异常不跳过其他责任；原异常与清理异常都保留 | `_safe_flush` 返回失败描述 → `_report_flush_failure` 写日志+状态字典；不重抛（避免顶掉正在传播的原异常）。`test_C09_flush异常不跳过运行态复位与落盘` 验证 |
| 5. 有 raw work 在途时标业务取消但旧 operation 仍占资源；新同类运行不抢出口；重复 cancel 不撤销唯一收尾 | `QueryService.rotator_restore_pending` + `cleanup.await_protected` + `release` 超时移交（租约保持登记）。`test_C03_普通异常…`、`test_C09_重复cancel不撤销唯一收尾责任` |

### 5.2 §R06.3 单一共享池 / §R06.4 关闭顺序

- **§R06.3 接口**：`acquire` / `submit` / `run` / `begin_stop` / `finish_operation` / `release` 在 R04-c 已实现，
  本批补齐异常路径所需的 `submit_cleanup`（§R06.4 第 4 步：停止业务后仍允许内部收尾提交）与
  `attach_restore_plan`。`run` 仍是 `shield(wrap_future(raw))`，raw Future 强引用在 `ResourceOperation`。
- **`run_in_executor` 盘点**（全仓扫描，含默认 executor）：`backend/system.py`（本地文件探测 →
  `submit_independent`）、`backend/monitor.py`（SMTP → `submit_independent` + `SendTracker`）、
  `backend/services/keys.py` / `backend/query.py` / `backend/providers/*` / `backend/upstream.py`
  （HTTP/WAF/探测/切换/恢复 → 租约 `run_operation`/`deps.run`）。**没有**新增 `run_in_executor(None, …)`；
  池仍是进程唯一、惰性创建、容量不扩大（`UPSTREAM_POOL_SIZE` 未改）。
- **共享池 Session 缓存键**：`http.session_key(base, scope)` 带出口代数；`_get_cffi_session` 传当前租约
  `session_scope`（`app:<id>/lc:<round>`）。`test_R04C_Session缓存键包含租约与认证上下文` 保持通过。
- **一次性 Session**：`upstream.get_waf_cookies` 与 `newapi.proxied_request` 的 Session 由同步 worker
  `try/finally` 关闭（既有）；`test_C06_一次性Session在worker内请求完成后关闭` 断言 close 晚于请求完成。
- **§R06.4 顺序**：`app._lifespan` 的退出改为「先 `operations.begin_stop()`（停提交入口）→ 收束受管任务 →
  宿主 shutdown（flush）→ `lease.release()`（等 raw 真正结束 → 恢复由业务 finally/协调者完成 → 关闲置
  Session → 关池）」；**不在 restore 之前 shutdown**（`test_PY07E_取消等待者在途线程请求仍按顺序回收`
  断言在途时 `pool-shutdown-enter(wait=True)` 不出现）。`shutdown(wait=False)` 的返回不再被当排空
  （排空一律读 `TrackedPool.in_flight()`）。

### 5.3 测试迁移（唯一一条）

`tests/test_py07_lifecycle_resources.py` 的 `test_PY07E_取消等待者在途线程请求仍按顺序回收` 与
`test_PY07E_有界等待超时不无限挂住退出`：原断言要求「超时后 `shutdown(wait=True)` 已进入 / `wait=False`
已返回 / `sessions.closed == 1`」。**这正是 S05 缺陷的形态**（在途时关 Session），因此按 §R06.4/§R06.5
重写为：在途时**不得**关 Session、不得关池、不得宣布已排空（`pending`/`raw-in-flight`）；放行后由
协调者完成「关池 → 关 Session」，并断言 `request-done < pool-shutdown-exit < session-closed`。
**没有删除任何业务断言**（「取消等待者 ≠ 线程请求结束」「按顺序回收」「有界等待不挂住退出」逐条保留），
只是把判据从旧顺序换成计划要求的顺序。

---

## 6. §R06.6 C01—C10 结果

`tests/test_remediation_cancellation.py`（11 条）+ `tests/test_remediation_resource_drain.py`（13 条），全部通过。

| 用例 | 触发 | 断言要点 | 结果 |
| --- | --- | --- | --- |
| C01 fast | 真实 `task.cancel()`；A 成功、B 阻塞在 await | A 的 `agentrouter:c01-a` 完整读盘（`used 7.0/quota 42.0/used0 7.0`）、`status=signed`、磁盘 `running=False`、`finished_at` 有值、`current/next_at=None`、代理已恢复、可再启动 | pass |
| C02 slow | 取消真实后台 task（`task.cancel()`，不是 `running=False`） | 内存+磁盘 `running=False`、`finished_at` 有值、已成功结果与用量落盘、registry/task 归属（取消后从受管表注销）、可再启动 | pass |
| C03 prepare/preflight | `rotator.start()` 内已切节点后取消 / 普通异常 / 恢复失败 | 取消与异常都恢复 `original`；恢复失败时 `rotator_restore_pending` 保持 `True`（责任不丢、不提前释放） | pass（2 条） |
| C04 query/snapshot | 单项成功后整批取消 | `c04:a1` 用量落盘；健康 `running=False` 且已完成列表保留（不称「无已确认项」）；快照第一个桶的条目落盘 | pass（2 条） |
| C05 并发确认 | 4 线程并发成功/失败确认；跨日/换身份；重复确认；未配置提交点 | 只提交成功项（失败不产生确认）、同轮重复确认只记 1 次、跨日/换身份不继承、`used0` 固定首次观测、未配置时不伪造成功 | pass（4 条） |
| C06 in-flight | `threading.Event` 证明 `worker_start`，再取消 await | worker 放行前**无** `session_close`、**无** `restore_start`；超时报告 `pending` + `handoff`；放行后 `worker_end < session_close`；一次性 Session 在请求完成后关闭 | pass（3 条：含 cancellation 文件 1 条） |
| C07 timeout | 超 drain → 退出原 app loop → 放行 worker | `pending` 报告；loop 退出后协调者仍恢复/flush/关闭；池引用在收尾前不变（无新池偷跑）；`recovery_required` 保留 + 门禁拒绝业务租约 + `ensure_recovered` 解除；恢复超时但 raw 在途时不发第二次 | pass（3 条） |
| C08 两 app | 关 A 而 B 持租约/正在请求 | B 的 Session 不关、池不换、`shutdowns == []`；最后租约退出才全局回收（池被替换）；真实 lifespan + 真实 HTTP 验证 B 仍 200 | pass（2 条） |
| C09 异常 | worker 异常、flush 异常、重复 cancel、close 时 spawn | worker 异常仍 `drained=True` 且 Session 被关、异常可从 Future 取出；flush 异常不跳过运行态复位与落盘且明确报告；重复 cancel 不撤销收尾（`protected_pending` 仍在，放行后执行到底）；close 期间 spawn 抛 `RuntimeError` 且 coroutine 被关闭 | pass（4 条） |
| C10 SMTP | 停止前未开始 vs 已开始 | `stop` 关登记入口（`accepting=False`）；停止后不再调度新发送（`start()` 返回 False）；已开始的发送在 tracker 里可见（`in_flight()==1`）并在放行后结束（`completed==1, pending==0`），不被撤销 | pass（2 条） |

**事件顺序记录**：`test_C06_屏障worker未结束前不关Session不恢复放行后收束` 与
`test_C07_超时退出原loop后协调者仍恢复落盘并关闭` 都断言 `worker_end` 早于 `session_close`；
`restore_start` 早于 `session_close` 且晚于 `worker_end`（S05 复验探针 §4.2 给同一结论）。
`restore` 完成后才释放出口权：`release` 超时路径把 `RestorePlan` 交给协调者，由协调者恢复成功后才
`_sync_finalize_sessions_and_pool`（关 Session / 关池 / 注销租约）。
**无 touched 时不得凭空恢复**：`RestorePlan.active()` 为假直接跳过（`test_C07` 的
`restore_events == []` 与 `test_R03_全部False时零代理重试零探测零恢复且代数不变`）。

---

## 7. §R06.5 的较小等价实现：逐条责任对照

本批按计划采用**完整形态**（惰性非 daemon 线程 + Queue 的进程级 `CleanupCoordinator`），不是更小的替代。
以下逐条对照计划 §R06.5 的九条责任与「draining / recovery_required 区分」：

| # | 计划责任 | 落点 | 证据 |
| --- | --- | --- | --- |
| 1 | 所有者接收 raw Futures / ledger / 最小持久化能力 / lease / RestorePlan 并强引用；原 app 停新工作、不关在用 Session、不切出口 | `CleanupJob.__init__`（`raw_futures`/`ledger`/`persist`/`lease`/`restore_plans` 全部强引用）+ `handoff_timeout`；`release` 超时路径**不 close 任何东西** | `test_C06`、`test_C07`、§4.2 |
| 2 | 所有权用 `threading.Lock` 保护的 token/状态；不依附已退出 loop 的 asyncio.Lock；取消等待者不释放持有者 | `CleanupJob.owner_token`（`app/lifecycle/reason`）+ `CleanupCoordinator._lock`；租约登记用 `_lease_lock`；`release` 只 `begin_stop` 不释放持有 | `test_C07`（loop 已退出后仍收尾）、`test_C09_重复cancel…` |
| 3 | 等业务 raw Futures 结束后经 cleanup-only submit 在原池恢复并等 raw 结果；最终 flush/释放与 `pool.shutdown` 在池外 | `CleanupJob.run` 的 `_wait_raw_futures` → `_run_restores`（`submit_cleanup`）→ `_persist_deferred` → `_finalize`（在协调者线程里 `shutdown(wait=True)`，不在池内工作线程） | `test_C07`、`test_PY07E_*` |
| 4 | 延后提交观测用同步、实例明确、受锁保护接口；配置/身份重查可用；不持整个 app、不依赖已关 loop | `ObservationCommitter.commit`（`threading.Lock`）+ `CleanupJob.persist`/`validate`（登记时按实例捕获，只存实例方法）；`persist_prefix` 限定本轮的 run token | `test_C04`、`test_C07` |
| 5 | DrainReport 区分 completed/pending/recovery_required/persistence_failed，列 operation ID、计数、时间、非秘密诊断 | `CleanupJob.report()` + `cleanup.drain_report()`；`lease.release` 报告 `pending`/`recovery_required`/`persistence_failed`/`handoff` | `test_C07_恢复失败保留recovery_required…`（断言报告里无 `secret`） |
| 6 | 最后 lease 超时后旧 generation 保持 draining；新生命周期不复用旧池、不另开池争用出口 | `lease._draining_pools` + `acquire()` 的 `wait_pool_idle` 门禁（等不到就抛 `EgressRecoveryRequired`）；`_pool` 引用在 draining 期间不动 | `test_C07`（`pool_in_flight`/池引用不变）、`test_C08` |
| 7 | 正常 bool 恢复成功按原语义完成、不无条件加 GET；失败/不确定/超时保留 `recovery_required` 与 original，门禁覆盖业务提交；`ensure_recovered` 在业务 acquire 之前 | `RestorePlan.run_sync`（只发一次 PUT，成功才 `bump_exit_generation`）；`EgressGate.mark/ensure_recovered`（先 GET，已是 original 直接解除，否则最多一次 PUT+核对）；`lease.acquire` 先 `ensure_recovered` | `test_C07_恢复失败保留recovery_required并门禁业务提交` |
| 8 | 恢复请求自己超时但 raw 仍在途时先等它结束，不立即发第二次；Session 等恢复结束后才关 | `CleanupJob._run_restores` 等 raw 结果（`restore-pending` 步骤），`_finalize` 在恢复之后 | `test_C07_恢复超时raw仍在途时不发第二次恢复` |
| 9 | 所有 HTTP/控制器/SMTP 设置有效请求超时 | 控制器 `_mihomo_call(timeout=8)`、`http.get_session(timeout=30)`、`smtplib(timeout=30)`（既有，本批未改） | 既有断言 + `test_C10` 的有界等待 |
| — | 区分 draining 与 recovery_required；后者移交最小 RecoveryRecord、保存失败报告后结束 Job；空队列 coordinator 退出；退出不清恢复记录；acquire 与恢复不互相等待 | `CleanupJob._mark_recovery` → `EgressGate.mark`（记录保留到 `ensure_recovered` 成功）；coordinator 在 `_jobs` 空时退出；`ensure_recovered` 用登记时捕获的同步控制器调用，不先要业务 lease | `test_C07_恢复失败…`（`gate.current() is not None` 保留）、`test_C07` 的 `wait_idle` |
| — | 「原 app loop 退出后仍最终关闭」 | `test_C07_超时退出原loop后协调者仍恢复落盘并关闭`：`asyncio.run(release)` 已返回（loop 关闭）后才放行 worker，协调者仍完成 Session 关闭与池回收 | pass |

---

## 8. DrainReport 字段语义

`lease.release()` 报告（既有键只增不改）：

| 字段 | 语义 |
| --- | --- |
| `drained` | 本租约登记的原始 Future **全部真正完成**（`future.done()` 现读，不是协程状态） |
| `timed_out` | 有界等待内未排空 |
| `pending` | `timed_out` 的等价布尔（**不是**全部释放；旧 operation 仍占资源） |
| `in_flight` | 收尾时刻仍未完成的原始 Future 数 |
| `final_lease` | 除本租约外没有别的租约且无待完成收尾 Job |
| `global_reclaimed` | 是否走了进程级回收（等池排空 → 关 Session → 关独立同步设施） |
| `pool` | `{drained, timed_out, pending, waited_seconds, timeout[, error]}` |
| `sessions` | `{closed, skipped, threads, errors[, skipped_reason]}`；`skipped_reason='raw-in-flight'` 表示**有意不关** |
| `sync_io` | `{shutdown: bool}` |
| `handoff` | 超时移交凭证：`{job_id, raw_futures, restore_plans}` |
| `recovery_required` | 是否留下 `RecoveryRecord`（出口状态未知，门禁生效） |
| `persistence_failed` | 延后落盘失败列表（非秘密字符串） |
| `error` | 拒绝全局回收的原因（诊断；不含秘密） |

`CleanupJob.report()` 另有 `completed` / `pending` / `recovery_required` / `persistence_failed` /
`operation_ids` / `raw_in_flight` / `steps`（步骤时间线）/ `errors` / `recovery`（非秘密摘要）。
**秘密（控制器 secret、cookie、token、密码）不进任何报告**（`test_C07_恢复失败…` 显式断言）。

---

## 9. 命令、退出码与产物

cwd 除注明外均为 `C:/Users/ytz/.codex/remediation/20260928`；解释器
`<worktree>/.venv/Scripts/python.exe`（3.12.11）。冻结源码副本 `source-fixed-r06`
（600 文件 / 7192981 字节，`29226ab…+dirty`，清单 `source-fixed-r06-manifest.json`）。

| # | 命令 | 输出 | 退出码 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | `build_source_copy.py --repo <worktree> --dest <abs>/source-fixed-r06 --manifest <abs>/source-fixed-r06-manifest.json` | — | **0** | 600 文件 / 7192981 B |
| 2 | `run_python.py --source <abs>/source-fixed-r06 --data <abs>/data/zc-r06-gate --guard-log <abs>/guard/r06-gate.jsonl --env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml pytest tests/test_remediation_cancellation.py tests/test_remediation_resource_drain.py -q` | `commands/r06/gate-new.txt` | **0** | **24 passed**；guard pass |
| 3 | 同 #2，测试集 = 任务书要求的 11 个文件（`--data data/zc-r06-required`，`guard/r06-required.jsonl`） | `commands/r06/required.txt` | **0** | **152 passed**；guard pass |
| 4 | 同 #2，`pytest tests/ -q -ra`（`--data data/zc-r06-full`，`guard/r06-full.jsonl`） | `commands/r06/full.txt` | **0** | **654 passed**；guard pass；`VERDICT=pass` |
| 5 | `<venv>/python.exe -X utf8 -m pytest tests/ -q`（直连 venv，worktree） | 见 §0 | **0** | **654 passed** |
| 6 | `<venv>/python.exe -X utf8 -m ruff check --no-fix backend/ balance_server.py` | `commands/r06/ruff-product.txt` | **0** | `All checks passed!` |
| 7 | `<venv>/python.exe -X utf8 -m ruff check --no-fix tests/` | `commands/r06/ruff-tests.txt` | **0** | `All checks passed!` |
| 8 | 取消探针（worktree 直跑，before） | `data/zcode-cancel-r06-before-result.json`、`commands/r06/` | **0** | `usage_keys=[]`, `health_running=true` |
| 9 | 取消探针（worktree 直跑，after） | `data/zcode-cancel-r06-after2-result.json` | **0** | `usage_keys=["zcode_cancel_site:a1"]`, `health_running=false` |
| 10 | 取消探针（运行器，`script` 模式） | `commands/r06/probe-runner2.txt`、`data/zc-r06-probe/out/zcode-cancel-result.json` | **0** | 同 #9；guard pass |
| 11 | S05 复验探针（worktree 直跑） | `data/s05-repro-r06-result.json` | **0** | `closed_while_running: [false]`；`restore_after_worker_end: true` |
| 12 | S05 复验探针（运行器，`script` 模式） | `commands/r06/s05-runner.txt`、`data/zc-r06-s05/out/s05-result.json` | **0** | 同 #11；guard pass |

- 守卫日志：`guard/r06-gate.jsonl`、`r06-required.jsonl`、`r06-full.jsonl`、`r06-probe.jsonl`、
  `r06-probe2.jsonl`、`r06-s05.jsonl` —— 六份均 `guard_verdict=pass`
  （install/finish/child-records/env/source-readonly）。
- **未执行**：`tests/test_waf.py`（手工网络脚本，项目默认排除，同前几批）。
- **失败**：0。

---

## 10. 回退包

位置：`C:/Users/ytz/.codex/remediation/20260928/rollback/R06/`
（`MANIFEST.json` + `files/` 下 15 个批前文件的实际内容）。

- 每个条目记录：相对路径、字节数、SHA-256、批前 git 状态（`modified-uncommitted` / `untracked`）、
  批后字节数/SHA-256、`changed` 布尔。20 条中 **16 条确有改动**（4 条：`backend/infra/http.py`、
  `backend/infra/operations.py`、`backend/services/usage.py`、`backend/services/health.py` 未改，
  但为完整性一并快照）。
- **R06 新增（回退时删除）**：`backend/infra/cleanup.py`、`backend/infra/ledger.py`、
  `backend/services/observations.py`、`tests/test_remediation_cancellation.py`、
  `tests/test_remediation_resource_drain.py`。
- 诚实说明：`tests/test_py07_lifecycle_resources.py` 的批前副本取自 `rollback/R05-cont/`（R06 开工前
  的同一文件，已核对含 R05 的旧断言「超时分支同样要回收已拥有的 Session」）；本批开工时该文件在
  工作树里未被改动，因此这份副本就是批前内容。

---

## 11. 未执行 / 偏离 / 诚实边界

1. **未执行**：`tests/test_waf.py`（手工脚本，默认排除）。
2. **未满足的要求**：无。
3. **实现形态**：§R06.5 按计划采用完整形态（惰性非 daemon 线程 + Queue），未采用更小替代；
   逐条责任对照见 §7。
4. **S05 分类**：本批只记录「缺陷已闭合」的对照事实，**不更改**审查对 S05 的新旧分类
   （审查明确要求补同场景 baseline 对照后才能改分类；本批提供的是旧证据 vs 修复后，不是 baseline 执行级对照）。
5. **一处计划措辞与代码现实的偏差**：§R06.1 说「raw Future 若返回原始 cffi Response，必须由该操作
   预先提供的纯同步 decoder 完成既有业务成功解析」。当前实现里所有业务确认点都在**既有业务解码之后**
   的领域结果上（`r['used']`/`r['quota']` 已是 round 过的值），没有「raw Response → 领域观测」的同步
   decoder 需求；因此本批**没有引入**通用 decoder 机制，而是保证：无法确认的原始响应不登记、不凭
   HTTP 200 编造成功、coordinator 不续跑已取消的 provider 协程。这是计划允许的等价处理
   （「无法同步确认的原始响应保留为未确认结果」）。
6. **`finished_at` 的既有语义**：站点 `_finish()` 在 `date` 已变化或站点配置变化时只复位
   `running`（不写 `finished_at`）—— 这是既有行为（昨天的在途任务不覆盖今天的结果），本批保留；
   取消路径下 `date` 未变，因此 `finished_at` 一定会写（C01/C02/C04 断言）。
7. **`QueryService.restore_plan` 是实例字段**：`_run_with_rotation` 每轮重建它并挂到
   `svc.restore_plan`，由调用方（`login_accounts_balances`）经 `retain_restore_responsibility`
   写进租约的 `handoff_context`。这是「RestorePlan 不保存入口模块/loop」约束下的最小传递路径；
   未新增公共 HTTP 接口。
