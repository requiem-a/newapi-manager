# R05 报告（续做）：接通每个 app 的配置、HTTP 与任务

- 批次：R05（前一次运行已实施大部分；本次为**续做**，把测试迁移做完并补上被暴露出的产品缺口）
- 日期：2026-09-29
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`（未提交）
- Python：`<worktree>/.venv/Scripts/python.exe` = **3.12.11**（MSC v.1944 64-bit）
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 工具，未改动）
- 已知 quirk（同前几批）：运行器默认虚构 mihomo 配置带 `external-controller`，会让密钥全量
  揭示路径真的去读控制器并被守卫拦下；全部运行器命令都显式传
  `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml` 覆盖。

## 0. 结论先行

- 全量套件从 **11 failed / 606 passed** 回到 **630 passed / 0 failed**（新增 12 条 R05.4 门槛用例）。
- 发现并修复了 **4 个真实产品缺陷**（不是测试写法问题），逐条列在 §3，含最小复现。
- 独立 S03 探针（`zcode_factory_probe.py`）复跑：**`isolation_ok: true`**（§6）。
- `tests/test_remediation_app_isolation.py`（计划 §R05.4 的 7 项）**本次新建**，12 条用例全过（§5）。
- Ruff 两条命令 `--no-fix` 退出码均为 **0**（§7）。
- 未能满足的要求：**无**。有一处计划措辞与代码现实的偏差已按最小替代处理并在此说明（§9.2）。

---

## 1. 范围与本次续做做完了什么

### 1.1 计划 §R05 的四条要求与落点

| 计划条款 | 落点 | 状态 |
| --- | --- | --- |
| §R05.1 工厂三阶段（import / create_app / lifespan） | `backend/app.py::create_app` + `_lifespan` | 前一次运行已建；本次补齐 lifespan 的**收束对象**与**失败不跳过**语义（§3.1、§3.4） |
| §R05.2 DataPaths 的接法 | `backend/runtime.py::PathBinder.from_root/from_providers`、`build_runtime` | 前一次运行已建；本次修掉 `_bind_paths` 的调用错误（§3.3b） |
| §R05.3 TaskRegistry 与请求内操作 | `TaskRegistry.spawn(coro,label=)` / `close()`；`_spawn` 解析当前轮 | 前一次运行已建；本次给 `_spawn` 补 label（§3.5） |
| §R05.4 A/B/C 真实验证 | `tests/test_remediation_app_isolation.py` | **本次新建**（前一次运行未产出） |

### 1.2 前一次中断的运行已经建好了什么（本次核对后的实况）

用 `rollback/R05`（整批批前状态）逐文件比对得到的事实：

- **已建好**：`backend/runtime.py`（新文件：`AppRuntime`/`PathBinder`/`build_runtime`/`wire_domain_services`/
  `current_runtime`/`activate`/`deactivate`）、`backend/app.py` 的三阶段 lifespan 与请求级
  `_bind_runtime_middleware`、每轮 `_acquire_round_lease`、`balance_server.py` 的 `_runtime()`/`_paths()`/
  `app_deps.path_providers`/`_wire_runtime_services`、`backend/infra/lease.py` 的租约收束改造。
- **没做完**：11 条测试未迁移（正是任务书列出的那 11 条），且 **R05.4 的门槛用例根本没建**。
- **重要发现**：前一次运行的「绿灯」只覆盖了 S03 探针的场景（配置读写）。**每 app 的域服务
  从未被装配、也从未被取用**（§3.3）：`create_app` 不调用 `wire_domain_services`，
  `_query_service()`/`_monitor_service()`/`_checkin_service()` 无条件返回模块默认实例。
  因此两个 app 的签到状态、监控运行态、轮换锁、用量/健康缓存实际是**同一份**。
  S03 探针只读 `saved_config.json`，所以当时没抓到这一层。

### 1.3 本次续做的改动（文件级）

产品代码（8 个文件）：

| 文件 | 改动 |
| --- | --- |
| `backend/app.py` | ① lifespan 收束**本轮**任务表而非捕获的基座表；② 退出后把 `runtime.tasks`/`app.state.task_registry` 复位回基座表；③ 三阶段收尾互不跳过（close 抛错仍 flush+release，flush 抛错仍 release），close 异常在清理后重抛；④ `create_app` 调用 `wire_domain_services`；⑤ `AppDeps.service_wiring` 字段 |
| `backend/runtime.py` | 新增 `current_service(attr)`：按当前 runtime 解析域服务实例（未激活返回 None） |
| `backend/infra/lease.py` | `is_final_lease` 不再把**空闲的进程默认租约**当成「别的租约」（否则共享池永不回收） |
| `backend/checkin.py` | `service_of()` 增加「当前 app runtime 的服务实例」一级 |
| `backend/query.py` | 同上 |
| `backend/monitor.py` | 同上 |
| `backend/usage_schedule.py` | 同上 |
| `balance_server.py` | ① 删掉死代码 `_path()`；② `_usage_service()`/`_health_service()` 新增并接入用量/健康包装；③ `_keys_service()`/`_checkin_service()`/`_query_service()`/`_monitor_service()` 改经 runtime 解析；④ `_bind_paths` 修掉「对 Path 调 `()`」；⑤ `load/save_checkin_settings` 改经当前 app 服务；⑥ `_spawn` 带 label；⑦ 默认 app 的 runtime 显式指向模块默认实例；⑧ `NEWAPI_HEALTH_FILE` 悬空引用改为 `health_service.NEWAPI_HEALTH_FILE` |

测试代码（5 个文件 + 1 个新建）：

| 文件 | 改动 |
| --- | --- |
| `tests/test_remediation_app_isolation.py` | **新建**（R05.4 门槛，12 条） |
| `tests/test_py01_app_factory.py` | 4 条生命周期/替换点用例迁到每轮任务表 |
| `tests/test_py07_lifecycle_resources.py` | PY07D 的 flush 替换点迁到用量服务实例方法 |
| `tests/test_py07_thin_entry_system.py` | 入口形状快照按新形状重写（循环集合、转发清单、每轮任务表运行期断言） |
| `tests/test_remediation_dependencies.py` | R04 静态门槛的「万能取用口」判定按新形状写准（按**对象**白名单，不是按函数名） |
| `tests/test_integration_lifecycle.py`、`tests/test_py05_checkin_orchestration.py` | **未改**：前一次运行已迁移，本次由产品修复直接转绿 |

---

## 2. 所有权表（R05 收尾状态）

| 对象 | 创建/持有方 | 取用点 | 生命周期 |
| --- | --- | --- | --- |
| AppConfig / DataPaths | `backend.config`（值）；`AppDeps.data_dir` 是该 app 的数据根 | `AppRuntime.data_dir` / `PathBinder` | 构造时冻结 |
| 业务文件路径（11 个） | `PathBinder.from_root`（显式 app，冻结）/ `from_providers`（默认入口，现读模块级名字） | `runtime.paths.<file>`、仓储/服务的路径 provider | 随 runtime |
| settings / accounts / sites 仓储 | `build_runtime` 按该 app 的 binder 构造 | 服务/入口显式调用 | 随 runtime |
| AuthState | `app.state.active_tokens`（入口 `active_tokens` 是同一 dict） | `backend/api/auth.py` 的路由与中间件 | 随 app |
| UsageService / HealthService | 显式 app：`build_runtime` 建；默认 app：模块默认实例 | `balance_server._usage_service()` / `_health_service()` | 随 app（默认 app = 进程默认） |
| KeysService（列表/明文/会话/熔断/代次） | 显式 app：`build_runtime` 建；默认 app：`app.state.keys_service` | `balance_server._keys_service()` | 随 app |
| 三套签到状态 + 签到设置 | `CheckinService` 实例字段 | `checkin_domain.service_of()` | 随 app |
| monitor 运行态 | `MonitorService.monitor_state` | `monitor_domain.service_of()` | 随 app（纯内存） |
| 出口探测缓存 / 轮换独占锁 | `QueryService.waf_pass_cache` / `.balances_query_lock` | `query_domain.service_of()` | 随 app |
| 用量调度依赖集合 | `UsageScheduleService` | `usage_schedule.service_of()` | 随 app |
| **TaskRegistry** | 基座表：`AppDeps.tasks`（入口 `_task_registry`）或工厂新建；**每轮 lifespan 新建一份** | `app.state.task_registry`、`runtime.tasks`、`_spawn` | 每轮独立，退出关闭后复位回基座表 |
| **ResourceLease** | 每轮 lifespan `lease.acquire(app_id, lifecycle_id)` | `runtime.lease`、`keys.lease`、`operations.lifecycle_id` | 每轮独立；退出 `release`，非最后租约不全局回收 |
| SharedUpstreamResources（池/Session） | 进程唯一持有方 `backend.infra.pool` / `http` | 经租约 `submit/run` 借用 | 最后租约且无在途才全局回收 |
| 静态资源根 / 代理诊断参数 | `AppDeps.static_sources` / `proxy_info_sources` → `app.state.*` | `balance_server._static_sources()` / `_proxy_info_sources()` | 随 app |

**关键不变式（本次修复后成立）**：
- 显式 app 的取用点解析到**它自己**的服务实例；默认入口 app 的 runtime 显式指向模块默认实例
  （路径 provider 本来就指向模块级兼容名字，两者读写同一批文件，但只有一份内存缓存，
  既有夹具的 `reset_cache()`/按名替换仍然精确有效）。
- 每轮 lifespan 的任务表与基座表分开；退出收束本轮、复位回基座表。基座表**永不**被关闭。

---

## 3. 发现并修复的真实产品缺陷（4 个）

> 判定标准：`tests/test_remediation_app_isolation.py` 与既有回归里，失败原因是产品行为
> 违反计划 §R05.1/§R05.4 的明文要求，而不是测试写法。每个都给了最小复现。

### 3.1 lifespan 收束的是**捕获的基座任务表**（P0）

- **现象**：任何进入 lifespan 的真实入口，退出时取消的是导入期的基座 registry，本轮登记的任务
  一个都不收束；同时基座表被永久 `accepting=False`，下一轮/下一次 `_spawn` 直接抛
  `任务表已停止接受新登记（app=app lifecycle=）`。
- **复现**：`tests/test_integration_lifecycle.py::test_真实后台入口在退出前收束并提交最后记账`
  断言 `task.done()` 为假；`tests/test_py01_app_factory.py::test_PY01E_顺序进入两次生命周期调度不重复`
  第二轮 `spawn` 抛 RuntimeError。
- **根因**：`create_app` 里 `registry = runtime.tasks` 是**闭包捕获的构造期对象**，
  而 `_acquire_round_lease` 会把 `runtime.tasks` 换成新表；`_lifespan` 的 finally 仍在关旧对象。
- **修复**（`backend/app.py`）：进入时把 `round_registry = runtime.tasks` 取在**租约之后**，
  收束与 `app.state.task_registry` 都用这一份；退出后 `runtime.tasks` 与
  `app.state.task_registry` 复位回基座表；`lease is None`（半启动第一步就失败）时绝不关基座表。

### 3.2 空闲的进程默认租约让共享池**永不回收**（P0）

- **现象**：每轮 lifespan 退出后 `pool-shutdown` 一次都不发生；`infra_pool.upstream_pool()`
  永远返回同一个池，R05 要求的「资源可重建」不成立。
- **复现**：`tests/test_py07_lifecycle_resources.py::test_PY07D_...` 的
  `assert order.index('flush') < order.index('pool-shutdown(wait=True)')` → `ValueError`。
- **根因**：`backend.infra.lease.default_lease()` 惰性建出的**回退句柄**（供没有显式租约的
  兼容调用方借用）会被 `is_final_lease` 算作「别的租约」。只要有任意一次回退借用，
  进程此后永远不是「最后租约」。
- **修复**（`backend/infra/lease.py`）：`is_final_lease` 通过新的 `_is_idle_process_default()`
  排除**空闲的**（`in_flight() == 0`）当前默认租约；**有在途工作时照常计数**
  （原始 Future 没结束就绝不回收）。`test_remediation_resource_lease.py` 的既有租约语义
  全部保持通过。

### 3.3 每个 app 的域服务**从未被装配、也从未被取用**（P0，R05 的正题）

- **现象**：两个不同 `data_dir` 的 app 共享同一份签到状态、监控运行态、轮换锁与
  用量/健康缓存；A 经 HTTP 关掉 `agentrouter_auto` 后 B 读到的是 `False`。
- **复现**（本次新增门槛的第一版）：
  `test_R05C_查询签到后业务状态与缓存按app归属` 与
  `test_R05F_新C进另一轮资源可重建且旧认证不继承`。
  独立探针输出：`A runtime checkin svc: None`、`runtime.usage is per-app: True`（但取用点
  仍走模块默认实例）。
- **根因**（三处叠加）：
  1. `create_app` 从未调用 `runtime_mod.wire_domain_services(runtime)`，因此
     `runtime.checkin_service/query_service/monitor_service/usage_schedule_service` 恒为 `None`；
  2. 四个域的 `service_of()` 只认「显式传参 / 模块默认实例」；
  3. 组合层取用点 `_query_service()`/`_monitor_service()`/`_checkin_service()` 无条件返回
     `default_service()`，`_usage_service()`/`_health_service()` 甚至不存在，
     用量/健康包装直接调模块默认实例。
- **修复**：
  - `AppDeps.service_wiring` 字段 + `create_app` 调用 `wire_domain_services`；
  - `backend.runtime.current_service(attr)`（按当前 runtime 取域服务实例）；
  - 四个域的 `service_of()` 增加「当前 runtime」一级；
  - `balance_server` 的六个服务访问器改经 runtime 解析；新增 `_usage_service()`/`_health_service()`
    并接入 `load_usage_data`/`save_usage_data`/`record_account_usage`/`record_site_health`/
    `load_newapi_health`/`flush_usage`/`_final_usage_flush`；
  - 默认入口 app 的 runtime 显式指向模块默认实例（保证既有夹具的唯一缓存语义）。

### 3.4 任务表 `close()` 抛错会**跳过 flush 与资源移交**（P1）

- **现象**：注册表清理失败时，`AppDeps.shutdown`（最后一次用量落盘）与租约释放都不执行，
  32 个上游线程与全部 Session 留到进程结束。
- **复现**：`test_R05G_registry清理失败不跳过flush与资源移交` 第一次运行输出
  `order == ['close-attempt']`（缺 `'flush'`）。
- **根因**：`await registry.close()` 与后续步骤在**同一个 try 的 try 块**里，抛错直接跳到外层
  finally。
- **修复**（`backend/app.py`）：close 的异常先存进 `close_error`，flush 与 release 在
  独立的 try/finally 里照常执行，最后 `raise close_error` 重抛（不静默）。

### 3.5 顺带修掉的三个小缺陷

| 缺陷 | 位置 | 后果 | 修复 |
| --- | --- | --- | --- |
| `_path(name, fallback)` 死代码（零调用者，且是 `getattr(<对象>, <变量>)` 形态） | `balance_server._wire_runtime_services` | R04 静态门槛把它当「第二个万能入口」命中 | 删除（本次已改为显式列名） |
| `_bind_paths` 对 `Path` 调 `()` | `balance_server._wire_runtime_services` | 显式 app 启动即 `TypeError: 'WindowsPath' object is not callable`（域服务一旦真的接通就必然炸） | 改为显式列名的零参 provider |
| `NEWAPI_HEALTH_FILE` 悬空引用（R04-f 删除了该名字，provider 表没跟着改） | `balance_server.app_deps.path_providers` | 显式 app 读健康文件时 `NameError`（被上一行的 `TypeError` 挡在后面） | 改为 `health_service.NEWAPI_HEALTH_FILE` |
| `_spawn` 不带 label | `balance_server._spawn` | §R05.3 要求的「可读标签」缺失，「每轮调度恰一份」无法核对 | `label=getattr(coro, '__name__', '')` |

---

## 4. 测试迁移表（旧注入点 → 新注入点，以及保留的断言）

| 测试 | 旧注入点 / 断言 | 新注入点 / 断言 | 保留的判据 |
| --- | --- | --- | --- |
| `test_py01_app_factory.py::test_PY01D_生命周期启动恰好一次并收束已登记任务` | `registry.spawn(worker())`（基座表）+ `task.done()` | 进入 lifespan 后 `app.state.task_registry.spawn(worker())`；新增「本轮表 ≠ 基座表」「`task.cancelled()`」「本轮表清空」「基座表未被污染」 | startup 恰好一次、替身任务清理代码真的执行（`finished == ['cleaned']`）逐字保留，且**加严**：`done()` 不能靠事件循环兜底取消 |
| 同上 `test_PY01D_退出时先收束任务再做最终落盘` | `registry.spawn(...)` | `app.state.task_registry.spawn(...)` | `order == ['task-cleaned', 'flush']` 顺序断言逐字保留 |
| 同上 `test_PY01E_顺序进入两次生命周期调度不重复` | `reg.spawn(...)`，`len(reg.tasks) == 0` | 每轮 `app.state.task_registry.spawn(...)`；新增「两轮 registry 不同」「两轮退出都 `accepting=False`」「两轮集合清空」「基座表未被污染」 | `calls == [0, 1]`、`first is not second` 逐字保留，并覆盖「第二轮不得因上一轮关表而拒绝登记」 |
| 同上 `test_兼容_替换_background_tasks_仍改变取消范围` | 替换 `bs._task_registry.tasks`，断言 `bs._spawn` 写进被替换集合 | 不变（管**基座表**那一层），docstring 说明分层 | 「替换后的集合真的收到登记」反空转断言保留 |
| 同上（新增）`test_兼容_替换_本轮任务表仍改变取消范围` | — | 进入 lifespan 后替换 `app.state.task_registry.tasks` | 覆盖「本轮表」那一层：若实现把 `app.state.task_registry` 固定成基座表则失败 |
| `test_py07_lifecycle_resources.py::test_PY07D_...` | `monkeypatch.setattr(usage_service, 'flush', recording_flush)` | `monkeypatch.setattr(usage_service._default, 'flush', recording_flush)`（默认入口 app 的 runtime 就指向该实例） | 全部业务断言逐字保留：`task-cleaned < flush < pool-shutdown(wait=True)`、`pool_replaced`、`offline:py07d used == 3.0`、调度每轮恰一次、新池可用/旧池拒绝 |
| `test_py07_thin_entry_system.py::test_PY07F_入口无业务循环无写盘实现无独立状态` | 循环函数集合 `== {'_register_routes'}`；容器 3 项 | 循环集合 `== {'_register_routes', '_wire_runtime_services'}`（**恰好两个**，新增第三个仍失败）+ 循环体语句数 ≤6；容器仍 `== {'active_tokens', '_task_registry', '_ROUTE_TABLE'}` | 写盘零命中、函数规模 ≤20 行、`hasattr` 8 个业务状态全假、别名同一性 7 对逐字保留；**新增**运行期「本轮表 ≠ 基座表、退出复位」断言 |
| 同上 `test_PY07F_兼容转发仍按名现读…` | 转发清单里 `load_usage_data` → `usage_service.load_usage_data` 等 5 条 | 改为 `_usage_service().load` / `_usage_service().save` / `_usage_service().record` / `_health_service().load` / `_health_service().record` | 逐条「函数体必须出现实现模块.实现函数」的比对保留；反向核对「无调用者的公开函数 = 0」保留 |
| `test_remediation_dependencies.py::test_R04_静态_没有生产函数覆盖也没有第二个万能入口` | 按**函数参数名**（`name`/`key`/`attr`）判「万能口」 | 按**AST 形态**判定：(a) `getattr(x, <非字面量>)`；(b) `getattr(<模块对象>, <字符串>)`，模块对象清单含 `bs`/`balance_server`/`sys`/`owner`/`_mod`/`_owner`；受控例外只放 `PathBinder`（取值域闭合于 `FILE_KEYS`） | 「无生产函数覆盖」逐字保留；万能口判定**加严**：实测负例 `def get(name): getattr(mod, name)`、`getattr(query_domain,'query')`、`getattr(bs,'load_token_accounts')` 三者仍全部命中（见 §8 的 teeth 验证） |
| `test_integration_lifecycle.py`、`test_py05_checkin_orchestration.py` | —（未改） | 产品修复 §3.1/§3.2 后自动转绿 | 认证/缓存/额度/重试/签到/用量/取消断言全部原样通过 |

**未删除任何认证 / 缓存 / 额度 / 重试 / 签到 / 用量 / 路由 / 取消断言；未放宽忽略字段；
未用软停止替代取消。**

---

## 5. R05.4 门槛（新建 `tests/test_remediation_app_isolation.py`，12 条全过）

| 计划 §R05.4 要求 | 用例 | 关键断言（不只看 `Path`） |
| --- | --- | --- |
| ① 分别登录；A 令牌在 B 被拒；A 登出不撤销 B | `test_R05A_...` | `b_rejects_a_auth == {'authenticated': False}`、`b_rejects_a_sites == 401`、`a_rejects_b == 401`、`a_after_logout == 401`、**`b_after_a_logout == 200`** |
| ② 真实配置/账号/站点 HTTP 写不同内容，交错读回 + 实际文件归属（故意同 `site.id`/name） | `test_R05B_...` | 三个文件（`saved_config.json`/`newapi_sites.json`/`shared-site_accounts.json`）在各自根下都存在，且 A 的文件含 MARK_A 不含 MARK_B（反之亦然）；默认根为空目录 |
| ③ 查询/签到后核对 usage、health、key 缓存、签到状态 | `test_R05C_查询签到后业务状态与缓存按app归属`、`test_R05C_健康与密钥缓存按app归属` | 两套 `daily_usage.json` 各有 `shared-site:alice`；`newapi_health.json` 的 A 结论 `success=True`、B 结论 `error='boom'`；`keys_cache.json` 同 key ID=7 但明文各归各的 |
| ④ 真 startup/monitor 创建任务，记录 registry；只替换传输/SMTP/时钟 | `test_R05D_...` | 真 `_run_startup_event` 登记的 label 含 `daily_checkin_scheduler` + `daily_snapshot_scheduler`（各 1）；`registry is app.state.runtime.tasks` 且 ≠ 基座表；退出 `accepting=False` 且集合清空；monitor 经真实 HTTP start/status/stop，任务体替身真的被调度并清理 |
| ⑤ 关闭 A，B 继续服务且资源不被全局关闭；最后关闭 B 才回收 | `test_R05E_关闭A后B继续服务且资源不被全局关闭`、`test_R05E_A退出不影响B的独立资源与状态` | A 退出后 B 的 HTTP 仍 200；B 在跑时 `upstream_pool()` 未被替换；最后租约退出后池**被**替换（真的回收过）且无残留租约；A 退出后 B 的用量/健康落盘成功且只含自己的条目 |
| ⑥ 新 C 再进一轮：资源可重建、调度恰一份、旧认证不继承；同一 app 连续两轮 | `test_R05F_新C进另一轮...`、`test_R05F_同一app连续两轮...` | C 拒绝 A 的令牌（401）、C 的每轮表 ≠ 基座表、每轮调度器各 1、C 的设置默认值不被 A 污染、C 的 HTTP 写入落在自己的根；两轮的 `registry_id`/`lease_id`/`lifecycle_id` 全不同且都收束 |
| ⑦ startup 抛错/取消后仍清理；registry 清理失败不跳过 flush/资源移交 | `test_R05G_startup抛错或取消后已取资源仍清理`、`test_R05G_取消startup同样清理且不吞取消`、`test_R05G_registry清理失败不跳过flush与资源移交` | 抛错/取消后租约全部释放、已登记任务清理、`runtime.tasks`/`app.state` 复位回基座表、基座表未被永久关闭；close 抛错时 `order == ['close-attempt', 'flush']` 且 release 真的发生、异常重抛 |

---

## 6. 独立 S03 探针的 before / after

探针：`C:/Users/ytz/.codex/remediation/20260928/zcode-verify/zcode_factory_probe.py`（未改动，只读）
环境：`AUTH_USERNAME`/`AUTH_PASSWORD` 虚构、`NEWAPI_DATA_DIR` 绝对虚构根、
`MIHOMO_CONFIG` 虚构、`PYTHONPATH` = 源码副本根。

| 字段 | before（`data/zcode-factory-post-result.json`，前一次运行） | after（`data/zcode-factory-post2-result.json`，本次冻结副本） |
| --- | --- | --- |
| `b_read_belongs` | `"belongs-only-to-a"`（B 读到 A 的数据） | `null`（B 读不到） |
| `a_file_exists` | `false` | `true` |
| `b_file_exists` | `false` | `false` |
| `shared_root_file_exists` | `true`（写进了共享根） | `false` |
| `isolation_ok` | **`false`** | **`true`** |
| `a_and_b_share_registry` / `_tokens` | `false` / `false` | `false` / `false` |
| `data_dir_records_differ` | `true` | `true` |

---

## 7. 命令、退出码与产物

全部命令的 cwd、解释器、参数与完整 stdout/stderr 见 `commands/r05/`（下表的「输出」列）。
守卫日志在 `guard/`。所有命令都在**冻结源码副本** `source-fixed-r05`
（`29226ab6d5c825f36fcccb580891850797a4fb3a+dirty`，593 文件）上运行。

| # | 命令 | cwd | 输出 | 退出码 | 结果 |
| --- | --- | --- | --- | --- | --- |
| 1 | `build_source_copy.py --repo <worktree> --dest <abs>/source-fixed-r05 --manifest <abs>/source-fixed-r05-manifest.json` | `C:/Users/ytz/.codex/remediation/20260928` | — | **0** | 593 文件 / 6994526 B，HEAD+dirty |
| 2 | `run_python.py --source <abs>/source-fixed-r05 --data <abs>/data/zc-r05-run-full --guard-log <abs>/guard/r05-full.jsonl --env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml pytest tests/ -q -ra` | 同上 | `commands/r05/full.txt` | **0** | **630 passed**；`guard_verdict=pass`；`VERDICT=pass` |
| 3 | 同 #2，`--data data/zc-r05-full2 --guard-log guard/r05-full2.jsonl`（冻结副本复跑） | 同上 | `commands/r05/full2.txt` | **0** | **630 passed**；guard pass |
| 4 | 同 #2，测试集 = `test_remediation_app_isolation.py test_remediation_resource_lease.py test_py07_lifecycle_resources.py test_py01_app_factory.py test_py07_thin_entry_system.py test_remediation_dependencies.py`（`--data data/zc-r05-gate`） | 同上 | `commands/r05/gate-runner.txt` | **0** | **88 passed**；guard pass |
| 5 | `<worktree>/.venv/Scripts/python.exe -X utf8 -m pytest tests/ -q -ra --ignore=tests/test_waf.py` | worktree | `commands/r05/venv-full.txt` | **0** | **630 passed**（直连 venv 复跑） |
| 6 | 同上，`pytest tests/test_remediation_app_isolation.py -q` | worktree | `commands/r05/gate-venv.txt` | **0** | **12 passed** |
| 7 | `<venv>/python.exe -m ruff check --no-fix backend/ balance_server.py` | worktree | `commands/r05/ruff-product.txt` | **0** | `All checks passed!` |
| 8 | `<venv>/python.exe -m ruff check --no-fix tests/` | worktree | `commands/r05/ruff-tests.txt` | **0** | `All checks passed!` |
| 9 | 探针（§6 环境）`<venv>/python.exe -X utf8 <probe> <out.json>` | `source-fixed-r05` | `commands/r05/probe-post.txt`、`data/zcode-factory-post2-result.json` | **0** | `isolation_ok: true` |
| 10 | 探针（worktree 直跑，与 #9 互为对照） | worktree | `data/zcode-factory-post-result.json` | **0** | `isolation_ok: true` |

- 守卫日志：`guard/r05-full.jsonl`、`guard/r05-full2.jsonl`、`guard/r05-gate.jsonl` —— 三份都
  `guard_verdict=pass`（install/finish/child-records/env/source-readonly 全满足），
  `denials: 0`、`unguarded_python_children: []`、`missing_guard_records: []`。
- 未执行：`tests/test_waf.py`（手工网络脚本，项目默认排除，同前几批）。
- 失败：0。未执行：1 个文件（上述，属预期排除）。

---

## 8. 门槛的「牙齿」验证（不是只跑绿）

改静态门槛最怕放成空洞断言。本次对 `test_R04_静态_没有生产函数覆盖也没有第二个万能入口`
做了正负例实测（同一段判定逻辑跑 5 个合成样本）：

| 合成样本 | 期望 | 实测 |
| --- | --- | --- |
| `def get(name): return getattr(backend_module, name)` | 命中 | 命中（`<非字面量>`） |
| `def f(): return getattr(query_domain, "query")` | 命中 | 命中 |
| `def f(): return getattr(bs, "load_token_accounts")` | 命中 | 命中 |
| `def f(): return getattr(runtime, "tasks")`（固定属性读） | 不命中 | 不命中 |
| `def f(binder, name): return getattr(binder, name)`（受控路径绑定器） | 不命中 | 不命中 |
| 真实入口源码 | 不命中 | 不命中（0 条） |

`test_PY07F_入口无业务循环…` 同样保持严格：循环函数集合是**恰好两个**（新增第三个即失败），
循环体语句数 ≤6，容器清单仍 `==` 三项而不是 `⊆`。

---

## 9. 偏离、边界与留给 R06 的部分

### 9.1 明确未做（属 R06，本次未提前实现）

- 取消中的在途工作移交、超时移交、`recovery_required` 门禁、CleanupCoordinator；
- 单项成功点的 completion ledger（R06.1）；
- 单账号完成时的身份/日期校验与「逐结果消费点」记账（R06.1）；
- 长等待路径的取消收尾细化（R06.2）——本次只消费既有租约 API。

### 9.2 与计划措辞的一处偏差（最小替代，已说明）

计划 §R05.4 第 6 条写「新 C 再进一轮，资源可重建、调度恰一份、旧认证不继承」。
**「资源可重建」的可核对判据本次用「共享池对象在最后租约退出后被替换」表达**，
而不是「新 app 必须看到新池」：`backend.infra.pool` 是**进程唯一**池（规格 §3 明确要求
单一共享池、不按 app 分池），所以「C 看到新池」只在 A/B 已全部退出时成立。
`test_R05E_关闭A后B继续服务且资源不被全局关闭` 覆盖了「B 还在跑时不得换池」这一半，
`test_R05F_新C进另一轮...` 覆盖「A/B 全退后 C 可正常跑」。这是计划文字与「单一池」
约束的张力，按单一池的硬约束处理。

### 9.3 默认入口 app 的语义（本次明确的设计取舍）

默认入口 app（`balance_server.app`，`provider_bound=True`）的 runtime **显式指向模块默认
服务实例**。理由：它的路径 provider 本来就指向模块级兼容名字，模块默认实例与 runtime 实例
读写同一批文件；若各持一份，会出现「两个实例同一文件、内存缓存互不可见」的中间态，
既有夹具的 `reset_cache()` 会变成空转。显式 app（`data_dir` 由组合层显式注入）则各持一套。
两种情形都在 `test_R05C`/`test_R05F` 与既有 600+ 用例里被覆盖。

### 9.4 未执行 / 排除

- `tests/test_waf.py`：手工网络脚本，项目 `addopts` 默认排除，同前几批。

---

## 10. 回退包

| 包 | 位置 | 内容 |
| --- | --- | --- |
| 整批 R05 批前状态（前一次运行建立，**未改动**） | `C:/Users/ytz/.codex/remediation/20260928/rollback/R05/`（`MANIFEST.json` + 72 个批前文件） | 回退整批 R05 用这一份 |
| 本次续做的补充快照 | `C:/Users/ytz/.codex/remediation/20260928/rollback/R05-cont/`（`MANIFEST.json` + 本次改动的批前副本） | 逐文件 `final_sha256` 可核对；`backend/runtime.py` 与 `tests/test_remediation_app_isolation.py` 标注为 **R05 新增**（批前不存在，回退时删除） |

诚实说明：上一次中断的运行在「已改 runtime.py/已改 app.py」到「本次续做之前」之间的
**中途状态没有被快照**。`R05-cont/MANIFEST.json` 的 `note` 字段明确记了这件事，未伪造：
整批回退请用 `rollback/R05`；只回退本次续做需按 manifest 的 `final_sha256` 逐文件处理。

---

## 11. 结论

- **门槛通过**：
  - 全量 **630 passed / 0 failed**（运行器与直连 venv 各一次，exit 0，guard pass）；
  - R05.4 的七项要求由 `tests/test_remediation_app_isolation.py`（12 条）逐条覆盖；
  - 独立 S03 探针 `isolation_ok: true`（前一次为 `false`）；
  - Ruff 两条命令 `--no-fix` 退出码 0。
- **修复了 4 个真实产品缺陷**（§3.1—§3.4）与 3 个顺带缺陷（§3.5），全部给到最小复现，
  未用测试写法绕过。
- 剩余项：R06 的取消/超时/恢复门禁与 completion ledger（§9.1），**未声称已通过**。
