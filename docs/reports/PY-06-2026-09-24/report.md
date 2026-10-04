# PY-06 阶段验收报告：查询、监控、健康与用量调度

报告日期：2026-09-24。对应[验收规格 §11 PY-06](../acceptance/python-refactor.md)与 PY06-A—F。本报告只覆盖 PY-06（12 条路由：查询 5、健康读取 1、监控 3、用量 3，以及快照/调度与出口轮换的归属），不含 PY-07 的剩余路由、完整启动关闭与资源收尾。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-06 查询、监控、快照/调度与相关 API 编排。核心目标：把入口里这四块实现（5 条查询路由 + AgentRouter 出口轮换、1 条健康读取、3 条监控路由 + 监控循环、3 条用量路由 + 每日快照/调度/旧 key 迁移/禁用过滤）收敛到 `backend/query.py`、`backend/monitor.py`、`backend/usage_schedule.py` 三个单一所有者，并**逐条保留已验证行为**（响应形状、禁用口径、`used0` 基线、90 天裁剪、批量写语义、告警去重/恢复、快照触发条件）。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-06。允许：查询、监控、快照/调度以及相关 API 编排。不做：把监控扩展为所有账号类型、全局增量查询 UI、快照并发性能升级、Playwright、Go/SQLite、前端改版。
- 前置验收报告及结论：
  - [PY-00](../PY-00-2026-09-24/report.md)：`部分通过`（PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞记部分通过）。
  - [PY-01](../PY-01-2026-09-24/report.md)：`通过`（提供 `backend/app.py::create_app` + `AppDeps`、`TaskRegistry` 与「按组合层模块名现读」范式）。
  - [PY-02](../PY-02-2026-09-24/report.md)：`通过`（站点/账号仓储、`active_newapi_accounts` 的现状口径、`save_newapi_accounts` 同名校验）。
  - [PY-03](../PY-03-2026-09-24/report.md)：`通过`（`backend/upstream.py` 的 session/请求 hook 归属；该报告明确把代理轮换实现与 `_balances_query_lock` / `_waf_pass_cache` 的所有权留给「PY-05/PY-06 的调用者域」，本批接手）。
  - [PY-05](../PY-05-2026-09-24/report.md)：`通过`（19 条签到路由；该报告明确 `_run_with_rotation` / `_sign_in_one` 属查询/余额域（PY-06），本批接手）。
- 开始与最终代码提交/未提交改动标识：HEAD `29226ab6d5c825f36fcccb580891850797a4fb3a`（PY-00 静态起点；**本重构全部改动仍未提交**）。本批新增/修改的未提交改动：`backend/query.py`（新增，未跟踪）、`backend/monitor.py`（新增，未跟踪）、`backend/usage_schedule.py`（新增，未跟踪）、`balance_server.py`（改：PY-06 四块实现换成兼容转发 + 三个域的 `install` 注入 + 启动快照片段抽到用量模块）、`tests/test_py06_query_monitor_usage.py`（新增，未跟踪）、`docs/reports/PY-06-2026-09-24/`（本报告与证据）。本批**未**碰 `backend/checkin.py`、`backend/services/keys.py`、`backend/services/usage.py`、`backend/services/health.py`、`backend/upstream.py`、`frontend/`、`.env`、`.git/config`。
- 当前源码副本的变更文件摘要或哈希：见本目录 `hashes.txt` 与 `versions.txt`（在全部验证命令之后重算）。关键值：
  - `balance_server.py` sha256 `992e52d92160ef1a7cb894966ae60dce2862298787e41381ce0b3a178213ce85`，2128 行（PY-06 开始前 2839 行；减少的 711 行是搬到三个新模块的实现，见下）。
  - `backend/query.py` sha256 `50c7e4e8476e9c10f1308a0faa407b91eb8f696dd3fb07d5c2a45150514a966c`，734 行。
  - `backend/monitor.py` sha256 `6d7f3e0a53a601ab8ed971db3068c7e6eefd293c51934ab83b1c334942bd98e7`，272 行。
  - `backend/usage_schedule.py` sha256 `b10fcedca66b86e430eb1612cb3365b3b2bff6f2e9ad4c80e3602e2cf7392325`，372 行。
  - `tests/test_py06_query_monitor_usage.py` sha256 `d8ea83c1fc08cd8761be505e43ba54a1724234c922f7cfcb7c113fccaf854158`，1318 行、23 个用例。
