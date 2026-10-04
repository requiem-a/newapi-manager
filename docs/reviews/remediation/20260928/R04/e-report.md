# R04-e 报告：query → checkin → monitor → usage_schedule 逐域迁移

- 批次：R04-e（R04 的第五个子批次；前置 R02、R03、R04-a/b/c/d 已完成且保持）
- 日期：2026-09-28
- 工作树：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`
- 分支 / HEAD：`codex/python-refactor-deepseek` / `29226ab6d5c825f36fcccb580891850797a4fb3a`
  （未提交的 PY-00..PY-08 + R01/R02/R03/R04-a/b/c/d + 本批候选即被测对象）
- Python：`.venv/Scripts/python.exe` = 3.12.11（pytest 9.0.2，ruff 0.14.14）
- 运行器：`docs/reviews/remediation-tools/run_python.py`（R01 交付，本批使用）
- **运行器 quirk（沿用 R02/R03/R04-b/c/d 的处置）**：运行器默认虚构 mihomo 配置带
  `external-controller`，会让 keys 取全量路径真的去读控制器并被 conftest 守卫拦成失败；
  本批所有运行器命令显式加
  `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml`（与 R02/R03/R04-b/c/d 相同）。
  未修改 R01 的工具。
- 与 **R04-f** 同一次实施、同一次验证：两批共享同一份源码与同一组运行（报告分开写，
  各自门槛证据独立）。入口侧改动见 `f-report.md`。

## 1. 范围（执行手册 §R04.3 的 R04-e 行 + §R04-a §5.4）

> 「query→checkin→monitor→usage_schedule 逐域迁移状态/依赖/handler」
> 证据：「每域完成即跑原回归及真实 HTTP smoke」

逐域内容（§R04-a §5.4）：

| 域 | 要求 | 本批落点 |
| --- | --- | --- |
| query | 69 处 `_name`/`_call` → 实例依赖；`_waf_pass_cache`（L303/340）、`_balances_query_lock`（L643）迁实例；`ExitRotator`/`_MihomoGroupSwitcher` 构造时注入 | `QueryService` + `QueryDeps`；`_run_with_rotation` 的 `should_stop`/`on_result` 语义与 WAF 预算/重试/中止节奏逐字保留 |
| checkin | 83 处 → 实例依赖；**三套状态字典迁服务实例（S06 正题）**；`_state_file`/`_newapi_state_path` 改注入路径 | `CheckinService`（`checkin_state` / `anyrouter_state` / `newapi_states` / `settings`）+ `CheckinDeps` |
| monitor | 10 处 → 实例；`monitor_state` 迁实例 | `MonitorService` + `MonitorDeps` |
| usage_schedule | 43 处 → 实例；L199 的 `_name('CONFIG_FILE')` 改注入 | `UsageScheduleService` + `UsageDeps`（`CONFIG_FILE` 是 `deps.CONFIG_FILE()`） |

**不做**（明确留给后续批次，见 §6）：R04-f 的入口安装链删除/兼容转发收缩/入口形状快照
重写（同批但记在 `f-report.md`）、R05 的按 app `build_runtime`/数据根接线、R06 的取消中
在途工作/超时移交/恢复失败门禁。

## 2. 改动文件与旧符号 → 新所有者映射

### 2.1 通用迁移形态（四个域一致）

迁移前（S02/S06 形态）：

```python
_owner = None
def install(owner): global _owner; _owner = owner
def _name(name): return getattr(_mod(), name)
def _call(name, *a): return _name(name)(*a)
# 取用点：st = _name('checkin_state')、await _call('sign_in_login', acc)
```

迁移后（实例注入，无模块级依赖）：

```python
class XxxService:            # 状态字段（dict / Lock / 容器）
    def __init__(self, *, deps=None): ...
class XxxDeps:               # 外部依赖：每个字段都是零参可调用对象
    __slots__ = (...)
