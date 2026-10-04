# R04-a 反向依赖与状态归属盘点（只读）

- 批次：R04-a（子批次首项，实施动作见 `docs/reviews/deepseek-python-refactor-remediation-plan.md:271`）
- 仓库工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab`，含未提交的 PY-00..PY-08 改动（本报告的候选版本）
- 方法：`rg`/`grep` + AST 静态解析 + 定向文件阅读。**未**导入 `balance_server`、未运行产品代码、未运行测试、未访问网络、未读取任何真实 `.env` / 业务 JSON / session 缓存 / Mihomo 配置。
- 本报告只做盘点与映射，**未修改任何产品代码**；行号以当前工作树为准，实施时可能漂移。
- 结论先行：**计划 §R04 的目标方向可行，但 §R04.4 里有一处对当前代码的判断不成立**（`keys.py` 的 `configure(owner)` 从未收到过 owner，见 §1.5 与 §5.0 的 U-1），另有一处实现比计划描述更差（`KeyDeps.pool_executor` 是**值快照**而非"快照风险"，见 §3.3）。

---

## 0. 术语与统计口径

- **反向依赖**：`backend/**` 里对入口 `balance_server` 模块对象或入口模块级名字的**运行期读取**。当前实现统一表现为「模块级 `_owner` + `_name()/`_call()/`_owner_attr()` 按名字现读」。
- 统计口径：AST 遍历 `ast.Call`，函数名为 `_name` / `_call` / `_owner_attr` 且第一个实参是字符串常量；**排除这些函数自身的定义体**。`_name(<非常量>)` 共 4 处，全部是 `_call` 内部对 `_name` 的转发（`backend/checkin.py:100`、`backend/query.py:96`、`backend/monitor.py:84`、`backend/usage_schedule.py:86`），已计入其所属模块。
- 「读」= 从入口取名字/对象；「写」= 改入口模块属性或改入口对象的内容。

### 0.1 逐模块命中数（反向依赖热点）

| 模块 | `_owner` 定义/读写 | `_name` | `_call` | `_owner_attr` | 合计动态读取 |
| --- | --- | --- | --- | --- | --- |
| `backend/checkin.py` | `_owner` 定义 L70、写 L79、读 L84、`_mod` L82 | 28 | 55 | 0 | **83** |
| `backend/query.py` | 定义 L73、写 L79、读 L84、`_mod` L82 | 36 | 33 | 0 | **69** |
| `backend/monitor.py` | 定义 L61、写 L67、读 L72、`_mod` L70 | 5 | 5 | 0 | **10** |
| `backend/usage_schedule.py` | 定义 L63、写 L69、读 L74、`_mod` L72 | 4 | 39 | 0 | **43** |
| `backend/services/keys.py` | 定义 L186、写 L321、读 L338、`_owner_attr` L336 | 0 | 0 | 1（调用点 L350） | **1** |
| `backend/upstream.py` | 定义 L58、写 L113、读 L77/L86、`_owner_attr` L84 | 0 | 0 | 1（调用点 L97） | **1** |
| `backend/app.py` | 无 `_owner`；`TaskRegistry.owner` 现读 L121-125 | 0 | 0 | 0（用 `getattr`，L122） | **1** |
| `backend/providers/**` | 无 `_owner`；三个 `set_*` 钩子槽位 | 0 | 0 | 0 | **0**（见 §1.4） |
| `backend/system.py` / `backend/static_site.py` | 无 `_owner`；路径/参数由入口显式传入 | 0 | 0 | 0 | **0**（见 §1.6） |
| 合计 | — | 73 | 132 | 3 | **208** |

入口侧安装链（`sys.modules[__name__]` 6 处 + `bind` + `configure` + 4 次 `install` + hooks）见 §1.3。

---

## 1. 反向依赖逐项清单

### 1.1 `backend/checkin.py`（83 处）

`_owner` 生命周期：`install(owner)`（L73-79）由入口 L1706 在导入期调用一次；`_mod()`（L82-86）未绑定时抛 `RuntimeError`；`_name`（L89-95）= `getattr(_mod(), name)`；`_call`（L98-100）= `_name(name)(*args)`。

读取的名字按语义分组（完整行号见 §1.7 表）：

| 名字 | 次数 | 代表行 | 读什么 | 读写 |
| --- | --- | --- | --- | --- |
| `checkin_state` | 1 | 108 | AgentRouter 签到状态 dict | 读对象；调用方后续就地写（L326/L1144/L1251 等） |
| `anyrouter_checkin_state` | 1 | 113 | AnyRouter 签到状态 dict | 读对象；就地写（L461/L526/L971 等） |
| `newapi_checkin_states` | 1 | 118 | 站点状态容器 dict | 读对象；就地写（L131-135） |
| `checkin_settings` | 1 | 123 | 签到开关 dict | 读对象；就地写（L1294-1315） |
| `NewapiSite` | 1 | 208 | 入口的模型类 | 读类型（`isinstance` + `type is` 判定） |
| `CHECKIN_STATE_FILE` / `ANYROUTER_CHECKIN_STATE_FILE` | 各 1 | 162-163 | 状态文件路径 | 读路径 |
| `datetime` | 2 | 253/258 | 入口持有的 `datetime` 类 | 读类型/调用（假时钟替换点） |
| `_spawn` | 1 | 263 | 受管任务登记函数 | 读函数（任务登记唯一写入者） |
| `usage_service` | 1 | 268 | 入口持有的用量服务**模块对象** | 读模块并 `.flush()` |
| `_get_waf_cookies_if_needed` | 6 | 494,1075,1110,1344,1363,1713 | WAF cookie 获取 | 读函数 |
| `_run_with_rotation` | 2 | 1215,1452 | 出口轮换调度 | 读函数 |
| `_sign_in_one` | 2 | 1217,1454 | 单账号签到 work | 读函数 |
| `_balances_query_lock` | 2 | 1150,1387 | 出口轮换独占锁 | 读锁对象并 `async with`（写锁状态） |
| `_site_or_error` / `_validate_newapi_accounts` / `active_newapi_accounts` / `load_newapi_accounts` | 1/1/1/2 | 244/248/234/239 | 站点定位、校验、账号口径 | 读函数 |
| `load_login_accounts` / `load_cookie_accounts` / `load_token_accounts` | 6/5/2 | 327/462/1106 等 | 三类账号加载 | 读函数 |
| `load_newapi_sites` / `load_newapi_checkin_state` | 6/1 | 1284/1654 等 | 站点清单、站点状态恢复 | 读函数 |
| `save_checkin_settings` / `save_newapi_sites` | 各 2 | 1317/1328 等 | 设置与站点落盘 | 读函数（触发写盘） |
| `record_account_usage` | 1 | 272 | 用量记账 | 读函数（写 usage 缓存） |
| `sign_in` / `sign_in_with_token` / `sign_in_login` / `sign_in_newapi` | 3/2/1/2 | 509/1118/395/660 等 | 四类签到 | 读函数 |
| `query_balance_newapi` / `newapi_turnstile_status` / `newapi_checkin_info` | 2/2/2 | 677/632/1858 等 | 站点查询/人机/状态 | 读函数 |
| `run_login_checkin` / `run_anyrouter_checkin` / `run_newapi_checkin` | 各 1 | 452/529/711 | **任务体本身** | 读函数并登记为 task |
| `start_login_checkin` / `start_anyrouter_checkin` / `start_newapi_checkin` | 各 2 | 1592/1597/1608 等 | 启动器（调度器回调自身） | 读函数 |
| `seconds_until_midnight` | 1 | 1586 | 0 点倒计时 | 读函数 |
| `checkin_gap_seconds` | 1 | 365 | 慢速签到间隔 | 读函数 |
| `renew_one_cookie` / `save_renewed_sessions` / `_session_expiry_info` | 各 1 | 1714/1715/1704 | 续期 | 读函数 |

**实际调用者链（举例，均经真实 HTTP 或 lifespan）**：

- `POST /api/login-accounts/checkin/fast` → `_register_routes` L1797 注册的 `login_checkin_fast` → `checkin_domain.login_checkin_fast`（L1136 起）→ `_name('load_login_accounts')` L1145 → `_name('_balances_query_lock')` L1150 → `_name('_run_with_rotation')` L1215 → `query_domain._run_with_rotation` → `_name('ExitRotator')`（`query.py:415`）。
- `POST /api/site/{site_id}/checkin/start` → `checkin_domain.site_checkin_start` → `start_newapi_checkin` → `_spawn(_name('run_newapi_checkin')(site, trigger))` L711 → 任务体读 `_call('newapi_turnstile_status')` L632 / `sign_in_newapi` L660 / `query_balance_newapi` L677。
- lifespan 启动 → `_run_startup_event`（入口 L1651-1656）→ `startup_event` → `_startup_event_impl` L1523 → `checkin_domain.startup_checkin_tasks(today)` L1549 → `_call('start_login_checkin')` L1636 等。
- `daily_checkin_scheduler`（入口 L1544 `_spawn`）→ `checkin_domain.daily_checkin_scheduler` → `_call('seconds_until_midnight')` L1586 → `_call('start_login_checkin')` L1592。

**关键点（与 S06 直接相关）**：三套状态 dict 的对象**创建在入口**（L327/L345/L363），checkin 模块只在 L131-135 对容器做惰性插入。因此「谁持有」在对象创建层面确实是入口，模块只是按名取用。

### 1.2 `backend/query.py`（69 处）

`_owner` 同构（L73-96）。分组：

| 名字 | 次数 | 行号 | 说明 |
| --- | --- | --- | --- |
| `_UPSTREAM_POOL` | 4 | 167,191,225,245 | 线程池**活代理**（入口 `__getattr__` L274-275 转发到 `pool.upstream_pool()`） |
| `ExitRotator` | 1 | 415 | 轮换器类（测试替换点） |
| `_mihomo_call` | 2 | 167,245 | 同步 controller 调用 |
| `_mihomo_controller` | 2 | 157,294 | controller 定位 |
| `_query_egress_ip` / `_probe_exit_passes_waf` | 2/1 | 318,330 / 334 | 出口探测 |
| `_waf_pass_cache` | 1 | 303 | 探测结果缓存（就地 `update`，L340 **写**） |
| `WAF_*` 常量 | 10 | 419-425,430,304 | 轮换预算/节奏 |
| `MIHOMO_*` 常量 | 5 | 125,168,257,298,322 | 配置路径、组名、跳过正则 |
| `_LOCAL_PROXY` / `_AGENTROUTER_PROXY` | 1/2 | 178 / 217 | 代理地址 |
| `AGENTROUTER_ORG_CONFIG` / `USER_AGENT` | 1/1 | 204/211 | 探测请求头 |
| `_agentrouter_key_sessions` | 1 | 374 | **就地 `pop`（写）**——会话缓存的权威持有方其实是 `keys.py`，入口 L1189 是别名 |
| `_agentrouter_session` / `agentrouter_real_balance` | 2/2 | 368,376 / 371,379 | agentrouter 登录与余额 |
| `_FATAL_LOGIN_MARKS` | 2 | 361,508 | fatal 标记 |
| `_login_balance_one` / `_run_with_rotation` / `_query_login_balances` / `_sign_in_one` | 1/1/1/1 | 493/492/647/508 | 内部编排（按名自读） |
| `load_login_accounts` / `load_token_accounts` / `load_newapi_accounts` | 2/1/1 | 594,633 / 560 / 683 | 账号加载 |
| `query_balance` / `query_balance_with_token` / `query_balance_login` / `query_balance_newapi` | 1 each | 533/572/603/700 | 单账号查询 |
| `record_site_health` | 6 | 681,686,691,695,703,707 | 健康记录（**写盘**） |
| `record_account_usage` / `usage_service` | 1/1 | 650/651 | 记账（`usage_service.flush()` 是写） |
| `load_newapi_health` | 1 | 734 | 健康读取 |
| `_get_waf_cookies_if_needed` | 2 | 525,564 | WAF |
| `_site_or_error` / `_validate_newapi_accounts` | 1/1 | 676/689 | 站点定位/校验 |
| `_balances_query_lock` | 1 | 643 | 轮换独占锁（`async with` 写） |
| `ANYROUTER_CONCURRENCY` / `NEWAPI_CONCURRENCY` | 2/1 | 529,568 / 694 | 并发上限 |

调用者链：`POST /api/query` → `query_domain.query` → `_get_waf_cookies_if_needed` L525 → `query_balance` L533；`GET /api/login-accounts/balances` → `login_accounts_balances` → `_name('_balances_query_lock')` L643 → `_query_login_balances` → `_call('_run_with_rotation')` L492 → `_name('ExitRotator')` L415 → `_name('_waf_pass_cache')` L303（`ExitRotator.start`）→ `_name('_UPSTREAM_POOL')` L245。

### 1.3 入口侧安装链（全部为**写**）

| 位置 | 动作 | 目标 | 时机 |
| --- | --- | --- | --- |
| `balance_server.py:117` | `_task_registry.bind(sys.modules[__name__])` | 写 `owner._background_tasks = registry.tasks`（`backend/app.py:141`） | 导入期 |
| `balance_server.py:116` | `TaskRegistry()` 构造 | 新任务集合 | 导入期 |
| `balance_server.py:1696` | `upstream.configure(sys.modules[__name__])` | 写 `upstream._owner`；并写三个 provider 的 `_session_getter`、`newapi._request_sender`、`newapi.status_cache` | 导入期（文件尾部） |
| `balance_server.py:1706` | `checkin_domain.install(sys.modules[__name__])` | 写 `checkin._owner` | 导入期 |
| `balance_server.py:1730/1731/1732` | `query_domain.install` / `monitor_domain.install` / `usage_domain.install` | 写各自 `_owner` | 导入期 |
| `balance_server.py:1715` | `_sync_key_deps()` | 构造 `KeyDeps` 并 `keys_service.configure(keys_service._owner, deps)`（L1332）；写 `keys._deps`、`keys._owner`、`keys_cache._path` | 导入期 + **每次密钥入口调用前**（L1260/1274/1384/1395/1402） |
| `balance_server.py:1716` | `_install_entry_hooks()` | **覆盖** `keys_service.resolve_key_ctx`（L1359）与 `keys_service._KeysExitRotator`（L1360）为代理 | 导入期 + 每次密钥入口调用前 |
| `balance_server.py:1332` | `keys_service.configure(keys_service._owner, deps)` | 传的是 `keys_service._owner` **自身**（见 U-1） | 每次 `_sync_key_deps` |
| `balance_server.py:1648/1656/1669/1686` | `app_deps.startup_calls` / `.startup` / `.credential_source` / `.shutdown` 赋值 | 工厂依赖 | 导入期 |
| `balance_server.py:1848` | `app_factory.create_app(app_deps, register_routes=_register_routes)` | 模块级 `app` | 导入期 |
| `backend/app.py:191-233` | `create_app` 组装 | `app.state.*`、`middleware`、`include_router`、`register_routes(application)` | 每次 `create_app` |
| `balance_server.py:1354` | `globals().get('_KeysExitRotator')` | 读**本模块**全局（自读，非反向） | 每次 `_rotator_proxy` 调用 |

`sys.modules[__name__]` 共 6 处（L117、1696、1706、1730、1731、1732），全部是「把入口模块对象交给下层」——即 S02 所述反向依赖的**安装端**。

`backend/app.py:58` 定义的 `BALANCE_SERVER_STARTUP = '__balance_server_startup__'` **全仓无引用**（唯一命中是定义本身），是已废弃的字符串接缝；入口改用 `app_deps.startup = _run_startup_event`（L1651-1656）实现同一目的。

### 1.4 `backend/providers/**` 是否保存入口函数对象 / lambda

| 检查项 | 结论 | 证据 |
| --- | --- | --- |
| provider 是否保存入口 lambda | **否**（PY-03 已修） | `anyrouter.py:91` `_session_getter = http.get_session`；`agentrouter.py:29` 同；`newapi.py:36` 同；`newapi.py:86` `_request_sender = None` |
| provider 是否保存入口函数对象 | **否**，但保存**指向 `backend.upstream` 的策略函数** | `upstream.configure`（`upstream.py:114-118`）把 `send_newapi_request` / `get_session` / `waf_cache` 写进 provider 槽位；`upstream.get_session`（L71-81）与 `send_newapi_request`（L91-100）内部再按 `_owner` 现读入口名字 |
| 是否存在捕获入口业务状态的闭包 | **是，但只在入口自身、不在 provider** | `balance_server.py:1300-1331` 的 `KeyDeps` 全部字段是捕获入口模块名字的 lambda（`lambda: KEYS_CACHE_FILE` 等）；这些 lambda 被交给 `keys.py` 保存（`keys._deps`） |
| 跨模块保存的函数参数 | `AccountCallDeps` 是 frozen dataclass，**每次调用新建**，不落库 | `balance_server.py:504-510` `_anyrouter_account_deps()`；`anyrouter.py:163-176` |
| `on_log` 回调 | 只作为 `sign_in(account, on_log=...)` 的**调用参数**传递，不保存 | `balance_server.py:498` → `agentrouter.py:160,189-190` |
| `AgentrouterSessionIO` | 保存入口 lambda：`get_session`（L1286）、`run_in_pool`（L1287，捕获 `_upstream_pool()`）、`save_sessions`（L1288 指向入口函数） | `balance_server.py:1285-1289`，存进 `keys._deps.agentrouter_session_io` |
| `KeyDeps.login_session` | 保存 `lambda account: _agentrouter_session(account)`（入口函数） | `balance_server.py:1330` |
| `KeyDeps.mihomo_node_skip` / `mihomo_group` | 存的是**值**（`MIHOMO_NODE_SKIP` 正则、`MIHOMO_GROUP` 字符串），非 lambda | `balance_server.py:1324-1325` |
| `KeyDeps.pool_executor` | 存的是**线程池实例值**（`_upstream_pool()` 立即求值） | `balance_server.py:1319`；消费点 `keys.py:777-779` 与 `keys.py:558-560` |

**结论**：S02 描述的"provider 持有入口 lambda"在 PY-03 后已不成立；反向依赖现在集中在 `upstream.get_session` / `send_newapi_request` 的**按名现读**（`upstream.py:78,97`）与 `keys.py` 的 `_owner_attr`（L350）。`tests/test_py07_thin_entry_system.py:90-109` 正是这条断言。

**补充（U-0）**：多处模块文档（`keys.py:312-318`、`keys.py:343-353`、`balance_server.py:266-268`）声称兼容层的存在理由是「既有测试会 `monkeypatch.setattr(bs, '_keys_list_cache' / '_UPSTREAM_POOL', …)`」。实测**不存在这类整名替换**（0 处）。测试只对这些缓存做就地读写（`bs._waf_pass_cache.update(...)`、`bs._keys_list_cache.clear()`）。真正被整名替换的入口名只有 6 个：`checkin_state`(3)、`newapi_checkin_states`(3)、`_balances_query_lock`(3)、`datetime`(3)、`checkin_settings`(2)、`monitor_state`(1)。这直接影响 R04-b/c/d 的兼容层收缩范围（详见 §5.0 U-0）。

### 1.5 `backend/services/keys.py`（1 处 `_owner_attr`）

- `_owner`：定义 L186；`configure(owner, deps)` L309-326 写 `_owner = owner`（L321）；`_owner_attr` L336-340；调用点 L350（`keys_list_cache_items`）。
- `keys_list_cache_items()`（L343-353）每次调用现读 `_owner._keys_list_cache`；读不到就退回 `keys_cache.items`。
- **U-1（未解决 / 计划判断不成立）**：入口唯一调用点是 `keys_service.configure(keys_service._owner, deps)`（`balance_server.py:1332`）。由于实参就是 `keys_service._owner` 本身，而 `_owner` 在导入期从未被其它地方写过（全仓 `_owner` 赋值点仅 `keys.py:321` 与各域 `install`），因此：
  - 生产运行中 `keys_service._owner is None` **恒成立**；
  - `_owner_attr` 永远返回 `None`，`keys_list_cache_items()` 永远走 `keys_cache.items` 兜底；
  - `configure` L325-326 的 `if owner is not None and not hasattr(owner, '_OWNER_KEYS_CACHE')` 分支永不执行——即入口 `_keys_list_cache`（L1174）**不是** `configure` 建立的，而是模块级赋值 `keys_service.keys_cache.items`。
  - 计划 §R04.4 写「[keys.py]…模块 `_deps`、列表/明文/会话/限流缓存、`KeyDeps.pool_executor` 快照；改为租约 run/submit」——**缓存与 `_deps` 的迁移是真实工作量**，但"`_owner_attr` 反向回读入口缓存"这条**在生产路径上当前并不生效**，R04-d 不能以"删掉回读"作为主要证据；必须以「`_deps`/`_owner` 的实例化」为证据。这也意味着 `test_py04_keys_service.py` 里对 `bs._keys_list_cache` 的断言只验证了别名同一性，没有验证回读链。

### 1.6 `backend/system.py` / `backend/static_site.py` / `backend/app.py`

- `system.py`：零 `_owner`。`proxy_info(probe, *, proxy, mihomo_group, mihomo_config, probe_tcp_fn)`（L60-105）全部参数显式传入；`asyncio.to_thread(mihomo_config.is_file)`（L102）是**默认 executor**（见 §3）。
- `static_site.py`：零 `_owner`。`frontend_index(dist, legacy)` / `index_response` / `catch_all_response(full_path, dist, legacy)` 全部显式传参。
- `app.py`：`TaskRegistry`（L101-157）持有 `owner` 并现读 `owner._background_tasks`（L121-125）——这是**工厂回读入口**的一处；`_live_tasks()` 是唯一读取点（`spawn` L131、`close` L152）。
- 未发现 `backend/**` 里出现 `bs.` / `balance_server.` 属性访问（唯一命中是 `backend/api/auth.py:28` 对 `state` 对象的 `getattr`，与入口无关）。

### 1.7 逐行命中表（完整）

> 由 AST 静态解析生成；`_name`/`_call` 的第一个实参为字符串常量的全部调用点。表外 4 处 `_name(<非常量>)` 是 `_call` 内部转发（已在 §0 说明）。

#### `backend/checkin.py`（83 处）

| 行 | 形式 | 读取的名字 | 所在函数 |
| --- | --- | --- | --- |
| 108 | `_name` | `checkin_state` | `checkin_state` |
| 113 | `_name` | `anyrouter_checkin_state` | `anyrouter_checkin_state` |
| 118 | `_name` | `newapi_checkin_states` | `newapi_checkin_states` |
| 123 | `_name` | `checkin_settings` | `checkin_settings` |
| 162 | `_name` | `CHECKIN_STATE_FILE` | `_state_file` |
| 163 | `_name` | `ANYROUTER_CHECKIN_STATE_FILE` | `_state_file` |
| 208 | `_name` | `NewapiSite` | `_newapi_state_path` |
| 234 | `_call` | `active_newapi_accounts` | `active_newapi_accounts` |
| 239 | `_call` | `load_newapi_accounts` | `_load_newapi_accounts` |
| 244 | `_call` | `_site_or_error` | `_site_or_error` |
| 248 | `_call` | `_validate_newapi_accounts` | `_validate_newapi_accounts` |
| 253 | `_name` | `datetime` | `_now` |
| 258 | `_name` | `datetime` | `_datetime_cls` |
| 263 | `_name` | `_spawn` | `_spawn` |
| 268 | `_name` | `usage_service` | `_flush_usage` |
| 272 | `_name` | `record_account_usage` | `_record_usage` |
| 314 | `_name` ×2 | `CHECKIN_MIN_DELAY` / `CHECKIN_MAX_DELAY` | `checkin_gap_seconds` |
| 327 | `_call` | `load_login_accounts` | `run_login_checkin` |
| 365 | `_name` | `checkin_gap_seconds` | `run_login_checkin` |
| 395 | `_call` | `sign_in_login` | `run_login_checkin` |
| 452 | `_name` | `run_login_checkin` | `start_login_checkin` |
| 462 | `_call` | `load_cookie_accounts` | `run_anyrouter_checkin` |
| 494 | `_call` | `_get_waf_cookies_if_needed` | `run_anyrouter_checkin` |
| 509 | `_call` | `sign_in` | `run_anyrouter_checkin` |
| 529 | `_name` | `run_anyrouter_checkin` | `start_anyrouter_checkin` |
| 632 | `_call` | `newapi_turnstile_status` | `run_newapi_checkin` |
| 660 | `_call` | `sign_in_newapi` | `run_newapi_checkin` |
| 677 | `_call` | `query_balance_newapi` | `run_newapi_checkin` |
| 711 | `_name` | `run_newapi_checkin` | `start_newapi_checkin` |
| 1075 | `_call` | `_get_waf_cookies_if_needed` | `checkin` |
| 1083 | `_call` | `sign_in` | `checkin` |
| 1106 | `_call` | `load_token_accounts` | `checkin_with_token` |
| 1110 | `_call` | `_get_waf_cookies_if_needed` | `checkin_with_token` |
| 1118 | `_call` | `sign_in_with_token` | `checkin_with_token` |
| 1145 | `_call` | `load_login_accounts` | `login_checkin_fast` |
| 1150 | `_name` | `_balances_query_lock` | `login_checkin_fast` |
| 1215/1217 | `_call`/`_name` | `_run_with_rotation` / `_sign_in_one` | `login_checkin_fast` |
| 1254 | `_call` | `load_login_accounts` | `login_checkin_start` |
| 1284 | `_call` | `load_newapi_sites` | `update_checkin_settings` |
| 1317 | `_call` | `save_checkin_settings` | `update_checkin_settings` |
| 1319 | `_call` | `load_newapi_sites` | `update_checkin_settings` |
| 1328 | `_call` | `save_newapi_sites` | `update_checkin_settings` |
| 1344 | `_call` | `_get_waf_cookies_if_needed` | `_persist_checkin_confirmations` |
| 1349 | `_call` | `sign_in` | `_persist_checkin_confirmations` |
| 1359 | `_call` | `load_token_accounts` | `_persist_checkin_confirmations` |
| 1363 | `_call` | `_get_waf_cookies_if_needed` | `_persist_checkin_confirmations` |
| 1368 | `_call` | `sign_in_with_token` | `_persist_checkin_confirmations` |
| 1382 | `_call` | `load_login_accounts` | `_persist_checkin_confirmations` |
| 1387 | `_name` | `_balances_query_lock` | `_persist_checkin_confirmations` |
| 1452/1454 | `_call`/`_name` | `_run_with_rotation` / `_sign_in_one` | `_persist_checkin_confirmations` |
| 1491 | `_call` | `load_login_accounts` | `login_checkin_start` |
| 1521 | `_call` | `load_newapi_sites` | `_all_checkin_settings` |
| 1554 | `_call` | `save_checkin_settings` | `update_checkin_settings` |
| 1556 | `_call` | `load_newapi_sites` | `update_checkin_settings` |
| 1565 | `_call` | `save_newapi_sites` | `update_checkin_settings` |
| 1586 | `_call` | `seconds_until_midnight` | `daily_checkin_scheduler` |
| 1592 | `_call` | `start_login_checkin` | `daily_checkin_scheduler` |
| 1597 | `_call` | `start_anyrouter_checkin` | `daily_checkin_scheduler` |
| 1600 | `_call` | `load_newapi_sites` | `daily_checkin_scheduler` |
| 1608 | `_call` | `start_newapi_checkin` | `daily_checkin_scheduler` |
| 1634/1636 | `_call` | `load_login_accounts` / `start_login_checkin` | `startup_checkin_tasks` |
| 1648/1650 | `_call` | `load_cookie_accounts` / `start_anyrouter_checkin` | `startup_checkin_tasks` |
| 1653/1654/1664/1666 | `_call` | `load_newapi_sites` / `load_newapi_checkin_state` / `load_newapi_accounts` / `start_newapi_checkin` | `startup_checkin_tasks` |
| 1677 | `_call` | `load_cookie_accounts` | `anyrouter_cookie_status` |
| 1703/1704 | `_name` | `load_cookie_accounts` / `_session_expiry_info` | `anyrouter_cookie_status` |
| 1712-1715 | `_name` | `load_cookie_accounts` / `_get_waf_cookies_if_needed` / `renew_one_cookie` / `save_renewed_sessions` | `anyrouter_renew` |
| 1758 | `_call` | `newapi_turnstile_status` | `site_turnstile` |
| 1809 | `_call` | `sign_in_newapi` | `site_cookie_checkin` |
| 1858/1859 | `_call` | `newapi_checkin_info` / `query_balance_newapi` | `site_checkin_sync` |
| 1971 | `_call` | `newapi_checkin_info` | `site_checkin_info_all` |

#### `backend/query.py`（69 处）

| 行 | 形式 | 读取的名字 | 所在函数 |
| --- | --- | --- | --- |
| 125 | `_name` | `MIHOMO_CONFIG_FILE` | `_mihomo_controller` |
| 157 | `_call` | `_mihomo_controller` | `_mihomo_endpoint` |
| 167-168 | `_name` ×3 | `_UPSTREAM_POOL` / `_mihomo_call` / `MIHOMO_GROUP` | `_mihomo_select_via_module` |
| 178 | `_name` | `_LOCAL_PROXY` | `_query_egress_ip` |
| 191 | `_name` | `_UPSTREAM_POOL` | `_query_egress_ip` |
| 204/211/217/221/225 | `_name`/`_call` | `AGENTROUTER_ORG_CONFIG` / `USER_AGENT` / `_AGENTROUTER_PROXY` ×2 / `agentrouter_block_reason` / `_UPSTREAM_POOL` | `_probe_exit_passes_waf` |
| 245/257 | `_name` ×2 | `_UPSTREAM_POOL` / `_mihomo_call` / `MIHOMO_GROUP` | `_MihomoGroupSwitcher._api` / `_select` |
| 294/298 | `_call`/`_name` | `_mihomo_controller` / `MIHOMO_GROUP` | `ExitRotator.start` |
| 303/304 | `_name` ×2 | `_waf_pass_cache` / `WAF_PASS_CACHE_TTL` | `ExitRotator.start` |
| 318/322/330/334 | `_call`/`_name` | `_query_egress_ip` / `MIHOMO_NODE_SKIP` / `_query_egress_ip` / `_probe_exit_passes_waf` | `ExitRotator.start` |
| 361/368/371/374/376/379 | `_name`/`_call` | `_FATAL_LOGIN_MARKS` / `_agentrouter_session` / `agentrouter_real_balance` / `_agentrouter_key_sessions` / `_agentrouter_session` / `agentrouter_real_balance` | `_login_balance_one` |
| 415 | `_name` | `ExitRotator` | `_run_with_rotation` |
| 419-425,430 | `_name` ×8 | `WAF_BATCH_SIZE`/`WAF_IP_BUDGET`/`WAF_ROUND_GAP`/`WAF_DEGRADED_GAP`/`WAF_COOLDOWN`/`WAF_MAX_ATTEMPTS`/`WAF_ABORT_STREAK`/`WAF_DEADLINE` | `_run_with_rotation` |
| 492/493 | `_call`/`_name` | `_run_with_rotation` / `_login_balance_one` | `_query_login_balances` |
| 508/510 | `_name`/`_call` | `_FATAL_LOGIN_MARKS` / `sign_in_login` | `_sign_in_one` |
| 525/529/533 | `_call`/`_name`/`_call` | `_get_waf_cookies_if_needed` / `ANYROUTER_CONCURRENCY` / `query_balance` | `query` |
| 560/564/568/572 | `_call`/`_name` | `load_token_accounts` / `_get_waf_cookies_if_needed` / `ANYROUTER_CONCURRENCY` / `query_balance_with_token` | `query_with_token` |
| 594/603 | `_call` | `load_login_accounts` / `query_balance_login` | `query_login_accounts` |
| 633/643/647/650/651 | `_call`/`_name` | `load_login_accounts` / `_balances_query_lock` / `_query_login_balances` / `record_account_usage` / `usage_service` | `login_accounts_balances` |
| 676/681/683/686/689/691/694/695/700/703/707 | `_call`/`_name` | `_site_or_error`/`record_site_health`×6/`load_newapi_accounts`/`_validate_newapi_accounts`/`NEWAPI_CONCURRENCY`/`query_balance_newapi` | `query_site` |
| 734 | `_call` | `load_newapi_health` | `sites_health` |

#### `backend/monitor.py`（10 处）

| 行 | 形式 | 读取的名字 | 所在函数 |
| --- | --- | --- | --- |
| 89 | `_name` | `monitor_state` | `monitor_state` |
| 94 | `_name` | `datetime` | `_now` |
| 109 | `_call` | `add_monitor_log` | `_log` |
| 138/142/146 | `_call`/`_name`/`_call` | `_get_waf_cookies_if_needed` / `ANYROUTER_CONCURRENCY` / `query_balance` | `monitor_loop` |
| 201 | `_name` | `send_alert_email` | `monitor_loop` |
| 213 | `_name` | `datetime` | `monitor_loop` |
| 240 | `_call` ×2 | `_spawn` / `monitor_loop` | `monitor_start` |

#### `backend/usage_schedule.py`（43 处）

| 行 | 形式 | 读取的名字 | 所在函数 |
| --- | --- | --- | --- |
| 91 | `_name` | `datetime` | `_now` |
| 101/103/106/107 | `_call` ×4 | `load_newapi_sites` / `usage_key` ×2 / `load_newapi_accounts` ×2 | `disabled_usage_keys` |
| 124-128 | `_call` ×5 | `load_newapi_sites` / `load_newapi_accounts` / `load_token_accounts` / `load_cookie_accounts` / `load_login_accounts` | `_usage_providers_by_name` |
| 139 | `_call` | `_usage_providers_by_name` | `migrate_usage_keys` |
| 161 | `_call` | `usage_key` | `migrate_usage_keys` |
| 172/175/178 | `_call` ×3 | `load_usage_data` / `migrate_usage_keys` / `save_usage_data` | `run_usage_key_migration` |
| 191/195/199/209/219/224/236/237/240/244/249 | `_call`/`_name` | `_get_waf_cookies_if_needed` / `ANYROUTER_CONCURRENCY` / `CONFIG_FILE` / `query_balance` / `load_token_accounts` / `query_balance_with_token` / `load_newapi_sites` / `active_newapi_accounts` / `NEWAPI_CONCURRENCY` / `query_balance_newapi` / `record_site_health` | `take_daily_snapshot` |
| 259/264/268/273 | `_call` | `usage_key` / `load_usage_data` / `_merge_usage_entry` / `save_usage_data` | `take_daily_snapshot` |
| 294/297 | `_call` | `seconds_until_midnight` / `take_daily_snapshot` | `daily_snapshot_scheduler` |
| 311/314/315 | `_call` ×3 | `load_usage_data` / `take_daily_snapshot` / `daily_snapshot_scheduler` | `startup_snapshot_tasks` |
| 336/337 | `_call` ×2 | `load_usage_data` / `disabled_usage_keys` | `get_today_usage` |
| 356/357 | `_call` ×2 | `load_usage_data` / `disabled_usage_keys` | `get_usage_history` |
| 371 | `_call` | `take_daily_snapshot` | `manual_snapshot` |

> 说明：`usage_schedule.py` 的 `take_daily_snapshot` 在 L199 直接 `_name('CONFIG_FILE')` 并 `read_text`（L202），这是**计划 §R04.4「settings 仓储和 usage_schedule：仍直接取设置/CONFIG_FILE 的路径也须迁移」的确切命中点**。

---

## 2. 旧符号 → 新所有者 → 调用方 → 生命周期映射

「当前所有者」= 本候选版实际创建/持有对象的位置；「拟所有者」= R04 目标（§R04.1 表）。**生命周期**列说明创建、更新、重置/关闭责任。

### 2.1 签到与监控运行态（S06 直接命中）

| 旧符号 | 当前所有者（证据） | 当前读取方 | 生命周期（当前） | 拟所有者 |
| --- | --- | --- | --- | --- |
| `checkin_state` | 入口模块级 dict，`balance_server.py:327-342` | `checkin.py:108`（`_name`）→ L326/449/932/1144/1251/1264/1381/1488/1501/1625/1639；入口 L1540 直读 `checkin_settings` 旁路 | 导入期创建；`save_checkin_state()` 落 `CHECKIN_STATE_FILE`（`checkin.py:173-175`）；`load_checkin_state()` 启动恢复并复位 `running/task/current/next_at`（`checkin_state_service.load`） | 当前 app 的 checkin 服务；历史结果落盘，任务句柄不序列化 |
| `anyrouter_checkin_state` | 入口 `balance_server.py:345-359` | `checkin.py:113` → L461/526/971/1674 | 同上，落 `ANYROUTER_CHECKIN_STATE_FILE` | 同上（独立实例或同一服务内两个命名状态） |
| `newapi_checkin_states` | 入口 `balance_server.py:363`（空容器，惰性插入见 `checkin.py:131-135`） | `checkin.py:118` → L131 | 容器导入期创建；每站点 dict 首次使用时惰性创建；每站点落 `site.state_path()` | 同上；按站点分片 |
| `monitor_state` | 入口 `balance_server.py:315-323` | `monitor.py:89` → L100/132/133/167/169/173/191/213/217/226/246/264；测试 `test_integration_lifecycle.py:24`、`test_py06:968` | **不落盘**，纯运行态；`monitor_start` 置 running 并登记 task（`monitor.py:240`）；`monitor_stop` 置 False 并 cancel（L250-253） | 当前 app 的 monitor 服务；停止自己的任务 |
| `checkin_settings` | 入口 `balance_server.py:618-623` | `checkin.py:123`；入口 L1540 直读 | 导入期创建；`load_checkin_settings()` 启动恢复（入口 L626-627 → `settings_repo.load_checkin_settings_into`，就地更新）；`update_checkin_settings` 就地改（`checkin.py:1294-1315`）+ 落 `CHECKIN_SETTINGS_FILE` | settings 仓储绑定 app 路径 + checkin 服务持有内存字典 |

> 注：入口 `_startup_event_impl` 在 L1540 直接读 `checkin_settings["agentrouter_auto"]`（不经 `_name`），这是入口仍持有业务状态的直接证据（S06）。

### 2.2 keys 服务的模块级状态

| 旧符号 | 当前所有者（证据） | 读取方 | 生命周期 | 拟所有者 |
| --- | --- | --- | --- | --- |
| 列表缓存 `_keys_list_cache` | `keys.keys_cache.items`（`keys.py:162` `KeyCacheStore`）；入口 L1174 是**别名赋值** | `keys_list_cache_items()`（L343-353，经 `_owner_attr`，但见 U-1）；入口 L1174 别名 | `KeyCacheStore.load/reset/save` 一律就地（L118-147）；`configure` 只换 `_path`（L324） | 当前 app keys 服务；服务负责 load/reset/flush |
| 明文缓存 `_key_value_cache` | `keys._key_value_cache`（L72），`key_value_cache` 别名 L76；入口 L1176 别名 | `keys.py:682`（写）、L682/`_reveal` 路径；入口别名 | 纯内存，进程结束即丢；删除 key 时按 `ref:id` 精确清 | 同上 |
| session 缓存 `_agentrouter_key_sessions` | `keys.py:366`；入口 L1189 别名 | `keys.py:432/477`；`query.py:374`（**就地 pop**） | 启动 `load_agentrouter_sessions(path)` 就地 `update`（L388）；TTL `AGENTROUTER_SESSION_TTL` L367；落盘经 `AgentrouterSessionIO.save_sessions`（L486-497） | 同上 |
| 限流熔断 `_keys_reveal_until` / `_keys_reveal_lock` | `keys.py:753-754`；入口 L1185-1186 别名 | `keys.py:886/904` | 纯内存；窗口 `KEYS_REVEAL_LIMIT_WINDOW` | 同上 |
| 组合层依赖 `_deps` | `keys.py:185`，由 `configure` 写（L322）；当前恒被入口每次调用重写 | `get_deps()`（L329-333）→ L395/436/492/509/892/815 | **模块级单例，两个 app 会互相覆盖**（§R04.2 明确禁止的形态） | app 实例上的 keys 服务对象 |
| `KeyDeps.pool_executor` | **值快照**：`balance_server.py:1319` 立即求值 `_upstream_pool()` | `keys.py:774/777-779`、L558-560 | 池被 `shutdown_upstream_pool()` 置空后，该快照仍指向已关闭池 → `RuntimeError: cannot schedule new futures after shutdown`（`infra/pool.py:17` 已警告）。**当前生产路径上 `_sync_key_deps` 在每次密钥入口前重跑（L1260/1274/1384/1395/1402），所以只在同一次调用内跨关停才暴露；`_KeysExitRotator` 由 L899 无参构造 → `get_deps()`，用的是最后一次 `_sync_key_deps` 的快照。** | 租约 `run/submit`，不缓存旧 executor |
| `keys_service.resolve_key_ctx` / `_KeysExitRotator` | 被入口 `_install_entry_hooks` **覆盖**（`balance_server.py:1359-1360`） | `keys.py` 内部（L899、以及 `keys_list/create/delete` 的服务内部调用） | 每次密钥入口调用前重装（L1260 等）；生产函数覆盖，计划 §R04.2 禁止 | 服务实例方法；测试改注入点 |

### 2.3 usage / health 缓存

| 旧符号 | 当前所有者（证据） | 读取方 | 生命周期 | 拟所有者 |
| --- | --- | --- | --- | --- |
| `_cache` / `_cache_path` / `_dirty` | `backend/services/usage.py:28-31`（模块级全局） | `load_usage_data`（L63-86）、`save_usage_data`（L89-96）、`record_account_usage`（L105-123）、`flush`（L126-131） | `reset_cache()` L34-39 全清；`_cache_path == USAGE_FILE` 做失效判定（L66）；`flush` 是唯一落盘点 | 当前 app usage 服务；按 app flush |
| `USAGE_FILE` | `usage.py:23` = `cfg.USAGE_FILE`；入口 L186 别名（**入口从未使用**，仅 L1431 注释） | `usage.py` 全部读写 | 模块级常量，改 `bs.USAGE_FILE` **不影响** `usage.py`（生产路径不读入口名）——注意 `tests/test_usage.py:54` 的 `usage_file` 夹具 patch 的是 `bs.USAGE_FILE`，`conftest._isolate_data_dir` 会同时重定向 `usage.USAGE_FILE`，所以测试仍隔离 | DataPaths 显式路径 |
| `_newapi_health` | `health.py:25`（模块级 dict）；入口 L718 别名 | `health.py:33-43/46-47/59-82`；入口 L718-727 包装 | `reset_cache()` L28-31 就地 clear；`load_newapi_health` 内存优先（L35-36），**无路径校验**（conftest L245-249 必须显式清） | 当前 app health 服务 |
| `NEWAPI_HEALTH_FILE` | `health.py:21`；入口 L717 别名 | `health.py:38/47` | 模块级常量；`conftest` 同时重定向两个模块 | DataPaths |

### 2.4 路径与仓储（隐式全局 `DATA_DIR`）

| 旧符号 | 当前所有者（证据） | 读取方 | 生命周期 | 拟所有者 |
| --- | --- | --- | --- | --- |
| `cfg.DATA_DIR` | `backend/config.py`（模块导入期求值） | `backend/storage/paths.py:14/19`（`site_accounts_path` / `site_state_path`） | 模块常量，导入期固定；`conftest` 靠 `monkeypatch.setattr(module,'DATA_DIR',tmp)` 重定向（L185-187） | `DataPaths.from_root(data_dir)` |
| `NewapiSite.accounts_path` / `state_path` | `backend/models/__init__.py:93-103`（每次调用惰性 import `paths`） | `sites.py:96/109`、`checkin.py:210` | 每次调用现算（不是快照）——但根仍来自全局 `cfg.DATA_DIR` | 改为 `site_accounts_path(site, *, data_dir)` |
| `CONFIG_FILE` / `NEW_ACCOUNTS_FILE` / `AGENTROUTER_ACCOUNTS_FILE` | `repositories/accounts.py:24-26`、`repositories/settings.py:29`；入口 L184-187 别名 | 入口包装按名传参（`balance_server.py:530/486/503`） | 模块常量 | settings/accounts 仓储按 app 绑定 |
| `NEWAPI_SITES_FILE` / `SITES_FILE` / `NEWAPI_SEED_SITES` | `repositories/sites.py:27-29`；入口 L193/231 | 入口 L521/526/538/543 按名传参 | 模块常量 | 同上 |
| `CHECKIN_SETTINGS_FILE` | `repositories/settings.py:30`；入口 L190 | `settings.py:125/131/139`（**模块级直读，非注入**） | 模块常量 | 同上 |
| `usage_schedule` 直读 `CONFIG_FILE` | `usage_schedule.py:199`（`_name('CONFIG_FILE')` → 入口 L184 → `cfg.CONFIG_FILE`） | L200-202 `read_text` | 读时现读入口名 | 仓储注入 |
| `KEYS_CACHE_FILE` | `keys.py:159`（`_default_cache_path`）；入口 L1178 别名；经 `KeyDeps.keys_cache_path` lambda 注入（入口 L1301） | `KeyCacheStore.path()`（L110-112） | 每次现读 lambda → 现读入口名 → 常量 | app 绑定路径 |
| `AGENTROUTER_SESSION_FILE` | 入口 L1191（`_cfg.AGENTROUTER_SESSIONS_FILE`）；**不是** `keys.py` 常量 | 入口 L1238（load）、L1248（save） | 模块常量 | app 绑定路径 |
| `FRONTEND_DIST` / `LEGACY_INDEX` | 入口 L809-810 | 入口 L819/824/1621；`app_deps` L1638-1639 | 模块常量 | app 静态根 |

### 2.5 TaskRegistry / 任务表

| 旧符号 | 当前所有者（证据） | 读取方 | 生命周期 | 拟所有者 |
| --- | --- | --- | --- | --- |
| `TaskRegistry.owner` | `backend/app.py:115-118`；入口 L117 `bind(sys.modules[__name__])` | `_live_tasks()` L119-125 | 导入期绑定；`bind` 写 `owner._background_tasks = self.tasks`（L141） | 移除 owner 回读；registry 只持自己的集合 |
| `_live_tasks()` | `app.py:119-125`：有 owner 时 `getattr(owner,'_background_tasks')` 且 `isinstance(set)` | `spawn` L131、`close` L152 | 每次调用现读 | 同上 |
| `_background_tasks` | 入口 L115 创建；`bind` 后指向 `registry.tasks` | `TaskRegistry._live_tasks`；测试 `test_integration_lifecycle.py:21`、`test_py05:314/969`、`test_py01:508` | 模块级 set | 当前 app runtime |
| `_spawn` | 入口 L120-122 → `_task_registry.spawn` | `checkin.py:263`（`_name('_spawn')`）→ L452/529/711/1650 等；`monitor.py:240`；`usage_schedule.py:314-315` | 每次调用现读入口名 | 服务持有的 registry |
| 任务句柄 | 各状态 dict 的 `'task'` 键（`checkin_state['task']` 等） | `checkin.py` 多处；`monitor.py:240/251-253` | 落盘时剔除（`checkin_state_service.save`）；恢复时复位 | 历史结果与运行句柄分离（R05.3） |
| `_task_registry` | 入口 L116；`app_deps.tasks` L1641 | 工厂 `create_app` L191 | 导入期创建（**违反 R05.1 第 1 条"不建线程池/不调度"的精神，但 registry 本身不是资源**） | 每轮 lifespan 独立 |

### 2.6 SharedUpstreamResources

| 组成 | 当前所有者（证据） | 读取/使用者 | 生命周期 | 拟所有者 |
| --- | --- | --- | --- | --- |
| 上游线程池 | `backend/infra/pool.py:27` 模块级 `_pool` 惰性单例（L34-39） | 所有 `run_in_executor` 站点（§3）；入口 `__getattr__` L274-275 活代理；`provider.upstream_pool()`（`anyrouter.py:104-108`、`agentrouter.py:79/117`、`newapi.py:117/139`） | `shutdown_upstream_pool(wait)` L42-53：关当前池并只在 `_pool is current` 时置空；可重建 | 进程唯一持有方 + app 租约借用 |
| Session 池 | `backend/infra/http.py:30-37`：thread-local `sessions` + 跨线程注册表 `_sessions_by_thread` | `http.get_session` L122-134；`close_all_sessions` L54-85；`reset_session_pool` L47-51 | 按线程创建；`close_all_sessions` 跨线程关闭并清注册表；`exit_generation` L37/110-114 每次切换 +1 | 同上 |
| 收尾编排 | `backend/upstream.release_resources()` L260-277：先 `_drain_pool_bounded`（L212-257，含超时 `shutdown(wait=False)` L256）再 `http.close_all_sessions()` L276 | 唯一调用点 `backend/app.py:212`（lifespan finally，**无条件**） | 每次 app 关闭都跑；超时路径存在 S05（关闭仍在途请求的 Session） | 进程级 CleanupCoordinator + 租约 |
| 一次性 Session | `upstream.get_waf_cookies` 内 `_do()` L145-164 **新建独立 Session 且不 close、不进注册表** | L150-155 | 每 5 分钟一次，泄漏一个 Session | R06.3 要求同步 worker 自己 `try/finally close` |

---

## 3. `run_in_executor` / 线程池逐点清单（R06.3 交付）

计划 R06.3（`docs/reviews/deepseek-python-refactor-remediation-plan.md:369-384`）要求「盘点全部 run_in_executor，包括 HTTP/WAF/探测/切换/恢复/SMTP；不能漏默认 executor」。

### 3.1 全部 `run_in_executor` 调用点（20 处，含 1 处 `to_thread`）

| # | 位置 | 业务 | executor 实参 | executor 来源 | 是否共享上游池 |
| --- | --- | --- | --- | --- | --- |
| 1 | `backend/upstream.py:168` | WAF 挑战页（新建一次性 Session） | `pool.upstream_pool()` | `backend.infra.pool` 模块单例 | **是**（直接 import，不经入口） |
| 2 | `backend/query.py:166-169` | mihomo 切节点（`_mihomo_select_via_module`） | `_name('_UPSTREAM_POOL')` | **入口名 → 入口 `__getattr__` L274 → `pool.upstream_pool()`** | 是（经反向依赖） |
| 3 | `backend/query.py:191` | 出口 IP 探测（`_query_egress_ip`） | `_name('_UPSTREAM_POOL')` | 同上 | 是（经反向依赖） |
| 4 | `backend/query.py:225` | WAF 放行探测（`_probe_exit_passes_waf`） | `_name('_UPSTREAM_POOL')` | 同上 | 是（经反向依赖） |
| 5 | `backend/query.py:244-246` | mihomo API（`_MihomoGroupSwitcher._api`，**切换与恢复共用**） | `_name('_UPSTREAM_POOL')` | 同上 | 是（经反向依赖） |
| 6 | `backend/monitor.py:200-202` | SMTP 告警邮件 | **`None`（asyncio 默认 executor）** | 默认 executor | **否** |
| 7 | `backend/providers/agentrouter.py:79` | `real_balance` 读 `/api/user/self` | `pool.upstream_pool()` | `backend.infra.pool` | 是 |
| 8 | `backend/providers/agentrouter.py:117` | `_login` 登录 | `pool.upstream_pool()` | 同上 | 是 |
| 9 | `backend/providers/anyrouter.py:126` | `request` 主请求 | `upstream_pool()`（本模块 L104-108 转发 `pool.upstream_pool()`） | 同上 | 是 |
| 10 | `backend/providers/anyrouter.py:157` | `request` WAF 挑战重试 | 同上 | 同上 | 是 |
| 11 | `backend/providers/newapi.py:117` | `request` | `pool.upstream_pool()` | 同上 | 是 |
| 12 | `backend/providers/newapi.py:139` | `proxied_request`（一次性连接） | `pool.upstream_pool()` | 同上 | 是 |
| 13 | `backend/services/keys.py:559` | agentrouter KeyCtx 请求闭包 | `deps.pool_executor` | `KeyDeps.pool_executor` = **入口 L1319 值快照** | 是（快照，见 §2.2） |
| 14 | `backend/services/keys.py:777-779` | `_MihomoSwitcherBase._api`（keys 侧切换/恢复） | `self._deps.pool_executor` | `get_deps()` → `keys._deps` | 是（快照） |
| 15 | `balance_server.py:1287` | `AgentrouterSessionIO.run_in_pool`（登录） | `_upstream_pool()` **在 lambda 内每次现读** | 入口 L247-254 | 是 |
| 16 | `balance_server.py:1370-1372` | `_mihomo_select_via_module`（**入口自己的一份**，与 #2 重复实现） | `_upstream_pool()` | 入口 L247-254 | 是 |
| 17 | `backend/system.py:102` | `mihomo_config.is_file`（`asyncio.to_thread`） | **默认 executor** | 默认 executor | **否** |
| 18 | `backend/infra/pool.py:51` | `current.shutdown(wait=...)`（非 executor 提交，列此备查） | — | — | — |
| 19 | `backend/upstream.py:235` | `threading.Thread`（一次性关闭线程，非 executor） | — | — | — |
| 20 | `backend/upstream.py:240` | `asyncio.sleep` 轮询（非 executor） | — | — | — |

### 3.2 按计划分类的覆盖核对

| 计划列举类别 | 对应调用点 | 备注 |
| --- | --- | --- |
| HTTP | #7,8,9,10,11,12,13,15 | 全部共享池 |
| WAF | #1（挑战页）、#4（放行探测）、#10（挑战重试） | 共享池 |
| 探测 | #3（出口 IP）、#4（WAF 放行）、#17（TCP 端口，默认 executor） | #17 是唯一非共享池的探测 |
| 切换 | #2, #5, #14, #16 | #2 与 #16 是**同一功能的重复实现**（入口 + query 各一份） |
| 恢复 | #5（`restore` → `_select` → `_api`）、#14（`_MihomoSwitcherBase.restore` → `_api`） | 恢复共用同一 `_api` 路径 |
| SMTP | #6 | **默认 executor**，计划明确要求"不能漏默认 executor" |
| 其它默认 executor | #17 | `to_thread` 等价于 `run_in_executor(None, ...)` |

### 3.3 R06.3 相关风险（实施前必须知道）

1. **默认 executor 两处**：#6（SMTP）与 #17（`to_thread`）。计划要求迁到「受控提交或明确登记的独立同步设施」。注意 `monitor.py` 模块文档 L33-42 明确承诺「协程取消不撤销已提交到默认线程池的同步发送」，迁移时若改为共享池，需同步修改该文档与 `test_py06` 的停止语义断言。
2. **`pool_executor` 是值快照**（`balance_server.py:1319`），与计划描述的"快照风险"一致但更严重：`_KeysExitRotator`（`keys.py:899` 无参构造 → `get_deps()`）在 `_sync_key_deps` 之后的任何池关停/重建后都会持有旧池。R04-c 必须把它改成"现读"或租约 `submit`。
3. **`_UPSTREAM_POOL` 活代理**：入口 `__getattr__`（L274-275）只对**属性访问**生效；`monkeypatch.setattr(bs,'_UPSTREAM_POOL', X)` 会写入真实模块全局并遮蔽 `__getattr__`（模块 `__getattr__` 只在常规查找失败时调用）。因此测试替换点与生产活代理是两套机制，迁移时不能只删 `__getattr__`。
4. **入口与 query 的重复切换实现**：#16（`balance_server.py:1365-1373`）与 #2（`query.py:161-170`）逻辑等价。`_sync_key_deps` 的 `select_node` 指向**入口**那份（L1323），而 `ExitRotator` 用的是 query 那份。R04-c 收敛时必须决定保留哪一个，否则测试替换 `bs._mihomo_call` 只能拦住其中一条链。
5. **`release_resources` 无条件全局关闭**：`app.py:212` 在每次 lifespan 退出都跑，两个 app 顺序启动/关闭时，先关的那个会关掉进程级共享池与所有 Session（计划 §R04.4 已列为必查点）。`release_resources` 自身无引用计数、无租约。

---

## 4. 测试耦合清单（入口 monkeypatch → 应迁注入点）

### 4.0 总量

统计口径：`monkeypatch.setattr(<root>, ...)`，其中 `<root>` 解析到 `bs` 或 `balance_server`（含 `bs.NewapiSite.xxx` 这类子对象形式，已单列）。全 `tests/*.py` 共 **526 处**：

| 测试文件 | 处数 | 其中子对象形式 | 主要用途 |
| --- | --- | --- | --- |
| `tests/test_py05_checkin_orchestration.py` | 87 | 2 | 签到编排、任务登记、取消 |
| `tests/test_py06_query_monitor_usage.py` | 83 | 2 | 查询/监控/用量/启动 |
| `tests/test_newapi_sites.py` | 64 | 2 | 站点 HTTP 契约 |
| `tests/test_usage.py` | 45 | 0 | 用量、轮换、mihomo |
| `tests/test_py03_upstream_resources.py` | 38 | 6 | 会话/钩子/轮换 |
| `tests/test_py04_keys_service.py` | 32 | 0 | 密钥服务 |
| `tests/test_py07_routes_static.py` | 31 | 2 | 路由分发、静态根 |
| `tests/test_py02_repositories.py` | 25 | 0 | 仓储路径 |
| `tests/test_py07_lifecycle_resources.py` | 25 | 2 | 生命周期、资源 |
| `tests/test_keys.py` | 23 | 0 | 密钥单测 |
| `tests/test_usage_flush_boundaries.py` | 20 | 0 | flush 边界 |
| `tests/test_integration_lifecycle.py` | 17 | 0 | 真实后台入口 |
| `tests/test_anyrouter_block.py` | 11 | 0 | 拦截 |
| `tests/test_py01_app_factory.py` | 9 | 0 | 工厂 |
| `tests/test_py07_thin_entry_system.py` | 9 | 0 | 薄入口审阅 |
| `tests/test_backend_http_contract.py` | 7 | 0 | HTTP 契约 |
| **合计** | **526** | 16 | — |

「子对象形式」= `monkeypatch.setattr(bs.NewapiSite, 'accounts_path'|'state_path', ...)`，出现在 `test_py07_routes_static.py:101-102`、`test_py07_lifecycle_resources.py`（同形）、`test_py03/05/06` 的少量站点类补丁。这些**不会**被「按模块名字现读」机制覆盖，是 R04-b 改 `NewapiSite.accounts_path` 签名时最先破坏的夹具（见 U-6）。

另有 2 处不经 `monkeypatch` 的入口名字直写：`test_py07_thin_entry_system.py:114`（`bs.load_token_accounts = lambda: ...`）与 `test_py04_keys_service.py:776`（就地改 `bs._keys_list_cache[...]`）。

### 4.1 计划点名的 9 个文件：逐条迁移表

| 测试文件:行 | 测试名 | 补丁名 | 意图 | 应迁往 |
| --- | --- | --- | --- | --- |
| `test_py07_thin_entry_system.py:122-123` | `test_PY07F_provider与服务保存的对象不是入口业务对象` | 读 `module._owner` 并断言 `is bs` | 结构断言"五个域都绑到入口" | **删除该断言**，替换为：①`create_app` 后各服务实例存在且被 app 持有；②经真实 HTTP 激活各域并由 fake 记录调用（计划 §R04.5） |
| `test_py07_thin_entry_system.py:112-118` | 同上 | `bs.load_token_accounts` | 证明依赖是"调用时名字读取"非快照 | 迁移到「app 的 keys 服务依赖对象字段」替换，断言服务调用新字段 |
| `test_keys.py:59` | `_keys_cache_tmp`（autouse） | `KEYS_CACHE_FILE` | 列表缓存落临时文件 | keys 服务实例的 `keys_cache_path` |
| `test_keys.py:241` | `use_ctx` fixture | `resolve_key_ctx` | 替换账号解析 | keys 服务实例的 `resolve_key_ctx`（或注入的 ref 解析器） |
| `test_keys.py:316,326-327,333-334,339,347-348,364,369,374-375` | ref 解析/限流用例 | `load_token_accounts`/`get_newapi_site`/`load_newapi_accounts`/`load_cookie_accounts`/`_get_waf_cookies_if_needed`/`anyrouter_request`/`anyrouter_block_reason` | 账号来源与上游替身 | `KeyDeps` 字段（`load_token_accounts` 等）；上游经租约 `submit` 替身 |
| `test_keys.py:393-394,403,408` | agentrouter session 复用/登录失败 | `load_login_accounts`/`_agentrouter_session` | 登录替身 | `KeyDeps.login_session` / `AgentrouterSessionIO.get_session` |
| `test_keys.py:422,433` | 批量列出坏账号/保序 | `resolve_key_ctx` | 逐账号解析替身 | keys 服务实例解析器 |
| `test_keys.py:477,491,507` | 撞限流换出口/熔断/轮换互斥 | `_KeysExitRotator` | 轮换器替身 | keys 服务 `exit_rotator_factory` 字段（**不再由入口 `_install_entry_hooks` 覆盖**） |
| `test_py04_keys_service.py:111` | `isolated_caches`（autouse） | `KEYS_CACHE_FILE` | 缓存隔离 | 同上 |
| `test_py04_keys_service.py:133-134` | `client` | `AUTH_USERNAME`/`AUTH_PASSWORD` | 登录 | 保留（`credential_source` 已支持，见 `app.py:77-81`） |
| `test_py04_keys_service.py:140` | `client` | `_spawn` | 启动不跑后台 | app runtime 的 registry（`spawn` 替身） |
| `test_py04_keys_service.py:153-167` | `_install_four_accounts` | `load_token_accounts`/`load_cookie_accounts`/`load_login_accounts`/`get_newapi_site`/`load_newapi_accounts`/`_get_waf_cookies_if_needed`/`_agentrouter_session` | 四类账号替身 | `KeyDeps` 字段 |
| `test_py04_keys_service.py:173,181,202` | `_wire_site_upstream`/`_wire_site_proxied_upstream`/`_patch_agentrouter_session` | `newapi_request`/`_proxied_newapi_request`/`_get_cffi_session` | 站点与 Session 替身 | `KeyDeps.newapi_request`/`proxied_newapi_request`；Session 经 `upstream` 的租约/注入 getter |
| `test_py04_keys_service.py:211,215,656-657` | PY04A 用例 | `anyrouter_request`/`anyrouter_block_reason` | 旧桶替身 | `KeyDeps.anyrouter_request`/`anyrouter_block_reason` |
| `test_py04_keys_service.py:356,343-377` | `test_PY04C_列表缓存身份在加载后与重置后都不变` | `KEYS_CACHE_FILE` | 缓存身份 | keys 服务实例路径 + **对象同一性断言保留** |
| `test_py04_keys_service.py:459,464,998,1003` | 两站点共享 token id / 同名账号 | `get_newapi_site`/`load_newapi_accounts` | 站点定位 | `KeyDeps` |
| `test_py04_keys_service.py:548-559` | `test_PY04_入口resolve_key_ctx仍按模块名字现读四类桶` | 四个入口名 | 证明入口包装仍现读 | **迁移**为「经真实 HTTP `/api/keys/*` 用四类账号」；名字现读断言随入口包装删除而移除（计划 §R04.5 明确要求替换，不能删业务断言） |
| `test_py04_keys_service.py:693` | 连接池 key 带出口代数 | `_get_cffi_session` | 代数 | Session 注入点 |
| `test_py04_keys_service.py:855,876` | 撞限流换出口/熔断 | `_KeysExitRotator` | 轮换替身 | keys 服务轮换工厂字段 |
| `test_py04_keys_service.py:904,906` | 另一个轮换在跑时不切节点 | `_balances_query_lock`/`_KeysExitRotator` | 互斥 | 轮换互斥应改为服务注入的 `in_rotation` 信号（当前 `KeyDeps.in_rotation` L1326 已存在） |
| `test_py05_checkin_orchestration.py:51-55` | `py05_env`（autouse） | 5 个路径常量 | 数据隔离 | app 的 DataPaths / 仓储路径 |
| `test_py05_checkin_orchestration.py:76,79-84` | `py05_env` | `_balances_query_lock`/`ExitRotator`/`WAF_*`/`_get_waf_cookies_if_needed`/`_get_cffi_session` | 轮换与上游替身 | checkin/query 服务实例依赖 |
| `test_py05_checkin_orchestration.py:192-234` | `test_PY05A_三类账号经真实HTTP入口执行成功已签失败` | `load_login_accounts`/`sign_in_login`/`load_cookie_accounts`/`_get_waf_cookies_if_needed`/`sign_in`/`newapi_turnstile_status`/`sign_in_newapi`/`query_balance_newapi` | 签到 HTTP 全链 | checkin 服务依赖字段 + provider 替身（经服务注入） |
| `test_py05_checkin_orchestration.py:314-328` | `test_PY05A_通过已注册任务更新状态且按名现读` | `_background_tasks`/三个 `run_*_checkin` | 任务体现读 | **保留语义**，改为 registry + 服务任务体字段 |
| `test_py05_checkin_orchestration.py:642-643,653` | 跨午夜 | `datetime`/`query_balance_newapi`/`newapi_checkin_info` | 假时钟 | 服务注入时钟（`Clock` 端口） |
| `test_py05_checkin_orchestration.py:733-744` | 网络守卫异常传播 | `_site_or_error`/`load_newapi_accounts`/`newapi_turnstile_status`/`sign_in_newapi` | 异常路径 | 服务依赖字段 |
| `test_py05_checkin_orchestration.py:792-811` | 续期 | `CONFIG_FILE`/`load_cookie_accounts`/`renew_one_cookie`/`_get_waf_cookies_if_needed`/`ANYROUTER_CONCURRENCY` | 续期链 | 仓储路径 + 服务依赖 |
| `test_py05_checkin_orchestration.py:848-878` | 旧开关迁移 | `load_login_accounts`/`load_cookie_accounts`/`start_*`/`seconds_until_midnight`/`_spawn` | 迁移与触发 | settings 仓储 + 服务调度器字段 |
| `test_py05_checkin_orchestration.py:894-930,961-969,1011-1038` | PY05H 取消路径 | `load_login_accounts`/`WAF_*`/`ExitRotator`/`sign_in_login`/`checkin_gap_seconds`/`_background_tasks` | 取消收尾 | 服务依赖 + registry |
| `test_py05_checkin_orchestration.py:1189-1191` | 十九条路由真实分发 | `sign_in`/`sign_in_with_token`/`_get_waf_cookies_if_needed` | 路由→实现 | 保留（经 HTTP），替身改注入点 |
| `test_py06_query_monitor_usage.py:107-138` | `py06_env`（autouse） | 8 个路径 + `_balances_query_lock`/`datetime`/`ExitRotator`/`WAF_*`/`_mihomo_call`/`_mihomo_controller`/`_get_waf_cookies_if_needed` | 全隔离 | app 路径 + query 服务依赖 |
| `test_py06_query_monitor_usage.py:239-253,292-322,345-397,452-570` | PY06A 各入口 | `_get_waf_cookies_if_needed`/`query_balance*`/`load_*_accounts`/`_agentrouter_session`/`agentrouter_real_balance`/`record_site_health` | 查询替身 | query/usage 服务依赖字段 |
| `test_py06_query_monitor_usage.py:752-828` | 快照/100 账号批量 | `_get_waf_cookies_if_needed`/`load_*`/`query_balance_newapi` | 用量快照 | usage 服务依赖 |
| `test_py06_query_monitor_usage.py:850-913` | 批次取消/中止 | `load_login_accounts`/`_query_login_balances` | 编排 | query 服务 |
| `test_py06_query_monitor_usage.py:964-1031` | 监控低额度/停止 | `query_balance`/`_get_waf_cookies_if_needed`/`send_alert_email` | 监控 | monitor 服务依赖（含 SMTP 发送器） |
| `test_py06_query_monitor_usage.py:1075-1081` | `_startup_env` | `_spawn`/`load_*`/`load_agentrouter_sessions`/`load_keys_list_cache`/`_get_waf_cookies_if_needed` | 启动替身 | lifespan/服务依赖 |
| `test_py06_query_monitor_usage.py:1148` | 未使用账号分支 | `seconds_until_midnight` | 时钟 | 服务时钟端口 |
| `test_py03_upstream_resources.py:101-178` | PY03A 认证头 | `load_token_accounts`/`anyrouter_request`/`load_cookie_accounts` | provider 替身 | provider 注入依赖（`AccountCallDeps` 由服务构造） |
| `test_py03_upstream_resources.py:241,310,367-469` | PY03B/D Session | `_get_cffi_session` | Session 替身 | `upstream` 的 session 注入点（**保留语义**，迁到 app 级注入） |
| `test_py03_upstream_resources.py:327` | PY03C 发请求 | `newapi_request` | 发送替身 | `upstream` 的 sender 注入点 |
| `test_py03_upstream_resources.py:335` | 解绑 owner 回退 | `upstream._owner` | provider 回退 infra | **删除**（R04-c 移除 `_owner` 后此测试失去对象；改为断言 app 级注入缺失时的明确错误） |
| `test_py03_upstream_resources.py:348-350` | agentrouter 环境 | `AGENTROUTER_SESSION_FILE`/`save_agentrouter_sessions` | 会话落盘 | keys 服务路径 + 注入 save 回调 |
| `test_py03_upstream_resources.py:500-501` | 切换替身 | `_mihomo_call`/`_mihomo_controller` | 出口控制 | query 服务注入的 mihomo 端口 |
| `test_py03_upstream_resources.py:516-544,573-611,637-638` | PY03E 轮换恢复 | `_query_egress_ip`/`_probe_exit_passes_waf`/`ExitRotator`/`WAF_*`/`_mihomo_controller` | 轮换契约 | query 服务依赖（**R03 修复的回归必须同时迁移**） |
| `test_py07_lifecycle_resources.py:158-190` | `py07_env` | 12 个路径/认证/状态/上游 | 全隔离 | app 依赖（`AppDeps`/DataPaths） |
| `test_py07_lifecycle_resources.py:229,249-250` | `test_PY07D_完整组装启动挂起实际任务关闭再启动` | `_spawn`/`run_login_checkin`/`load_login_accounts` | 生命周期 | **保留**，改经 app runtime 的 registry + 服务任务体 |
| `test_py07_lifecycle_resources.py:131` | `test_PY07C_...` | 断言 `registry_owner == 'balance_server'` | 子进程入口探针 | 改为断言「同一份组装 + registry 属当前 app」 |
| `test_usage_flush_boundaries.py:51,73,213` | T1/T2/`_make_site` | `NEWAPI_SITES_FILE` | 站点隔离 | DataPaths |
| `test_usage_flush_boundaries.py:61,96,240` | T1/T2/T7 | `newapi_request` | 站点上游替身 | provider 注入 |
| `test_usage_flush_boundaries.py:105-177` | T3-T6 | `load_login_accounts`/`_query_login_balances`/`_run_with_rotation`/`sign_in_login`/`checkin_gap_seconds`/`CHECKIN_STATE_FILE` | 批次落盘边界 | 服务依赖 + DataPaths（**这些断言是 R04 门槛"R02/R03 行为仍通过"的组成部分，不能删**） |
| `test_usage_flush_boundaries.py:257-262` | T8 | `sign_in_newapi`/`query_balance_newapi` | 取消落盘 | checkin 服务依赖 |
| `test_usage_flush_boundaries.py:298-299` | T10 | `startup_event`/`_spawn` | 退出 flush | lifespan 钩子（`AppDeps.shutdown`）+ registry |
| `test_integration_lifecycle.py:21-30` | `test_真实后台入口在退出前收束并提交最后记账` | `_background_tasks`/四个状态/`startup_event` | 真实后台入口 | registry + 服务状态（**该用例是 R05 的关键前置，必须先迁**） |
| `test_integration_lifecycle.py:44-47` | 同上 | 四个 `run_*`/`monitor_loop` 任务体 | 任务体替身 | 服务任务体字段 |
| `test_integration_lifecycle.py:81-92,101-116` | 异常/取消传播 | `_site_or_error`/`load_newapi_accounts`/`newapi_checkin_states`/`newapi_turnstile_status`/`sign_in_newapi` | 取消收尾 | checkin 服务状态 + 依赖 |

### 4.2 不在计划点名列表、但同样耦合入口的文件（补充，避免漏迁）

- `tests/test_usage.py`（45 处）：`USAGE_FILE`（L54，patch 的是入口名而生产 `usage.py` 不读它）、`ExitRotator`/`WAF_*`（L302-310、L482-526）、`_mihomo_call`/`_mihomo_controller`/`_query_egress_ip`/`_probe_exit_passes_waf`（L568-602）、`MIHOMO_CONFIG_FILE`（L556-561）、`_agentrouter_session`/`agentrouter_real_balance`（L320-526）、`AGENTROUTER_SESSION_FILE`（L372-418）、`_get_cffi_session`（L182）、`load_login_accounts`（L270/515）、`_query_login_balances`（L540）、`CHECKIN_SETTINGS_FILE`（L644）、`save_checkin_state`（L662）、`sign_in_login`（L679-710）。
- `tests/test_newapi_sites.py`（64 处，其中 2 处为 `bs.NewapiSite` 子对象形式）：几乎全是 `newapi_request` + 站点路径 + `record_account_usage`/`newapi_checkin_info` 等，属 PY-02/PY-06 契约，R04-b/e 迁移路径时需同步。
- `tests/test_py02_repositories.py`（25 处）：`NEW_ACCOUNTS_FILE`/`CONFIG_FILE`/`AGENTROUTER_ACCOUNTS_FILE`/`NEWAPI_SITES_FILE`/`NEWAPI_SEED_SITES` 直接 patch 入口名 → 对应 R04-b 的仓储显式路径。
- `tests/test_py01_app_factory.py`（9 处）：`_background_tasks`（L508）、`_spawn`（L536）、`startup_event`（L553）、`AUTH_*`（L34-35/537-538/565）→ 对应 R04-f。
- `tests/test_anyrouter_block.py`（11 处）：`anyrouter_request`/`_get_cffi_session`/`load_cookie_accounts`/`save_renewed_sessions`/`renew_one_cookie`/`ANYROUTER_CONCURRENCY` → 对应 R04-e。
- `tests/test_py07_routes_static.py`（31 处）：`_SERVICE_KEYS_LIST`/`_SERVICE_KEYS_CREATE`/`_SERVICE_KEYS_DELETE`（L350-352）**直接替换入口保存的服务实现槽位**；`FRONTEND_DIST`/`LEGACY_INDEX`（L615-616）；`_get_waf_cookies_if_needed`/`sign_in`/`sign_in_with_token`（L368-377）→ 对应 R04-d/f。
- `tests/test_backend_http_contract.py`（7 处）：`newapi_request`/`sign_in_newapi` → 对应 R04-e。
- `tests/conftest.py`：`_DATA_FILE_NAMES`（L163-177）与 `_redirect`（L180-192）依赖「模块里存在同名 `Path` 属性」，是 R04-b 迁路径时**最容易静默失效**的隔离机制（`conftest` 自己也在 L243-249 说明健康缓存无路径校验必须显式清）。

### 4.3 `_owner is bs` 类结构断言的完整清单

| 位置 | 断言 | 处置 |
| --- | --- | --- |
| `test_py07_thin_entry_system.py:121-123` | 五个域 `_owner is bs` | 计划 §R04.5 要求替换为「所有权与真实调用验证」 |
| `test_py07_lifecycle_resources.py:131` | `registry_owner == 'balance_server'` | 替换为「registry 属当前 app」 |
| `test_py07_thin_entry_system.py:126-199` | 入口模块级容器清单恰好 11 项（L166-171） | R04-f 删除状态后此清单必然变化，需同步更新为「入口只剩组合对象」 |
| `test_py07_thin_entry_system.py:193-199` | 入口最大函数 ≤20 行 | 迁移后入口函数只会更小，可保留 |
| `test_py07_thin_entry_system.py:227-278` | 47 条兼容转发必须转发到实现模块 | R04-f 删除转发时需同步收缩该清单 |

---

## 5. R04-b … R04-f 建议子批次计划

> 计划 §R04.3 只给了一句话级动作；下面是针对**当前实际代码**的可执行拆解。迁移顺序遵守 §R04.2 的固定依赖方向：`create_app/build_runtime → 当前 app 路由 → 领域服务 → 仓储/provider/资源接口`。
> **前置约定**：R04-b 之前必须先做 R02（缓存归属）与 R03（布尔契约）——计划 §0.2 的批次表如此规定，且两者都改 `keys.py`。

### 5.0 实施前必须澄清/修正的冲突

| 编号 | 计划表述 | 实际代码 | 影响 | 最小替代方案 |
| --- | --- | --- | --- | --- |
| **U-0**（本次新发现，影响 R04-b/c/d 的证据设计） | §R04.1/§R04.4 与多处模块文档把「既有测试会 `monkeypatch.setattr(bs, '_keys_list_cache' / '_UPSTREAM_POOL' / '_waf_pass_cache' / '_key_value_cache' / …)`」当作兼容层存在的理由 | **这些整名替换在测试里一个都不存在**。逐名核对 `grep -rn "monkeypatch.setattr(bs, '<name>'" tests/`：`_keys_list_cache` 0、`_UPSTREAM_POOL` 0、`_waf_pass_cache` 0、`_key_value_cache` 0、`_agentrouter_key_sessions` 0、`_keys_reveal_until` 0。测试对这些缓存只做**就地读写**（`bs._waf_pass_cache.update(...)`、`bs._keys_list_cache.clear()`、`bs._key_value_cache[...] = ...`）。真正被整名替换的只有：`checkin_state` 3、`newapi_checkin_states` 3、`_balances_query_lock` 3、`datetime` 3、`checkin_settings` 2、`monitor_state` 1 | ① `keys.py:312-318`、`keys.py:343-353` 的 `_owner_attr('_keys_list_cache')` 现读机制，与 `balance_server.py:266-268` 的 `_UPSTREAM_POOL` 活代理，其**声称服务的替换点没有真实调用者**（叠加 U-1 后完全空转）；② 若照文档假设去"保住兼容层"，会把无消费者的机制带进新架构；③ 按实际测试（就地读写）设计，迁移只需保证"同一个 dict 对象"而非"按名现读" | ① R04-b/c 的兼容层收缩以**实测清单**为准：只有上表 6 个名字需要保留"整名替换"语义，其余（缓存 dict、路径常量、上游池）只需对象同一性 + 就地读写；② 同步修正 `keys.py:312-318/343-353` 与 `balance_server.py:266-268` 的失实注释（**不得**据此注释扩大兼容层）；③ 删除 `_UPSTREAM_POOL` 活代理前，先确认 `test_integration_lifecycle.py:16` 与 `test_py03_upstream_resources.py:281` 的 `bs._UPSTREAM_POOL is pool.upstream_pool()` 断言改用 provider/资源接口断言 |
| **U-1** | §R04.4：「[keys.py]…模块 `_deps`、列表/明文/会话/限流缓存、`KeyDeps.pool_executor` 快照；改为租约 run/submit」隐含"服务通过 `_owner_attr` 回读入口缓存"是活跃问题 | `keys._owner` 在生产中**恒为 `None`**（`balance_server.py:1332` 传的是 `keys_service._owner` 自身，无其它写点）。`_owner_attr`/`keys_list_cache_items` 的回读分支从未执行 | 若 R04-d 以"删除回读"为唯一证据，会得到"改前改后行为相同"的空证据 | R04-d 的证据改为：①`_deps` 从模块级单例改为 app 实例字段；②`resolve_key_ctx`/`_KeysExitRotator` 的**函数覆盖**（L1359-1360）移除后，经真实 HTTP 的四类账号密钥用例仍通过；③两个 app 交错调用互不串（新增）。同时删除 `_owner`/`_owner_attr`/`keys_list_cache_items` 的入口回读分支并**修正 `configure` 签名**（去掉 `owner` 参数） |
| **U-2** | §R04.4：「[app.py]：TaskRegistry.owner/bind/_live_tasks、startup 字符串接缝」 | `BALANCE_SERVER_STARTUP`（`app.py:58`）全仓零引用，字符串接缝**已不存在** | 该项无工作 | 删除死常量；把精力放在 `TaskRegistry.owner`/`_live_tasks` 的移除 |
| **U-3** | §R04.1 表：「TaskRegistry/请求内操作登记 → 当前 app runtime」 | registry 在**导入期**创建（`balance_server.py:116`）并 `bind` 到入口（L117），`app_deps.tasks` 把它交给工厂 | 若 R04 就改成每 app 新建，`test_py07_lifecycle_resources.py:131` 的 `registry_owner` 探针与 `test_integration_lifecycle.py:21` 会同时失败 | R04-f 只删除 `owner`/`bind`/`_live_tasks` 回读，保留"registry 由组合层创建并注入"；"每轮 lifespan 独立 registry"留给 R05.3 |
| **U-4** | §R04.1 表：「SharedUpstreamResources → 进程唯一持有方」+ §R04.3 R04-c「实现最小共享资源 acquire/submit/run/正常 release」 | `pool.py`/`http.py` 是纯模块级单例，`upstream.release_resources` 无租约、无引用计数；`app.py:212` 无条件调用 | R04-c 要同时改 pool/http/upstream/app 四处，工作量比"六子批次"里一行大 | R04-c 先只做「`release_resources` 增加 lease 计数 + 最后租约才关闭」与「`pool_executor` 快照改现读」，`acquire/submit/run/begin_stop/finish_operation` 的完整接口按 R06.3 表实现但**只接入 keys 与 query 两个调用方**；其余调用方在 R06 收口。这样 R04-d/R05 有可用接口，又不把 R06 的异常场景提前判通过 |
| **U-5** | §R04.4：「keys.py：…`KeyDeps.pool_executor` 快照；改为租约 run/submit，不能缓存旧 executor」 | `pool_executor` 是**值**（L1319 立即求值），且 `_KeysExitRotator` 经 `get_deps()` 在构造时快照进 `self._deps`（L815/L765-771） | 仅把 `KeyDeps.pool_executor` 改成 lambda 不够：`_MihomoSwitcherBase.__init__` 会把它存进实例 | R04-c 同时改 `_MihomoSwitcherBase`：不再保存 `deps` 实例，改为每次 `get_deps()`（或在实例上存"租约句柄"而非 executor） |
| **U-6** | §R04.4：「paths.py、models、sites 仓储：`NewapiSite.accounts_path`/`state_path` 隐式读取全局 `DATA_DIR`」 | `models/__init__.py:93-103` 每次调用**惰性 import** `paths` 再读 `cfg.DATA_DIR`；`checkin.py:201-216` 还额外按入口 `NewapiSite` 做类型判定 | 只改 `paths.py` 加 `data_dir` 参数不会生效：调用方 `sites.py:96/109` 与 `checkin.py:210` 都不传 | R04-b 按 §R05.2 的 `site_accounts_path(site, *, data_dir)` / `site_state_path(site, *, data_dir)` 改造，**同时**改 `models.NewapiSite.accounts_path` 签名为 `accounts_path(self, *, data_dir)` 或改由仓储显式调用（后者更符合 §R04.1「仓储按 app 路径绑定」）。注意 `test_py07_routes_static.py:101-102` 与 `test_py07_lifecycle_resources.py` 直接 monkeypatch `bs.NewapiSite.accounts_path`，签名变化会破坏这些夹具 |
| **U-7** | §R04.5：「`_owner is bs` 结构断言替换为所有权与真实调用验证」 | `test_py07_thin_entry_system.py:126-199` 的容器清单断言（L166-171）与转发清单（L227-278）把**入口的当前形状**固化为预期 | 这些断言在 R04 期间会持续变红，容易诱使实施者放宽断言而不是迁移 | 明确：这两个清单断言属于「入口形状快照」，R04-f 完成时按新形状整体重写一次；中间子批次不逐个修改，避免制造"边改边绿"的假证据 |

### 5.1 R04-b：仓储显式路径 + usage/health/keys/session 缓存迁到 app 实例

| 项 | 内容 |
| --- | --- |
| 改的文件/符号 | `backend/storage/paths.py`（`site_accounts_path`/`site_state_path` 加 `*, data_dir`）；`backend/models/__init__.py:93-103`（`accounts_path`/`state_path` 去全局根）；`backend/repositories/sites.py:94-109`、`backend/repositories/accounts.py:29-60`、`backend/repositories/settings.py:40-141`（路径改为显式参数或实例字段）；`backend/services/usage.py:23/28-31`（`USAGE_FILE`/`_cache`/`_cache_path`/`_dirty` → 实例）；`backend/services/health.py:21/25`（`NEWAPI_HEALTH_FILE`/`_newapi_health` → 实例）；`backend/services/keys.py:162/185/366/753-754`（`keys_cache`/`_deps`/`_agentrouter_key_sessions`/`_keys_reveal_until` → 实例） |
| 新所有者 | `build_runtime()` 创建的 per-app 服务对象；`AppDeps` 增 `runtime` 字段（§R04.1 允许 `app.state.runtime`） |
| 迁移顺序 | ① `DataPaths.from_root(data_dir)`（含 `site_accounts(site)`/`site_state(site)`）→ ② 三个仓储改为「构造时接收路径或 DataPaths」→ ③ usage/health 缓存改实例（保留纯函数 `merge_entry`/`usage_key`/`_trim`）→ ④ keys 的四个缓存改实例 → ⑤ 入口改为从 `app.state.runtime` 取 |
| 同批必须迁的测试 | `test_py02_repositories.py`（25 处路径 patch）、`test_usage.py:54`、`test_py07_routes_static.py:91-104`、`test_py07_lifecycle_resources.py:158-167`、`test_py05_checkin_orchestration.py:51-55`、`test_py06_query_monitor_usage.py:107-114`、`test_usage_flush_boundaries.py:51/73/213`、`test_py04_keys_service.py:111/356`、`test_keys.py:59`、`tests/conftest.py:163-192`（`_DATA_FILE_NAMES` 需同步为新形态，否则隔离静默失效） |
| 门槛 | 两实例交错 `load/reset/flush` 不串；`test_py04_keys_service.py:343-377` 的对象同一性断言仍通过；R02 保持 |

### 5.2 R04-c：upstream/provider 实例上下文 + 最小共享资源租约

| 项 | 内容 |
| --- | --- |
| 改的文件/符号 | `backend/upstream.py:58/77-100/103-118/212-277`（`_owner`、`get_session`、`send_newapi_request`、`configure`、`release_resources`）；`backend/infra/pool.py:27-53`；`backend/infra/http.py:30-37/54-85`；`backend/app.py:212`（无条件 release）；`balance_server.py:1287/1319/1365-1373`（`_key_session_io`/`pool_executor` 快照/重复的 `_mihomo_select_via_module`）；`backend/providers/*.py:29-38/86-99/91-101`（三个 `set_*` 钩子） |
| 新所有者 | 进程级 `SharedUpstreamResources`（池 + Session 注册表 + 收尾编排）+ 每 app `ResourceLease` |
| 迁移顺序 | ① 在 `upstream.py` 内实现 R06.3 表的最小接口（`acquire/submit/run/begin_stop/release`）→ ② `release_resources` 改为「按租约收束，最后租约才全局回收」→ ③ provider 钩子从模块级 `set_*` 改为 provider facade 实例属性（§R04.1 的「WAF/协议上下文」行）→ ④ 删除 `upstream._owner` 与 `_owner_attr`，session getter 改为显式注入（默认 infra）→ ⑤ 把 §3 表里 20 处调用点逐一改为 `lease.run/submit`（SMTP 与 `to_thread` 单独登记） |
| 同批必须迁的测试 | `test_py03_upstream_resources.py:241/310/327/335/367-469/500-501/516-644`（38 处）、`test_py07_thin_entry_system.py:90-109`（provider 槽位断言）、`test_py07_lifecycle_resources.py:229-...`（资源收尾顺序）、`test_integration_lifecycle.py:14`（`bs._UPSTREAM_POOL is pool.upstream_pool()`） |
| 门槛 | 建 B 后 A 的替身不被覆盖；单一池；raw Future 登记；最后租约才正常关闭 |
| 风险 | §3.3 的 5 条；特别是 #16/#2 重复实现与 `_UPSTREAM_POOL` 的 `__getattr__` 语义 |

### 5.3 R04-d：keys HTTP 接实例

| 项 | 内容 |
| --- | --- |
| 改的文件/符号 | `balance_server.py:1155-1216`（`_SERVICE_*` 槽位与别名）、`1260-1274`、`1279-1333`（`_key_session_io`/`_sync_key_deps`）、`1336-1362`（`_install_entry_hooks` 的两处函数覆盖）、`1218-1250`（缓存加载/保存包装）、`1382-1404`（三条路由包装）；`backend/services/keys.py:309-353`（`configure`/`_owner_attr`/`keys_list_cache_items`） |
| 新所有者 | 当前 app 的 keys 服务实例；路由从 `app.state.runtime.keys` 取 |
| 迁移顺序 | ① keys 服务类化（实例字段：缓存、session、限流、reveal）→ ② 删 `_install_entry_hooks` 的函数覆盖，`resolve_key_ctx`/`_KeysExitRotator` 成为实例方法/可注入工厂 → ③ `configure` 签名去掉 `owner`（U-1）→ ④ 三条路由改为直接调实例 → ⑤ 删 `_SERVICE_*` 槽位 |
| 同批必须迁的测试 | `test_py04_keys_service.py`（32 处，尤其 L548-559 的"入口 resolve_key_ctx 仍按模块名字现读"必须替换为真实 HTTP 四类账号用例）、`test_keys.py:241/393-408/422/433/477/491/507`、`test_py07_routes_static.py:350-352`（`_SERVICE_KEYS_*` 替换点） |
| 门槛 | 真实 HTTP 注入捕获；R02/R03 通过；**不得删除认证/缓存/额度/重试断言**（计划 §R04.5） |

### 5.4 R04-e：query → checkin → monitor → usage_schedule 逐域迁移

| 域 | 改的文件/符号 | 同批测试 | 备注 |
| --- | --- | --- | --- |
| query | `backend/query.py` 全部 `_name`/`_call`（69 处）→ 实例依赖；`_waf_pass_cache`（L303/340）、`_balances_query_lock`（L643）迁实例；`ExitRotator`/`_MihomoGroupSwitcher` 改为实例化时注入 | `test_py06_query_monitor_usage.py:107-138/239-570/615-759`、`test_usage.py:302-310/482-602`、`test_py03_upstream_resources.py:516-644` | `_run_with_rotation` 的参数语义（`should_stop`/`on_result`）必须逐字保留 |
| checkin | `backend/checkin.py` 全部（83 处）→ 实例依赖；三套状态字典迁服务实例（**S06 的正题**）；`_state_file`/`_newapi_state_path`（L159-216）改注入路径 | `test_py05_checkin_orchestration.py`（87 处）、`test_newapi_sites.py`（64 处中的签到部分）、`test_integration_lifecycle.py:81-116`、`test_usage_flush_boundaries.py:171-262` | 任务句柄与历史结果分离（§R05.3）；`_spawn` 改服务持有的 registry |
| monitor | `backend/monitor.py`（10 处）→ 实例；`monitor_state` 迁实例 | `test_py06_query_monitor_usage.py:964-1031`、`test_integration_lifecycle.py:21-30` | SMTP 的默认 executor 处置在 R04-c 已定，此处只接依赖 |
| usage_schedule | `backend/usage_schedule.py`（43 处）→ 实例；L199 的 `_name('CONFIG_FILE')` 改仓储注入 | `test_py06_query_monitor_usage.py:752-828/1075-1148`、`test_usage_flush_boundaries.py:51-240`、`test_usage.py:96-104` | 快照的"合并而非覆盖"与 90 天裁剪不得改 |
| 每域完成即跑 | 原回归 + 真实 HTTP smoke（计划 §R04.3 R04-e 行） | — | 中间允许未迁域暂留旧链，但必须标明未完成 |

### 5.5 R04-f：剩余 system/static/startup/兼容转发 + 删除 owner 安装链

| 项 | 内容 |
| --- | --- |
| 改的文件/符号 | `balance_server.py`：L107-122（`active_tokens`/`_background_tasks`/`_task_registry`/`bind`）、L184-231（路径常量与状态字典残留）、L315-363、L618-623、L717-727、L808-810、L947-963、L1171-1216、L1523-1550（`_startup_event_impl`）、L1634-1686（`app_deps` 与钩子）、L1696-1732（安装链）、L1735-1848（`_register_routes` 与 `app`）；`backend/app.py:58`（死常量）、`101-157`（`TaskRegistry.owner`/`bind`/`_live_tasks`） |
| 新所有者 | `build_runtime()` 组装的完整 runtime；入口只留「真实组合 + 有清单的兼容转发」 |
| 迁移顺序 | ① system/static 的路径参数改从 runtime 取（`FRONTEND_DIST`/`LEGACY_INDEX`/`_PROXY`/`MIHOMO_*`）→ ② startup 编排改调 runtime 服务 → ③ 删除六个 `install`/`configure`/`bind` 调用与各域 `_owner`/`_name`/`_call` → ④ 收缩兼容转发到「有调用者清单」的最小集 → ⑤ 更新入口形状快照测试 |
| 同批必须迁的测试 | `test_py07_thin_entry_system.py`（9 处 + L126-278 两个清单断言）、`test_py07_lifecycle_resources.py:131`、`test_py01_app_factory.py:508/536/553`、`test_py07_routes_static.py:615-616` |
| 门槛 | 完整生产图无反向入口；R05 接口齐全；`test_py07_thin_entry_system.py:56-87` 的静态 AST 扫描仍零命中（注意它只扫 `import`/`import_module`/`__import__`/`sys.modules` 下标，**不扫 `getattr`**，所以必须补运行期断言，否则会像现在一样"绿着但 S02 仍存在"） |

### 5.6 跨批次约束（来自计划，逐条落到本次盘点）

1. 「每域同时迁测试注入点并删除其旧生产链，不留一份未被调用的新实现」（§R04.3 末）——对应 §4.1 每个域的行；**特别提示** `test_py04_keys_service.py:548-559` 与 `test_py07_routes_static.py:350-352` 是"为了保住旧替换点而存在的用例"，必须随生产链一起删改，不能保留。
2. 「不能把 Runtime 包装成万能 `get(name)` 供下层回读」（§R04.1）——因此 R04-b 的 `app.state.runtime` 只允许组合/路由接入层使用；keys/monitor 按 §R04.1 的窄接口（keys：账号定位/缓存/请求/出口/时钟；monitor：查询/邮件/配置/registry）。
3. 「模块级 `configure(deps)` 若仍覆盖全局 `_deps`，同样会使两个 app 互相覆盖，不能视为实例注入完成」（§R04.2）——**当前 `_sync_key_deps`（L1292-1333）正是这个形态**，R04-b/d 必须把它整体移除，而不是改名。
4. 门槛：「单一权威所有者在 load/reset 后仍成立；入口无独立业务状态，无动态反向调用、生产函数覆盖或另一万能入口」（§R04.5 末）。

---

## 6. 未能完成 / 未解决项

| 编号 | 项 | 原因 |
| --- | --- | --- |
| N-1 | 无法确认 `keys_service._owner` 在**任何**生产或测试路径上被赋予非 `None` 值 | 全仓 grep + AST：`_owner` 的写点只有 `keys.py:321`（`configure` 的形参）与各域 `install`；`configure` 唯一调用方传的是 `keys_service._owner` 自身。**结论已足够强**（U-1），但"是否存在通过 `__import__`/反射间接赋值的路径"无法用静态手段穷尽；建议 R04-d 实施前用一次性运行期断言（`assert keys._owner is None`）确认，再删除 |
| N-2 | `_name`/`_call` 读取的名字**是否被真正消费**（例如读到的函数是否立即调用、读到的 dict 是否被写）未逐处区分 | 逐处区分需要运行期跟踪或数据流分析；本次只做到"读取形式 + 所在函数 + 名字"三级。对 R04 的迁移决策无影响（无论读写都要迁），但会影响"哪些 `_call` 可以合并为直接 import"的优化判断 |
| N-3 | 计划的 §R04.3 表格把 R04-a 的证据定为「旧符号→新所有者→调用方→生命周期映射」；本报告给出映射，但**"新所有者"是拟议值，不是已验证的实现** | 计划 §0 明确「拟新增的类型…必须在用户明确启动修复后创建，不能当成当前实现或通过证据」 |
| N-4 | 未评估 R04 各子批次的**工时/风险排序** | 超出本子批次（盘点）范围；仅在 §5 标注了 U-1..U-7 七处冲突 |
| N-5 | 未执行任何测试，因此 §4 的"应迁往"列是**基于源码结构的推断**，未验证迁移后测试是否可通过 | 硬约束：不得运行测试 |

---

## 7. 引用索引（本报告全部事实的定位）

| 主题 | 位置 |
| --- | --- |
| 计划 §R04 全文 | `docs/reviews/deepseek-python-refactor-remediation-plan.md:240-299` |
| R06.3 线程池租约 | 同上 `:369-384` |
| 审查 S02 / S06 | `docs/reviews/deepseek-python-refactor-review.md:51-65` / `:113-123` |
| 验收 §3 所有权表 / PY07-F / PY08-B | `docs/acceptance/python-refactor.md:44-60` / `:192` / `:204` |
| 入口安装链 | `balance_server.py:117,1696,1706,1730-1732,1715-1716,1848` |
| 入口状态定义 | `balance_server.py:315-363,618-623,717-727,947-963,1171-1216` |
| keys 配置与回读 | `backend/services/keys.py:185-186,309-353` |
| upstream 钩子与收尾 | `backend/upstream.py:58,71-118,212-277` |
| pool / http | `backend/infra/pool.py:27-53`；`backend/infra/http.py:30-85,105-134` |
| TaskRegistry | `backend/app.py:101-157,191-233` |
| 路径 | `backend/storage/paths.py:12-19`；`backend/models/__init__.py:93-103` |
| 缓存服务 | `backend/services/usage.py:23-131`；`backend/services/health.py:21-82` |
| 测试隔离机制 | `tests/conftest.py:158-255` |
| 入口形状快照测试 | `tests/test_py07_thin_entry_system.py:56-278` |
