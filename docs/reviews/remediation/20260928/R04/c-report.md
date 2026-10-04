# R04-c 报告：upstream/provider 实例上下文 + 最小共享资源租约

- 批次：R04-c（R04 的第三个子批次；前置 R02、R03、R04-a、R04-b 已完成且保持）
- 日期：2026-09-28
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（未提交的 PY-00..PY-08 + R01/R02/R03/R04-b 候选即被测对象）
- Python：`.venv/Scripts/python.exe` = 3.12.11（pytest 9.0.2，ruff 0.14.14）
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 交付，本批使用）
- **运行器 quirk（沿用 R02/R03/R04-b 的处置）**：默认虚构 mihomo 配置带
  `external-controller`，会让 keys 取全量路径真的去读控制器并被 conftest 守卫拦成失败；
  本批所有运行器命令显式加
  `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`（与 R02/R03/R04-b 相同）。
  未修改 R01 的工具。
- 同批一起执行了 **R04-d**（见 `d-report.md`）：两批共享同一份源码与同一次验证，
  报告分开写，各自的门槛证据独立。

## 1. 范围（执行手册 §R04.3 的 R04-c 行 + §R04-a §5.2 + §R06.3）

> 「upstream/provider 用实例上下文或显式参数，移除生产全局 set_* hook；
> 同时实现最小共享资源 acquire/submit/run/正常 release」
> 门槛：「建 B 后 A 替身不被覆盖；单一池、raw Future 登记、最后租约才正常关闭」

本批**不做**（明确留给后续批次，见 §8）：`backend/checkin.py` 与 `monitor.py`/
`usage_schedule.py` 的域 `_owner` 链、`query.py` 的域状态迁移（`_waf_pass_cache`/
`_balances_query_lock` 迁实例）、入口状态字典与 owner 安装链的删除、R06 的取消中在途工作/
超时移交/恢复失败门禁。

## 2. 改动文件与旧符号 → 新所有者映射

| 旧符号（位置） | 新所有者（R04-c 后） | 迁移方式 |
| --- | --- | --- |
| `upstream._owner` / `_owner_attr` / `get_session` 按名回读 / `send_newapi_request` 按名回读 | **删除**；`upstream.get_session` 是 infra 显式薄包装，`upstream.send_newapi_request` 是 provider 显式实现 | 不再按入口模块名现读；组合层若要拦截，注入 provider 上下文（见下） |
| `upstream.configure(owner)`（写 `_owner` + 三个 provider 的模块槽位） | `upstream.configure(*, session_getter=, request_sender=, status_cache=)` 写 **ProviderContext 实例属性** | 只写显式传入的字段；省略字段保持原值 |
| `anyrouter._session_getter` / `set_session_getter`、`agentrouter._session_getter` / `set_session_getter`、`newapi._session_getter` / `set_session_getter` / `_request_sender` / `set_request_sender` / `set_status_cache`（模块级全局槽位） | 新增 `backend/providers/context.py::ProviderContext`（每 provider 一个 `context` 实例：`session_getter`/`request_sender`/`status_cache`/`app_id`/`session_scope`） | 模块级 `set_*` 全局 hook 整体删除；取用点读实例属性 |
| `newapi.status_cache` 模块全局 dict | `provider_context.shared_status_cache`（进程唯一 dict）+ `newapi.context.status_cache` 指向它 | 同一对象；`anyrouter.waf_cache` 也指向它 |
| `KeyDeps.pool_executor` **值快照**（U-5） | `KeyDeps.lease` + `KeyDeps.run/submit`（每次现读租约 → 进程唯一池）；`_live_executor` 删除 | `_MihomoSwitcherBase` 不再保存 executor/池，每次 `_deps.run(...)` |
| 入口 `_mihomo_select_via_module`（与 `query.py` 的重复实现） | **`backend.query._mihomo_select_via_module` 唯一实现**；入口只保留兼容名指向它 | 消除「patch `bs._mihomo_call` 只拦一条链」的隐患（R04-a §3.3 item 4） |
| `upstream.get_waf_cookies` 的一次性 Session（不 close、不进注册表） | 同步 worker 自己 `try/finally` close | §R06.3 点名项 |
| `http.get_session(key, proxies)` | `http.get_session(key, proxies, *, scope='')` + `http.session_key(base, scope='')` | 缓存键并入租约/认证上下文（R06.3） |
| `monitor.py` 的 `run_in_executor(None, send_alert_email, ...)`（默认 executor） | `backend.infra.pool.submit_independent(...)` + `asyncio.shield(wrap_future(...))` | 明确登记的独立同步设施（容量固定、关停时序可核对） |
| `system.py` 的 `asyncio.to_thread(mihomo_config.is_file)`（默认 executor） | 同上（独立同步设施） | 同上 |
| 新符号 | 位置 | 语义 |
| --- | --- | --- |
| `ResourceLease` / `ResourceOperation` / `OperationCredential` | `backend/infra/lease.py` | §R06.3 的租约与登记类型 |
| `acquire(app_id, lifecycle_id)` / `submit` / `run` / `begin_stop` / `finish_operation` / `release` | 同上（`upstream` 重新导出） | §R06.3 表逐条实现 |
| `pool.independent_pool` / `submit_independent` / `shutdown_independent_pool` | `backend/infra/pool.py` | 独立同步设施（SMTP/本地探测） |
| `upstream.release_resources()` | 改为**按租约收束**；非最后租约不全局回收 | §R06.4 第 6 条 |

