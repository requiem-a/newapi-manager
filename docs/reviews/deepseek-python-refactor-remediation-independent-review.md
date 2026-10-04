# DeepSeek Python 整改独立复验

日期：2026-09-29。被审查分支：`codex/python-refactor-deepseek`；HEAD：`29226ab6d5c825f36fcccb580891850797a4fb3a`，包含当前未提交及未跟踪改动。

**结论：本轮整改不能验收通过。确认 6 个 P1 问题，R08 的「A—F 六项全部通过」结论需要撤回；PY-08 仍未通过，Python 拆分这一 Go 前置尚未满足。**

这不否定已完成的修复。独立复跑现有后端全集确实为 **660 passed**，Ruff 通过，Node 为 **8/8**；但新增反例证明缓存、真实 app 接线和取消收尾仍未满足整改手册。测试通过与这些反例同时成立，原因是现有用例未覆盖相应调用链或时序。

本次只新增审查报告和工作树外的取证文件，未修改产品、既有测试、历史报告或当前状态文档，未启动 Go/SQLite。依据为 [整改手册](deepseek-python-refactor-remediation-plan.md)、[CONTEXT](../../CONTEXT.md)、[ADR 0002](../adr/0002-observations-and-checkin-results.md)、[ADR 0006](../adr/0006-python-refactor-before-go.md)。

## 1. 被测版本与执行边界

- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。
- 独立证据根：`C:/Users/ytz/.codex/remediation/20260929-codex-review`，下文称 `REVIEW_ROOT`。
- 冻结副本：`REVIEW_ROOT/source`，使用审阅过的 `build_source_copy.py` 创建，排除真实配置、业务数据、虚拟环境及 Git 元数据。冻结时共 603 个文件；清单为 `manifest.json`。
- 将 `backend/**`、`balance_server.py`、`tests/**`、`frontend/src/**` 及指定依赖配置共 **157 个文件**与 R08 冻结清单、当前工作树比较：文件集合相同、SHA-256 差异均为 0。证据为 `verified-files.json`、`verified-file-set.json`。因此以下问题不是审查时换错版本造成的。
- `balance_server.py` SHA-256：`c4a851b37428b20010e4a4f793a17be81a533b4a71d00f02a85a13016a2a3373`；`backend/config.py`：`6d2a77abb37bced31dcbff589d95d43c1625ce22c9496f73c4f94e347daad619`，与 R08 报告相同。
- Python：工作树 `.venv/Scripts/python.exe`，3.12.11。产品导入、后端测试和探针全部经过 R01 `docs/reviews/remediation-tools/run_python.py`；使用独立虚构数据根、无 controller 的虚构 Mihomo 配置、假传输或线程屏障。
- 所有本轮产品运行的 `guard_verdict=pass`，拒绝次数为 0；汇总见 `runner-results-index.json`。未访问真实上游、代理控制器、邮件或凭据，未监听 8003。阻塞线程均在探针 `finally` 放行，并完成探针自身清理。

## 2. 确认问题

### F01 [P1] 补取阶段重新采样 epoch，已删除的调用密钥重新进入缓存

位置：[backend/services/keys.py](../../backend/services/keys.py)，第 **1998** 行；缓存写回在第 2013 行。

`_keys_list_impl` 在列表请求开始时保存了 cache epoch，但 `_reveal_accounts` 没有沿用它。每次 `_one` 开始时重新读取当前 epoch，使等待轮换准备或补取锁期间已失效的旧列表获得新 epoch。最外层最后虽然拒绝旧 HTTP 响应，缓存已先被污染。

确定复现时序：

1. 旧列表 GET 返回 key7 明文和 key8 脱敏，暂停在 `rotator.prepare`。
2. 另一请求 DELETE 7 成功，推进 epoch 并清空缓存；随后 refresh 返回 HTTP 500。此时缓存确实为空。
3. 放行旧流程，补取阶段重新取新 epoch，只向上游请求仍存在的 key8 明文。
4. 含旧 key7 的完整列表被写回内存和磁盘；旧请求最后返回账号配置变化错误。
5. 下一次列表请求 `cached=true`、零上游调用，重新返回已删除的 key7 明文。结果中 `deleted_key_on_disk=true`、`deleted_key_resurrected=true`。

删除后的成功上游请求严格只有 `ids=[8]`，没有通过伪造「上游仍返回已删除 key」制造缺陷。这是本地旧缓存复活，不表示上游密钥撤销被撤回。

修复要求：将首次读取列表前捕获的 epoch 贯穿补取、重试、写回及最终响应；旧 epoch 的完整列表不能获得新 epoch。补上上述时序的回归。对应手册 R02.4/R02.5，尤其 K11。

