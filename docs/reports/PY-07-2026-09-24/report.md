# PY-07 阶段验收报告：剩余路由、完整启动与关闭、薄入口

报告日期：2026-09-24。对应[验收规格 §12 PY-07](../acceptance/python-refactor.md)与 PY07-A—G。本报告只覆盖 PY-07（`GET /api/system/proxy-info`、页面两条 `GET /` 与 `GET /{full_path:path}`、完整启动/关闭与资源收尾、薄入口审阅），不含 PY-08 的最终验收。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-07 剩余路由、完整启动与关闭、薄入口与**资源释放**。核心目标：
  1. 把最后 3 条路由（系统 1 + 页面 2）的实现从入口收敛到明确模块（`backend/system.py`、`backend/static_site.py`）；
  2. 把退出时的资源收尾做成**可证明的关闭顺序**（这是本批的独立正确性修复，见「独立修复」一节）；
  3. 把入口残留的业务实现（旧桶单账号余额/签到协议、账号与站点 CRUD、每日签到调度、启动补签、session 身份判断、禁用口径）继续收敛到各自域，使「薄入口」可被机械核对。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-07。允许：静态/系统路由、组装收尾、兼容转发与资源释放。**不做**：新增部署模式、支持多 worker 共享 JSON、以关进程掩盖未清理资源、Go/SQLite/Playwright、前端改版。
- 前置验收报告及结论：
  - [PY-00](../PY-00-2026-09-24/report.md)：`部分通过`（PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞记部分通过）。
  - [PY-01](../PY-01-2026-09-24/report.md)：`通过`（`backend/app.py::create_app` + `AppDeps` + `TaskRegistry` + 「按组合层模块名现读」范式）。
  - [PY-02](../PY-02-2026-09-24/report.md)：`通过`（账号/站点仓储与 `active_newapi_accounts` 口径）。
  - [PY-03](../PY-03-2026-09-24/report.md)：`通过`（`backend/upstream.py` 的 hook 归属；该报告明确把 `_UPSTREAM_POOL` 快照与资源关闭留给 PY-07）。
  - [PY-04](../PY-04-2026-09-24/report.md)：`通过`（密钥服务与缓存身份修复）。
  - [PY-05](../PY-05-2026-09-24/report.md)：`通过`（19 条签到路由；该报告明确登记「2 条旧桶路由的编排仍写在入口，可在 PY-07 连同其余残留路由一起处理」）。
  - [PY-06](../PY-06-2026-09-24/report.md)：`通过`（12 条查询/监控/用量路由；该报告明确 `_UPSTREAM_POOL` 仍是实例快照、资源收尾归 PY-07）。
- 开始与最终代码提交/未提交改动标识：HEAD `29226ab6d5c825f36fcccb580891850797a4fb3a`（PY-00 静态起点；**本重构全部改动仍未提交**；本批未提交、未推送、未改动 `.git/config`）。本批修改/新增：`balance_server.py`（改）、`backend/infra/http.py`（改）、`backend/infra/pool.py`（改）、`backend/app.py`（改）、`backend/upstream.py`（改）、`backend/checkin.py`（改）、`backend/providers/anyrouter.py`（改）、`backend/repositories/sites.py`（改）、`backend/static_site.py`（新增）、`backend/system.py`（新增）、`backend/services/accounts.py`（新增）、`tests/test_py07_routes_static.py`、`tests/test_py07_lifecycle_resources.py`、`tests/test_py07_thin_entry_system.py`（新增）、`docs/reports/PY-07-2026-09-24/`（本报告与证据）。**未碰**：`frontend/`（含 `frontend/dist`）、`tests/conftest.py`、`backend/query.py`、`backend/monitor.py`、`backend/usage_schedule.py`、`backend/services/usage.py`、`backend/services/health.py`、`backend/services/keys.py`、`.git/config`、真实数据目录。
- 当前源码副本的变更文件摘要或哈希：见本目录 `hashes.txt`（在全部验证命令之后重算）。关键值：
  - `balance_server.py` sha256 `9ead2c7c3fc55b36c6f5069ffe6c6e3dd393963dcd7a9a68623c31ad7755acb4`，**1852 行**（PY-07 开始时 2128 行、PY-00 静态起点 4253 行；本批净减 276 行，全部是搬到既有域模块或新模块的实现）。
  - `backend/static_site.py` sha256 `970024fbc87dd03943498295d6b8f0f2bc637d64cb786c9e15a23402f2787d34`，75 行（新增：页面两条路由的实现）。
  - `backend/system.py` sha256 `bc00517ff4cb386bd7cf39cf842a2908ef22400066efaf52b49b27bd772bc623`，104 行（新增：代理诊断路由实现）。
  - `backend/services/accounts.py` sha256 `610a77a6f60d6027ea2f6b8854d098bc14a7f23b5744238c532d27962a1f5e39`，132 行（新增：11 条账号/站点路由的出参编排）。
  - `backend/infra/http.py` sha256 `bdd08d9768e5a9d6666569bf390812bcf5363e6630041e1a63acba780cd1cf5e`，134 行（跨线程 Session 注册表 + `close_all_sessions()`）。
  - `backend/upstream.py` sha256 `283acbdabb4c28bdc0ac89ebee34f300eac3803d5a0a3d8c900410e3dd5ef8dc`，277 行（`release_resources()` 关闭顺序编排）。
  - 三个新测试文件合计 1516 行、**16 个用例**（PY07-A..G）。