### 2.1 §R06.3 接口逐条落点

| §R06.3 接口 | 实现位置 | 语义核对 |
| --- | --- | --- |
| `acquire(app_id,lifecycle_id) -> ResourceLease` | `lease.acquire` | 进程唯一资源所有者下的句柄；`shared_pool()` 恒为 `pool.upstream_pool()`，不另开池 |
| `submit(lease,operation_id,fn,*args) -> concurrent.futures.Future` | `lease.submit` | 返回**原始** Future；登记在租约与进程表；完成回调只注销登记，在途计数现读 `future.done()` |
| `run(lease,operation_id,fn,*args)` | `lease.run` | `await shield(wrap_future(raw))`；等待者取消抛 `CancelledError` 但 raw 仍登记（测试证明） |
| `begin_stop(lease)` | `lease.begin_stop` | 置 `accepting=False`、拒新业务；仅对 `raw.cancel()` 成功的未开始任务计 `cancelled_not_started` |
| `finish_operation(operation,restore_plan)` | `lease.finish_operation` | 进程所有者把同步收尾 Job 提交到共享池并强引用，返回 `OperationCredential`（可 `await wait()`） |
| `release(lease,timeout) -> DrainReport` | `lease.release` | 有界等本租约 raw 排空；非最后租约只注销本租约（`global_reclaimed=False`）；最后租约且无在途才全局回收；超时则拒绝回收并保留登记 |

**本批只接入 keys 与 query 两个调用方**（R04-a U-4）：`backend/providers/*`（HTTP/WAF）、
`backend/query.py`（切换/探测）、`backend/services/keys.py`（keys 请求与 mihomo）已改走
`lease.run_operation` / `KeyDeps.run`；`checkin.py`/`monitor.py`/`usage_schedule.py` 的
`run_in_executor` 站点仍走旧链（域迁移在 R04-e），**R06 的异常场景未标记为通过**。

## 3. 门槛证据（新增 `tests/test_remediation_resource_lease.py`，16 用例）