证据：`keys-probe/keys-epoch-probe.py`、`keys-probe/keys-epoch-output.txt`、`data/keys-epoch/out/keys-epoch-result.json`。目标断言失败；运行器退出 1，内部脚本退出 3，守卫通过。

### F02 [P1] 显式 app 未装配密钥依赖，真实 HTTP 回退读取默认数据根

位置：[balance_server.py](../../balance_server.py)，第 **1967—1970** 行；[backend/runtime.py](../../backend/runtime.py) 第 343 行。

`build_runtime` 建立独立 `KeysService` 时只有 cache path，没有 deps。`_wire_runtime_services` 的显式 app 分支保留这个实例，却只为查询、签到、监控和用量调度配置依赖；密钥依赖仅注入默认实例。于是 `get_deps` 使用缺少传输能力、读取模块默认仓储的空默认配置。

使用真实 `create_app`、生产路由、startup/shutdown、lifespan 和 HTTP 登录，默认根与显式 app 根分别写入不同虚构账号：

- `GET /api/token/accounts` 正确返回显式 app 的 `EXPLICIT-ROOT-ACCOUNT`。
- 同一 app 的 `POST /api/keys/list`、`refs=["token:0"]` 却返回 `DEFAULT-ROOT-ACCOUNT`，同时报 `TypeError: 'NoneType' object is not callable`。
- `GET /api/site/local-site/accounts` 可读本站账号，密钥列表却报「站点 local-site 不存在」。
- `app.state.runtime.keys.deps is None`。

这直接破坏真实密钥功能与 app 数据隔离；不能以两个缓存对象可分别落盘证明生产接线完成。现有 `test_R05C_健康与密钥缓存按app归属`（`tests/test_remediation_app_isolation.py:306`）直接调用 `put_list`，绕过了失败路径。

修复要求：为每个 app 的密钥实例注入其账号/站点读取、请求、租约、会话持久化等依赖；经两个 app 的真实 `/api/keys/*` 验证，不只验证缓存 API。对应 R04-d、R05.4、PY08-B。

证据：`evidence-probe/keys_app_probe.py`、`evidence-probe/findings.md`、`data/evidence-keys-app/out/keys-app-result.json`。脚本退出 0 是「断言缺陷确实出现」，不表示产品通过；lifespan 正常关闭，守卫通过。

### F03 [P1] 生产 provider 使用默认租约，app 关闭看不到自己的在途请求

位置：[backend/infra/lease.py](../../backend/infra/lease.py)，第 **296—298** 行；实际入口包括 `backend/providers/newapi.py` 的 `request`。

`run_operation` 无条件使用 `default_lease()`，忽略当前 app 的租约。生产路径也没有调用 `OperationRegistry.record()`。新建的 app 操作登记表因而不能证明真实请求被管理。

探针激活带 app lease 和 OperationRegistry 的 runtime，调用真实 `newapi.request`，只用 `threading.Event` 替换 Session 请求传输。worker 已开始后实测：

```text
app_in_flight = 0
default_in_flight = 1
registry_in_flight = 0
```

取消等待者并关闭 app 租约后，返回 `drained=true`、`pending=false`、清理 Job 数 0，而实际 worker 仍在运行。它没有随该 app 的观测/恢复上下文移交，关闭 app 提交入口也没有阻断这条默认租约路径。此反例没有声称当场提前关闭 Session；证明的是所有权和关闭判据失效。

修复要求：让真实 provider、查询/WAF 等同步提交取得所属 app/operation 的窄资源依赖，真实登记 raw Future；关闭和移交使用同一所有者。保留直接 provider 传输屏障用例，不能只测试手动 `lease.submit(app_lease, ...)`。对应 R04-c、R05.3、R06.3、PY08-B/E。

证据：`lifecycle-probe/lifecycle_probe.py provider-ownership`、`data/lifecycle-provider-ownership/out/result.json`。脚本断言反例成功，退出 0、守卫通过。

### F04 [P1] 延后清理再次超时后提前恢复出口，并遗弃最终收尾责任

位置：[backend/infra/cleanup.py](../../backend/infra/cleanup.py)，第 **297—305** 行；`run()` 第 272—274 行继续执行恢复。

`_wait_raw_futures` 达到自己的 timeout 后只记日志并返回，调用方随即恢复出口、提交和 finalize。finalize 即使发现池仍忙也注销租约；Job 被标为完成并移出 coordinator。超时只应结束调用方等待，不能结束对在途线程的所有权。

Event 屏障保持 worker 不结束，`release(timeout=0.05)` 触发移交，继续等到 coordinator 的第二个等待窗口也到期。实测：