- 执行日期、系统、Python/Node/包管理器与依赖版本：2026-09-24（+08:00）；win32 10.0.26200 x64，Git Bash（MINGW64_NT-10.0-26200）；Python 3.12.11、uv 0.11.30、pytest 9.0.2、ruff 0.14.14、Node v22.22.3；fastapi 0.128.0、starlette 0.50.0、pydantic 2.12.5、httpx 0.28.1、curl_cffi 0.15.0（见 `env.txt`）。
- 实际工作目录、验证副本、临时数据目录、测试端口：工作目录 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`（即唯一验证副本，未另做源码拷贝）；导入前设置虚构 `AUTH_USERNAME=py07-fake-user` / `AUTH_PASSWORD=py07-fake-pass` 与绝对临时 `NEWAPI_DATA_DIR`（pytest `tmp_path` / `mktemp` 目录）。**未占用任何端口**：全部 HTTP 用例走进程内 ASGI 传输（`httpx.ASGITransport`），PY07-C 的两条入口路径在子进程里**拦截 `uvicorn.run`**；未启动主服务、未触碰 8003（该端口属于用户自己的进程）。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| 前端入口选择（构建产物 → 旧模板 → 缺失） | `backend/static_site.py::frontend_index` | `GET /`（经入口薄 handler） | 否（每次调用重新判断，不缓存） | `test_PY07B_catch_all注册在最后且静态根来自注入路径`、`cmd-06-py07-entry.txt` |
| `GET /` 响应（入口内容或 503 提示页） | `backend/static_site.py::index_response` | `GET /` | 否（503 文案与状态码逐字保留） | `test_PY07B_旧模板回退与资源全缺失的503基线` |
| `GET /{full_path:path}`：静态文件 → SPA 回退 → JSON 404 / 503 | `backend/static_site.py::catch_all_response` | `GET /{full_path:path}` | 否（越界边界不放宽） | `test_PY07B_有构建产物时静态文件SPA回退与边界` |
| 代理诊断（只读展示、可选 TCP 探测、凭据打码） | `backend/system.py::proxy_info` / `mask_proxy_url` / `probe_tcp` | `GET /api/system/proxy-info` | 否（默认不发探测、字段逐字一致） | `test_PY07G_*`、`cmd-09-py07-proxy.txt` |
| 旧桶单账号余额/签到协议（auth 头构造、拦截判断、重试退避） | `backend/providers/anyrouter.py::query_balance(_with_token)` / `sign_in(_with_token)` / `_*_impl` / `api_url`（依赖经 `AccountCallDeps` 注入） | 内部（`/api/query`、`/api/token/query`、两条旧桶签到、快照） | 否（替换点仍生效，重试节奏逐字保留） | `cmd-06-py07-entry.txt`、既有 `tests/test_usage.py`、`tests/test_py03_upstream_resources.py` |
| 账号/站点 11 条路由的出参编排（校验、写盘、探测、错误体） | `backend/services/accounts.py`（9 个函数）+ `backend/repositories/sites.py::active_accounts` | `GET/POST /api/token/accounts`、`GET/POST /api/login-accounts/accounts`、`GET/POST /api/sites`、`POST /api/sites/probe`、`GET/POST /api/site/{site_id}/accounts` | 否（业务失败仍是 200 + `{'success': False}`） | `test_PY07A_五十二条路由的真实HTTP分发到已迁移实现`、既有 `tests/test_py02_repositories.py`、`tests/test_newapi_sites.py` |
| 每日 0 点自动签到调度器 | `backend/checkin.py::daily_checkin_scheduler` | 生命周期 + `_spawn` | 否（开关、顺序、注册次数逐字保留） | `test_PY07D_完整组装启动挂起实际任务关闭再启动`、既有 `tests/test_py05_checkin_orchestration.py` |
| 启动补签判定（三套状态各自的条件） | `backend/checkin.py::startup_checkin_tasks` | 生命周期进入时 | 否（条件逐字保留） | 同上、既有 `tests/test_py06_query_monitor_usage.py::test_PY06F_*` |
| 旧桶两条签到路由的编排 | `backend/checkin.py::checkin` / `checkin_with_token`（入口改为薄转发） | `POST /api/checkin`、`POST /api/token/checkin` | 否（`bs.sign_in` 等替换点仍生效） | `test_PY07A_五十二条路由的真实HTTP分发到已迁移实现`、既有 `tests/test_py05_checkin_orchestration.py` |
| session 身份本地判断（gob `\x02id`） | `backend/checkin.py::_session_is_authenticated`（入口薄包装） | 续期/`cookie-status` | 否 | 既有 `tests/test_anyrouter_block.py`（9 处断言） |
| 退出资源收尾（在途线程请求 → Session → 线程池） | `backend/upstream.py::release_resources` + `backend/infra/http.py::close_all_sessions` + `backend/infra/pool.py` | 生命周期退出（工厂 finally） | **是（本批独立正确性修复，见下）** | `test_PY07D_*`、`test_PY07E_*`、`cmd-08-py07-resources.txt` |

### 独立修复：退出时的资源收尾（区别于代码搬迁）

规格 §12 明确「资源关闭不足属于本批明确覆盖的生命周期工作，但须以独立修复说明区别于代码搬迁」。本节把它单独登记；其余条目都是**同一实现的搬家**，本条是**行为修复**。

| 项 | 迁移前 | 迁移后 |
| --- | --- | --- |
| 上游线程池 | `pool.shutdown_upstream_pool()` **全仓零调用点**；32 个 `upstream` 工作线程留到进程结束 | 生命周期退出时调用；关闭顺序里的第 1 步 |
| Session 池 | `backend/infra/http.py` **没有** close-all；`reset_session_pool()` 只清**调用线程**的字典，且零调用点 | 新增跨线程注册表（每线程字典同时登记在模块级表里，**同一个 dict 对象**）与 `close_all_sessions()`，关闭采用它的所有 Session（含其它线程），并返回 `{'closed','skipped','threads','errors'}` 报告 |
| `_UPSTREAM_POOL` | 入口**实例快照**：`shutdown_upstream_pool()` 置空后入口变量仍指向已关闭的旧池（recon §9-10，PY07-D 失败点） | 入口不再存快照：`bs._UPSTREAM_POOL` 经模块 `__getattr__` **现读** `pool.upstream_pool()`；三处内部使用点改走 `_upstream_pool()`。关停后可重建可用池（`test_PY07D_关闭后重建的Session是新的可用对象` 与 `cmd-05-py07-routes.txt` 之外的所有权探针为证） |
| 关闭顺序 | 只有「取消 `_background_tasks` + `usage_service.flush()`」；协程取消对线程里的同步请求没有任何影响 | 工厂 `_lifespan` finally 固定三步（**顺序不可交换**）：① `TaskRegistry.close()` 收束受管任务；② 宿主 `shutdown` 钩子（最后一次用量落盘）；③ `upstream.release_resources()` 有界等待在途线程请求 → 关闭全部 Session → 关闭线程池 |
| 有界等待 | 无（没有等待，也没有上界） | `upstream.POOL_DRAIN_TIMEOUT = 35.0`（略大于单请求 30s 传输超时），轮询步长 0.02s；超时后**不再等待**并记录，强制 `shutdown(wait=False)`，规则写在代码与报告里 |
| 协程取消的语义 | 未显式区分 | 明确：取消等待者**不等于**线程请求结束；等待对象是线程池，不是协程状态（`test_PY07E_取消等待者在途线程请求仍按顺序回收` 用 `concurrent.futures.Future.running()` 直接证明） |

**没有采取的捷径**（规格明确禁止）：不以关进程掩盖未清理资源（`release_resources()` 返回报告而不退出进程）、不把取消语义放宽成「取消即完成」、不在 teardown 里把一切 kill 掉（`close_all_sessions()` 只关「已登记、拥有」的 Session，`shutdown(wait=True)` 让在途任务跑完）。

**兼容与风险**：`http.reset_session_pool()` 语义不变（仍只清调用线程，测试与就地复位用）；`pool.shutdown_upstream_pool(wait)` 只清空**当前这个**池的引用（超时分支晚到的清空不会丢掉新池）；`asyncio.wrap_future` 一类的「取消即 done」包装 future 与线程侧真实状态的区别已写进测试注释。

### 路由归属与 52 条对账（规格 §2）

| 批次 | 条数 | 说明 |
| --- | --- | --- |
| PY-01 | 3 | 鉴权三条（`backend.api.auth`，工厂 include） |
| PY-02 | 11 | 配置与账号 8 + 站点配置 3 |
| PY-03 | 1 | `GET /api/waf/warmup`（PY-03 已迁到 `backend.upstream.waf_warmup`，**本批未改**） |
| PY-04 | 3 | 密钥三条 |
| PY-05 | 19 | 签到相关 19 条 |
| PY-06 | 12 | 查询 5 + 健康读取 1 + 监控 3 + 用量 3 |
| **PY-07** | **3** | **`GET /api/system/proxy-info` + `GET /` + `GET /{full_path:path}`** |
| 合计 | **52** | API 50 + 页面 2 |

- **本批实际归属的 3 条路由**与规格 §2 一致；`GET /api/waf/warmup` 归 **PY-03**（该行在 §2 的「WAF / PY-03」分组，`per_py_counts` 亦为 PY-03:1），**PY-07 不重复计数**。
- 三处一致对账：规格 §2 表（3+11+1+3+19+12+3=52）、PY-00 `routes-baseline.json` 的 `per_py_counts`、以及本批 `cmd-05-py07-routes.txt` 实测注册集合（52 条、无重复、handler 名逐条一致、catch-all 在最后）。**未发现算术不符**；任务书把 `/api/waf/warmup` 列为「PY-07 的 3 条之一」与规格 §2 的归属不同，按规格 §2 与 PY-00 基线以 PY-03 计，本条作为归属澄清登记，不通过调整条数凑数。
- 从 `_ROUTE_TABLE` 的注册顺序看，`GET /api/system/proxy-info` 在用量三条之后、catch-all 之前；页面两条分别在注册序**第 5 位**（`/`，在鉴权三条与 `/api/waf/warmup` 之后）与**末位**（catch-all）——与基线完全一致（`cmd-05-py07-routes.txt` 第 5 行、第 51–52 行）。

### 状态与资源归属表（规格 §3 的更新）

| 对象 | 权威持有方（唯一） | 创建 | 共享 / 读取方式 | 关闭责任 | 本批是否改动 |
| --- | --- | --- | --- | --- | --- |
| 配置与数据路径 | `backend/config.py`（导入时求值，`.env` 先于常量） | 模块顶层 | 入口/各模块按需引用；conftest 按名字重定向 | 无（进程级不可变） | 否 |
| 本管理器登录状态 | **组合层**（入口 `active_tokens`，与 `app.state.active_tokens` 同一 dict） | 导入时 `{}` | `backend.api.auth` 的路由与中间件读 `app.state`；`credential_source` 每次现读入口 `AUTH_*` | 无（进程内内存） | 否（本批只做同一性核对） |
| 仓储与账号引用 | `backend/repositories/{accounts,sites,settings,ref}.py` | 仓储模块 | 入口薄包装按名现读并传路径；`active_accounts` 新增在此 | 无 | **是（`active_accounts` 迁入）** |
| WAF / Turnstile 缓存 | `backend/upstream.py::waf_cache`（= provider 的同一 dict） | provider 模块级 | 入口 `waf_cache` 是同一对象别名；provider 经 `set_status_cache` 指向它 | 无（进程内缓存，TTL 过期即失效） | 否（同一性核对） |
| 上游会话（登录结果） | `backend/services/keys.py::_agentrouter_key_sessions` | 服务模块级 | 入口别名同一对象；落盘 `agentrouter_sessions.json` | 不关闭（数据，不是连接） | 否 |
| 密钥快照与明文缓存 | `backend/services/keys.py::keys_cache.items` / `key_value_cache` | 服务模块级 | 入口 `_keys_list_cache` / `_key_value_cache` 是**同一对象**（PY-04 的就地更新修复） | 无（缓存） | 否（同一性核对） |
| 签到状态与任务句柄 | 三套状态字典**归组合层**（入口 `checkin_state` / `anyrouter_checkin_state` / `newapi_checkin_states`），句柄写在各字典 `task` 键 | 导入时构造 | `backend/checkin.py` 全部经 `_name(...)` 现读；落盘剔除 `task` | 任务句柄由 `TaskRegistry.close()` 取消并等待 | **是（访问器与编排迁入；对象位置不变）** |
| 用量与健康 | `backend/services/usage.py`（内存 + `daily_usage.json`）/ `backend/services/health.py`（`newapi_health.json`） | 服务模块级 | 入口薄包装；别名同一对象 | 用量：退出前最后一次 `flush()`（宿主钩子）；健康：每次记录整写 | 否 |
| **HTTP、线程池与出口** | **Session：`backend/infra/http.py`（唯一所有者）**；**线程池：`backend/infra/pool.py` 惰性单例（唯一实例，provider/服务/入口共用）**；**出口代数：`backend/infra/http.py`** | Session 在**取用线程**内创建并就地登记进跨线程注册表；池在首次取用时创建 | 入口 `_get_cffi_session` / `_UPSTREAM_POOL`（活代理）→ provider/服务按名现读；`backend/query.py` 按名现读 `_UPSTREAM_POOL` | **`backend/upstream.release_resources()` 是唯一编排者**：① 有界等待在途线程请求并关池（`POOL_DRAIN_TIMEOUT=35s`）② 关闭全部 Session ③（顺序不可交换）；工厂在生命周期退出时调用 | **是（本批全部新增/修复）** |
| 出口轮换锁 `_balances_query_lock` / 探测缓存 `_waf_pass_cache` | 组合层（入口模块级） | 导入时构造 | `backend/query.py`、`backend/checkin.py`、`backend/services/keys.py` 按名现读同一对象 | 无（进程内运行态） | 否 |

### 保留的兼容转发和原因

- **入口 158 个薄转发**（函数体只有一条转发语句）：完整清单、逐条调用者（既有测试文件 + 下层模块）、实现目标与**逐条保留理由**见 `cmd-10-py07-compat.txt`（表格 158 行 + 每行一列理由）。归并说明：
  1. **鉴权 3 条**是 `backend.api.auth` 的**同一个函数对象**（工厂 include 的路由对象），入口保留同名仅为旧调用方按名引用；
  2. **provider/键服务的纯函数与类型**（`KeyCtx`、`_parse_token_items`、`_token_row`、`reveal_key_values` 等）是同一对象别名；
  3. 其余是 `return <域模块>.<实现>(...)` 的转发。**每行的保留理由按证据分类**（同一行可命中多类，分类计数见 `cmd-10-py07-compat.txt` 末尾）：
     - `测试替换点`（121 行）：既有测试按 `bs.<name>` 引用并 monkeypatch；
     - `下层现读点`（63 行）：下层模块用字符串名现读该访问器（`_name('...')` 范式）；
     - `入口内部按名调用`（84 行）：入口内其它代码（含别的薄转发）仍按此名解析，当次调用经入口名字；
     - `历史公开名`（21 行）：本批无任何调用者，保留为旧调用方/脚本可能按名引用的公开名。
     共同前提：实现一律按「组合层模块名现读」取用这些名字——删除任一名字前必须先确认其调用者清单为空，否则会让替换点失效，变成「测试改了名字、真实依赖没变」的假绿。
- **状态对象仍建在组合层**（`active_tokens`、三套签到状态、`monitor_state`、`checkin_settings`、`_waf_pass_cache`、`_balances_query_lock`、`_background_tasks`、`_ROUTE_TABLE`）：规格 §3 的「只有一个权威持有方」成立——入口是**组合层**，各域一律按名现读同一对象，没有第二份副本（`cmd-06-py07-entry.txt` §3/§4 用 AST 清单 + 10 组同一性断言核对）。
- **provider 钩子不再持有入口对象**：三个 `_session_getter` 与 `_request_sender` 指向 `backend.upstream` 的策略函数，`status_cache` 指向共享 `waf_cache`；唯一保留的入口引用是各域模块的 `_owner`（**模块引用**，用于按名现读兼容访问器，不是业务对象）与 `backend/services/keys.py` 每次调用重建的依赖闭包（闭包体是模块全局名字查找，不做值快照——反空转探针见 `cmd-07-py07-deps.txt` §3/§4）。
- **本批未迁移的事项（明确保留）**：`_ROUTE_TABLE` 与 `_register_routes`（组合层的注册动作，不是业务实现）；`_startup_event_impl`（启动顺序编排，14 条语句，全部是「调用 + 打印」）；`save_agentrouter_sessions`（落盘经 `json_store.atomic_write_json` 单行转发，避免与服务回调解成递归）；`_site_or_error`（组合层的站点定位包装，3 行）；`_key_session_io` / `_sync_key_deps` / `_install_entry_hooks` / `_mihomo_*`（依赖注入与替换点接线）。这些在报告中逐条列出，不宣称「入口已无任何代码」。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY07-A（52 条基线路由逐条同方法/同路径/同行为） | 遍历最终 app 的 `APIRoute`，与 PY-00 `routes-baseline.json` 的 52 条 `(method, path, handler)` 逐条比对；再把各域实现换成探针，经**真实 HTTP** 打全部 52 条 | 注册集合：52 条（API 50 + 页面 2）、顺序与 handler 名**逐条一致**、重复 0、catch-all 是最后一条；探针计划 52 条全部命中且响应体恰为对应实现的返回值（`{'probe': <实现名>}`）；方法语义：`GET /api/sites/probe` → 404 `{'success': False, 'error': '未知接口: /api/sites/probe'}`（catch-all 的 JSON 404），`POST /api/sites/health` → 405；**无重复鉴权路由**：三条鉴权路径各恰好注册一次，`endpoint` 就是 `backend.api.auth` 的函数对象，`backend.api.auth` 只提供这 3 条 | 通过 | `test_PY07A_五十二条基线路由的注册集合方法与handler`、`test_PY07A_五十二条路由的真实HTTP分发到已迁移实现`、`cmd-05-py07-routes.txt`、`cmd-12-py07-scenarios.txt` |
| PY07-A（旧 handler 不再偷偷持有业务） | 同上（探针法）：若某条路由仍挂着入口内联实现或另一份拷贝，响应不会是探针值 | 52/52 的响应体来自已迁移实现；`/api/checkin`、`/api/token/checkin` 经 `backend.checkin.run_batch_checkin`（探针记录调用序列为 `['run_batch_checkin']`）；`POST /api/sites` 等站点/账号路由经 `backend.services.accounts`；`/` 与 catch-all 经 `backend.static_site`；`/api/system/proxy-info` 经 `backend.system` | 通过 | 同上 |
| PY07-B（有/无前端构建产物、深层 SPA、旧模板回退、资源缺失、越界） | 三种静态根组合下经真实 HTTP 请求 `/`、`/assets/app.js`、`/dashboard/settings/1`、`/accounts/agentrouter/0`、`/api/nope/nope`、`/api`、`/assets/missing.js`，并对 `../secret.txt`、`../../secret.txt`、`/%2e%2e/secret.txt` 做越界尝试 | ① 有 dist：`/`→`<html>DIST-INDEX</html>`（200）；`/assets/app.js`→`console.log("dist")`；`/dashboard/settings/1`→DIST-INDEX；`/api/nope/nope`→404 `{'success': False,'error':'未知接口: /api/nope/nope'}`；`/api`→404 `未知接口: /api`；`/assets/missing.js`→DIST-INDEX（回退不是 404）。② 只有旧模板：`/`、`/dashboard`、`/assets/app.js` 都返回 `<html>LEGACY-INDEX</html>`；`/api/nope` 仍 JSON 404。③ 两者都缺：`/`→**503** + 「前端资源缺失」提示页，`/dashboard`→**503** `{'success': False,'error':'前端资源缺失'}`，`/api/nope` 仍 JSON 404。④ 越界：`../secret.txt` 与 `/%2e%2e/secret.txt` 都**没有**返回 dist 之外的 `TOP-SECRET`（`is_relative_to` 边界不放宽）。⑤ catch-all **最后注册**，已注册的 `/api/sites` 不会被吃掉（200 + `sites`） | 通过 | `test_PY07B_有构建产物时静态文件SPA回退与边界`、`test_PY07B_旧模板回退与资源全缺失的503基线`、`test_PY07B_catch_all注册在最后且静态根来自注入路径` |
| PY07-C（两条入口选择） | 子进程里分别执行 `runpy.run_path('balance_server.py', run_name='__main__')` 与 uvicorn 的真实装载器 `uvicorn.importer.import_from_string('balance_server:app')`，**`uvicorn.run` 被替换成记录器**（不监听端口）；进程环境给虚构认证 + 临时 `NEWAPI_DATA_DIR` | 两条路径：`uvicorn.run(app, host='127.0.0.1', port=8003)` 各被调用**恰好 1 次**（记录器只记录，**未真正占用 8003**）、`run_target_is_module_app=True`、`lifespan=True`、路由数 52 且 `(method, path, handler)` 序列**完全相同**、`auth_routes=['/api/check-auth','/api/login','/api/logout']`、`app.state.data_dir == 注入的临时目录`（进程环境优先，未落到仓库根）；`registry_owner`：导入路径为 `balance_server`，`__main__` 路径为运行命名空间且 `_background_tasks` 已绑定 | 通过 | `test_PY07C_两条入口路径装载同一组装流程且不占用端口`、`cmd-13-py07-entry-paths.txt` |
| PY07-D（完整组装启动 → 挂起实际入口任务 → 关闭 → 再启动一次） | 真实 `bs._lifespan(bs.app)`（真跑 `startup_event`）；把 `run_login_checkin` 换成「进入即挂起、收尾记一笔用量」的实际任务体，由**启动补签**路径登记；两轮进出；`_spawn` 包一层记录登记序列；`usage_service.flush` 与 `pool.shutdown_upstream_pool` 记录顺序 | 第一轮登记序列：`['daily_checkin_scheduler', 'daily_snapshot_scheduler', 'worker']`（每类**各 1 次**；今日已有快照故无 `take_daily_snapshot`）；退出后任务 `done()=True`、`_background_tasks` 清空 0、顺序为 `task-cleaned` → `flush` → `pool-shutdown(wait=True)`；磁盘 `daily_usage.json` 含 `{今天: {'offline:py07d': {'used': 3.0, 'quota': 9.0, ...}}}`（被收束任务在 finally 里记的账**落盘**）；第二轮同样收束、同样置空；**关停后可重建**：新池 `run_in_executor(...)` 返回 `pool-ok`，旧池 `submit` 抛 `RuntimeError`（cannot schedule new futures after shutdown） | 通过 | `test_PY07D_完整组装启动挂起实际任务关闭再启动`、`test_PY07D_关闭后重建的Session是新的可用对象` |
| PY07-E（取消等待者 ≠ 线程请求结束；资源按顺序回收） | 在线程池里 `submit` 3 个受控「同步请求」：各自在线程上取 Session 后阻塞在 `threading.Event`；等待者用 `asyncio.wrap_future` 包装后 `cancel()`；随后跑真实收尾 `upstream.release_resources()` | 取消后：`Future.running()=True`、`done()=False`（**三个线程请求仍在跑**）、跨线程注册表里仍有 3 个 Session；收尾进行 0.2s 时：`teardown.done()=False`、已关 Session = 0、线程池未关（`pool-shutdown-enter(wait=True)` 已出现、无 `exit`）；放行后报告 `{'pool': {'drained': True, 'timed_out': False, 'waited_seconds': 0.14, 'timeout': 10}, 'sessions': {'closed': 3, 'skipped': 0, 'threads': 3, 'errors': []}}`；事件顺序 `request-started-0..2 → pool-shutdown-enter(wait=True) → request-done-0..2 → pool-shutdown-exit(wait=True) → session-closed ×3`（**请求结束早于关池，关 Session 晚于关池**）；用后 `registered_session_count()=0`、三个 Session `closed=True` | 通过 | `test_PY07E_取消等待者在途线程请求仍按顺序回收`、`cmd-08-py07-resources.txt` |
| PY07-E（有界等待/超时规则明确） | `POOL_DRAIN_TIMEOUT` 调成 0.3s，一个请求一直不放行，跑 `release_resources()` | 报告 `{'drained': False, 'timed_out': True, 'waited_seconds': ≥0.3, 'timeout': 0.3}`；超时后不再等待：`pool-shutdown-enter(wait=False)` 与 `exit(wait=False)` 出现（`wait=True` 那次仍在另一线程里等）；已拥有的 1 个 Session 仍被回收（`sessions.closed=1`）；放行后卡住的请求结束、等待方也退出（无残留线程） | 通过 | `test_PY07E_有界等待超时不无限挂住退出` |
| PY07-F（静态依赖扫描 + 入口审阅） | ① AST 扫描 `backend/**/*.py` 的 import / `__import__` / `importlib` / `sys.modules` 反向引用；② 子进程只 import 下层模块；③ provider/服务钩子槽位与 lambda 检查；④ 入口 AST：循环、写盘、模块级容器、别名同一性；⑤ 兼容转发表（逐条给出调用者与保留理由） | ① 反向引用 **0 命中**；② `balance_server` **未被加载**（`reverse_loaded=False`，子进程退出码 0）；③ 4 个函数钩子指向 `backend.upstream`（`get_session` / `send_newapi_request`）、`status_cache` 是共享 `waf_cache`，**无 lambda**；④ 入口循环只有 1 处（`_register_routes` 的路由表遍历）、直接写盘调用 **0**（只余 `json_store.atomic_write_json` 单行转发）、模块级可变容器恰为 11 个组合层状态对象、10 组别名同一性全部 `True`、最大函数 `_startup_event_impl` 14 条语句；⑤ 兼容转发表 158 行，每行含调用者与**保留理由**（分类计数：测试替换点 121、下层现读点 63、入口内部按名调用 84、历史公开名 21，同一行可多类） | 通过 | `test_PY07F_*`（4 例）、`cmd-06-py07-entry.txt`、`cmd-07-py07-deps.txt`、`cmd-10-py07-compat.txt` |
| PY07-F（额外：provider 保存的函数/lambda 是否捕获入口业务对象） | 检查钩子槽位对象身份 + 反空转探针（重绑入口 `load_token_accounts` 后看服务侧依赖读到什么） | 钩子槽位全部 `is` `backend.upstream` 的对象、`__module__` 都不是 `balance_server`；重绑入口名字后服务依赖立即读到 `['SENTINEL-NOT-A-SNAPSHOT']`（**不是导入期快照**）。唯一保留的入口引用是 5 个 `_owner` **模块引用**（用于按名现读兼容访问器）与 `backend/services/keys.py` 每次调用重建的依赖闭包（闭包体为模块全局查名）——已如实登记，不宣称「运行时依赖已完全消除」 | 通过 | `test_PY07F_provider与服务保存的对象不是入口业务对象`、`cmd-07-py07-deps.txt` §3/§4 |
| PY07-G（默认读取 vs 显式探测，虚构代理凭据） | `bs._PROXY = 'http://fake-user:fake-pass@127.0.0.1:9/'`（虚构）、`HTTPS_PROXY`/`HTTP_PROXY` 清空或改指其它地址；先 `GET /api/system/proxy-info`，再 `GET /api/system/proxy-info?probe=true`；`bs.probe_tcp` 换成记录替身 | 默认读取：`probe` 替身调用 **0 次**、`reachable=None`、`url='http://***:***@127.0.0.1:9/'`、`source='default'`、`has_credentials=True`、`mihomo={'group':'','rotation_enabled':False,'config_path':...,'config_exists':False}`；显式探测：替身调用 **1 次**且参数 `('127.0.0.1', 9, 2.0)`、`reachable=True`；两次响应文本都不含 `fake-user`/`fake-pass`；字段集合与基线一致（`success` + `proxy{url,source,has_credentials,reachable}` + `mihomo{group,rotation_enabled,config_path,config_exists}`）；`HTTPS_PROXY` 只影响 `source` 标注、不改代理地址；无法解析的代理地址（`not-a-url`）不触发探测且 `reachable=None` | 通过 | `test_PY07G_默认读取不发探测请求且不泄露凭据`、`test_PY07G_显式探测只命中替身且字段兼容`、`cmd-09-py07-proxy.txt` |
| 52 条对账（批次归属与算术） | 规格 §2 表、PY-00 `routes-baseline.json` 的 `per_py_counts`、本批实测注册集合三者对照 | 3/11/1/3/19/12/3 = 52（API 50 + 页面 2）；PY-07 本批实为 3 条（系统 1 + 页面 2）；`/api/waf/warmup` 归 PY-03；**无不符项** | 通过 | `cmd-05-py07-routes.txt`、`docs/reports/PY-00-2026-09-24/routes-baseline.json` |

## 验证命令

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `timeout 600 uv run python -u -X utf8 -m pytest tests/ -q`（仓库根） | **0** | `522 passed in 69.41s`（本批前基线 506 passed；新增本批 16 例；零失败、零跳过、无挂起） | `cmd-01-pytest.txt`（基线见 `baseline-01-pytest.txt`：`506 passed in 66.12s`，退出码 0） |
| `timeout 200 uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | **0** | `All checks passed!` | `cmd-02-ruff.txt` |
| `timeout 200 node --test tests/*.mjs`（仓库根） | **0** | `# tests 8 / # pass 8 / # fail 0 / # skipped 0` | `cmd-03-node.txt` |
| `timeout 200 git diff --check`（仓库根） | **0** | 仅 4 条既有 `LF will be replaced by CRLF` 信息（README/REFACTOR_NOTES/docs 两个文档），无空白错误 | `cmd-04-git-diff-check.txt` |
| `uv run python -X utf8 docs/reports/PY-07-2026-09-24/py07_probe.py routes` | **0** | 52 条、无重复、catch-all 在最后、批次计数一致 | `cmd-05-py07-routes.txt` |
| `... py07_probe.py entry` | **0** | 入口：1 处循环（路由注册）、0 处直接写盘、11 个模块级容器与期望集合一致、10 组别名同一性全 True | `cmd-06-py07-entry.txt` |
| `... py07_probe.py deps` | **0** | 反向引用 0；子进程未加载入口；4 个钩子无 lambda；反空转探针通过 | `cmd-07-py07-deps.txt` |
| `... py07_probe.py resources` | **0** | 取消等待者后线程请求仍在跑；顺序 `请求结束 → 关池 → 关 Session`；关停后可重建；旧池拒绝新任务 | `cmd-08-py07-resources.txt` |
| `... py07_probe.py proxy` | **0** | 默认 0 次探测、显式 1 次只命中替身、无凭据泄露、字段兼容 | `cmd-09-py07-proxy.txt` |
| `... py07_probe.py compat` | **0** | 158 个入口薄转发，逐条列出实现目标、调用者与**保留理由**（分类计数见输出末尾） | `cmd-10-py07-compat.txt` |
| `timeout 200 uv run ruff check --no-fix tests/test_py07_*.py py07_probe.py`（本批新增文件补查） | **0** | `All checks passed!` | `cmd-11-new-file-lint.txt` |
| `timeout 400 uv run python -u -X utf8 -m pytest tests/test_py07_*.py -v` | **0** | `16 passed in 2.99s`（PY07-A..G 逐条列出） | `cmd-12-py07-scenarios.txt` |
| `uv run python -X utf8 docs/reports/PY-07-2026-09-24/py07_entry_paths.py` | **0** | 两条入口路径的子进程摘要（52 条路由序列一致、8003 被拦截记录） | `cmd-13-py07-entry-paths.txt` |