| 用例 | 对应门槛 | 关键断言（实际文件位置） |
| --- | --- | --- |
| `provider上下文是实例_B不覆盖A的替身` | 建 B 后 A 不被覆盖 | 两个 `ProviderContext` 各持自己的 accessor/sender/cache；`ctx_a.get_session('k') == 'SESSION-A'`，B 的 configure 后不变 |
| `configure只写实例属性不写模块全局` | 同上 | `context` 实例身份稳定；省略字段保持原值；`_session_getter`/`set_session_getter`/`_request_sender`/`set_request_sender`/`set_status_cache`/`upstream._owner`/`_owner_attr` 全部 `hasattr` 为假 |
| `密钥服务依赖按实例隔离_B不覆盖A` | 同上 | `configure(deps_b, service=svc_b)` 后 `svc_a.deps.load_token_accounts() == ['A']` |
| `密钥服务租约按实例隔离` | 同上 | A/B 各持租约；B 的 `begin_stop` 不影响 A |
| `租约借用的就是进程唯一池` | 单一池 | `lease.shared_pool() is pool.upstream_pool()` |
| `池重建后轮换器用新池不拿旧快照` | 单一池 + U-5 | 关池重建后 `_MihomoSwitcherBase._api` 仍成功；`'pool_executor' not in KeyDeps.__slots__` |
| `密钥服务提交经租约落到共享池` | 单一池 | 工作线程名以 `upstream` 开头；完成后 `lease.in_flight() == 0` |
| `submit返回原始Future且完成才扣在途` | raw Future 登记 | `isinstance(raw, concurrent.futures.Future)`；未完成时 `in_flight()==1`；完成后登记表里无 `op:one` |
| `取消asyncio等待者不算raw完成` | raw Future 登记 | 取消后 `task.cancelled() is True` 且 `lease.in_flight()==1`、`raw.running()`；放行后归零 |
| `begin_stop拒绝新业务且只把未开始的当未执行` | raw Future 登记 | `cancelled_not_started == 0`（已在跑的 raw 不算未执行）；再 `submit` 抛 `ResourceLeaseClosed` |
| `finish_operation返回可等待凭证` | §R06.3 | 收尾 Job 真的执行；`operation.restore_plan`/`cleanup_future` 已登记 |
| `非最后租约不关池不关Session` | 最后租约才正常关闭 | A 退出：`final_lease=False`、`global_reclaimed=False`、池对象不变、Session 未 close、注册表仍 1；B 退出：`global_reclaimed=True`、`sessions.closed==1`、注册表 0、可重建 |
| `在途未结束时release不假报已排空` | 最后租约才正常关闭 | 超时报告 `timed_out=True`/`drained=False`/`global_reclaimed=False`/`in_flight=1`；放行后再 release 才 `drained=True` |
| `release_resources按租约收束且不关别人的池` | 同上 | 有其它租约时 `global_reclaimed=False` 且池仍可用 |
| `一次性Session由同步worker自己关闭` | §R06.3 | 挑战页 Session `closed is True`；`registered_session_count()` 不变（不进全局注册表） |
| `Session缓存键包含租约与认证上下文` | §R06.3 | 同 scope 复用、跨 scope 不复用、带/不带 scope 不复用；`session_key` 带 scope |

R02/R03 保持：`test_remediation_cache_identity.py`（29）、`test_remediation_exit_contract.py`（15）、
`test_keys.py`（41）、`test_py04_keys_service.py`（48）全部通过；`select_node` 的
bool 契约（`True` only）与 `query._MihomoGroupSwitcher._api` 的 `None/{}` 约定都有专门用例。

## 4. 测试迁移表