- `worker_running=true` 时已经发生 `restore_start`；事件顺序为 `worker_start → restore_start → worker_end`。
- worker 未放行时 `coordinator_idle=true`、`lease_released=true`。
- 放行 worker 后 Session 仍登记 1、共享池仍开放；Job 却报告完成，没有后续 Job 负责关闭。

现有 C07 在第一个 `release` 返回后立即放行 worker，且该用例 `restore_plans=()`，没有覆盖第二次超时及真实恢复责任。

修复要求：raw Future 未完成时保留 Job、租约及恢复责任；用完成通知或持续受控等待推进，真正结束后再恢复/提交/关闭。增加跨两个等待窗口且带 touched RestorePlan 的屏障用例。对应 R06.4/R06.5、C06/C07、PY08-E。

证据：`lifecycle-probe/lifecycle_probe.py timeout`、`data/lifecycle-timeout/out/result.json`。退出 0 表示反例断言成功，守卫通过。

### F05 [P1] A 的超时收尾会关闭 B 仍持有的共享资源

位置：[backend/infra/lease.py](../../backend/infra/lease.py)，第 **493—502** 行，调用链为 `handoff_timeout → _sync_finalize_sessions_and_pool`。

正常 release 检查最后租约，超时 Job 的 finalize 没有该检查，只凭线程池暂时空闲就全局关闭 Session 和线程池。线程池空闲不等于 B 已释放使用权。

建立 A/B 两个租约并为 B 创建缓存 Session；A worker 超过 app 侧 drain 时间，移交后在 Job 等待窗口内放行。实测同时成立：

```text
B_lease_active = true
B_session_closed = true
shared_pool_destroyed = true
old_pool_shutdown = true
```

B 的有效租约未能阻止 A 回收共享资源。现有 C08 验证正常退出，没有覆盖 A 超时移交后的 finalize。

修复要求：超时和正常收尾共用最后租约判断，并在统一同步边界保护判断与回收，避免与新提交竞态。非最后租约只完成自身责任。增加 A 超时、B 仍存活的用例。对应 R06.3/R06.4、C08、PY08-B/E。

证据：`lifecycle-probe/lifecycle_probe.py two-app-timeout`、`data/lifecycle-two-app-timeout/out/result.json`。退出 0 表示反例断言成功，守卫通过。

### F06 [P1] 密钥流程忽略节点恢复失败，局部恢复责任随请求丢失

位置：[backend/services/keys.py](../../backend/services/keys.py)，第 **2047—2049** 行。

底层 `restore()` 已能返回 False 并保留 `_touched`，但 `_reveal_accounts` 的 finally 丢弃返回值。请求结束后局部 rotator 没有转成生命周期长于该请求的恢复记录，也未阻止后续业务。这与 F04 的 coordinator 错误分属两个修复点：此路径根本没有移交到 coordinator。

使用真实 `_KeysExitRotator`、`_select` 和 `restore`，只替换控制器、布尔选节点接口和 HTTP 传输：直连补取 429 → 选择 candidate 成功 → 代理补取成功 → 恢复 original 返回 False。第一次响应仍成功且 `warning=null`。下一次 refresh 的业务 GET 在任何恢复动作之前已提交，控制器仍停在 candidate，`generation_change=0`。

该结果证明恢复失败被丢弃、后续业务未受门禁约束；探针没有访问真实代理，也不据此断言直连 GET 实际经过候选代理。原 R03 测试持有 rotator 检查 `_touched`，不能证明生产调用结束后责任仍有人持有。

修复要求：恢复失败或取消时移交原节点/touched 等最小恢复信息；恢复确认前限制依赖该出口的业务提交，并保留诊断。增加完整列表调用结束后再发请求的测试。对应 R03.2、R06.5、PY08-E。

证据：`keys-probe/keys-restore-probe.py`、`keys-probe/keys-restore-output.txt`、`data/keys-restore/out/keys-restore-result.json`。目标断言失败；运行器退出 1，内部脚本退出 3，守卫通过。

## 3. 本轮验证与现有证据核对