def configure(deps, *, service=None) -> XxxService: ...
def default_service() -> XxxService: ...
def deps_of(service=None) -> XxxDeps: ...
# 取用点：st = service_of(service).checkin_state、await deps.sign_in_login()(acc)
```

**注入约定（与 R04-c/d 的 `KeyDeps` 同源）**：`XxxDeps` 的字段是零参可调用对象，
返回「当前」的值/函数对象 —— 与迁移前的 `_name(name)` **逐字同义**。组合层
（入口 `_build_xxx_deps()`）注入 `lambda: <入口兼容名>`，所以既有测试对入口名字的
monkeypatch 仍然决定真实行为（不是「测试改了名字、实现还用自己那份」的空转绿）。
函数型名字在调用点写成 `deps.<名字>()(…)`。

### 2.2 query（`backend/query.py`）

| 旧符号 | 新所有者 | 迁移方式 |
| --- | --- | --- |
| `_owner` / `install` / `_mod` / `_name` / `_call` | **删除** | 无模块级依赖集合 |
| `_waf_pass_cache`（入口模块级 dict） | `QueryService.waf_pass_cache`（实例字段，永不重绑） | `ExitRotator.start` 就地 `update`；入口不再有该名字 |
| `_balances_query_lock`（入口模块级 Lock） | `QueryService.balances_query_lock` | `login_accounts_balances` / `login_checkin_fast` 用同一个对象；keys 的 `in_rotation` 经 `_query_service().balances_query_lock.locked()` |
| `_name('ExitRotator')` / `_name('WAF_*')` / `_name('MIHOMO_*')` / `_name('_LOCAL_PROXY')` / `_name('_AGENTROUTER_PROXY')` / `_name('AGENTROUTER_ORG_CONFIG')` / `_name('USER_AGENT')` / `_name('_FATAL_LOGIN_MARKS')` | `QueryDeps` 同名字段 | 组合层 `lambda: <入口名字>` |
| `_call('_mihomo_controller' / '_mihomo_call' / '_query_egress_ip' / '_probe_exit_passes_waf' / 'agentrouter_block_reason')` | `QueryDeps` 同名字段 | 同上 |
| `_call('_agentrouter_session')` / `_call('agentrouter_real_balance')` / `_name('_agentrouter_key_sessions')` | `QueryDeps` 同名字段 | 同上 |
| `_call('_login_balance_one' / '_run_with_rotation' / '_query_login_balances' / 'sign_in_login')` | `QueryDeps` 同名字段 | 内部编排也经注入现读（既有替换点不变） |
| `_call('_get_waf_cookies_if_needed' / 'query_balance' / 'query_balance_with_token' / 'query_balance_login' / 'query_balance_newapi' / 'load_*_accounts' / '_site_or_error' / '_validate_newapi_accounts')` | `QueryDeps` 同名字段 | 同上 |
| `_call('record_site_health')` / `_name('load_newapi_health')` | `QueryDeps` 同名字段 | 健康事实来源仍是 health 服务唯一缓存 |
| `_name('usage_service').flush()` / `_call('record_account_usage', …)` | `QueryDeps.flush_usage` / `record_account_usage` | 组合层指 `usage_service.flush` / `record_account_usage` |
| `ExitRotator` / `_MihomoGroupSwitcher.__init__()` | 构造时注入 `service`（默认实例） | 依赖从 `deps_of(self._service)` 现读，池关停重建后不拿旧快照 |
| `_run_with_rotation(accounts, work, initial_force, on_result, should_stop)` | 同签名 + `service=None` | **参数语义逐字保留**（见 §3.1） |

### 2.3 checkin（`backend/checkin.py`，S06 正题）

| 旧符号 | 新所有者 | 迁移方式 |
| --- | --- | --- |
| `_owner` / `install` / `_mod` / `_name` / `_call` | **删除** | — |
| `checkin_state`（入口模块级 dict，`balance_server.py:327-342`） | **`CheckinService.checkin_state`** | 入口不再有该名字；三套状态机访问器全部改服务实例字段 |
| `anyrouter_checkin_state`（入口 L345-359） | **`CheckinService.anyrouter_state`** | 同上（字段名改为 `anyrouter_state`，避免与旧模块级名混淆） |
| `newapi_checkin_states`（入口 L363 空容器 + 惰性插入） | **`CheckinService.newapi_states`** | `newapi_state(site)` 就地惰性分片，容器永不重绑 |
| `checkin_settings`（入口 L618-623） | **`CheckinService.settings`** | `load_checkin_settings`/`save_checkin_settings` 就地在服务字段上读写 |
| `_state_file('login'/'anyrouter')` 按入口名现读 | `CheckinService.state_file(kind)` 经 `CheckinDeps.CHECKIN_STATE_FILE` / `ANYROUTER_CHECKIN_STATE_FILE` | `monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', …)` 仍生效 |
| `_newapi_state_path(site)` 按入口名现读 `DATA_DIR` / `NewapiSite` | `CheckinService.newapi_state_path(site)` 经 `CheckinDeps.DATA_DIR` / `NewapiSite` | `bs.NewapiSite.state_path` 的 patch 仍生效（类型判定用注入的类） |
| `_now` / `_datetime_cls`（按入口名现读 `datetime`） | `CheckinDeps.datetime` | 假时钟 patch `bs.datetime` 仍生效 |
| `_spawn` / `_flush_usage` / `_record_usage` | `CheckinDeps._spawn` / `flush_usage` / `record_account_usage` | 任务登记走 `_task_registry`（R04-f 起 `bs._spawn` 直接转发它） |
| 其余 40+ 个 `_call('<名字>', …)`（`sign_in*`、`newapi_*`、`load_*`、`start_*`、`run_*`、`save_*`、`renew_one_cookie`、`save_renewed_sessions`、`seconds_until_midnight`、`checkin_gap_seconds`、`_site_or_error`、`_validate_newapi_accounts`、`active_newapi_accounts`、`_run_with_rotation`、`_sign_in_one`、`_balances_query_lock`） | `CheckinDeps` 同名字段 | 组合层 `_build_checkin_deps()` 注入 `lambda: <入口名字>` |
| `renew_one_cookie` 的 `expiry_info` / `is_authenticated` | 保持**显式实参**（入口薄包装传入 `bs._session_expiry_info` / `bs._session_is_authenticated`） | 与 `require`/`block_reason`/`config`/`user_agent` 同一形态，不重复进依赖集合 |
| `renew_one_cookie` 的 `require`/`block_reason`/`config`/`user_agent` | 保持显式实参 | 同迁移前 |