用例计数说明（避免与 PY-06 的 506 直接相减）：本批开始时捕获的基线是 **506 passed**（PY-00—PY-06 交付口径，本批未改动的用例集合，`baseline-01-pytest.txt`），本批新增三个 PY-07 测试文件 **16 例**，故最终 522 = 506 + 16；本批自身的稳定口径是「新文件 16 例全绿，其余文件零回归」。

**隔离事故（本批内发现并已处理，如实登记）**：`py07_entry_paths.py`（本报告的证据脚本）第一次运行时，**父进程**在设置虚构认证之前就 import 了 `balance_server`，触发了 PY-00 已记录的隔离漏洞分支——`auth_service.load_credentials()` 生成随机密码并**追加写入仓库根的 `.env`**。发现后立即 `rm -f .env` 并确认该文件不存在（`git check-ignore -v .env` 显示它被 `.gitignore` 忽略，`git status` 也从未显示它），随后在脚本开头补上「导入前注入 `AUTH_USERNAME/AUTH_PASSWORD`」的防护并重跑（`cmd-13-py07-entry-paths.txt` 无 `[AUTH]` 生成提示）。pytest 全量运行不受影响（`tests/conftest.py` 在收集期就注入虚构认证并重定向 `PROJECT_ROOT`）。这不是产品缺陷，是证据脚本的隔离疏漏；本批**未改产品代码**来掩盖它。