- 执行日期、系统、Python/Node/包管理器与依赖版本：2026-09-24（+08:00）；win32 10.0.26200 x64，Git Bash；Python 3.12.11、uv 0.11.30、pytest 9.0.2、ruff 0.14.14、Node v22.22.3；fastapi 0.128.0、starlette 0.50.0、pydantic 2.12.5、httpx 0.28.1、curl_cffi 0.15.0（见 `env.txt`）。
- 实际工作目录、验证副本、临时数据目录、测试端口：工作目录 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`（即唯一验证副本，未另做源码拷贝）；`AUTH_USERNAME=py06-final-user`、`AUTH_PASSWORD=py06-final-pass`（虚构）、`NEWAPI_DATA_DIR=/tmp/py06-final-data`（Git Bash 路径）。**未占用任何端口**：全部 HTTP 用例走进程内 ASGI 传输（`httpx.ASGITransport`），未启动主服务、未占用 8003。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| 旧桶 cookie 账号批量查余额（WAF 前置、并发、汇总） | `backend/query.py::query` | `POST /api/query` | 否 | `test_PY06A_旧桶cookie查询入口成功失败慢账号` |
| 旧桶 PAT 账号批量查余额（显式账号 / 缺省读桶 / 空桶） | `backend/query.py::query_with_token` | `POST /api/token/query` | 否 | `test_PY06A_旧桶PAT查询入口显式与默认账号及空桶分支` |
| 账密账号顺序查余额（账号间 1.5s 防 429） | `backend/query.py::query_login_accounts` | `POST /api/login-accounts/query` | 否 | `test_PY06A_账密查询入口顺序执行成功失败慢账号` |
| 账密余额（出口轮换独占、session 失效重登、记账提交点） | `backend/query.py::login_accounts_balances` / `_query_login_balances` / `_login_balance_one` | `GET /api/login-accounts/balances` | 否 | `test_PY06A_账密余额入口成功失败慢账号与基线落盘`、`test_PY06D_*` |
| AgentRouter 出口轮换（`ExitRotator`、`_MihomoGroupSwitcher`、mihomo 读取与出口探测、分批/预算/冷却/中止） | `backend/query.py`（类与函数） | 上述 balances 与 PY-05 的 fast 全签（按名复用） | 否（节奏与阈值逐字保留） | `cmd-06-py06-ownership.txt`、`cmd-07-py06-flushes.txt`、既有 `tests/test_usage.py`、`tests/test_py03_upstream_resources.py` |
| 通用站点并发查余额 + 健康记录四个写入时点 | `backend/query.py::query_site` | `POST /api/site/{site_id}/query` | 否 | `test_PY06A_站点查询入口成功失败慢账号与健康增量记录`、`test_PY06A_站点查询的禁用站点无账号与同名分支` |
| 健康记录读取（事实来源） | `backend/query.py::sites_health`（数据仍归 `backend/services/health.py`） | `GET /api/sites/health` | 否 | `test_PY06A_站点健康读取与查询同源且可从磁盘恢复` |
| 监控循环、去重/恢复告警、邮件与日志 | `backend/monitor.py::monitor_loop` / `send_alert_email` / `add_monitor_log` | `POST /api/monitor/start`、`POST /api/monitor/stop`、`GET /api/monitor/status` | 否 | `test_PY06E_监控启动低额度去重恢复再降低与停止`、`test_PY06E_停止时SMTP已在途不撤销不等待且不再调度新发送` |
| 今日基线 / 90 天历史 / 手动快照 | `backend/usage_schedule.py::get_today_usage` / `get_usage_history` / `manual_snapshot` | `GET /api/usage/today`、`GET /api/usage/history`、`POST /api/usage/snapshot` | 否 | `test_PY06B_*`、`test_PY06C_*` |
| 每日快照（合并写入、站点健康、90 天裁剪） | `backend/usage_schedule.py::take_daily_snapshot` | 手动入口 + 0 点调度 + 启动补快照 | 否 | `test_PY06C_快照路径同样按90天裁剪且不覆盖当天已有基线`、`test_PY06D_站点快照100账号用量只写一次而健康按站点写` |
| 每日快照调度器与启动补快照条件 | `backend/usage_schedule.py::daily_snapshot_scheduler` / `startup_snapshot_tasks` | 生命周期进入时（原 `_startup_event_impl` 里的一段） | 否（条件与注册次数逐字保留） | `test_PY06F_启动补快照与每日任务只按原条件触发每轮只注册一次`、`test_PY06F_未使用账号分支不执行实际请求` |
| 旧 key 迁移（裸名 → `站点:账号名`）、供应商归属推断、禁用 key 过滤 | `backend/usage_schedule.py::migrate_usage_keys` / `_usage_providers_by_name` / `run_usage_key_migration` / `disabled_usage_keys` | 启动迁移 + 用量出参 | 否 | 既有 `tests/test_usage.py`（迁移 7 例）、`test_PY06B_禁用对象按既有口径过滤查询与用量出参` |

仍保留的兼容转发和原因（状态/资源所有者已标注）：

1. **入口 61 个 PY-06 兼容名**（`cmd-08-py06-compat.txt` §1/§4）：查询与轮换 30 个（`query`、`query_with_token`、`query_login_accounts`、`login_accounts_balances`、`query_site`、`sites_health`、`ExitRotator`、`_MihomoGroupSwitcher`、`_mihomo_controller`、`_mihomo_call`、`_mihomo_endpoint`、`_mihomo_select_via_module`、`_query_egress_ip`、`_probe_exit_passes_waf`、`_login_balance_one`、`_run_with_rotation`、`_query_login_balances`、`_sign_in_one`、`_FATAL_LOGIN_MARKS`、`MIHOMO_*` 3 个、`WAF_*` 9 个）、监控 7 个（`monitor_start` / `monitor_stop` / `monitor_status` / `monitor_loop` / `add_monitor_log` / `send_alert_email` / `monitor_state`）、用量 12 个（`take_daily_snapshot`、`manual_snapshot`、`get_today_usage`、`get_usage_history`、`seconds_until_midnight`、`daily_snapshot_scheduler`、`migrate_usage_keys`、`run_usage_key_migration`、`_usage_providers_by_name`、`disabled_usage_keys`、`load_usage_data`、`save_usage_data`、`usage_key`、`record_account_usage`、`_merge_usage_entry`）+ 健康别名。原因：既有测试与旧调用方按 `bs.<name>` 引用并 monkeypatch，`backend/checkin.py` 的 fast 全签也按入口名复用轮换函数。**行为归三个新模块，状态对象见下表**。
2. **状态对象仍建在入口**：`monitor_state`（监控运行态，纯内存）、`_balances_query_lock`（轮换独占锁）、`_waf_pass_cache`（出口探测缓存，TTL 30 分钟）、`MIHOMO_*` / `WAF_*` 常量。原因：既有用例整体重绑或就地改这些入口名字（`monkeypatch.setattr(bs, 'monitor_state', {...})`、`bs._balances_query_lock`、`bs._waf_pass_cache.update(...)`、`bs.WAF_ROUND_GAP = 0`），搬走会让「测试改了名字、实现还写旧对象」变成空转绿。三个模块一律按入口名**现读**（`cmd-06-py06-ownership.txt` §2 是反空转证据）。
3. **12 条路由的 handler 仍是入口薄转发**（注册点未变，`_ROUTE_TABLE` 里 12 行原样保留）：`POST /api/query` 等 12 条的 `(method, path, handler 名)` 与注册顺序与 PY-00 基线一致（`cmd-05-py06-routes.txt`）。彻底搬迁 handler 与资源收尾属 PY-07。
4. **健康与用量的内存缓存/落盘不在本批搬动**：`backend/services/health.py`、`backend/services/usage.py` 未改；入口的 `load_newapi_health` / `record_site_health` / `load_usage_data` / `save_usage_data` / `usage_key` / `_merge_usage_entry` / `record_account_usage` 仍是它们的薄包装。

本批修改/新增的每个文件都能对应到任务要求或证据：`backend/query.py`（查询 + 轮换 + 健康读取）、`backend/monitor.py`（监控）、`backend/usage_schedule.py`（用量 API + 快照/调度）、`balance_server.py`（兼容转发、三个域的 `install` 注入、启动快照片段抽出）、`tests/test_py06_query_monitor_usage.py`（PY06-A—F 与路由对账）、`docs/reports/PY-06-2026-09-24/*`（证据与探针）。

### 按域状态持有方表（规格 §11 交付项）

| 对象 | 权威持有方（唯一） | 创建 | 共享/读取方式 | 更新 / 失效 | 本批是否改动 |
| --- | --- | --- | --- | --- | --- |
| 用量内存缓存（`_cache` / `_cache_path` / `_dirty`）与落盘 `daily_usage.json` | `backend/services/usage.py` | 服务模块级，首次 `load_usage_data` 或 `save_usage_data` 填 | 入口 `load_usage_data` / `save_usage_data` 是薄包装；`backend/usage_schedule.py` 按入口名 `_call(...)` 现读 | `record_account_usage` 就地合并 + 标脏；`flush()` 原子写；`_trim` 保留 90 天 | 否（仅迁调用方） |
| 今日基线 `used0` 语义 | `backend/services/usage.py::merge_entry` | 首次记账时按 `prev.used0 → prev.used → 新 used` 回退确定 | 快照经 `_merge_usage_entry`、记账经 `record_account_usage`，两条路径同一函数 | 写入后当天不再改动（`test_PY06B`、`test_PY06C` 断言） | 否 |
| 站点健康记录 `_newapi_health` 与 `newapi_health.json` | `backend/services/health.py` | 服务模块级 dict；入口 `_newapi_health` 是**同一对象**的别名 | `load_newapi_health` / `record_site_health` 转发；`sites_health` 路由按入口名读 | 每次 `record_site_health` 整文件原子写；`reset_cache` 后从磁盘重读 | 否（仅迁读取路由） |
| 监控运行态 `monitor_state`（`running` / `task` / `config` / `last_check` / `next_check` / `alerted_accounts` / `logs`） | **组合层（入口模块级 dict）** | 入口导入时一次构造；测试就地复位 | `backend/monitor.py::monitor_state()` 按入口名现读（兼容整体重绑） | 就地赋值；`alerted_accounts` / `logs` 允许整体替换（保留原语义）；**不落盘** | 是（实现搬迁，对象与位置不变） |
| 轮换独占锁 `_balances_query_lock` | **组合层（入口模块级）** | 入口导入时 `asyncio.Lock()` | `backend/query.py` 按入口名现读；`backend/checkin.py` 的 fast 路径与 `backend/services/keys.py` 的 `in_rotation` 判定看同一把锁 | `async with` 获取/释放；取消路径也释放（`test_PY06D_批次取消与抛错时释放锁且不写半份文件`） | 是（实现搬迁） |
| 出口探测缓存 `_waf_pass_cache`（`ts` / `nodes` / `ips`） | **组合层（入口模块级 dict）** | 入口导入时 `{'ts': 0.0, 'nodes': [], 'ips': []}`；`reset_cache` 由测试 `.update()` | `ExitRotator.start()` 按入口名现读，TTL 内命中缓存 | 就地 `.update(...)`，从不重绑；TTL `WAF_PASS_CACHE_TTL`=30 分钟 | 是（实现搬迁） |
| 出口代数 | `backend/infra/http.py` | http 层模块级 | 入口不持副本，`bs._exit_generation` 经 `__getattr__` 转发 | `bump_exit_generation()` 在切/恢复节点后 +1，逼重建连接 | 否 |
| 上游线程池 `_UPSTREAM_POOL` | `backend/infra/pool.py`（单例） | `pool.upstream_pool()` | 入口模块级**实例快照**（recon §9-10）；`backend/query.py` 按入口名现读 | 本批不调用 `shutdown_upstream_pool`；**资源收尾归 PY-07** | 否 |
| 受管任务表 `_background_tasks`（= `TaskRegistry.tasks`） | `backend/app.py::TaskRegistry` | PY-01 建立 | 入口 `_spawn` → `TaskRegistry.spawn`；三个新模块按入口名 `_spawn` 现读 | 登记加入、done 回调移除；生命周期退出 `TaskRegistry.close()` | 否（本批只用） |
| 快照/调度任务的登记 | 入口 `_spawn`（唯一登记入口） | `startup_snapshot_tasks`（补快照 + 每日调度器）、`manual_snapshot` | 按入口名现读 `_spawn` / `take_daily_snapshot` / `daily_snapshot_scheduler` | 每轮各登记一次（`test_PY06F`） | 是（触发条件从入口抽到用量模块，语义不变） |
| 站点的「参与查询/统计」口径 `active_newapi_accounts` | **入口（唯一口径）**，PY-02 建立 | 入口模块级函数 | `backend/usage_schedule.py` 与 `backend/checkin.py` 都按入口名现读 | 站点禁用 → 整站空；否则剔除逐账号禁用 | 否（本批不改口径） |

### flush / 提交点表（规格 §11 交付项）

| 流程（PY-06 域） | 记账方式 | 提交点（flush） | 落盘次数 | 证据 |
| --- | --- | --- | --- | --- |
| `GET /api/login-accounts/balances`（含 names 过滤、提前中止） | 整批结果回来后逐条 `record_account_usage('agentrouter', ...)` | 紧接着一次 `_name('usage_service').flush()`（`backend/query.py:650-651`） | 100 个账号 → **1 次** | `test_PY06D_账密余额100账号批次用量只写一次`、`test_PY06D_批次提前中止时已成功项仍然保存`、`cmd-07-py06-flushes.txt` |
| `POST /api/usage/snapshot` / 0 点快照 / 启动补快照（`take_daily_snapshot`） | 不逐条记账：各账号查询结果先汇总，再 `_merge_usage_entry` 合并进当天条目 | 末尾**一次** `save_usage_data`（`backend/usage_schedule.py:268-273`） | 100 个账号 → **1 次** | `test_PY06D_站点快照100账号用量只写一次而健康按站点写` |
| 启动旧 key 迁移 | 只在确有迁移条数时写 | `_call('save_usage_data', ...)`（`backend/usage_schedule.py:178`） | 0 或 1 次 | 既有 `tests/test_usage.py` 迁移组 |
| 应用退出 | 由工厂的 shutdown 钩子收尾 | 入口 `_final_usage_flush()` → `usage_service.flush()`（`balance_server.py:1959`），在受管任务收束**之后** | ≤1 次 | 既有 `tests/test_usage_flush_boundaries.py::test_应用正常退出时收尾落盘`、`tests/test_integration_lifecycle.py` |
| `POST /api/site/{site_id}/query` | **不记用量**（只写健康事实） | 不涉及 | 0 次 | `test_PY06A_站点查询…`、`cmd-07-py06-flushes.txt` |
| 监控（start/stop/status、`monitor_loop`） | **不记用量、不写健康** | 不涉及 | 0 次 | `test_PY06E_*`、`cmd-07-py06-flushes.txt` 中 `backend/monitor.py`「（无）」 |
| 读取类（`GET /api/usage/today`、`/api/usage/history`、`GET /api/sites/health`） | 只读 | 不涉及 | 0 次 | `test_PY06B_禁用对象按既有口径过滤查询与用量出参` |

**异常 / 取消 / 退出边界**：

- `login_accounts_balances` 的记账循环是**同步**的（结果全部拿到后才记），可打断点只有查询期的 `await`。因此取消/抛错时**没有任何「已确认」条目**：实测取消继续向外传播、轮换锁释放、用量文件根本不产生（`test_PY06D_批次取消与抛错时释放锁且不写半份文件`）。这不是缺口，是这条流程的既有语义；报告把它作为**显式规则**登记，而不是宣称「取消时也能部分落盘」。
- 提前中止（WAF 惩罚期）是「批次结束」的一种：已成功条目仍按一次 flush 落盘（`test_PY06D_批次提前中止时已成功项仍然保存`）。
- 退出：`_lifespan` 先收束受管任务再 `_final_usage_flush()`；被取消的签到类任务在各自收尾里已 flush（PY-05 覆盖），退出时再补一次，保证「退出前一刻还在记账的内存条目」落盘。

### 三个持久化/运行域不可视为同一事务（规格 §11 交付项）

| 域 | 权威持有方 | 落盘时机 | 文件 | 误判后果 |
| --- | --- | --- | --- | --- |
| 用量记账 | `backend/services/usage.py`（内存 `_cache` + `_dirty`） | **延迟**：`record_account_usage` 只标脏；`flush()` / `save_usage_data` 才原子写 | `daily_usage.json` | 用「健康记录已写」推断「用量已提交」会漏掉最后一次 flush |
| 站点健康 | `backend/services/health.py`（唯一缓存） | **立即**：每次 `record_site_health` 整文件写 | `newapi_health.json` | 用「快照已写完健康」推断同一次快照的用量也已落盘 |
| 监控运行态 | 组合层 `monitor_state` | **不落盘**（进程结束即消失） | — | 用「监控在跑」推断后台有持久化保证 |

运行期证据（`cmd-06-py06-ownership.txt` §3）：① `record_account_usage` 后用量文件仍不存在；② `flush()` 后出现；③ `record_site_health` 立刻写出健康文件；④ 健康写入不改变用量文件内容；⑤ 监控运行态没有任何 `*monitor*` 文件；⑥ 运行态字典里不含 `used0` / `quota` 键。`take_daily_snapshot` 同时碰前两个域（逐站点健康立刻落盘 + 末尾用量一次写），两者**没有**共享事务：快照中途失败时已写下的健康结论仍在盘上，用量文件保持上一次的完整内容（`cmd-07-py06-flushes.txt` 的静态调用点清单可逐行核对）。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY06-A（cookie/PAT/账密/余额/站点 5 类查询入口） | 逐条经**真实 HTTP**（`bs.app` + `httpx.ASGITransport`）调用：`POST /api/query`（ok/bad/slow 三账号）、`POST /api/token/query`（显式 2 账号 + 缺省读桶 + 空桶）、`POST /api/login-accounts/query`（顺序执行 + 空桶）、`GET /api/login-accounts/balances`（成功/401 重登/慢账号 + names 过滤） | `/api/query`：慢账号未返回时请求不结束；`summary={'total_quota':13.0,'total_used':3.0,'account_count':3,'success_count':2}`，失败原因原样透传，三次调用拿到的是入口那份同一 WAF cookies 对象；PAT：显式 `['ta','tb']`、缺省 `['tc']`、空桶 `{'success': False,'error':'new_accounts_config.json 不存在或为空'}`；账密：调用顺序 `['l_ok','l_bad','l_slow']` 且任一时刻只有一个在途（顺序执行），空桶错误体一致；balances：`summary={'total_quota':6.0,'total_used':2.0,'account_count':3,'success_count':2}`、401 账号重登 2 次、names 过滤后只查 1 个、结果不带 `as_of`、记账落盘 `{agentrouter:b_ok, agentrouter:b_slow}` 且 `used0=0.5` | 通过 | `test_PY06A_旧桶cookie查询入口成功失败慢账号`、`test_PY06A_旧桶PAT查询入口显式与默认账号及空桶分支`、`test_PY06A_账密查询入口顺序执行成功失败慢账号`、`test_PY06A_账密余额入口成功失败慢账号与基线落盘`（`cmd-10-py06-scenarios.txt`） |
| PY06-A（站点查询：慢账号 + 禁用 + 健康记录） | `POST /api/site/qa/query`，站点 `concurrency=1`，账号 `slow/off(禁用)/bad(401)/ok`；另测未知站点、禁用站点、无账号、遗留同名账号四个拒绝分支 | 慢账号期间请求不结束、健康记录 `running=True total=3 results=[]`；结束后结果顺序 `['slow','bad','ok']`（禁用账号不在结果里也不打上游）、`summary={'total_quota':2.0,'total_used':0.5,'account_count':3,'success_count':2}`、进度 `[0,1,2]` 且每步 `running=True total=3`；清健康缓存后从 `newapi_health.json` 读回同一结论，文件名/`access_token`/`'t'` 不落盘；四个拒绝分支响应与基线一致（`站点 nope 不存在` / `QD 已禁用` / `没有 QE 账号` / `name 不能重复`），且**一次上游请求都没打** | 通过 | `test_PY06A_站点查询入口成功失败慢账号与健康增量记录`、`test_PY06A_站点查询的禁用站点无账号与同名分支` |
| PY06-A（健康读取同源 + 读盘恢复） | 查询前/查询后各 `GET /api/sites/health`，再清健康缓存重读 | 查询前 `{'success': True, 'health': {}}`；查询后接口返回的就是服务里那份事实（`bs._newapi_health is health_service._newapi_health`）；清缓存后从磁盘读回 `running=False total=3 results`，且 `read_health_from_disk() is health_service._newapi_health` | 通过 | `test_PY06A_站点健康读取与查询同源且可从磁盘恢复` |
| PY06-A（不扩展旧专用账号能力） | 检查三套旧桶模型的字段；跑三条旧桶查询入口并记录 `record_site_health` 调用 | `AccountItem` / `TokenAccountItem` / `LoginAccountItem` 均**无** `disabled` 字段（`NewapiAccountItem` 本来就有，未改）；旧桶查询不写站点健康记录、且不产生 `newapi_health.json` | 通过 | `test_PY06A_旧专用账号不因本批新增disabled或健康持久化能力` |
| PY06-B（同站多账号 + 跨站同名 + 两次不同 used 观测） | 站点 a（账号 `same` / `second` / `off`(禁用)）与站点 b（同名 `same`），跑两次 `take_daily_snapshot`，第二次改 a 的 used/quota | 第一次：key 恰为 `{a:same, a:second, b:same}`（禁用账号不入快照），`a:same={used:1.0,quota:10.0,used0:1.0,tier:public}`、`b:same={used:100.0,quota:200.0,used0:100.0}`；第二次：`a:same.used=2.5 quota=8.0` 而 **`used0` 仍为 1.0**、`a:second.used0=5.0` 不变、`b:same` 逐字段不变；`get_today_usage().baseline={'a:same':1.0,'b:same':100.0}` | 通过 | `test_PY06B_跨站同名与两次观测的used0基线` |
| PY06-B（禁用对象过滤口径） | 启用站点（含 `ok` 与 `banned`(禁用)）+ 整站禁用站点；再构造含禁用 key 的历史快照后打两个用量接口 | 查询结果只有 `['ok']`，上游命中只有 `[('e','ok')]`；`/api/usage/today` 的 baseline 只剩 `{e:ok}`；`/api/usage/history` 当天同样只剩 `{e:ok}` | 通过 | `test_PY06B_禁用对象按既有口径过滤查询与用量出参` |
| PY06-C（固定时钟 + 91 天 + 记账/裁剪/模拟重启） | 假时钟固定为「今天 08:00」，磁盘预置 91 天历史，跑一次 `record_account_usage` + `_final_usage_flush`，随后 `reset_cache` 模拟重启 | 写盘前 91 条；记账后磁盘恰为最近 90 天、第 91 天（最旧）被**真正删除**且无遗留应删日期；当天条目 `{used:99.0, quota:5.0, used0:0.0}`（used 更新、基线不变）；重启重读后 90 天与前值一致；`/api/usage/today` 的 `date` 与 baseline、`/api/usage/history` 的 90 天同样正确 | 通过 | `test_PY06C_91天历史按保留规则裁剪并可模拟重启读回` |
| PY06-C（快照路径裁剪 + 合并而非覆盖） | 同 91 天历史，当天预置 `agentrouter:login`（used0=7.0），经真实 HTTP `POST /api/usage/snapshot` 跑一次站点账号快照 | 响应 `{'success': True,'message':'快照已执行'}`；磁盘 90 天且最旧日期被裁掉；当天条目 `{x:acct（历史原样）, agentrouter:login（used0 仍 7.0）, c:n（used0=0.5）}` | 通过 | `test_PY06C_快照路径同样按90天裁剪且不覆盖当天已有基线` |
| PY06-D（一批 100 条 + 计数原子写） | 经真实 HTTP `GET /api/login-accounts/balances`，100 个账密账号，统计用量文件的 `atomic_write_json` 调用次数 | `summary={'total_quota':100.0,'total_used':50.0,'account_count':100,'success_count':100}`；**用量落盘恰 1 次**（未退回逐账号重写）；磁盘 100 条且 `used0` 全为 0.5；数据目录无 `*.tmp` 残留，文件是完整 JSON | 通过 | `test_PY06D_账密余额100账号批次用量只写一次`、`cmd-07-py06-flushes.txt` §2 |
| PY06-D（快照 100 条：用量 1 次 / 健康按站点） | 经真实 HTTP `POST /api/usage/snapshot`，站点 100 个账号，同时统计用量与健康两个文件的写次数 | 用量文件 **1 次**、健康文件 **1 次**（该站点查询结束时写一次）；磁盘当天 100 条、健康记录 `running=False results=100`。两个域的写次数与时机不同，证明不是同一事务 | 通过 | `test_PY06D_站点快照100账号用量只写一次而健康按站点写`、`cmd-06-py06-ownership.txt` §3 |
| PY06-D（异常/取消边界） | 直调入口 `login_accounts_balances()`：① 查询在途中 `task.cancel()`；② 查询抛 `RuntimeError` | ① 取消继续传播（`CancelledError`）、轮换锁在持有后被释放、用量文件**不产生**；② 异常原样传播、锁释放、同样没有半份用量文件 | 通过 | `test_PY06D_批次取消与抛错时释放锁且不写半份文件`、`cmd-07-py06-flushes.txt` §3 |
| PY06-D（提前中止边界） | `_query_login_balances` 替身返回「前 2 个成功 + 后 3 个 WAF 惩罚期中止」 | `success_count=2 / account_count=5`；用量落盘**1 次**，磁盘只有 `{agentrouter:a0, agentrouter:a1}`（中止不丢已确认项） | 通过 | `test_PY06D_批次提前中止时已成功项仍然保存` |
| PY06-E（监控：启动→低→再检测→恢复→再低→停止） | 经真实 HTTP `POST /api/monitor/start`（间隔取最小可推进值 1 秒/轮）+ `GET /api/monitor/status` ×2；`query_balance` 替身按轮给出 quota `[5,5,50,5]`，第 4 轮后置 `running=False`；`send_alert_email` 为记录替身 | 4 轮检测；邮件**恰 2 封**（第 1、4 轮），第 2 轮同账号不再告警；日志中 `低于阈值` 2 条、`告警邮件已发送` 2 条、`所有账号余额正常` 2 条（第 2 轮已告警故无新告警条目、第 3 轮恢复，均走既有分支）、末条 `监控已停止`；`alerted_accounts={'m1'}`；`monitor/status` 无 `success` 外层、`config.account_count=1`、`last_check/next_check` 非空；重复 start 返回 `监控已在运行中`，非运行态 stop 返回 `监控未在运行`；账号范围：`load_cookie_accounts/load_token_accounts/load_login_accounts/load_newapi_sites` **一次都没被调用** | 通过 | `test_PY06E_监控启动低额度去重恢复再降低与停止` |
| PY06-E（停止时 SMTP 已在途） | `send_alert_email` 替身在线程池里阻塞（`threading.Event`），在发送在途时 `POST /api/monitor/stop` | stop 立即返回 `{'success': True,'message':'监控已停止'}`；此刻完成计数仍为 0；调度协程在 5 秒内结束（`task.cancelled()` 为真）；之后 0.3 秒内**没有任何新的发送调度**；放行后在途发送自行完成（完成计数 1）——**取消协程不撤销邮件、也不等待它**；`monitor_state['running']=False`、`task=None`；被取消的协程不再走收尾日志（与迁移前一致，登记为已知行为） | 通过 | `test_PY06E_停止时SMTP已在途不撤销不等待且不再调度新发送` |
| PY06-F（启动补快照与每日任务条件 + 假时钟） | 直接驱动 `bs.startup_event()`（`_spawn` 换成记录名字并关闭协程的替身），假时钟在 `2026-09-20 08:00` → `2026-09-21 07:30` → `2026-09-21 09:00` 之间推进 | 无今日快照：注册序列 `['take_daily_snapshot','daily_snapshot_scheduler','daily_checkin_scheduler']`（补快照与每日任务**各一次**）；已有今日快照：`['daily_snapshot_scheduler','daily_checkin_scheduler']`（不补）；推进到次日：补快照重新触发；次日已有快照后再启动：仍只注册一次、不重复补快照 | 通过 | `test_PY06F_启动补快照与每日任务只按原条件触发每轮只注册一次` |
| PY06-F（未使用账号分支不执行实际请求） | 站点「整站禁用」+ 站点「只含禁用账号」+ 空旧桶 + WAF cookies 可用；把 `query_balance` / `query_balance_with_token` / `query_balance_newapi` 换成「一被调用就断言失败」的替身 | 启动补快照真跑一遍：三个查询替身**一次都没被调用**，`daily_usage.json` 与 `newapi_health.json` 都不产生；每日调度器跑过 ≥2 轮「无账号」分支同样不写盘 | 通过 | `test_PY06F_未使用账号分支不执行实际请求` |
| 12 条路由对账（注册集合/顺序/总数） | 遍历最终 app 的 `APIRoute`，与规格 §2 的 12 条 `(method, path)` 逐条比对；检查总数与重复 | 显式 `APIRoute` 共 **52** 条（50 API + 2 页面）、无重复；12 条**全部命中**且相对顺序与基线一致；用量/监控前缀下无清单外路由；框架路由 4 条单列（其中无 `/api` 前缀项） | 通过 | `test_PY06_十二条路由的实际注册与顺序`、`cmd-05-py06-routes.txt` |
| 12 条路由对账（handler 归属） | 把 `backend.query` / `backend.monitor` / `backend.usage_schedule` 里 12 个实现换成探针，逐条经真实 HTTP 打一次 | 12 条全部 `200`，响应体恰为对应探针输出（如 `/api/monitor/status` → `{'probe':'monitor_status'}`），证明 app 走的是新实现而不是入口残留实现 | 通过 | `test_PY06_十二条路由的请求分发到已迁移实现` |
| 状态归属与「按名现读」探针 | 脚本断言状态对象同一性、重绑入口名后实现跟随、三个域的落盘边界 | 全部通过（`cmd-06-py06-ownership.txt`、`cmd-07-py06-flushes.txt`、`cmd-08-py06-compat.txt`） | 通过 | `py06_probe.py ownership/flushes/compat` |

## 验证命令

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `timeout 600 uv run python -u -X utf8 -m pytest tests/ -q`（仓库根） | 0 | `506 passed in 66.69s`；零失败、零跳过、无挂起 | `cmd-01-pytest.txt`、`env.txt` |
| `timeout 200 uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | 0 | `All checks passed!` | `cmd-02-ruff.txt` |
| `timeout 200 node --test tests/*.mjs`（仓库根） | 0 | `# tests 8 / # pass 8 / # fail 0` | `cmd-03-node.txt` |
| `timeout 200 git diff --check`（仓库根） | 0 | 仅 4 条既有 `LF will be replaced by CRLF` 信息（README/REFACTOR_NOTES/docs 两个文档），无空白错误 | `cmd-04-git-diff-check.txt` |
| `timeout 200 uv run ruff check --no-fix tests/test_py06_query_monitor_usage.py docs/reports/PY-06-2026-09-24/py06_probe.py`（本批新增文件补查） | 0 | `All checks passed!` | `cmd-09-new-file-lint.txt` |
| `uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py routes` | 0 | 12/12 命中、顺序一致、52 条显式路由无重复 | `cmd-05-py06-routes.txt` |
| `uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py ownership` | 0 | 同一性 9 项、反空转 5 项、三域分离 6 项全部 OK | `cmd-06-py06-ownership.txt` |
| `uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py flushes` | 0 | 调用点清单（含行号）+ 100 账号 1 次原子写 + 取消边界 4 项 OK | `cmd-07-py06-flushes.txt` |
| `uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py compat` | 0 | 61 个兼容名可解析；三模块无反向 import；关键名归属正确 | `cmd-08-py06-compat.txt` |
| `timeout 600 uv run python -u -X utf8 -m pytest tests/test_py06_query_monitor_usage.py -v` | 0 | `23 passed in 37.01s`（PY06-A—F 与两组对账逐条列出） | `cmd-10-py06-scenarios.txt` |

用例计数说明（避免与 PY-05 的 483 直接相减）：本批开始时捕获的基线是 **483 passed**（PY-05 交付口径，本批未改动的用例集合），本批新增 `tests/test_py06_query_monitor_usage.py` **23 例**，故最终 506 = 483 + 23；本批自身的稳定口径是「新文件 23 例全绿，其余文件零回归」。

复用既有证据起点（规格 §11 指定）：`tests/test_usage.py`（key 前缀、迁移 7 例、轮换重试/中止/锁争用、mihomo 控制器解析、`ExitRotator` 去重与恢复、`_sign_in_one` fatal 判定）、`tests/test_backend_service_usage.py`（`used0` 不可覆盖、90 天保留、损坏文件留档、批量记账只落盘一次）、`tests/test_usage_flush_boundaries.py`（sync/余额批次/fast 轮换/慢速检查点/取消/退出的最终提交点、100 账号 1 次写）、`tests/test_newapi_sites.py`（禁用过滤、健康落盘与共享缓存、实时进度、错误分类）、`tests/test_backend_http_contract.py`（`monitor/status` 与 `check-auth` 无 `success` 外层）、`tests/test_integration_lifecycle.py`（真实后台入口在退出前收束并提交最后记账，含 monitor 一类）、`tests/test_py03_upstream_resources.py`（轮换的正常/异常/取消恢复与「未完成请求不当作已结束」）。这些用例在本批**未改动**且全部通过。

## 正确性与实际限制

- **是否修改路由、数据格式、凭据用途或运行副作用**：路由的 `(method, path, handler 名)`、注册顺序与总数（52 条）**未变**（`cmd-05-py06-routes.txt`）；JSON 文件名与内容契约未变（`daily_usage.json`、`newapi_health.json`、`newapi_sites.json`、账号/状态/设置文件路径与字段未动）；凭据用途未变（查询只用配置里的 PAT/Cookie/账密，未新增请求头或凭据类型）；运行副作用未新增（未新增后台活动、未改快照触发条件、未改轮换节奏/阈值、未改保留天数）。**唯一一处实现层面的顺带调整**：入口里被迁走的四个 import（`json`、`smtplib`、`email.mime.text.MIMEText`、`datetime.timedelta`）已移除，同时把 `datetime` / `time` / `asyncio` 三个模块级名字显式登记进 `__compat_exports__`——因为既有用例按 `bs.datetime`（假时钟）、`bs.time.time`、`bs.asyncio.sleep` 打桩，删除这些名字会让测试的 `monkeypatch.setattr`（默认 `raising=True`）直接报错。这不是行为变化，是兼容面登记。
- **是否有真实联网验证**：**没有**。全部上游调用、代理切换与 SMTP 都是替身，且 conftest 的 curl_cffi/socket/DNS 守卫全程生效（`py06_env` 里 `_mihomo_call` / `_mihomo_controller` 的默认替身会直接断言失败，防止用例误触真实本机代理）。因此本报告的结论限定为「离线行为一致」，**不构成**对真实 anyrouter/PAT/通用站点余额查询结果、真实 WAF 出口轮换、真实代理节点切换或真实邮件投递的验证。
- **未通过、部分通过和未执行项及原因**：无「未通过」、无「部分通过」、无「未执行」（PY06-A—F 六个场景全部执行并有证据）。但有三个**边界说明**，它们描述的是既有语义而不是本批缺口：
  1. **取消时不承诺部分落盘**：`login_accounts_balances` 的记账在整批结果之后同步完成，可打断点只有查询期；取消/抛错时没有「已确认」条目，因此只保证「取消传播 + 锁释放 + 不写半份文件」。已成功条目仍落盘的保证适用于**批次结束（含提前中止）**这一边界（`test_PY06D_批次提前中止时已成功项仍然保存`）。
  2. **停止不撤销、也不等待在途发送**：`monitor_stop` 只置运行标记并取消调度协程；已提交到默认线程池的同步 SMTP 发送按「自行结束」规则处理（上界是 `smtplib` 的 `timeout=30`），本批不新增等待逻辑，也不宣称取消会撤销邮件。停止后不再调度新的发送（已在用例中实测）。
  3. **PY06-D 的两条边界用例直调入口函数**（`bs.login_accounts_balances()`）以精确控制取消/异常时点，因为这两条路径无法从 HTTP 层在「查询在途」这一刻注入；12 条路由的 HTTP 可达性由两组路由对账用例覆盖（`test_PY06_十二条路由的请求分发到已迁移实现` 等）。
- **已发现但本批不处理的问题**（都不改变本批结论，登记以备后续）：
  1. **监控日志的既有显示口径**：某账号本轮仍低于阈值但此前已告警过时，`low_balance` 为空，因此打印「所有账号余额正常」。这与迁移前完全一致，属显示口径问题而非本批引入；本批按真实契约断言（2 条），未改行为。
  2. **被取消的监控协程不再写「监控已停止」日志**：`monitor_stop` 先 `cancel()`，收尾日志走不到。与迁移前一致，已在用例中显式断言并登记。
  3. **`_UPSTREAM_POOL` 仍是实例快照**（recon §9-10）：`shutdown_upstream_pool()` 之后入口变量会指向已关闭的旧池。本批只把它按名现读，**不宣称**任何资源已关闭；线程池与 Session 的收尾证据归 PY-07。
  4. **`take_daily_snapshot` 对任何异常都不做逐账号兜底**：整批 `gather` 抛错时不会写出半份用量（用量只在末尾一次合并写），但**已写的健康记录会留在盘上**。这是「两个域不是一个事务」的直接后果，已在上面显式说明，不在本批修。
  5. **`MonitorStartRequest.interval_hours=0` 会让监控循环空转**（`int(0)` 步不进睡眠）。既有行为，本批不新增校验；用例取最小可推进值（1 秒）而不是 0。
- **需要用户决定的具体差异及建议**：
  1. 监控的**账号范围**是否要在后续阶段扩展为「所有账号类型」（当前只覆盖启动请求里传入的旧桶 cookie 账号）。这会新增上游请求与告警语义，属产品范围变更，**建议单独立项**。
  2. 是否要把「停用对象」口径从站点账号扩展到旧专用账号（`disabled` 字段）。本批明确**不扩展**（PY06-A 有反向断言），如需统一停用语义应作为独立功能设计（涉及数据迁移与前端）。
  3. 12 条路由的 handler 是否在 PY-07 继续收敛（当前是入口薄转发 + 注册表原样保留）。**建议连同 PY-07 的范围一并决定**。

## 回退与阶段结论

- 本批回退方法、前置版本以及数据可读性：本批**没有任何 Git 提交**，回退即「丢弃工作树改动」：删掉未跟踪的 `backend/query.py`、`backend/monitor.py`、`backend/usage_schedule.py`、`tests/test_py06_query_monitor_usage.py`、`docs/reports/PY-06-2026-09-24/`，把 `balance_server.py` 还原到 PY-05 交付的状态（HEAD `29226ab6d5c825f36fcccb580891850797a4fb3a` 上的工作树版本，sha256 `706fa8d5eea25b25e3d8cac1366f648525839247c6310c99fb631f9807cf7542`），并撤销组装块里的三个 `install(...)` 调用（入口本来就在该版本里完整实现这 12 条路由）。前置版本为 PY-05 报告记录的 `balance_server.py` 哈希。数据可读性：本批未改任何 JSON 文件名或字段、未做数据迁移、未写真实数据目录（全部用例与探针都指向 `NEWAPI_DATA_DIR` 临时目录），因此回退不需要数据修复；已有的 `daily_usage.json` / `newapi_health.json` 在改造前后都能被读写（迁移的 key 规则与保留规则都逐字保留）。
- 结论（通过 / 未通过 / 部分通过 / 未执行）：**通过**。PY06-A—F 六个场景全部执行并通过；12 条路由的注册集合、顺序、总数与 handler 归属逐条对账通过；三域状态持有方、`used0` 基线、90 天裁剪、批量写语义、告警去重/恢复、快照触发条件均有磁盘级证据；全量 506 例（含本批 23 例）零失败、零挂起，ruff 干净，node 8/8，`git diff --check` 干净。
- 该结论是否满足下一阶段前置：PY-07 的硬前置是「PY-01—PY-06 完成」，其中 PY-06 需交付「12 条路由与三个域的归属清楚、状态持有方与 flush 调用表齐备、三个持久化/运行域不被当成同一事务」。当前已满足该描述（本报告与 `cmd-06/07-py06-*` 为证）。**是否开启 PY-07 由编排方按门槛判断，本报告不自动宣称已获授权。**
- 路线图已更新的条目与报告链接：本报告**不更新**路线图（由编排方统一回写）。报告位置：`docs/reports/PY-06-2026-09-24/report.md`；证据：同目录 `env.txt`、`versions.txt`、`hashes.txt`、`cmd-01..10-*.txt`、`py06_probe.py`。
- 用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围：本批授权范围为 PY-06，**已完成**。不据此启动 PY-07，不据此改动前端、Go/SQLite、Playwright，也不据此扩展监控账号范围或统一停用语义（见「需要用户决定的具体差异」）。