**状态机语义逐字保留**：五种账号状态（`pending`/`signed`/`already`/`failed`/`manual`）、
`running` 是批次字段而非第六种状态、`manual`（需浏览器验证）与 `trigger`（触发方式）不混用、
任务句柄在落盘时剔除（`_checkin_save`）、恢复时强制复位
`running`/`task`/`current`/`next_at` 而历史结果保留（`checkin_state_service.load`）。

### 2.4 monitor（`backend/monitor.py`）

| 旧符号 | 新所有者 | 迁移方式 |
| --- | --- | --- |
| `_owner` / `install` / `_mod` / `_name` / `_call` | **删除** | — |
| `monitor_state`（入口模块级 dict，不落盘） | **`MonitorService.monitor_state`** | 入口不再有该名字 |
| `_now` / `_call('add_monitor_log')` / `_call('_spawn')` / `_call('monitor_loop')` / `_call('_get_waf_cookies_if_needed')` / `_call('query_balance')` / `_name('send_alert_email')` / `_name('ANYROUTER_CONCURRENCY')` | `MonitorDeps` 同名字段 | 告警去重/恢复语义、SMTP 提交到独立同步设施（R04-c）逐字保留 |

### 2.5 usage_schedule（`backend/usage_schedule.py`）

| 旧符号 | 新所有者 | 迁移方式 |
| --- | --- | --- |
| `_owner` / `install` / `_mod` / `_name` / `_call` | **删除** | — |
| `_name('CONFIG_FILE')`（**L199 直读，计划 §R04.4 点名**） | `UsageDeps.CONFIG_FILE()` | 入口注入 `lambda: CONFIG_FILE`，patch 仍生效；不再按名现读入口模块 |
| `_name('datetime')` / `_call('_spawn')` / `_call('take_daily_snapshot')` / `_call('daily_snapshot_scheduler')` / `_call('seconds_until_midnight')` | `UsageDeps` 同名字段 | — |
| `_call('load_usage_data' / 'save_usage_data' / 'usage_key' / '_merge_usage_entry' / 'disabled_usage_keys' / '_usage_providers_by_name' / 'migrate_usage_keys')` | `UsageDeps` 同名字段 | — |
| `_call('load_*_accounts' / 'active_newapi_accounts' / 'load_newapi_sites' / 'query_balance*' / 'record_site_health')` | `UsageDeps` 同名字段 | — |
| `UsageScheduleService` | 只承载依赖集合 | 本域**没有**自己的可变业务状态（用量缓存归 `backend/services/usage.py`、健康归 `health.py`）——这是「状态在哪、依赖从哪来」两件事分开的结果，不是空壳（见 §6 偏离 3） |