| 检查 | 本轮结果 | 证据/限制 |
| --- | --- | --- |
| 后端现有全集，经 R01 runner | **660 passed，80.43s**；runner 退出 0 | `data/full/full.txt`、`full.exit.txt`、`out/runner-summary.json` |
| Ruff 产品及测试 | **退出 0**，`All checks passed!` | `ruff check --no-fix --no-cache backend/ balance_server.py tests/`；输出在本次审查工具记录 |
| Node 测试 | **8/8，退出 0** | 显式展开 `tests/*.mjs` 后 `node --test`；输出在本次审查工具记录 |
| 实际工作树 `git diff --check` | **退出 0** | 仅既有 LF/CRLF 提示；不代表覆盖全部未跟踪文件 |
| 六个独立缺陷反例 | **全部复现** | 上述探针与各例完整结果；守卫均通过、无拒绝 |
| hostile 全集、前端 tsc/build/ESLint | 本轮未重跑 | 本次不重新声明 R08-D 的所有子项均已独立通过 |
| R07 实际 app 读回 | 检查了脚本和已存 a4/a5 比较结果，本轮未重跑 | 确实使用 lifespan 与 ASGI HTTP，结果存在且业务差异为空；不能据此证明 F02 的显式 app 接线 |
| R02—R05-cont 逐批回退 | **仍未演练** | R07/R08 自己也列为未验证；不能把包存在写成所有阶段恢复已验证 |

现存回退工具还有一个需补强的门槛问题：`rollback/R07/tools/r07_rollback_drill.py` 的 main 不因 problems/mismatch/smoke 失败返回非零，smoke 也未走 R01 受控入口。这次存档结果的这些字段为正常值，因此本报告不据此反推已存回退失败；但后续不能只凭该命令退出 0 判定演练通过。

## 4. 验收裁定与后续范围

| 门槛 | 本轮裁定 |
| --- | --- |
| A 路由/HTTP | 现有契约回归通过；本轮没有新增确定的路由清单缺陷，未重新全面裁定 A |
| B 所有权/隔离 | **不通过**：F02、F03、F05 |
| C 数据/回退 | 已存读回证据可核；逐批回退边界尚未补齐，不作全部完成声明 |
| D 命令 | 本轮复跑的后端、Ruff、Node、diff-check 通过；其余不冒充重跑 |
| E 生命周期 | **不通过**：F03—F06；F01 也证明并发失效门槛未闭合 |
| F 交付/结论 | 需要新增勘误，收回「无阻塞项、六项全通过」并统一当前状态 |

建议修复顺序：先关闭 F01 的旧缓存写回与 F02 的缺失接线；随后把 F03—F06 作为一次连贯的资源所有权修复处理，避免只修 helper 而生产仍绕过。每项先将独立反例转成相应回归，保留现有业务断言；最后对同一冻结源码重新裁定门槛。不要用删除断言、提前放行线程或直接写缓存替代生产验证。

当前 [R08 报告](remediation/20260928/R08/report.md)、CONTEXT、路线图、ADR 0006 和 REFACTOR_NOTES 的通过声明与本次反证冲突。应新增勘误并更新当前状态，保留原始报告。**本次审查未替执行者改写这些材料，也未开始产品修复。**

## 5. 证据索引

全部运行证据位于工作树之外的 [独立审查目录](C:/Users/ytz/.codex/remediation/20260929-codex-review)。

- [冻结清单](C:/Users/ytz/.codex/remediation/20260929-codex-review/manifest.json)、[157 文件哈希比较](C:/Users/ytz/.codex/remediation/20260929-codex-review/verified-files.json)、[文件集合比较](C:/Users/ytz/.codex/remediation/20260929-codex-review/verified-file-set.json)。
- [运行器结果索引](C:/Users/ytz/.codex/remediation/20260929-codex-review/runner-results-index.json)、[后端完整输出](C:/Users/ytz/.codex/remediation/20260929-codex-review/data/full/full.txt)。
- [缓存与恢复详报及命令](C:/Users/ytz/.codex/remediation/20260929-codex-review/keys-probe/findings.md)。
- [工厂隔离详报及命令](C:/Users/ytz/.codex/remediation/20260929-codex-review/evidence-probe/findings.md)。
- [生命周期详报](C:/Users/ytz/.codex/remediation/20260929-codex-review/lifecycle-probe/findings.md)。
- 每个 `data/<case>/out/runner-summary.json` 保存实际脚本参数、解释器、cwd、源码/数据路径、子命令退出码及守卫日志位置。

密钥相关两个探针以「预期正确行为」断言，当前失败；工厂与生命周期探针以「缺陷事实成立」断言，当前成功。必须读取断言语义和结果字段，不能将所有退出 0 解释成产品通过。

## 6. 后续按阶段补查

用户随后要求核对 PY-08 以外阶段并编写修复方案。补查又确认配置导入边界、正常查询未 flush、普通线程确认回调写默认 app 三项问题；其证据与限定记入[后续执行方案](deepseek-python-refactor-followup-remediation-plan.md)第 1 节（F07—F09），本报告原六项取证保持不变。该次文档工作已统一更正当前状态入口；R09—R16 仍仅为方案、尚未实施。