## 正确性与实际限制

- **是否修改路由、数据格式、凭据用途或运行副作用**：
  - 路由：`(method, path, handler 名)`、注册顺序、总数（52）**未变**（`cmd-05-py07-routes.txt`）。
  - 数据格式：JSON 文件名与字段契约未变；本批未做数据迁移、未写真实数据目录。
  - 凭据用途：未新增请求头或凭据类型；`/api/system/proxy-info` 的凭据仍只回布尔与打码地址。
  - **运行副作用有一处预期变化**（独立修复）：生命周期退出时现在会关闭上游线程池与全部 Session。对生产是「退出前真正回收资源」，对测试是「任何进入 lifespan 的用例退出时会关停进程级共享池」——这是有意的（池可重建）。
  - 兼容面新增一个可注入名：入口 `probe_tcp` 现在会被 `get_proxy_info` 按名现读后传入 `backend.system.proxy_info`（此前入口自己实现并直接调用）；无既有测试替换它，行为逐字不变。
- **是否有真实联网验证**：**没有**。全部上游调用、代理探测、mihomo 交互都是替身，conftest 的 curl_cffi/socket/DNS 守卫全程生效；PY07-C 用子进程拦截 `uvicorn.run`，未监听任何端口。因此结论限定为「离线行为一致」，**不构成**对真实 anyrouter/站点请求、真实代理连通性或真实前端构建产物的验证（`frontend/dist` 未读取、未改动，测试用临时静态根）。
- **未通过、部分通过和未执行项及原因**：无「未通过」、无「部分通过」、无「未执行」（PY07-A—G 七个场景全部执行并有证据）。四点边界说明（描述既有语义，不是本批缺口）：
  1. **PY07-C 不启动真实服务**：两条入口路径只验证「装载到同一个 app、同一组装流程、runner 调用形状一致」；端口 8003 属于用户进程，本批不占用、不探活。
  2. **超时分支的代价是显式声明的**：等满 `POOL_DRAIN_TIMEOUT` 后不再等待，此时关 Session 可能与仍在跑的那次请求竞争；上界取 35s（单请求传输超时 30s 之上），并且超时后 `shutdown(wait=False)` 的池仍会等自己的任务结束后释放线程（`test_PY07E_有界等待超时不无限挂住退出` 用放行后检查收尾）。
  3. **取消语义**：`TaskRegistry.close()` 只承诺「已登记的受管任务会结束」；请求协程内的 fast 全签（PY-05 覆盖）不在登记表里，退出时由它自己的 `finally` 收尾——本批不为它新增登记。
  4. **`asyncio` 包装 future 的取消**：`loop.run_in_executor` 返回的 asyncio future 被取消后会变成 `done`（并尝试取消底层 `Future`，对**已开始运行**的任务无效），因此 PY07-E 的「线程请求仍在跑」证据用 `concurrent.futures.Future.running()`，不用包装 future 的状态——这一点已写进测试注释，避免后来者误判。