**语义逐字保留**：快照「合并而非覆盖」（`usage_data.get(today, {})` 后 `merge_entry`）、
90 天裁剪（快照路径 `[:90]` 与 `usage._trim` 数值一致）、`used0` 当天首次观测后不变、
`disabled_usage_keys` 的禁用口径、旧 key 迁移的幂等与「重名按优先级归属」。

## 3. 逐域门槛证据

### 3.1 query：`_run_with_rotation` 参数语义与节奏逐字保留

对 `_run_with_rotation` 做 AST 归一化对照（`rollback/R04ef/backend/query.py` vs 批后，
只去掉 `deps.X()` 的间接层与 docstring）：函数签名差异仅多一个 `service=None`，
函数体差异**只有** `_name('X')` → `deps.X()` 的机械替换（见 `commands/_semantic_diff` 输出，
本报告 §3.5 命令）。保留项：

- `should_stop` 在**每轮开始前**询问一次，返回 True 时把剩余账号标成
  `{'success': False, 'error': '已手动停止', 'message': '已手动停止'}`；
- `on_result` 在账号到达终态时回调（`success` / `fatal` / 不轮换 / 达最大尝试）；
- `WAF_BATCH_SIZE` 分批、`WAF_IP_BUDGET` 预算 + 热度记账（`hot` 计入 `ip_use[cur]`）、
  `WAF_COOLDOWN` 冷却、`WAF_ROUND_GAP`/`WAF_DEGRADED_GAP` 轮间等待、`WAF_MAX_ATTEMPTS`、
  `WAF_ABORT_STREAK` 提前中止、`WAF_DEADLINE` 整轮上限；
- 未完成账号的两种错误文案（惩罚期 / 超时未完成）与 `finally: await rotator.restore()`。

`test_py03_upstream_resources.py` 的 PY03-E 四个用例（正常结束/普通异常/取消/未完成同步请求）
与 `test_usage.py` 的轮换用例全部通过，`test_remediation_exit_contract.py` 的 15 条 R03
出口契约也通过 —— 它们断言的是**事件序列与计数**，不是「函数还在」。

### 3.2 checkin：三套状态迁实例 + 五态语义

| 判据 | 证据 |
| --- | --- |
| 三套状态只在服务实例字段上 | `test_remediation_dependencies.py::test_R04_运行期_单一权威所有者在load_reset后仍成立`（load/save 后对象同一性不变）；`test_R04_运行期_签到域经真实HTTP取用注入依赖`（`bs._checkin_service().anyrouter_state['accounts']['c']['status'] == 'signed'`） |
| 入口无独立业务状态 | 同文件 `test_R04_运行期_单一权威所有者…` 的 `hasattr` 断言 + `test_py07_thin_entry_system.py::test_PY07F_入口无业务循环无写盘实现无独立状态` 第 4 组 |
| 五种账号状态/`manual` 不是 failed/`trigger` 不混用 | `test_py05_checkin_orchestration.py` PY05-A/B/C/D/E/F/G/H 全通过（含 `manual` 计数、跨午夜、同名换身份、取消收尾） |
| 任务句柄不序列化 + 历史结果保留 | PY05-F 的「模拟重启」段：`checkin_state.json` 里 `'task' not in disk`、`running is False`、`total`/`accounts` 保留 |
| 状态文件路径注入 | PY05 各用例仍 `monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / ...)`（经 `CheckinDeps.CHECKIN_STATE_FILE` 现读）；站点状态文件走 `CheckinDeps.DATA_DIR` + `bs.NewapiSite.state_path` |

### 3.3 monitor：运行态迁实例 + 停止语义不变

- `test_py06_query_monitor_usage.py` PY06-E 两条（低额度去重/恢复/再降低 + 停止时 SMTP
  已在途不撤销不等待）通过；
- `test_integration_lifecycle.py::test_真实后台入口在退出前收束并提交最后记账[monitor]`
  通过（真实 lifespan 退出时收束 monitor 任务并落盘最后一笔记账）；
