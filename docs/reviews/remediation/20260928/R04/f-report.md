# R04-f 报告：剩余 system/static/startup/兼容转发接通，删除 owner 安装链

- 批次：R04-f（R04 的第六个子批次，R04 收尾；前置 R02、R03、R04-a/b/c/d/e 已完成且保持）
- 日期：2026-09-28
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`
- Python / 运行器 / mihomo quirk：同 `e-report.md`（`.venv` 3.12.11；运行器
  `docs/reviews/remediation-tools/run_python.py`；显式
  `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`；未改 R01 工具）
- 与 **R04-e** 同一次实施、同一次验证（命令/退出码/守卫日志见 `e-report.md` §5，
  本节只列与入口侧相关的部分）

## 1. 范围（执行手册 §R04.3 的 R04-f 行 + §R04-a §5.5）

> 「剩余 system/static/startup/兼容转发接通，删除 owner 安装链」
> 门槛：「完整生产图无反向入口；R05 接口齐全」

§R04-a §5.5 的迁移顺序逐条落点：

1. system/static 的路径参数改从 runtime 取（`FRONTEND_DIST` / `LEGACY_INDEX` / `_PROXY` /
   `MIHOMO_*`）→ `AppDeps.static_sources` / `AppDeps.proxy_info_sources`；
2. startup 编排改调 runtime 服务 → `_startup_event_impl` 调各域服务（状态在服务实例上）；
3. 删除六个 `install`/`configure`/`bind` 调用与各域 `_owner`/`_name`/`_call` → 已完成
   （R04-c 删 upstream，R04-e 删四域，R04-f 删 `TaskRegistry.owner`/`bind`/`_live_tasks`）；
4. 收缩兼容转发到「有调用者清单」的最小集 → 删除 29 个零调用者名字（§3）；
5. 更新入口形状快照测试 → 按新形状重写（不放松，§4）。

## 2. 改动文件与旧符号 → 新所有者映射

| 旧符号（位置） | 新所有者（R04-f 后） | 迁移方式 |
| --- | --- | --- |
| `TaskRegistry.owner` / `bind(owner)` / `_live_tasks()`（`backend/app.py:115-150`） | **删除** | 任务集合就是 `registry.tasks`（唯一权威持有方）；组合层创建 registry 并注入 `AppDeps.tasks` |
| 入口 `_background_tasks`（`balance_server.py:114`） | **删除** | `bs._task_registry.tasks` 即同一集合；`_spawn` 转发到 registry |
| `BALANCE_SERVER_STARTUP`（`backend/app.py:64`，全仓零引用） | **删除**（R04-a U-2） | 字符串接缝已由 `AppDeps.startup` 取代 |
| 入口 `_app_lifespan()` + `__getattr__('_lifespan')` 转发 | `__getattr__` 直接返回 `app.router.lifespan_context` | 少一层间接；`bs._lifespan(bs.app)` 用法不变 |
| `FRONTEND_DIST` / `LEGACY_INDEX` 由入口 handler **直接读** | `AppDeps.static_sources`（组合层注入 `lambda: (FRONTEND_DIST, LEGACY_INDEX)`）+ `app.state.static_sources` | handler 只向 runtime 取参数；`monkeypatch.setattr(bs, 'FRONTEND_DIST', …)` 仍生效 |
| `_PROXY` / `MIHOMO_GROUP` / `MIHOMO_CONFIG_FILE` 由入口 handler 直接读 | `AppDeps.proxy_info_sources` + `app.state.proxy_info_sources` | 同上；`probe_tcp_fn` 仍由入口现读注入 |
| `_load_dotenv()`（入口薄包装，零调用者） | **删除** | `.env` 加载由 `backend.config` 在常量求值前完成（PY-01 既有修复） |
| `_read_json_models` / `_blank_checkin_state` / `_checkin_add_log` / `_checkin_save` / `_checkin_load` / `_anyrouter_account_deps`（入口零调用者） | **删除** | 实现分别在 `backend.storage.json_store` / `backend.checkin` / `backend.services.checkin_state` / `backend.providers.anyrouter` |
| `_classify_query_error` / `_query_balance_impl` / `_sign_in_impl`（入口零调用者） | **删除** | 实现在 `backend.providers.newapi` / `anyrouter` |
| `_confirmed_checkin` / `_current_checkin_records` / `_recount_checkin` / `_persist_checkin_confirmations` / `_anyrouter_checkin_status_payload` / `_newapi_checkin_status_payload`（入口零调用者） | **删除** | 实现在 `backend.checkin` |
| `_mihomo_endpoint` / `_mihomo_select_via_module`（入口零调用者） | **删除** | 实现在 `backend.query`（`_mihomo_select_via_module` 由 `_build_key_deps` 直接引 `query_domain.` 那份） |
| `_usage_service()`（入口零调用者） | **删除** | `usage_domain.default_service()` 由组装块直接调用 |
| `add_anyrouter_checkin_log` / `add_newapi_checkin_log` / `save_anyrouter_checkin_state` / `save_newapi_checkin_state` / `load_anyrouter_checkin_state` / `get_waf_cookies` / `mask_proxy_url` / `save_keys_list_cache` / `save_newapi_health`（入口零调用者） | **删除**（`load_anyrouter_checkin_state` 保留，入口 startup 调用） | 实现分别在 `backend.checkin` / `backend.upstream` / `backend.system` / `backend.services.keys` / `backend.services.health` |
| `KEYS_CACHE_MAX_AGE` / `TOKEN_LIST_PATH` / `TOKEN_EXPIRE_SECONDS` / `NEWAPI_HEALTH_FILE`（入口零调用者常量） | **删除**（`TOKEN_PAGE_SIZE` 保留，测试引用） | 常量在 `backend.services.keys` / `backend.config` |
| `reveal_key_values` / `_reveal_scope` / `_reveal_accounts`（入口零调用者别名） | **删除** | 实现与权威名在 `backend.services.keys` |
| `login` / `logout` / `check_auth`（入口别名，零调用者） | **保留**（鉴权三条路由由工厂 include，别名是公开 API 面的一部分） | 由反向核对白名单显式列出（§3.2） |
| 各域 `_owner` / `install` / `_mod` / `_name` / `_call`（四域 + upstream） | **删除** | R04-c（upstream）+ R04-e（query/checkin/monitor/usage_schedule） |
| 新符号 | 位置 | 语义 |
| --- | --- | --- |
| `AppDeps.static_sources` / `AppDeps.proxy_info_sources` | `backend/app.py` | 静态资源根与代理诊断参数的**现读取用点**；`create_app` 挂到 `app.state` |
| `app.state.static_sources` / `app.state.proxy_info_sources` | `backend/app.py::create_app` | system/static handler 的参数来源（缺省退回构造时快照，纯工厂用例不变） |
| `bs._checkin_service()` / `_monitor_service()` / `_query_service()` / `_usage_service()`（`_usage_service` 未保留） | `balance_server.py` | 各域服务实例的取用点（组合层内部用） |
| `_build_query_deps` / `_build_checkin_deps` / `_build_monitor_deps` / `_build_usage_deps` | `balance_server.py` | 各域依赖集合的组装（字段 = `lambda: <入口兼容名>`） |

## 3. 兼容转发收缩（有调用者清单）

### 3.1 方法

`commands/_compat_inventory.py` / `_entry_callers.py` / `_entry_reachability.py`（脚本留档）：
对入口每个顶层定义统计**三类调用者** ——

1. **入口内部**：路由表 `_register_routes` 注册、`_build_*_deps` 注入、`app_deps`/组装块引用；
2. **测试**：`bs.<name>`、`monkeypatch.setattr(bs, '<name>', …)`、`getattr(bs, '<name>')`；
3. **归档探针**（`docs/reports/**/*.py`、`docs/reviews/evidence/**/*.py`）：只作参考，
   不因为归档脚本引用而保留生产名字。

三类全为零的名字**删除**。批前/批后入口顶层名字集合之差共 **41 个**：
8 个业务状态对象（`checkin_state` / `anyrouter_checkin_state` / `newapi_checkin_states` /
`checkin_settings` / `monitor_state` / `_waf_pass_cache` / `_balances_query_lock` /
`_background_tasks`）+ 1 个入口私有函数（`_app_lifespan`，`__getattr__` 内联）+ 32 个
零调用者转发/常量/别名（§2 表逐条列出；脚本输出见 `commands/_compat_inventory.py`）。
**不保留「看起来还在、没人调用」的空壳转发** ——
这正是 §R04.3 末行「不留一份未被调用的新实现」的镜像要求。

### 3.2 最终形状（反向核对）

| 判据 | 值 | 证据 |
| --- | --- | --- |
| 入口顶层定义 | 159（函数）+ 1 类 + 62 模块赋值 | `_compat_inventory.py` |
| 公开函数 | 114 | 同上 |
| **无调用者的公开函数** | **0** | `test_py07_thin_entry_system.py::test_PY07F_兼容转发…` 第 3 组（运行期逐名核对路由表 + 测试引用 + 入口内部引用） |
| 转发快照清单 | 84 条（逐条比对函数体必须出现 `实现模块.实现函数`） | 同用例第 2 组 |
| 路由 | 52 条显式（50 API + 2 页面），catch-all 最后 | `test_PY07A_五十二条基线路由…`、`test_PY07C` 子进程探针 |
| 循环 / 写盘 / 容器 | 循环只在 `_register_routes`；无直接写盘；模块级容器 3 项（`active_tokens` / `_task_registry` / `_ROUTE_TABLE`） | 同用例第 1、2、3 组 |
| 入口函数规模 | 最大 `_startup_event_impl` 14 行（≤20） | 同用例第 6 组 |
| `BALANCE_SERVER_STARTUP` | 已删除（`hasattr` 为假） | 同用例第 4 组的 `hasattr` 断言族（见 §4.2） |
| `TaskRegistry.owner`/`bind`/`_live_tasks` | 全部 `hasattr` 为假 | `test_R04_静态_各域不再有owner安装链` + `test_PY07C` 的 `registry_has_owner_attr` |

## 4. 入口形状快照测试的更新（R04-a U-7）

§R04-a U-7 要求：这两个清单断言在 R04-f 完成时**按新形状整体重写一次**，
**不能放松成空洞断言**，中间子批次不逐个修改（避免「边改边绿」的假证据）。

### 4.1 容器清单（`tests/test_py07_thin_entry_system.py` 原 L166-171）

| | 迁移前 | R04-f 后 |
| --- | --- | --- |
| 断言 | 恰好 11 项：`active_tokens`、`_background_tasks`、`_task_registry`、`_ROUTE_TABLE`、`monitor_state`、`checkin_state`、`anyrouter_checkin_state`、`newapi_checkin_states`、`checkin_settings`、`_waf_pass_cache`、`_balances_query_lock` | 恰好 **3 项**：`active_tokens`、`_task_registry`、`_ROUTE_TABLE` |
| 严格性 | `set(containers) == expected` | 同（**未放松**） |
| 新增 | — | 第 4 组：**运行期** `hasattr` 断言入口**没有** 8 个业务状态名；`_task_registry is app.state.task_registry`；`_task_registry.tasks is app.state.task_registry.tasks` |

### 4.2 静态 AST 扫描 + 运行期断言（计划 §R04-f 门槛的原话）

> 「`test_py07_thin_entry_system.py:56-87` 的静态 AST 扫描仍零命中（注意它只扫
> `import`/`import_module`/`__import__`/`sys.modules` 下标，**不扫 `getattr`**，
> 所以必须补运行期断言，否则会像现在一样"绿着但 S02 仍存在"）」

补上的**运行期**断言（两处，互不替代）：

1. `test_py07_thin_entry_system.py::test_PY07F_入口无业务循环无写盘实现无独立状态` 第 4 组
   —— 入口 `hasattr` 8 个业务状态名全为假（S06 判据）；
2. `tests/test_remediation_dependencies.py::test_R04_运行期_只导入下层时入口不进sys_modules且下层不持有入口对象`
   —— 子进程只导入下层模块：入口不进 `sys.modules`，且**遍历下层模块命名空间**逐个检查
   有没有对象 `is balance_server` 或 `__module__ == 'balance_server'`（这覆盖 `getattr`
   动态读取留下的任何运行期引用）。另有 `test_R04_运行期_组合层注入的是依赖而非入口模块`
   逐字段核对注入的是取用回调、不是模块对象或业务状态容器。

`test_R04_静态_下层不import入口也不动态反向取名字` 还把静态扫描本身加严到覆盖
`getattr(<入口>, '<name>')` 形态（原扫描的缺口）。

### 4.3 转发清单（原 L227-278 的 47 条）

重写为 **84 条**（`forwards` 字典），每条都断言入口函数体出现
`实现模块别名.实现函数`；并新增**反向核对**（§3.2 的「无调用者的公开函数 = 0」）。
清单比原来长是因为：R04-e 把四个域的 handler 实现全部收到 `backend.*` 后，
入口对这些名字的转发**仍有调用者**（路由表注册 + `_build_*_deps` 注入 + 测试替换点），
而原来只有 47 条是因为当时部分实现仍在入口内联。

## 5. 门槛证据

### 5.1 完整生产图无反向入口

| 判据 | 证据 |
| --- | --- |
| 静态：下层不 import 入口、不 `getattr` 入口、无 `_owner`/`_name`/`_call`/`install` | `test_R04_静态_下层不import入口也不动态反向取名字`、`test_R04_静态_各域不再有owner安装链`（参数化 7 个模块） |
| 静态：无生产函数覆盖、无万能 `get(name)` 取用口 | `test_R04_静态_没有生产函数覆盖也没有第二个万能入口` |
| 运行期：只导入下层时入口不进 `sys.modules`、下层不持有入口对象 | `test_R04_运行期_只导入下层时入口不进sys_modules且下层不持有入口对象`（子进程） |
| 运行期：注入的是依赖回调而非入口模块/状态 | `test_R04_运行期_组合层注入的是依赖而非入口模块` |
| 运行期：四域经真实 HTTP / lifespan 取用注入依赖 | `test_R04_运行期_查询域…` / `_签到域…` / `_监控域…` / `_用量域…` / `_startup经lifespan激活三域` |
| 真实 HTTP smoke（六步） | `commands/r04ef-smoke.txt` 的 `R04EF_SMOKE` 输出：`entry_states_absent` 8 名全 true |
| 生产图实际注册 | 52 条显式路由逐条对上基线；`test_PY07C` 子进程两条入口路径（`python balance_server.py` 与 `uvicorn balance_server:app`）装载同一组装、任务表属当前 app、不占端口 |

### 5.2 R05 接口齐全

R04 只交付「接口形状」，实际按 app 组装是 R05 的工作。本批可供 R05 直接使用的接缝：

| 接缝 | 位置 | R05 用途 |
| --- | --- | --- |
| `AppDeps`（含 `data_dir` / `tasks` / `credential_source` / `startup` / `shutdown` / `keys_service` / `static_sources` / `proxy_info_sources`） | `backend/app.py` | 每 app 一套依赖，工厂不再回读 `.env` |
| `XxxService` + `XxxDeps` + `configure(deps, *, service=)` + `default_service()` | 四域 + keys | `build_runtime()` 给每个 app 建独立实例并注入依赖 |
| `DataPaths.from_root(data_dir)` | `backend/storage/paths.py` | 按 app 数据根解析固定业务文件与站点文件 |
| `SitesRepository` / `AccountsRepository` / `SettingsRepository`（构造时绑定路径） | `backend/repositories/*` | 每 app 一套仓储 |
| `UsageService` / `HealthService` / `KeysService`（实例字段持缓存与路径） | `backend/services/*` | 每 app 一套缓存与落盘 |
| `TaskRegistry`（只持 `self.tasks`） | `backend/app.py` | R05.3 的 `spawn(coro, label=...)` / 每轮 lifespan 独立 registry |
| `ResourceLease` / `acquire/submit/run/begin_stop/finish_operation/release` | `backend/infra/lease.py`（R04-c） | R05 的 per-app lease、R06 的超时移交 |
| `ProviderContext` | `backend/providers/context.py`（R04-c） | 每 app provider 上下文 |
| `app.state.static_sources` / `proxy_info_sources` | `backend/app.py` | system/static 参数按 app 提供 |

**未做（明确留给 R05/R06，见 §7）**：per-app `build_runtime`/数据根接线、每轮 lifespan
独立 registry、`TaskRegistry.spawn(coro, label=…)`、`OperationRegistry`、取消/超时/恢复门禁。

## 6. 测试迁移表

| 测试 | 原断言 | R04-f 后 | 保留的判据 |
| --- | --- | --- | --- |
| `test_py07_thin_entry_system.py::test_PY07F_入口无业务循环无写盘实现无独立状态` | 容器清单 11 项 + 别名同一性 10 对（含 `query_domain._name('_waf_pass_cache')`） | 容器清单 3 项 + **运行期**入口无业务状态 + 别名同一性 7 对（去掉已删除的域状态对） | 循环/写盘/函数规模断言逐字保留；新增的 `hasattr` 断言比原来更严（原来只查清单，不查「入口有没有这些名字」） |
| 同上（第 2 组转发清单） | 47 条 | 84 条 + 反向核对「无调用者的公开函数 = 0」 | 「函数名相同不代表还在入口实现里」的逐条函数体比对保留 |
| 同上（键服务对象同一性） | 4 个名字含 `reveal_key_values` | 4 个名字改为 `KeyCtx` / `_parse_token_items` / `_token_row` / `list_account_keys` | 同一性判据保留（只换成仍有调用者的四个） |
| `test_py07_lifecycle_resources.py::test_PY07C…` | `registry_owner == 'balance_server'`、`registry_bound_to_module` | `registry_has_owner_attr is False`、`registry_owns_tasks is True` | 两条入口路径装载同一组装、52 路由、数据根、不占端口全部保留 |
| `test_py07_thin_entry_system.py::test_PY07F_provider与服务保存的对象不是入口业务对象` | 注释提到「其余四域属 R04-e，未完成前仍保留 `_owner`」 | 注释更新（R04-e 已完成）；断言不变（只对 upstream 断言删除） | provider 上下文实例三元组、共享缓存同一对象、按名现读保留 |
| `tests/test_backend_storage.py` 文件头 | 「`_atomic_write_json` / `_read_json_models` 是现行 balance_server 里的两个基础函数」 | 未改（`_atomic_write_json` 仍在入口，`_read_json_models` 已删除；文件头是描述性文字，断言走 `backend.storage.json_store`） | 原子写/损坏文件/临时文件清理断言全部保留 |
| `tests/test_py01_app_factory.py` | `bs.app.state.task_registry.tasks is bs._background_tasks` | `bs.app.state.task_registry.tasks is bs._task_registry.tasks` | 「入口 app 在导入后没有已登记任务」「替换 `_background_tasks` 仍改变取消范围」等价改写为替换 `bs._task_registry.tasks`（反空转断言保留） |
| `tests/test_py07_routes_static.py::test_PY07B_catch_all注册在最后且静态根来自注入路径` | `monkeypatch.setattr(bs, 'FRONTEND_DIST', other)` 后 `bs.frontend_index()` 跟着变 | 不变（注入的取用点就是 `lambda: (FRONTEND_DIST, LEGACY_INDEX)`） | 「静态根来自注入路径、不写死仓库路径」判据保留 |

**未删除任何认证/缓存/额度/重试/签到/用量/路由断言**；未放宽忽略字段；未用软停止替代取消。

## 7. 命令、退出码与结果

命令、环境、退出码、输出位置与守卫日志**与 `e-report.md` §5 完全同一批**（R04-e 与
R04-f 在同一次实施中完成，共享同一次验证）：

- 批前基线：`commands/r04ef-pre-full.txt`（599 passed，exit 0，守卫 pass）
- 运行器必需集（14 文件）：`commands/r04ef-required.txt`（351 passed，exit 0，守卫 pass）
- 运行器 R04 门槛：`commands/r04ef-gate.txt`（18 passed，exit 0，守卫 pass）
- 运行器全量：`commands/r04ef-full.txt`（**617 passed**，exit 0，守卫 pass）
- 最终冻结源码复跑：`commands/r04ef-full2.txt`（**617 passed**，exit 0，守卫 pass）、
  `commands/r04ef-required2.txt`（351 passed，exit 0）、`commands/r04ef-gate2.txt`（18 passed，exit 0）
- 逐域：`commands/r04ef-dom-{query,checkin,monitor,usage}.txt`（92 / 106 / 30 / 78，全 exit 0）
- 真实 HTTP smoke：`commands/r04ef-smoke.txt`（exit 0，守卫 pass，`ok:true`）；
  最终冻结源码复跑 `commands/r04ef-smoke2.txt`（exit 0，守卫 pass，`ok:true`）
- 守卫日志：`guard/r04ef-*.jsonl`（全部 `guard_verdict=pass`）
- venv 全量：`commands/r04ef-post-full-pytest.txt`（617 passed，exit 0）
- ruff：`commands/r04ef-ruff-product.txt`（exit 0）、`commands/r04ef-ruff-tests.txt`（exit 0）

`tests/test_waf.py` 保持默认排除。

## 8. R04.1 要求的所有权表（R04 收尾状态）

§R04.1 的目标所有权表逐行落点（「当前所有者」= R04-f 后**实际代码**的持有方）：

| 对象 | 创建/持有方（R04-f 后） | 使用者与收尾责任 | 状态 |
| --- | --- | --- | --- |
| AppConfig/DataPaths | `backend.config` 提供值；`AppDeps.data_dir` 是「该 app 的数据根」（组合层注入） | 仓储按 `data_dir`/路径 provider 构造（`_sites_repo`/`_accounts_repo`/`_settings_repo`）；**不可运行时改全局常量**（R05 的 `DataPaths.from_root` 已就位） | 部分：R05 的 per-app `build_runtime` 未做 |
| settings/accounts/sites 仓储 | 入口组装块按 app 路径 provider 构造（`_sites_repo` 等） | 服务/入口显式调用；不从入口回取路径（`_name('CONFIG_FILE')` 已删） | 完成（R04-b + R04-e 的 `CONFIG_FILE` 注入） |
| AuthState | `app.state.active_tokens`（入口 `active_tokens` 是同一 dict 的别名） | auth API/middleware 同一状态；`credential_source` 每次现读入口凭据名 | 完成（PY-01/R04-f） |
| KeyService 的列表/明文/会话/限流缓存 | `KeysService` 实例字段（`backend/services/keys.py`） | 路由经 `app.state.keys_service`；服务负责 load/reset/flush | 完成（R04-b/d） |
| 三类签到状态/任务关联 | **`CheckinService` 实例字段**（`checkin_state` / `anyrouter_state` / `newapi_states`） | 业务结果落盘（`checkin_state_service.save` 剔除 `task`），任务句柄不序列化 | **完成（R04-e，S06）** |
| monitor 状态 | **`MonitorService.monitor_state`**（纯内存，不落盘） | monitor 路由/循环；停止自己的任务 | **完成（R04-e）** |
| usage/health 缓存及 dirty | `UsageService` / `HealthService` 实例字段（R04-b） | query/checkin/monitor/snapshot 按 app flush | 完成（R04-b；R04-e 接入注入） |
| WAF/协议上下文 | `ProviderContext` 实例（三个 provider 各一；共享 `shared_status_cache`） | 按现有站点/出口规则隔离和失效 | 完成（R04-c） |
| TaskRegistry/请求内操作登记 | 入口创建 `_task_registry` 并注入 `AppDeps.tasks`；集合 = `registry.tasks`（无 owner 回读） | R05/R06 收束（per-lifespan registry、`spawn(label=)`、OperationRegistry） | 部分：R05.3/R06 未做（§R04-a U-3 明确留给 R05） |
| SharedUpstreamResources | 进程唯一持有方 `backend.infra.pool` / `http`；经 `backend.infra.lease` 的租约借用 | app 租约借用，最后租约且无在途工作才关闭（R04-c 已实现最小接口） | 完成（R04-c 的最小接口）；R06 的异常场景未做 |
| 出口探测缓存 / 轮换独占锁 | **`QueryService.waf_pass_cache` / `.balances_query_lock`** | query 的轮换编排；keys 的 `in_rotation` 经同一把锁 | **完成（R04-e）** |
| 静态资源根 / 代理诊断参数 | `AppDeps.static_sources` / `proxy_info_sources`（组合层注入）→ `app.state.*` | system/static handler 向 runtime 取参数 | **完成（R04-f）** |

## 9. 未执行 / 偏离说明

1. **未执行**：`tests/test_waf.py`（手工网络脚本，项目默认排除）。
2. **偏离（已说明）**：运行器默认虚构 mihomo 配置带 `external-controller`（同
   R02/R03/R04-b/c/d/e，用 `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml` 覆盖）。
3. **最小替代（保留 `login`/`logout`/`check_auth` 别名）**：这三个名字在入口零调用者
   （路由由工厂 include `backend.api.auth`），但它们是**公开 API 面**的一部分
   （`bs.login` 是文档/调用方可见的入口名），且 R04 门槛的「无空壳转发」判据针对的是
   **业务实现转发**。处置：保留别名，由反向核对的显式白名单列出（不是静默豁免 ——
   白名单写在断言里，新增公开函数仍会失败）。
4. **`_usage_service()` 未保留**：R04-e 初版加了它但零调用者，按同一原则删除
   （组装块直接 `usage_domain.default_service()`）。
5. **`load_anyrouter_checkin_state` 保留**：入口 `_startup_event_impl` 调用它
   （恢复顺序与原实现一致），属「有调用者的兼容转发」。
6. **未做**：R05 的 per-app runtime/数据根接线、R06 的取消/超时/恢复门禁。
   **未声称已通过。**

## 10. 回退包

位置：`C:/Users/ytz/.codex/remediation/20260928/rollback/R04ef/`
（71 个批前文件的实际内容 + `MANIFEST.json`；与 R04-e 同一份 —— 两批同一次实施）。
本批新增（回退时删除）：`tests/test_remediation_dependencies.py`。

## 11. 结论

- R04-f 门槛**通过**：
  - **完整生产图无反向入口**：静态（不 import/不 `getattr`/无 owner 安装链/无函数覆盖/
    无万能 get）+ 运行期（子进程只导下层 + 下层不持有入口对象 + 四域经真实 HTTP/lifespan
    取用注入依赖）双证据（§5.1）；
  - **R05 接口齐全**：`AppDeps` 全字段、四域 `Service`/`Deps`/`configure`/`default_service`、
    `DataPaths.from_root`、三仓储实例化、三缓存服务实例化、`TaskRegistry.tasks`、
    `ResourceLease`、`ProviderContext`、`app.state.static_sources`/`proxy_info_sources`（§5.2）；
  - **兼容转发收缩到有调用者清单**：32 个零调用者转发/常量/别名删除（入口顶层名字共减 41 个），公开函数无调用者 = 0，
    转发快照 84 条逐条比对函数体（§3）；
  - **入口形状快照按新形状重写**（不放松，§4），并补上计划点名的运行期断言。
- 全量：批前 599 → 批后 **617 passed**（0 failed）；ruff 两命令 `--no-fix` 退出码 0。
- 剩余项已在 §8/§9 逐条标明并指向 R05/R06，**未声称已通过**。
