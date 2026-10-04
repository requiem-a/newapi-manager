# PY-03 阶段验收报告：上游、会话、缓存与代理资源

报告日期：2026-09-24。对应[验收规格 §8 PY-03](../acceptance/python-refactor.md#8-py-03上游会话缓存与代理资源)与 [PY03-A—E](../acceptance/python-refactor.md#8-py-03上游会话缓存与代理资源)。本报告只覆盖 PY-03，不含 PY-04 的密钥服务、PY-05 的签到编排、PY-06 的查询/监控/用量、PY-07 的路由与资源收尾。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-03 上游、会话、缓存与代理资源（Python 拆分第四道门槛）。核心目标：把入口残留的上游/会话/缓存/代理逻辑移入明确的模块归属，并**逐条保留已验证行为**。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-03。允许：入口残留上游逻辑、hook 注入、会话与代理协调的模块归属。不做：更换 curl_cffi、扩大并发、减少限流等待、改变代理默认值、升级挑战处理策略、Go/SQLite/Playwright、前端改版。
- 前置验收报告及结论：
  - `docs/reports/PY-00-2026-09-24/report.md`：结论 `部分通过`（PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞而记部分通过；PY00-B/C/D 通过）。
  - `docs/reports/PY-01-2026-09-24/report.md`：结论 `通过`。PY-01 提供了 `backend/app.py::create_app` + `AppDeps` 注入模式与 `TaskRegistry` 的「按组合层模块名现读」范式，本批的 hook 归属沿用同一范式。
  - **PY-02 正并发执行**（本工作树已出现未跟踪的 `backend/repositories/`、`tests/test_py02_repositories.py`）。本批**未编辑** PY-02 拥有的账号/站点/设置仓储文件。
- 开始与最终代码提交/未提交改动标识：起点 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`（`git rev-parse HEAD` 核对，与规格 §2 静态起点一致）。分支 `codex/python-refactor-deepseek`。工作树含未提交源码改动，**本批未做任何提交**。
- 当前源码副本的变更文件摘要或哈希（完整 sha256 与版本见 `versions.txt`）：
  - `backend/upstream.py`：sha256 `643b4ecf148dfef0149f5e7ebf3e11e468de16171e1e853da1a9b559e0821c96`，190 行（**本批新增**，上游会话/共享缓存/hook 协调层的唯一所有者）。
  - `balance_server.py`：sha256 `f1b940c67e9afc60020d6bbd5b900ab31cbf1453c079489ba1f56c0ff9e79898`，4269 行（修改：删除 hook 安装、删除 `get_waf_cookies` 实现、`waf_cache`/`_waf_lock` 改为转发、新增 `upstream.configure` 调用）。
  - `tests/test_py03_upstream_resources.py`：sha256 `f5ff5bd13d3ce678e5af893d35e6a382ec7cd79339bc4e4e249a86431f3ea652`，645 行（**本批新增**，23 例）。
  - 未跟踪的规划文档（`AGENTS.md`、`CONTEXT.md`、`docs/acceptance/`、`docs/adr/`、`docs/deepseek-handoff.md`、`docs/development-plan.md`、`docs/development-roadmap-go-sqlite.md`、`docs/research/`）保持原位。`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`、`backend/api/auth.py`、`backend/config.py`、`backend/app.py`、`tests/conftest.py`、`tests/test_py00_isolation.py`、`tests/test_py01_app_factory.py` 的改动非本批产生，**未触碰**。
- 执行日期、系统、Python/Node/包管理器与依赖版本：2026-09-24；Windows-11-10.0.26200-SP0（win32 x64）；Python 3.12.11（uv 0.11.30）；Node v22.22.3；fastapi 0.128.0、starlette 0.50.0、curl-cffi 0.15.0、pydantic 2.12.5、uvicorn 0.40.0、pytest 9.0.2、httpx 0.28.1、ruff 0.14.14。
- 实际工作目录、验证副本、临时数据目录、测试端口：
  - 工作目录：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。
  - 验证副本：本工作树本身（含未提交源码，未用 `git archive HEAD`）。
  - 临时数据目录：导入应用前设置绝对临时 `NEWAPI_DATA_DIR`（`mktemp -d`）与虚构 `AUTH_USERNAME=py03-fake-user` / `AUTH_PASSWORD=py03-fake-pass`；单测另用 pytest `tmp_path`。
  - 测试端口：**本批未启动任何服务、未占用任何端口**。全部验证离线，未调用 `uvicorn.run`。
  - 证据目录：`docs/reports/PY-03-2026-09-24/`。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| provider hook 安装（3 个 session getter lambda + `set_request_sender` + `set_status_cache`，入口导入时执行） | 唯一安装者 `backend/upstream.py::configure(owner)`，由入口组装块显式调用一次；provider 侧只持有 `backend.upstream` 的策略函数 | 无（内部组装） | 否（同一策略、同一替换点，只是所有者换人） | `cmd-07-ownership-probe.txt`；`test_PY03C_入口与provider的缓存线程池是同一对象`、`test_PY03C_测试替身在真实调用链生效_*` |
| Session 取用点（入口 `_get_cffi_session` 被 provider 以 lambda 捕获） | `backend/upstream.py::get_session`：绑定组合层模块后**按名字现读** `owner._get_cffi_session`；未绑定时退回 `backend.infra.http.get_session` | 无（provider 内部） | 否（测试替换 `bs._get_cffi_session` 仍拦截真实链） | `test_PY03C_测试替身在真实调用链生效_取Session`、`test_PY03C_解绑owner后provider回退到infra默认实现` |
| newapi 请求发送点（入口 `_newapi_request_via_module` 持有入口 `newapi_request` 函数对象） | `backend/upstream.py::send_newapi_request`：按名字现读 `owner.newapi_request`，否则走 provider 真实实现 | 无（provider 内部） | 否 | `test_PY03C_测试替身在真实调用链生效_发请求`、`cmd-09-hook-chain.txt` |
| WAF / Turnstile 共享缓存（入口 `waf_cache = anyrouter_provider.waf_cache` 别名 + `set_status_cache` 注入） | 唯一对象 `backend/upstream.py::waf_cache`，即 `anyrouter_provider.waf_cache`；入口 `waf_cache` 仍是同一 dict | `/api/waf/warmup`、站点 Turnstile 探测 | 否（仍是同一对象，非两份 dict） | `test_PY03C_入口与provider的缓存线程池是同一对象`、`test_PY03C_写入口缓存provider立即可见` |
| WAF cookie 生产（`get_waf_cookies`，含 singleflight 锁与挑战页解析） | `backend/upstream.py::get_waf_cookies` + `_waf_lock`；入口 `get_waf_cookies` / `_get_waf_cookies_if_needed` 保留为转发 | 内部（warmup/查询/签到调用） | 否（逐行等价，仅模块归属变化） | `test_backend_provider_anyrouter.py`、`test_anyrouter_block.py` 全绿 |
| `GET /api/waf/warmup` handler（PY-03 唯一路由） | `backend/upstream.py::waf_warmup`；入口保留同名转发供旧调用方与测试按名引用 | `GET /api/waf/warmup` | 否（响应体逐字一致） | `cmd-08-route-reconcile.json`；`test_backend_provider_anyrouter.py` |
| `WAF_CACHE_TTL` / `_WAF_CHALLENGE_RE` / `_ESA_DENY_RE` 入口常量 | 使用点随 `get_waf_cookies` 迁入 `backend/upstream.py`；入口删除已无引用的 `_WAF_CHALLENGE_RE`/`_ESA_DENY_RE`（`_ESA_DENY_RE` 原本在入口就是死代码） | 无 | 否 | `git diff balance_server.py` |
| 上游固定线程池 `_UPSTREAM_POOL` | 仍为 `pool.upstream_pool()` 的同一实例；入口/upstream/provider 三方同一对象 | 全部 `run_in_executor` | 否 | `test_PY03C_入口与provider的缓存线程池是同一对象`、既有 `test_integration_lifecycle.py` |

### 保留的兼容转发与原因（状态/资源所有者）

| 兼容转发 | 为什么保留 | 所有者 |
| --- | --- | --- |
| 入口 `_get_cffi_session` | `tests/test_anyrouter_block.py:218`、`tests/test_usage.py:182` 直接 monkeypatch 它；`backend.upstream.get_session` 按此名现读 | `backend/upstream.py::get_session`（策略）、`backend/infra/http.py`（真实实现） |
| 入口 `newapi_request` | 大量测试 monkeypatch；`backend.upstream.send_newapi_request` 按此名现读 | `backend/upstream.py::send_newapi_request`（策略）、`backend/providers/newapi.py::request`（真实实现） |
| 入口 `_newapi_request_via_module` | **已删除**：其唯一职责（转发到 `newapi_request` 让 patch 生效）已由 `upstream.send_newapi_request` 的按名现读取代 | — |
| 入口 `waf_cache` / `_waf_lock` | 测试直接读写 `bs.waf_cache`；`_waf_lock` 由 upstream 持有、入口暴露同对象 | `backend/upstream.py` |
| 入口 `get_waf_cookies` / `_get_waf_cookies_if_needed` / `waf_warmup` | 旧调用方与测试按名引用；`_get_waf_cookies_if_needed` 被 6 处测试 patch | `backend/upstream.py` |
| 入口 `_ar_session_key` | `test_usage.py` 直接用；语义仍是 `http.session_key`（出口代数归 http 层拥有） | `backend/infra/http.py` |
| 入口 `_solve_acw_sc_v2` | `test_anyrouter_block.py:223` 直接调用；算法归 provider | `backend/providers/anyrouter.py` |
| 入口 `anyrouter_request` / `anyrouter_block_reason` / `agentrouter_real_balance` / `query_balance_login` / `sign_in_login` / `_proxied_newapi_request` / `_classify_query_error` / `query_balance_newapi` / `newapi_turnstile_status` / `sign_in_newapi` / `newapi_checkin_info` | 既有 monkeypatch 目标（recon §1.5 列出的 12 个转发包装），本批未动 | 各 provider / 本批外 |

### 本批未迁移的事项（明确保留为未完成）

- **代理轮换实现（`ExitRotator`、`_KeysExitRotator`、`_MihomoGroupSwitcher`）仍留在入口**：规格 §8 明确「两个代理锁/轮换实现当前仍有复杂耦合。本批先列出锁/状态所有权并保留已验证行为」。它们被 `test_usage.py` 以 `bs.ExitRotator` / `bs._KeysExitRotator` / `bs._mihomo_call` / `bs._mihomo_controller` / `bs._query_egress_ip` / `bs._probe_exit_passes_waf` 共 6 个名字 monkeypatch；整体搬迁会要求为每个名字再造一层「按名现读」间接，超出本批范围且属于 PY-05/PY-06 的调用者域。本批只交付**所有权清单 + 行为回归证据**（见下节）。
- **`_agentrouter_session`（会话解析）仍在入口**：它属于 PY-04 的 `resolve_key_ctx` 调用域，且是 `bs._agentrouter_session` 的 monkeypatch 目标。本批交付其行为回归（PY03-D），不搬迁。
- **资源关闭**：`pool.shutdown_upstream_pool()` 与 `http.reset_session_pool()` 仍无生产调用点；`reset_session_pool()` 仍只清**调用线程**的缓存，不证明所有 worker 线程 Session 已关闭。**本报告不宣称 Session 已关闭**（PY-07 范围）。
- **`_keys_list_cache` 的重绑定隐患**（recon §9-1）未处理（PY-04 范围）。
- `_UPSTREAM_POOL` 仍是**实例快照**而非活代理（`shutdown_upstream_pool` 置空后入口变量变陈旧），属 PY-07。

## 锁 / 状态所有权清单（规格 §8 要求交付）

| 锁 / 状态 | 定义位置（现状） | 保护对象 | 持有方判定 | 本批是否改动 |
| --- | --- | --- | --- | --- |
| `http._exit_generation` | `backend/infra/http.py:20` | 出口代数（唯一副本） | **http 层**；入口只经 `__getattr__` 转发、不持副本 | 否 |
| `http._thread_local.sessions` | `backend/infra/http.py:18` | 按「key + 线程」缓存的 curl_cffi Session | **http 层**；`reset_session_pool()` 只清调用线程（已知局限，PY-07） | 否 |
| `_waf_lock` | **`backend/upstream.py`**（本批迁入） | WAF cookie singleflight | **upstream**；入口 `_waf_lock` 是同对象转发 | **是（迁入 upstream）** |
| `waf_cache` | **`backend/upstream.py`**（同一 dict，即 `anyrouter_provider.waf_cache`） | 两个语义共用：`'anyrouter'`（WAF cookies）与 `'turnstile:<site>:<domain>:<proxy\|direct>'`（Turnstile 探测） | **upstream**；provider 与入口都指向同一对象 | **是（所有者显式化，对象不变）** |
| `newapi_provider.status_cache` | 模块全局，`set_status_cache` 整体重绑 | Turnstile 探测缓存 | 重绑到 `upstream.waf_cache` | **是（由 upstream.configure 安装）** |
| `_balances_query_lock` | 入口（现 1969 行） | AgentRouter 出口轮换独占（查询/全签）；`_reveal_accounts` 只**读** `locked()` 决定是否退化 | **入口**（调用者域，PY-06） | 否 |
| `_keys_reveal_lock` | 入口（现 3346 行） | 取全量 key 的跨账号协调（会切 mihomo 节点） | **入口**（PY-04） | 否 |
| `_agentrouter_login_lock` | 入口（现 2994 行） | agentrouter 登录串行 + `sleep(1.5)` 节奏 | **入口**（PY-04） | 否 |
| `_waf_pass_cache` | 入口（现 1968 行） | 「哪些节点能过 WAF」，TTL 30 分钟 | **入口**（`ExitRotator` 内部，PY-06） | 否 |
| `_keys_reveal_until` | 入口（现 3345 行） | 按 scope 的限流熔断时间戳 | **入口**（PY-04） | 否 |
| `_agentrouter_key_sessions` | 入口（现 2991 行） | 上游登录会话（唯一保存者） | **入口**（PY-04 会迁到会话服务） | 否 |
| `_UPSTREAM_POOL` | 入口（现 228 行）= `pool.upstream_pool()` 实例快照；惰性单例在 `backend/infra/pool.py` | 上游请求专用线程池（32 worker） | **pool 模块**持有单例；入口持有快照 | 否 |

### 交叉锁耦合（保留现状，未改）

`_reveal_accounts` 只**读** `_balances_query_lock.locked()` 来决定是否启用 `_KeysExitRotator`（拿不到互斥就退化为直连硬扛）；真正持有 `_balances_query_lock` 的是 `login_accounts_balances`（现 1789 行）与 `login_checkin_fast`（现 1728/1789 附近）。这是「两个轮换实现共用 `_MihomoGroupSwitcher` 底座 + 一个只读锁判定」的既有耦合。本批**未**引入新的公平调度、全局预算或合并读取策略，也未改变任何锁的获取顺序或范围。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY03-A | 用捕获请求的替身分别查询 PAT（`token:i` / newapi `auth=token`）与 Cookie（`cookie:i` / newapi `auth=cookie`）账号 | PAT：`Authorization: Bearer PAT-SECRET` + 站点用户头取 `user_id`，**无 Cookie 头**，cookies 只有 WAF cookie；Cookie：`Cookie: session=SESSION-SECRET`，**无 Authorization**，用户头取 `api_user`，WAF cookie 与账号 cookie 合并；newapi 站点每个账号**恰好 1 个请求**、路径无 `/api/user/login`（无多余网页登录）；两账号顺序查询第二个不带第一个的 cookie；请求 URL 前缀 = 站点配置域名 | `通过` | `tests/test_py03_upstream_resources.py::test_PY03A_PAT账号只发Bearer与用户头不混发Cookie`、`test_PY03A_Cookie账号只发Cookie不混发Bearer`、`test_PY03A_通用站点两类凭据不混发且不触发网页登录`、`test_PY03A_两个账号的Cookie不会互相串发`；`cmd-05-py03-newtests.txt` |
| PY03-B | 两账号先后使用同线程 Session（经 `upstream.get_session`，provider 真实取用点）；切换出口代数后再请求 | 同线程同 key 复用同一 Session（构造 1 次）；每次取用 `cookies.clear()` 计数 = 2（不串号）；不同 key 独立；agentrouter 的会话 key 由 `http.session_key` 生成，代数 +1 后 key 由 `:gN` 变 `:gN+1`（换新会话，不钉旧出口）；`bs._ar_session_key('agentrouter') == http.session_key('agentrouter')`；`bs._exit_generation` 跟 http 层一致；**通用 newapi 站点 key 不含代数**（既有契约，取全量 key 靠 `proxied_request` 一次性连接换出口）——已固定为回归 | `通过` | `test_PY03B_同线程复用Session且每次清Cookie`、`test_PY03B_切换出口代数后新会话且不钉旧出口`、`test_PY03B_agentrouter连接池key带出口代数`；既有 `tests/test_backend_infra_http.py`（8 例）继续全绿；`cmd-05-py03-newtests.txt` |
| PY03-C | 分别从入口兼容层与 provider 取得线程池 / 缓存；替换入口 `_get_cffi_session` / `newapi_request` 观察真实链 | `bs.waf_cache is upstream.waf_cache is anyrouter.waf_cache` = True；`newapi.status_cache is bs.waf_cache` = True；`bs._waf_lock is upstream._waf_lock` = True；`bs._UPSTREAM_POOL is pool.upstream_pool()` = True；往 `bs.waf_cache` 写 Turnstile 条目后 `bs.newapi_turnstile_status` **缓存命中不再打上游**；替换 `bs._get_cffi_session`：provider 取 Session 时真的走替身；替换 `bs.newapi_request`：`provider.send` 链真的转发到替身；解绑 owner 后 `anyrouter.get_session('k') is http.get_session('k')` | `通过` | `test_PY03C_入口与provider的缓存线程池是同一对象`、`test_PY03C_写入口缓存provider立即可见`、`test_PY03C_测试替身在真实调用链生效_取Session`、`test_PY03C_测试替身在真实调用链生效_发请求`、`test_PY03C_解绑owner后provider回退到infra默认实现`；`cmd-07-ownership-probe.txt` |
| PY03-D | AgentRouter 有效/过期会话分别触发解析；模拟 429（空体）与非 JSON；用**可控时钟**推进 TTL；替身观测串行与节奏 | 有效会话（`expires` 未过）**不触发登录**（访问器零调用），直接返回缓存 cookies/user_id；过期会话走登录、写回缓存并带 TTL；429 → `RuntimeError('登录被站点限流（429）…')`（不是 JSONDecodeError）；非 JSON → `RuntimeError('登录响应不是 JSON…')`；可控时钟场景：TTL-1 秒复用（登录计数仍 1）、+2 秒重登（计数 2）、重登后再次复用（计数仍 2，恢复后的有效会话可用）；节奏：每次登录后 `sleep(1.5)` 恰好 3 次、并发登录峰值活跃数 = 1（锁串行化） | `通过` | `test_PY03D_有效会话直接复用不重新登录`、`test_PY03D_过期会话走登录并写回缓存`、`test_PY03D_过期会话遇上429报限流语义`、`test_PY03D_过期会话遇上非JSON报明确错误`、`test_PY03D_控制时钟验证过期与恢复后可用`、`test_PY03D_登录请求串行且保留节奏`（全部用替身 `sleep`，**无真实长睡眠**） |
| PY03-E | 模拟代理准备/开始（节点可能已切）及运行中两个时点；分别正常结束、普通异常、取消；另测 start 失败与未完成请求 | 正常结束：轮换后 `restore()` 把节点切回「原节点」，且每轮 `bump_exit_generation`（代数 > 起始值）；普通异常：`work` 抛错时 `_run_with_rotation` 的 `finally` 仍 `restore()` → 节点回「原节点」；取消：协程被 cancel 后节点仍回「原节点」；未完成同步请求：`work` 必须走到结束（`started == finished == ['a']`）才计入结果，`aborted=False`，节点回原值 —— 未完成不会被当作已结束；start 失败（mihomo 不可用）→ 不切任何节点、按不轮换策略跑完 | `通过` | `test_PY03E_ExitRotator正常结束恢复原节点`、`test_PY03E_普通异常也必须恢复原节点`、`test_PY03E_取消时恢复原节点`、`test_PY03E_未完成同步请求不会被当作已结束随意切出口`、`test_PY03E_启动失败时不切换出口` |

### hook 迁移后仍拦截的生产调用链（规格强制项）

迁移后，provider 不再持有入口的 lambda/函数对象；它们持有 `backend.upstream` 的策略函数，策略函数**在每次调用时**按组合层模块名现读入口兼容名。因此这两个替换点仍然是真实生产链上的唯一拦截点：

1. **Session 取用**（`backend.upstream.get_session` → `owner._get_cffi_session` → `backend.infra.http.get_session`）拦截：
   - `providers/anyrouter.py::request` → `get_session('anyrouter', proxies)`：AnyRouter 余额查询 / 签到 / 续期的全部上游请求；
   - `providers/agentrouter.py::_login` → `get_session(http.session_key('agentrouter'), proxies)`，`real_balance` → `get_session(http.session_key('agentrouter-self'), proxies)`：AgentRouter 登录即签到与 `/api/user/self` 余额；
   - `providers/newapi.py::request` → `get_session('newapi:<site>:<proxy|direct>', proxies)`：通用站点的余额 / 签到 / 签到信息 / Turnstile 探测；
   - 静态证据 `cmd-09-hook-chain.txt`：四个 provider 请求函数均经 `get_session(`。
2. **newapi 请求发送**（`backend.upstream.send_newapi_request` → `owner.newapi_request`）拦截 `providers/newapi.py::send`，即 `query_balance` / `sign_in` / `checkin_info` / `turnstile_status` 四条全走 `send` 的链（`cmd-09-hook-chain.txt` 逐条 True）。

**反空转证据（定向变异）**：

| 变异 | 内容 | 是否被捕获 |
| --- | --- | --- |
| A | `upstream.get_session` 改成构造时快照 `_session_accessor_snapshot`，不再按名字现读 | 被捕获：`test_PY03B_切换出口代数后新会话且不钉旧出口`、`test_PY03C_测试替身在真实调用链生效_取Session` FAILED（且 conftest 网络守卫直接抛 `NetworkAccessInTest`，证明漏配替身会立刻炸出而不是静默出网） |
| B | `upstream.send_newapi_request` 绕过入口名字直接调 `newapi_provider.request` | 被捕获：`test_PY03C_测试替身在真实调用链生效_发请求` FAILED（同样触发网络守卫） |

变异验证后已逐一还原，`backend/upstream.py` 与还原副本逐字节相同（`diff` 无输出），最终 sha256 见 `versions.txt`。

## 验证命令

工作目录统一为仓库根 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。导入应用前设置虚构 `AUTH_USERNAME=py03-fake-user` / `AUTH_PASSWORD=py03-fake-pass` 与绝对临时 `NEWAPI_DATA_DIR`。每条命令**独立执行并即时读取退出码**。

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| 基线：`uv run python -X utf8 -m pytest tests/ -q`（本批改动前） | `0` | **370 passed**（与前置报告一致），无 failed/skipped | `baseline-01-pytest.txt` |
| 基线：`uv run ruff check --no-fix backend/ balance_server.py` | `0` | `All checks passed!` | `baseline-02-ruff.txt` |
| 基线：`node --test tests/*.mjs` | `0` | 8 / 8 通过，0 fail | `baseline-03-node.txt` |
| `uv run python -X utf8 -m pytest tests/ -q`（最终） | `0` | **416 passed** in 24.01s。其中本批新增 23 例；`370 → 393` 为本批增量；**393 → 416 的 23 例是 PY-02 并发新增的 `tests/test_py02_repositories.py`**，非本批产物。无 failed、无 skipped | `cmd-01-pytest.txt` |
| `uv run python -X utf8 -m pytest tests/test_py03_upstream_resources.py -q` | `0` | 23 passed in 0.53s（本批新增用例单独全绿） | `cmd-05-py03-newtests.txt` |
| `uv run ruff check --no-fix backend/ balance_server.py` | `0` | `All checks passed!`；无任何诊断 | `cmd-02-ruff.txt` |
| `uv run ruff check --no-fix tests/test_py03_upstream_resources.py backend/upstream.py` | `0` | `All checks passed!`（新增文件补查 lint，规格「新增/修改测试的 lint 按本批文件补查」） | `cmd-06-ruff-new-files.txt` |
| `node --test tests/*.mjs` | `0` | `# tests 8 / # pass 8 / # fail 0 / # skipped 0` | `cmd-03-node.txt` |
| `git diff --check` | `0` | 仅 4 条 `LF will be replaced by CRLF` 提示（`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`，均为工作树既有状态，非本批）；**非 warning 行 0 条**，无空白错误 | `cmd-04-git-diff-check.txt` |
| `uv run python -X utf8 docs/reports/PY-00-2026-09-24/route_reconcile.py`（隔离 env） | `0` | 显式 **52** 条、框架 4 条；与 `routes-baseline.json` 的 52 条 (method, path, handler) **EXACT MATCH: True**；`warmup` 行为 `('GET','/api/waf/warmup','waf_warmup')`，handler 名未变 | `cmd-08-route-reconcile.json` |
| 所有权/依赖静态探针（虚构 env） | `0` | 见 PY03-C 行与 `cmd-07-ownership-probe.txt` 全部 True；`provider 不持有入口函数对象: True`；`替换入口 _get_cffi_session 后 upstream 现读生效: True` | `cmd-07-ownership-probe.txt` |
| hook 生产调用链静态探针 | `0` | `query_balance/sign_in/checkin_info/turnstile_status -> send` 全 True；四个 provider 请求函数均 `get_session(` | `cmd-09-hook-chain.txt` |
| 静态反向依赖扫描 | `0` | `grep -rn "import balance_server" backend/` 无命中；`set_session_getter`/`set_request_sender`/`set_status_cache` 在 `backend/` 内的调用点**只有** `backend/upstream.py` | 本报告「hook 迁移后仍拦截的生产调用链」节 |

### 缺失工具、跳过用例与既存错误

- 缺失工具：无（Python/uv/ruff/node 均在位）。
- 跳过用例：pytest 无 skip；`tests/test_waf.py` 是 `pyproject.toml` 明确排除的手动联网脚本（设计如此）。node 无 skipped。
- 前置旧错误：包内无前置 pytest/ruff 失败。
- 本轮新增错误：pytest/ruff/node/route reconcile 均无新增错误。既有 370 例基线用例全部保留，无删减、无削弱断言。
- **测试夹具隔离修复（独立记录，见下节）**：本批新增文件的 autouse 夹具修复了「出口代数是进程级全局、被本批用例推进后污染后续用例」的用例间耦合。

## 正确性与实际限制

- 本批是否修改路由、数据格式、凭据用途或运行副作用；若有，依据和兼容方式：
  - **路由**：集合、顺序、方法与 handler 名完全不变（52 条与 PY-00 基线逐条一致，`waf_warmup` 仍是该路由的 endpoint 名）。PY-03 归属的 1 条路由实现体移到 `backend/upstream.py`，入口保留同名转发。
  - **数据格式**：未改。JSON 文件名、字段、`ref` 协议、日期与用量基线均未动。`AGENTROUTER_SESSIONS_FILE` 的写入仍在入口 `save_agentrouter_sessions`，本批未动其格式。
  - **凭据用途**：未改。PAT / Cookie / 上游登录会话的承载方式与分流规则逐字保持（PY03-A 固定）。未引入任何新的凭据来源或用途。
  - **运行副作用**：hook 安装时机从「入口导入时」变为「入口组装块（路由表之后的组装阶段）」。二者都在**导入/组装期**完成，且都发生在任何 provider 调用之前（provider 调用只可能在 lifespan/请求期），因此对外可观测行为不变。**导入/组装仍不发上游请求、不启动调度**（PY-01 已证，本批未破坏）。组装期不再有新增 IO。
- 是否有真实联网验证：**无**。全部验证离线；conftest 的 curl_cffi/socket/DNS 守卫全程生效（变异测试中守卫确实抛出了 `NetworkAccessInTest`）。因此**不宣称**任何真实 WAF 挑战、真实代理节点切换、真实上游登录已通过。`/api/waf/warmup`、`ExitRotator`、`_agentrouter_session` 的真实站点行为均**未**联网验证。
- 未通过、部分通过和未执行项及原因：**无未通过、无未执行**。PY03-A—E 五个场景全部执行且证据齐全。代理轮换实现与 `_agentrouter_session` 的搬迁按规格「先列所有权、保留已验证行为」处理，属**规格允许的本批范围**，不是缺口。
- 已发现但本批不处理的问题：
  - `reset_session_pool()` 只清**调用线程**的缓存，不证明所有 worker 线程 Session 已关闭；`pool.shutdown_upstream_pool()` 仍零调用点。本报告**不宣称**资源已关闭（PY-07）。
  - `_UPSTREAM_POOL` 是实例快照；`shutdown_upstream_pool()` 会把 `pool._pool` 置 None，此后入口变量指向已 shutdown 的旧池（PY-07 的 PY07-D 失败点）。
  - `newapi` 的 session key 不含出口代数（既有契约）。这意味着若将来把 newapi 纳入代数式轮换，需要显式改 key 方案；本批按既有行为固定，未改。
  - `_keys_list_cache` 的 `global` 重绑定隐患（PY-04）。
  - `_agentrouter_key_sessions` 只在入口持有，PY-04 迁会话服务时应一并迁走。
  - **PY-00 的 `route-reconcile.json` 被本批的重跑覆盖**：该脚本按设计把输出写在自身目录。重跑后 52 条路由集合与 `routes-baseline.json` 逐条一致（`EXACT MATCH: True`），差异仅为 `newapi_data_dir_env` 等临时目录字段（每次运行的 `mktemp -d` 值不同，本来就不是稳定值）。已把本轮输出副本存入 `cmd-08-route-reconcile.json` 作为本批证据。**未修改** PY-00 的其他证据文件。
- 需要用户决定的具体差异及建议：**无**。本批未触碰任务范围、外部契约、数据迁移或真实资源行为的实质分歧。hook 归属的取舍（保留入口兼容名 + `backend.upstream` 按名现读）沿用 PY-01 已交付并经变异验证的同一范式，供编排方复核。

### 独立记录的测试夹具隔离修复（区别于代码迁移）

**现象**：`backend.infra.http._exit_generation` 是**进程级全局**，`bump_exit_generation()` 只增不减；而 `tests/test_backend_infra_http.py::test_代数变化导致重建连接` 断言 `session_key('agentrouter') == 'agentrouter:g0'`（假定起始代数恒为 0）。本批 PY03-B/E 会用**真实轮换**把代数推进，于是「单独跑 `test_py03_*.py` 再跑 `test_backend_infra_http.py`」会让后者失败（实测 `agentrouter:g11`）。

**性质判定**：这是**既有测试的进程级隐式耦合**，不是本批引入的缺陷——`tests/test_usage.py:574` 早已推进同一全局量，只是文件名字母序（`test_backend_infra_http` < `test_py03` < `test_usage`）在**全量跑**时掩盖了它。本批扩暴露了该耦合。

**修复**（仅测试夹具，**不改生产行为**）：本批新增文件加 autouse 夹具，在用例结束后把 `http._exit_generation` **直接写回**用例开始时的值。用直接赋值而非 `monkeypatch.setattr`——后者会在 teardown 时「恢复它 setattr 时看到的现值」，而那时现值已被本用例推进，等于没有恢复。

**证据**：修复前 `pytest tests/test_py03_upstream_resources.py tests/test_backend_infra_http.py -q` → 1 failed；修复后同命令 → `67 passed`，反向顺序 `31 passed`，全量 → `416 passed`。既有的 `test_backend_infra_http.py` 与 `test_usage.py` 断言**未被削弱或改动**。

## 回退与阶段结论

- 本批回退方法、前置版本以及数据可读性：本批改动集中在 3 个文件：`balance_server.py`（删除 hook 安装与 `get_waf_cookies` 实现，改为转发 + `upstream.configure` 调用）、`backend/upstream.py`（新增，190 行）、`tests/test_py03_upstream_resources.py`（新增，645 行）。回退方式为：撤销 `balance_server.py` 的改动、删除 `backend/upstream.py`、`tests/test_py03_upstream_resources.py` 与 `docs/reports/PY-03-2026-09-24/`。**不使用** `reset --hard`、`clean`、`checkout` 等破坏性操作（本批未执行任何此类命令），不修改 `.git/config`。前置版本为 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`。**数据可读性不受影响**：本批未改任何 JSON 文件名/字段/路径规则，回退后旧数据原地可读。
- 结论（通过 / 未通过 / 部分通过 / 未执行）：**通过**。PY03-A—E 五个场景全部执行并通过；370 例基线用例零回归；52 条路由与 PY-00 基线逐条一致且 `warmup` handler 名不变；5 个 provider hook 安装点已由入口移入 `backend.upstream`，provider 不再持有入口函数对象/lambda，且两个替换点仍拦截真实生产链（本批针对两条 hook 各做 1 次定向变异，2 次均被捕获并触发网络守卫）；缓存/线程池三方同一对象；锁/状态所有权已列表并全部保留既有行为。
- 该结论是否满足下一阶段前置：PY-04 的硬前置是「PY-02、PY-03」（规格 §9）。本批已把 PY-03 范围内的入口残留上游逻辑、hook 注入归入明确模块，并保留全部已验证行为。PY-02 是否已完成需看 PY-02 自身报告。**是否开启 PY-04 由编排方按门槛判断，本报告不自动宣称已获授权。**
- 路线图已更新的条目与报告链接：**未更新路线图状态文件**（按任务约束由编排方统一维护）。报告路径：`docs/reports/PY-03-2026-09-24/report.md`。
- 用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围：本批授权范围为 PY-03，**已完成**。不据此启动 PY-04/05/06/07 或任何 Go/SQLite/Playwright/前端改版动作，也不宣称 PY-07 的资源关闭已完成。