- 运行态落在 `MonitorService.monitor_state`：`test_R04_运行期_监控域经真实HTTP取用注入依赖且状态归服务实例`
  断言 start 后 `running is True`、stop 后 `running is False` 且 `task is None`。

### 3.4 usage_schedule：合并/裁剪/`used0` 不变

- PY06-C（91 天裁剪 + 模拟重启读回）、PY06-D（100 账号批次只写一次 + 取消边界）、
  PY06-F（启动补快照只按原条件、每轮只注册一次）通过；
- `test_usage_flush_boundaries.py` 10 条（T10/T11 的 flush 边界）通过；
- `test_usage.py` 45 处入口 patch 全部改走注入依赖后通过（含 `migrate_usage_keys`
  优先级、旧 key 幂等、`used0` 不被覆盖）；
- 新增运行期断言：`test_R04_运行期_用量域经真实HTTP取用注入依赖且快照合并不覆盖` ——
  先写当天 `used0=3.0` 基线，跑真实 `POST /api/usage/snapshot` 后
  `GET /api/usage/today` 仍返回 `3.0`，且新站点条目的 `used0 == used == 2.0`。

### 3.5 真实 HTTP smoke（R04-e 的「每域完成即跑」证据）

`commands/_r04ef_smoke.py`（经 R01 运行器 `script` 模式运行，守卫先装好）逐个域走**真实
ASGI app + 真实中间件鉴权**，上游全部是记录器：

```
R04EF_SMOKE {
 "steps": [
   {"step":"query","status":200,"success":true,
    "deps_called":["waf",["anyrouter-balance","q"]]},
   {"step":"checkin","status":200,"signed":1,"state_owner":"signed","entry_has_state":false},
   {"step":"monitor","status":200,"running":true,"stopped":true,"entry_has_state":false},
   {"step":"usage","snapshot":true,"baseline_keys":["smoke:n"],"history_days":1,
    "site_recorded":{"used":2.0,"quota":7.0,"used0":2.0,"tier":"public"}},
   {"step":"system","status":200,"fields":["mihomo","proxy","success"]},
   {"step":"static","status":200,"body_head":"<!doctype html>..."}],
 "entry_states_absent":{"checkin_state":true,"anyrouter_checkin_state":true,
   "newapi_checkin_states":true,"checkin_settings":true,"monitor_state":true,
   "_waf_pass_cache":true,"_balances_query_lock":true,"_background_tasks":true},
 "services":{"checkin":true,"monitor":true,"query":true,"usage":true},
 "ok":true}
```

`entry_states_absent` 全 true 即「入口无独立业务状态」（S06）；`services` 全 true 即
「组合层取到的就是模块默认服务实例」；`deps_called` 记录的是**注入依赖**被生产路径调用。

## 4. 测试迁移表

### 4.1 机械迁移（状态对象 → 服务实例字段）

统一重写规则（`commands/_migrate_tests_state.py`，脚本本身留档）：

| 旧写法 | 新写法 |
| --- | --- |
| `bs.checkin_state` | `bs._checkin_service().checkin_state` |
| `bs.anyrouter_checkin_state` | `bs._checkin_service().anyrouter_state` |
| `bs.newapi_checkin_states` | `bs._checkin_service().newapi_states` |
| `bs.checkin_settings` | `bs._checkin_service().settings` |
| `bs.monitor_state` | `bs._monitor_service().monitor_state` |
| `bs._waf_pass_cache` | `bs._query_service().waf_pass_cache` |
| `bs._balances_query_lock` | `bs._query_service().balances_query_lock` |
| `bs._background_tasks` | `bs._task_registry.tasks`（R04-f） |
| `monkeypatch.setattr(bs, '<状态名>', X)` | `monkeypatch.setattr(bs._<域>_service(), '<字段名>', X)` |

覆盖 14 个测试文件（`test_backend_http_contract` / `test_integration_lifecycle` /
`test_keys` / `test_newapi_sites` / `test_py01_app_factory` / `test_py03_upstream_resources` /
`test_py04_keys_service` / `test_py05_checkin_orchestration` / `test_py06_query_monitor_usage` /
`test_py07_lifecycle_resources` / `test_py07_routes_static` / `test_py07_thin_entry_system` /
`test_usage` / `test_usage_flush_boundaries`）。