- **已发现但本批不处理的问题**（登记以备后续）：
  1. **入口仍有 158 个兼容转发与 11 个组合层状态对象**：删除它们需要先替换全部既有测试的 monkeypatch 目标与 conftest 的重定向方式，属独立工作（建议随 M2 或测试重构处理），本批只给出清单与保留理由。
  2. **`/api/waf/warmup` 的批次归属**：规格 §2 与 PY-00 基线都记为 PY-03，任务书把它列进 PY-07 的三条；本报告按规格 §2 记录为 PY-03，请编排方在路线图口径上统一（不影响任何实现）。
  3. **`config` 与数据路径仍在导入时求值**：`backend/config.py` 的 `DATA_DIR` / `PROXY` 在模块顶层算好（PY-01 已把 `.env` 提前到常量之前）。真正「依赖创建前注入」的完整形态（工厂注入路径对象）未做，属后续阶段。
  4. **`_UPSTREAM_POOL` 现在是活代理（`__getattr__`）**：`hasattr(bs, '_UPSTREAM_POOL')` 会**创建**线程池（惰性）。这与迁移前的「导入即建池」相比更省资源，但任何把它当普通属性探测的调用方需要知道这一点；本批未发现此类调用方。
  5. **超时分支会留下一个一次性关闭线程**：`shutdown(wait=True)` 被抢占后仍在另一个线程里等待，直到该任务自然结束（受请求自身 30s 超时约束）。