| 测试文件 | 原注入点 | 迁移后 | 保留的断言 |
| --- | --- | --- | --- |
| `test_py03_upstream_resources.py` | `anyrouter._session_getter is upstream.get_session` | `anyrouter.context.session_getter is not None`（组合层注入的按名现读访问器） | 同线程复用/清 cookie/不同 key 独立全部保留 |
| 同上 | `newapi.status_cache is bs.waf_cache` | `newapi.context.status_cache is bs.waf_cache`（并加 `upstream.waf_cache` 三方同一） | 缓存命中不打上游、写入立刻可见 |
| 同上 | `bs._UPSTREAM_POOL is pool.upstream_pool()` | `lease.shared_pool() is pool.upstream_pool()` + 默认租约唯一 | 单一池语义保留（改断言到资源接口，见 R04-a U-0） |
| 同上 | `test_PY03C_解绑owner后provider回退到infra默认实现`（`upstream._owner = None`） | `test_PY03C_provider上下文退回infra默认实现且无owner回读`：断言 `_owner`/`_owner_attr` 已删除 + 未注入时走 infra | 回退语义以「删除后的明确行为」保留 |
| `test_integration_lifecycle.py` | `bs._UPSTREAM_POOL is pool.upstream_pool()` | `lease.shared_pool() is pool.upstream_pool()` + `upstream.default_lease() is lease.default_lease()` | 「不能让入口和 provider 各建一个池」的意图保留 |
| `test_keys.py` | `monkeypatch.setattr(bs, 'resolve_key_ctx', ...)` | `keys_service._default.resolve_key_ctx_impl` | 坏账号隔离、保持传入顺序全部保留 |
| 同上 | `monkeypatch.setattr(bs, '_KeysExitRotator', lambda: rotator)` | `keys_service._default.exit_rotator_factory` | 撞限流换出口、出口用尽熔断、轮换互斥全部保留 |
| `test_py04_keys_service.py` | `_KeysExitRotator` 三处 | `keys._default.exit_rotator_factory` | 换出口/熔断/「另一个轮换在跑不切节点」断言逐条保留 |
| 同上 | `_SERVICE_KEYS_*` 槽位断言 | 服务实例方法同一性（`KeysService.keys_list.__func__`）+ `app.state.keys_service` | 「HTTP 确实进服务」的证明保留（替换 `keys.list_account_keys` 记录调用） |
| 同上 | `test_PY04_入口resolve_key_ctx仍按模块名字现读四类桶` | `test_PY04_四类账号经真实HTTP解析且依赖按模块名字现读`（真实 HTTP + 重绑入口名字后解析到新账号） | **反空转断言保留**（不是删掉业务断言） |
| 同上 | agentrouter 连接池 key 精确等于 `agentrouter-keys:gN` | 断言 `endswith(':gN')` + 前缀含 `app:`/账号名 | 「换出口必须换 key」的语义保留（键还多了租约上下文，R06.3） |
| `test_py07_routes_static.py` | `_SERVICE_KEYS_LIST/CREATE/DELETE` 槽位替换 | `bs._keys_service()` 上的三个实例方法替换 | 52 条路由逐条真实 HTTP 分发全部保留 |
| `test_py07_thin_entry_system.py` | 三个 `_session_getter`/`_request_sender`/`status_cache` 槽位 | `ProviderContext` 实例三元组 + 共享缓存同一对象 + 按名现读 | 「provider 不持有入口业务对象」的判据保留 |
| 同上 | `bs._sync_key_deps()` 快照断言 | `bs._build_key_deps()`（同样断言调用时现读） | 反空转语义保留 |
| 同上 | 五个域 `_owner is bs` | 只对 `backend.upstream` 断言 `_owner` 已删除（其余四域属 R04-e，未完成前不冒充） | 结构断言按批次边界收缩，未放宽 |
| `test_py06_query_monitor_usage.py` | 注释「默认线程池」 | 注释改为「明确登记的独立同步设施」 | 停止语义断言逐字保留（`stop` 立即返回、在途发送不撤销不等待、不再调度新发送） |
| `test_remediation_exit_contract.py` | `KeyDeps(pool_executor=...)` | 删除该参数（不再有值快照） | R03 的 15 条出口契约全部保留 |

未删除任何认证/缓存/额度/重试/签到/用量断言；未扩大忽略字段；未用软停止替代取消。

## 5. 命令、退出码与结果

cwd 均为工作树根（运行器为副本根）。运行器用例：