**依赖名（`_get_waf_cookies_if_needed` / `ExitRotator` / `WAF_*` / `load_*` / `sign_in*` …）
一个都不需要改**：它们经 `XxxDeps` 注入、组合层指回入口名字，`monkeypatch.setattr(bs, …)`
仍然生效 —— 这正是「反空转」的证明（若某处被快照，这些用例会红）。

### 4.2 逐条语义迁移（不是机械改名）

| 测试 | 原注入点 | 迁移后 | 保留的业务断言 |
| --- | --- | --- | --- |
| `test_py06_query_monitor_usage.py::test_PY06_状态归属与按名现读探针` | `query_domain._mod() is bs`、`_name('_waf_pass_cache') is bs._waf_pass_cache`、重绑 `bs.monitor_state` 后实现跟着换 | 改名 `test_PY06_状态归属与依赖现读探针`：断言入口**没有**这些名字、服务实例字段唯一、重绑服务实例状态后实现跟着换、`query_domain.deps_of().query_balance()` 现读入口名字 | 保留「反空转」：重绑入口 `bs.query_balance` 后依赖取到新对象 |
| `test_py07_thin_entry_system.py::test_PY07F_入口无业务循环无写盘实现无独立状态` | 容器清单 11 项（含三套状态/监控/缓存/锁） | 容器清单 3 项（`active_tokens` / `_task_registry` / `_ROUTE_TABLE`）+ **运行期**断言「入口无业务状态」（`hasattr` 8 个名字）+ 别名同一性 | 循环只在 `_register_routes`、无直接写盘、最大函数 ≤20 行全部保留 |
| `test_py07_thin_entry_system.py::test_PY07F_兼容转发仍按名现读…` | 47 条转发清单 | 按新形状重写为**仍有调用者**的转发清单（84 条，见 `f-report.md` §3）+ 反向核对「每个公开入口函数都有调用者」 | 「函数名相同不代表还在入口实现里」的判据保留（逐条比对函数体） |
| `test_py07_lifecycle_resources.py::test_PY07C…` | `registry_owner == 'balance_server'` / `registry_bound_to_module` | `registry_has_owner_attr is False`（R04-f 删除 owner/bind）+ `registry_owns_tasks is True`（app 上那份任务表） | 两条入口路径装载同一 52 条路由、数据根来自环境、不占端口全部保留 |
| `test_py07_thin_entry_system.py::test_PY07F_provider与服务保存的对象不是入口业务对象` | 对 `upstream._owner` 断言已删除 | 不变（R04-c 已覆盖）；R04-e/f 新增的域 `_owner` 删除由 `test_remediation_dependencies.py` 逐模块断言 | provider 上下文实例三元组、共享缓存同一对象、按名现读全部保留 |
| `test_integration_lifecycle.py` / `test_py05_checkin_orchestration.py` 的 `_spawn` 隔离 | `monkeypatch.setattr(bs, '_background_tasks', set())` | `bs._task_registry.tasks` 替换（等价语义：登记写进被替换的集合） | 「退出收束真实后台任务」的断言保留（`test_PY01D` 的反空转用例仍证明替换生效） |

### 4.3 新增

| 文件 | 用例数 | 覆盖 |
| --- | --- | --- |
| `tests/test_remediation_dependencies.py` | 12 个用例（含参数化共 18 项） | R04 门槛四组：静态（不 import 入口/不动态取名字/无 owner 安装链/无函数覆盖/无万能 get）、运行期所有权（单一权威 + load/reset 后同一性）、运行期反向调用（子进程只导下层 + 下层不持有入口对象）、运行期生产执行（查询/签到/监控/用量经真实 HTTP + startup 经真实 lifespan） |

## 5. 命令、退出码与结果

cwd 均为工作树根（运行器为副本根）。运行器参数：

```
--source C:/Users/ytz/.codex/remediation/20260928/source-fixed-r04ef
--data   C:/Users/ytz/.codex/remediation/20260928/data/<case>
--guard-log C:/Users/ytz/.codex/remediation/20260928/guard/<log>.jsonl
--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml
```

`--source` 由 `docs/reviews/remediation-tools/build_source_copy.py` 生成：
**590 文件 / 6900746 字节**，版本 `29226ab6d5c825f36fcccb580891850797a4fb3a+dirty`，
清单 `source-fixed-r04ef-manifest.json`。

### 5.1 运行器（主证据）