- **需要用户决定的具体差异及建议**：
  1. 上面第 2 条（`/api/waf/warmup` 归属口径）请编排方确认后统一文档；
  2. 第 1 条（是否继续削减兼容转发 / 组合层状态对象，以及配套的测试改造）建议作为 M2 前置的独立议题；
  3. 退出时关闭进程级共享线程池对**单进程**部署是收益（不再留 32 个工作线程）；若将来要支持多 app 实例共进程（spec §12 明确「不支持多 worker 共享 JSON」），需要把它从「工厂无条件调用」改成「宿主显式声明」——本批不做。

## 回退与阶段结论

- **本批回退方法、前置版本以及数据可读性**：本批**没有任何 Git 提交**，回退即「丢弃本批工作树改动」：把 `balance_server.py`、`backend/infra/http.py`、`backend/infra/pool.py`、`backend/app.py`、`backend/upstream.py`、`backend/checkin.py`、`backend/providers/anyrouter.py`、`backend/repositories/sites.py` 还原到 PY-06 交付状态（`balance_server.py` sha256 `992e52d92160ef1a7cb894966ae60dce2862298787e41381ce0b3a178213ce85`，2128 行），删除本批新增的 `backend/static_site.py`、`backend/system.py`、`backend/services/accounts.py`、`tests/test_py07_*.py`（3 个）与 `docs/reports/PY-07-2026-09-24/`。数据可读性：本批未改任何 JSON 文件名/字段、未迁移数据、未写真实数据目录（全部用例与探针都指向 `NEWAPI_DATA_DIR` 临时目录），回退不需要数据修复；回退后上游线程池/Session 的收尾回到「无调用点」，即恢复 PY-06 记录的已知不足（不残留错误数据）。**未使用** `git reset --hard` / `git clean` / `git checkout -b`，未改动 `.git/config`，未重启主服务、未触碰 8003。
- **结论（通过 / 未通过 / 部分通过 / 未执行）**：**通过**。PY07-A—G 七个场景全部执行并通过：52 条基线路由的注册集合/方法/handler/顺序/分发逐条对账通过且无重复鉴权路由；静态资源与 SPA 回退、JSON 404 与 503 基线、越界边界均有真实 HTTP 证据且 catch-all 最后注册；两条入口路径装载同一组装流程且未占用端口；完整启动—挂起—关闭—再启动给出任务收束、调度不重复、最终落盘与线程池/Session 可重建的实际证据；取消等待者与线程请求结束被显式区分，关闭顺序（在途请求 → Session → 线程池）有顺序日志与收尾报告；入口审阅（无反向导入、无业务循环、无直接写盘、无独立状态、钩子不持有入口对象）机械可核对；代理信息默认读取 0 次探测、显式探测只命中替身且不泄露凭据。全量 522 例（含本批 16 例）零失败零挂起，ruff 干净，node 8/8，`git diff --check` 干净。
- **该结论是否满足下一阶段前置**：PY-08 的前置是「PY-00—PY-07 报告均通过」。本报告交付了 PY-08 需要的三件事：① 完整路由集合与 handler 归属（`cmd-05`、`cmd-12`）；② 状态所有权表（含**HTTP、线程池与出口**行的关闭责任与顺序）；③ 入口审阅与兼容转发清单（`cmd-06`、`cmd-07`、`cmd-10`）。**是否开启 PY-08 由编排方按门槛判断，本报告不自动宣称已获授权。**
- **路线图已更新的条目与报告链接**：本报告**不更新**路线图（由编排方统一回写）。报告位置：`docs/reports/PY-07-2026-09-24/report.md`；证据：同目录 `env.txt`、`hashes.txt`、`baseline-01-pytest.txt`、`cmd-01..13-*.txt`、`py07_probe.py`、`py07_entry_paths.py`。
- **用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围**：本批授权范围为 PY-07，**已完成**（含明确登记的「本批未迁移事项」与四点边界说明）。不据此启动 PY-08，不据此改动前端、Go/SQLite/Playwright，也不据此削减兼容转发或改动部署模式。