```
--source C:/Users/ytz/.codex/remediation/20260928/source-fixed-r04cd
--data C:/Users/ytz/.codex/remediation/20260928/data/r04cd-full
--guard-log C:/Users/ytz/.codex/remediation/20260928/guard/<log>.jsonl
--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml
```

`--source` 由 `docs/reviews/remediation-tools/build_source_copy.py` 生成：
**585 文件 / 6764183 字节**，版本 `29226ab6d5c825f36fcccb580891850797a4fb3a+dirty`，
清单 `source-fixed-r04cd-manifest.json`（tracked 136，排除 1）。

### 5.1 运行器（主证据）

| 命令 | 退出码 | 结果 | 输出 | 守卫判定 |
| --- | --- | --- | --- | --- |
| `run_python.py ... pytest tests/test_remediation_resource_lease.py -q` | **0** | 16 passed | `commands/r04cd-runner-gate.txt` | pass（install/finish/child-records/env/source-readonly） |
| `run_python.py ... pytest <11 个必需文件> -q` | **0** | **218 passed** | `commands/r04cd-runner-required.txt` | pass |
| `run_python.py ... pytest tests/ -q` | **0** | **599 passed** | `commands/r04cd-runner-full.txt` | pass |

守卫日志：`guard/r04cd-gate.jsonl`、`guard/r04cd-required.jsonl`、`guard/r04cd-full.jsonl`
（另有中间轮次 `r04cd-required2.jsonl`、`r04cd-full2.jsonl`，同样 pass）。

### 5.2 venv 直接运行（对照，显式虚构环境）

`AUTH_USERNAME=py00-test-user AUTH_PASSWORD=py00-test-pass NEWAPI_DATA_DIR=<case>
MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`

| 命令（逐文件） | 退出码 | 结果 | 输出 |
| --- | --- | --- | --- |
| `python -m pytest tests/test_py03_upstream_resources.py -q` | 0 | 23 passed | `commands/r04cd-perfile/` |
| `... tests/test_keys.py -q` | 0 | 41 passed | 同上 |
| `... tests/test_py04_keys_service.py -q` | 0 | 48 passed | 同上 |
| `... tests/test_remediation_cache_identity.py -q` | 0 | 29 passed | 同上 |
| `... tests/test_remediation_exit_contract.py -q` | 0 | 15 passed | 同上 |
| `... tests/test_py07_thin_entry_system.py -q` | 0 | 6 passed | 同上 |
| `... tests/test_py07_lifecycle_resources.py -q` | 0 | 5 passed | 同上 |
| `... tests/test_py07_routes_static.py -q` | 0 | 5 passed | 同上 |
| `... tests/test_integration_lifecycle.py -q` | 0 | 7 passed | 同上 |
| `... tests/test_py06_query_monitor_usage.py -q` | 0 | 23 passed | 同上 |
| `... tests/test_remediation_resource_lease.py -q` | 0 | 16 passed | 同上 |
| `python -m pytest tests/ -q` | **0** | **599 passed** | `commands/r04cd-post-full-pytest.txt` |
| `python -m ruff check --no-fix backend/ balance_server.py` | **0** | All checks passed | `commands/r04cd-ruff-product.txt` |
| `python -m ruff check --no-fix tests/` | **0** | All checks passed | `commands/r04cd-ruff-tests.txt` |

`tests/test_waf.py` 保持默认排除（项目 `addopts` + 运行器默认 `--ignore`）。

### 5.3 批前 vs 批后

| | 批前（R04-b 末） | 批后（R04-c+d） |
| --- | --- | --- |
| 全量 | 579 passed | **599 passed**（+20：R04-c 门槛 16 + R04-d 门槛 4） |
| 失败/错误 | 0 | 0 |

## 6. 未执行 / 偏离说明