| 命令（用例集） | 退出码 | 结果 | 输出 | 守卫判定 |
| --- | --- | --- | --- | --- |
| 批前基线 `pytest tests/ -q` | 0 | **599 passed** | `commands/r04ef-pre-full.txt` | pass |
| 最终冻结源码复跑全量（`r04ef-full2`） | 0 | **617 passed** | `commands/r04ef-full2.txt` | pass |
| 最终冻结源码复跑必需集（`r04ef-required2`） | 0 | **351 passed** | `commands/r04ef-required2.txt` | pass |
| 最终冻结源码复跑 R04 门槛（`r04ef-gate2`） | 0 | **18 passed** | `commands/r04ef-gate2.txt` | pass |
| 必需集 14 文件（见下） | **0** | **351 passed** | `commands/r04ef-required.txt` | pass |
| R04 门槛 `tests/test_remediation_dependencies.py` | **0** | **18 passed** | `commands/r04ef-gate.txt` | pass |
| 全量 `pytest tests/ -q` | **0** | **617 passed** | `commands/r04ef-full.txt` | pass |
| 域 query：`test_py06_query_monitor_usage.py test_usage.py test_py03_upstream_resources.py` | 0 | 92 passed | `commands/r04ef-dom-query.txt` | pass |
| 域 checkin：`test_py05_checkin_orchestration.py test_newapi_sites.py test_integration_lifecycle.py test_usage_flush_boundaries.py` | 0 | 106 passed | `commands/r04ef-dom-checkin.txt` | pass |
| 域 monitor：`test_py06_query_monitor_usage.py test_integration_lifecycle.py` | 0 | 30 passed | `commands/r04ef-dom-monitor.txt` | pass |
| 域 usage：`test_py06_query_monitor_usage.py test_usage_flush_boundaries.py test_usage.py` | 0 | 78 passed | `commands/r04ef-dom-usage.txt` | pass |
| 真实 HTTP smoke（`script` 模式） | **0** | 6 域步骤全通过，`ok:true` | `commands/r04ef-smoke.txt` | pass |
| 最终冻结源码复跑 smoke（`r04ef-smoke2`） | **0** | `ok:true` | `commands/r04ef-smoke2.txt` | pass |

必需集 = `test_py05_checkin_orchestration` / `test_py06_query_monitor_usage` / `test_usage` /
`test_usage_flush_boundaries` / `test_integration_lifecycle` / `test_py03_upstream_resources` /
`test_keys` / `test_py04_keys_service` / `test_newapi_sites` / `test_py07_routes_static` /
`test_py07_lifecycle_resources` / `test_py07_thin_entry_system` / `test_py01_app_factory` /
`test_remediation_dependencies`。

守卫日志：`guard/r04ef-pre-full.jsonl`、`guard/r04ef-required.jsonl`、`guard/r04ef-gate.jsonl`、
`guard/r04ef-full.jsonl`、`guard/r04ef-dom-{query,checkin,monitor,usage}.jsonl`、
`guard/r04ef-smoke.jsonl`、`guard/r04ef-smoke2.jsonl`、`guard/r04ef-{full2,required2,gate2}.jsonl` —— 全部 `guard_verdict=pass (install/finish/child-records/env/source-readonly)`。

### 5.2 venv 直接运行（对照，显式虚构环境）

`AUTH_USERNAME=u AUTH_PASSWORD=p NEWAPI_DATA_DIR=/tmp/nx MIHOMO_CONFIG=/tmp/nx/mihomo.yaml`

| 命令 | 退出码 | 结果 | 输出 |
| --- | --- | --- | --- |
| `python -m pytest tests/ -q` | **0** | **617 passed** | `commands/r04ef-post-full-pytest.txt` |
| `python -m ruff check --no-fix backend/ balance_server.py` | **0** | All checks passed | `commands/r04ef-ruff-product.txt` |
| `python -m ruff check --no-fix tests/` | **0** | All checks passed | `commands/r04ef-ruff-tests.txt` |

`tests/test_waf.py` 保持默认排除（项目 `addopts` + 运行器默认 `--ignore`）。

### 5.3 批前 vs 批后

| | 批前（R04-c/d 末） | 批后（R04-e+f） |
| --- | --- | --- |
| 全量 | 599 passed | **617 passed**（+18：R04 门槛新增） |
| 失败/错误 | 0 | 0 |