1. **未执行**：`tests/test_waf.py`（手工网络脚本，项目默认排除）。
2. **偏离（已说明）**：运行器默认虚构 mihomo 配置带 `external-controller`，会让 keys
   取全量路径真的去读控制器（被守卫拦成 `NetworkAccessInTest`）；该失败在批前源码上同样
   存在（R04-b 报告 §7 已记录）。本批用 `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`
   覆盖为无 controller 虚构配置。**建议 R01 运行器把默认虚构配置改成不带
   `external-controller`**。
3. **最小替代（U-0）**：`bs._UPSTREAM_POOL` 活代理按证据删除（R04-a U-0：整名替换在测试里
   0 处；只影响属性访问，反而让「属性访问拿到活池、`setattr` 拿到真实全局」两套机制并存）。
   两条断言迁移到 provider/资源接口（`lease.shared_pool()`、`context.status_cache`），
   池的唯一权威持有方与「单一池」语义不变。
4. **最小替代（U-5）**：`KeyDeps.pool_executor` 不是改名成 lambda，而是**删除该字段**：
   改持租约句柄 + `run/submit`。`_MihomoSwitcherBase` 不再保存 deps 实例之外的 executor。
5. **`configure` 语义**：`ProviderContext.configure` / `upstream.configure` **只写显式传入
   的字段**（`None` 是有效值，表示退回 infra 默认实现）。这是必要的：否则一次只带
   `session_getter` 的 configure 会把 `request_sender` 清成 None（本批调试期真实踩到，
   被 `test_usage_flush_boundaries` 的 4 个用例抓出）。
6. **本批只接入 keys 与 query**（R04-a U-4）：`checkin.py`/`monitor.py`/`usage_schedule.py`
   的 `run_in_executor` 站点仍走旧链；R06 的取消中在途工作、超时移交、恢复失败门禁
   **未实现、未标记通过**。
7. **域状态未迁**：`query._waf_pass_cache`/`_balances_query_lock`、`monitor_state`、
   三个签到状态字典仍归入口模块级对象（R04-e/f）；本批只把**提交机制**换成租约。

## 7. 回退包

位置：`C:/Users/ytz/.codex/remediation/20260928/rollback/R04cd/`
（23 个批前文件的实际内容 + `MANIFEST.json`：相对路径 / 字节数 / SHA-256 / 未提交状态）。

覆盖文件（与批后对照，其中 20 个确有改动）：

```
backend/upstream.py            backend/infra/pool.py          backend/infra/http.py
backend/providers/newapi.py    backend/providers/anyrouter.py backend/providers/agentrouter.py
backend/services/keys.py       backend/monitor.py             backend/system.py
backend/query.py               backend/app.py                 balance_server.py
tests/test_py03_upstream_resources.py   tests/test_py04_keys_service.py
tests/test_py07_routes_static.py        tests/test_py07_thin_entry_system.py
tests/test_integration_lifecycle.py     tests/test_keys.py
tests/test_py06_query_monitor_usage.py  tests/test_remediation_exit_contract.py
tests/test_backend_provider_newapi.py   tests/test_backend_provider_anyrouter.py
tests/test_backend_provider_agentrouter.py
```

本批新增（回退时删除）：`backend/infra/lease.py`、`backend/providers/context.py`、
`tests/test_remediation_resource_lease.py`。

## 8. 结论

- R04-c 门槛**通过**，四项逐条有可核对断言（§3）：
  - **建 B 后 A 替身不被覆盖**：provider 上下文与密钥服务依赖都是实例字段；
  - **单一池**：租约借用的就是 `backend.infra.pool` 单例，池重建后轮换器不拿旧快照；
  - **raw Future 登记**：`submit` 返回原始 Future；取消 asyncio 等待者不减少在途；
  - **最后租约才正常关闭**：非最后租约不关池/不关 Session；最后租约且无在途才全局回收，
    超时拒绝回收且责任留在登记里。
- 全量：批前 579 → 批后 **599 passed**（0 failed）；ruff 两命令 `--no-fix` 退出码 0。
- 未完成项已在 §6 逐条标明并指向 R04-e/R06，**未声称已通过**。