## 6. 未执行 / 偏离说明

1. **未执行**：`tests/test_waf.py`（手工网络脚本，项目默认排除）。
2. **偏离（已说明）**：运行器默认虚构 mihomo 配置带 `external-controller`，会让 keys
   取全量路径真的去读控制器（被守卫拦成 `NetworkAccessInTest`）；该失败在批前源码上
   同样存在（R04-b/c/d 报告已记录）。本批用
   `--env MIHOMO_CONFIG=<case>/mihomo-nocontroller.yaml` 覆盖为无 controller 虚构配置。
   **建议 R01 运行器把默认虚构配置改成不带 `external-controller`**（本批不改 R01 工具）。
3. **最小替代（`UsageScheduleService` 只有依赖集合）**：§R04.1 表要求「usage/health 缓存及
   dirty → 当前 app 对应服务」，R04-b 已把用量缓存迁到 `backend/services/usage.UsageService`、
   健康迁到 `health.HealthService`（本批保持）。用量**调度**域本身没有自己的可变业务状态，
   因此 `UsageScheduleService` 只承载依赖集合。这不是「空壳新类」：它承载的是**按 app 注入
   的依赖**（R05 的 `build_runtime` 会给每个 app 建一套），且 R04 门槛要求
   「单一权威所有者在 load/reset 后仍成立」——用量缓存的所有权证据在
   `test_remediation_per_app_state.py`（R04-b）与 `test_remediation_dependencies.py`（本批）。
4. **`anyrouter_state` 字段改名**：迁移前入口模块级名字是 `anyrouter_checkin_state`；
   服务字段命名为 `anyrouter_state`（`checkin_state` 已占用「AgentRouter 状态」的含义）。
   测试迁移统一改为 `bs._checkin_service().anyrouter_state`，语义与断言逐条保留。
5. **`CheckinDeps` 裁剪**：初版把 `_session_expiry_info` / `_session_is_authenticated` /
   `load_checkin_settings_into` / `save_checkin_settings_data` 也放进依赖集合，但它们的
   实际消费者是入口薄包装的显式实参（`renew_one_cookie`）或仓储模块函数（签到设置读写走
   `settings_repo`），在服务内部**没有取用点**。按「不留未被调用的机制」删除这些字段
   （R04 门槛的同一原则），由 `test_R04_运行期_各域服务实例是同一对象且依赖已注入`
   的「无 None 字段」断言兜住。
6. **未做**：R05 的按 app `build_runtime`/数据根接线（入口目前仍只有一个默认服务实例）、
   R06 的取消中在途工作/超时移交/恢复失败门禁。**未声称已通过**。

## 7. 回退包

位置：`C:/Users/ytz/.codex/remediation/20260928/rollback/R04ef/`
（71 个批前文件的实际内容 + `MANIFEST.json`：相对路径 / 字节数 / SHA-256 / 未提交状态）。

覆盖范围：`backend/**/*.py` 全部 + `balance_server.py` + `tests/*.py` 全部。
其中批前未提交（uncommitted）的 32 个（本批改动集中在这批文件里）。

本批新增（回退时删除）：`tests/test_remediation_dependencies.py`。

R04-e/f 是同一次实施，回退包同一份；R04-f 的入口改动也在这 71 个文件内。

## 8. 结论

- R04-e 门槛**通过**（四项逐条有可核对证据）：
  - **每域完成即跑原回归**：query 92 / checkin 106 / monitor 30 / usage 78 全通过（§5.1）；
  - **真实 HTTP smoke**：六个步骤经真实 app + 真实鉴权 + 注入依赖记录器，`ok:true`（§3.5）；
  - **状态迁实例**：三套签到状态 + 监控运行态 + 出口探测缓存/轮换锁都在服务实例字段上，
    `load/reset` 后对象同一性不变（§3.2/§3.3/§4.1）；
  - **入口无独立业务状态**：`entry_states_absent` 8 个名字全 true（§3.5），
    `test_py07_thin_entry_system` 的容器清单从 11 项收缩到 3 项（§4.2）。
- 全量：批前 599 → 批后 **617 passed**（0 failed）；ruff 两命令 `--no-fix` 退出码 0。
- 未完成项已在 §6 逐条标明并指向 R05/R06，**未声称已通过**。
