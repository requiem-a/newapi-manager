# PY-01 阶段验收报告：应用工厂、鉴权与生命周期边界

报告日期：2026-09-24。对应[验收规格 §6 PY-01](../acceptance/python-refactor.md#6-py-01应用工厂鉴权与生命周期边界)与 [PY01-A—E](../acceptance/python-refactor.md#6-py-01应用工厂鉴权与生命周期边界)。本报告只覆盖 PY-01，不含其他域的路由/响应搬迁。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-01 应用工厂、鉴权与生命周期边界（Python 拆分第二道门槛）。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-01。允许：应用组装、配置注入、auth 路由接入、任务登记基础和对应测试。不做：提前改其他域的响应或认证模型、增加自动任务、全局响应包装重写、前端改版、Go/SQLite/Playwright。
- 前置验收报告及结论：`docs/reports/PY-00-2026-09-24/report.md`，结论 `部分通过`（PY00-B/C/D 通过；PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞而记部分通过）。PY-01 的硬前置「可信基线与隔离」已满足：340 passed / ruff clean / node 8/8，路由集合已对账 52 条，零未解释新失败。
- 开始与最终代码提交/未提交改动标识：起点 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`（与规格 §2 静态起点一致，`git rev-parse HEAD` 核对）。分支 `codex/python-refactor-deepseek`。工作树含未提交源码改动，**本批未做任何提交**。
- 当前源码副本的变更文件摘要或哈希（完整 sha256 见 `versions.txt`）：
  - `balance_server.py`：sha256 `4ea357789bb80d396177fcf06e0122810dae58ee881fe28a789f982c74c57a35`，4394 行（原 4253 行；+282 / −141 净变更 ~423 行）。
  - `backend/app.py`：sha256 `8dba5425b57f5a9c6724ca39fbb3848457e489c601c86c5fe488a5d58e178fb4`，213 行（**本批新增**）。
  - `backend/api/auth.py`：sha256 `ab23d5985264280ca41efde3c6b65bc00570225dfff3a3a28a71328fae24b925`，66 行（修改）。
  - `backend/config.py`：sha256 `c75132fb5b57ff5352bb965e22394502457755b5e8fcbb7e3f44e51a16a85131`，175 行（修改，配置正确性修复）。
  - `tests/test_py01_app_factory.py`：sha256 `65a943db923e8e9e3dea15ecb08be8b3e3582c58226e4f09131d931bc098266a`，603 行（**本批新增**，30 例）。
  - 未跟踪的规划文档（`AGENTS.md`、`CONTEXT.md`、`docs/acceptance/`、`docs/adr/`、`docs/deepseek-handoff.md`、`docs/development-plan.md`、`docs/development-roadmap-go-sqlite.md`、`docs/research/`）保持原位。`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md` 的改动非本批产生，未触碰。
- 执行日期、系统、Python/Node/包管理器与依赖版本：
  - 日期：2026-09-24；系统：`Windows-11-10.0.26200-SP0`（win32 x64）。
  - Python 3.12.11（uv 管理）；uv 0.11.30；Node v22.22.3。
  - 关键依赖：fastapi 0.128.0、starlette 0.50.0、curl-cffi 0.15.0、pydantic 2.12.5、uvicorn 0.40.0、pytest 9.0.2、httpx 0.28.1、ruff 0.14.14。
- 实际工作目录、验证副本、临时数据目录、测试端口：
  - 工作目录：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。
  - 验证副本：本工作树本身（含未提交源码，未用 `git archive HEAD`）。
  - 临时数据目录：`NEWAPI_DATA_DIR` 指向 `mktemp -d` 生成的绝对临时目录（配置对账、入口探针）与 pytest `tmp_path`（单测）。
  - 测试端口：**本批未启动任何服务、未占用任何端口**。入口验证用 `uvicorn.importer.import_from_string` 装载 + 源码级检查 `__main__` 分支，不调用 `uvicorn.run`。**本机 8003 端口由用户既有主服务进程（PID 37364，启动时间 2026-09-20）持有，不是本批产生**；一次 runpy 探针曾意外走到真实 `uvicorn.run`，因端口已被占用而立即绑定失败退出，未影响该进程，其后已把探针改为不执行 `__main__` 分支。
  - 证据目录：`docs/reports/PY-01-2026-09-24/`。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| 应用创建（模块级 `app = FastAPI(...)`） | `backend/app.py::create_app(deps, register_routes)` 工厂；入口 `app = app_factory.create_app(app_deps, register_routes=_register_routes)` | `balance_server:app`（uvicorn）、`python balance_server.py` | 否（同一 app 对象、同一组装结果） | `cmd-07-entry-paths.txt`；`test_PY01D_*` |
| 鉴权三条路由（入口内联实现） | `backend/api/auth.py` 的 `login`/`logout`/`check_auth`，由工厂 `include_router` 接入**最终 app** | POST `/api/login`、POST `/api/logout`、GET `/api/check-auth` | 否（状态码与 JSON 逐字一致） | `test_PY01A_*`、`test_PY01B_鉴权路由由api模块提供且被同一app安装` |
| 全局鉴权中间件（入口 `@app.middleware`） | `backend/api/auth.py::auth_middleware`，由工厂显式 `application.middleware('http')(...)` 安装 | 所有非公开路径 | 否（401 + `{'success': False, 'error': ...}`，「未登录/登录已过期」文案不变） | `test_PY01B_缺令牌与无效令牌语义保持`、`test_PY01B_全局中间件确实挂在最终app上` |
| 登录态 `active_tokens`（模块级 dict） | 唯一持有方 `app.state.active_tokens`；入口模块级 `active_tokens` 是**同一个 dict**（注入 `AppDeps.auth_tokens`） | 三条鉴权路由 + 中间件 | 否 | `test_兼容_active_tokens与app_state是同一对象` |
| 登录账号密码 `AUTH_USERNAME/AUTH_PASSWORD` | 值仍由 `auth_service.load_credentials()` 在**导入时**解析；路由经 `app.state.credential_source` 每次都**现读模块级名字** | 登录比对 | 否（测试 patch 仍生效） | `test_兼容_替换认证凭据仍对登录生效` |
| 生命周期 `_lifespan`（入口定义） | 工厂按注入依赖生成；模块名 `_lifespan` 由 `__getattr__` 转发到 `app.router.lifespan_context` | TestClient / uvicorn lifespan | 否（进入跑 startup、退出收束任务 + 最终 flush） | `test_PY01D_入口lifespan别名驱动真实app`、`test_兼容_替换_startup_event_仍替换真实启动` |
| 退出时的用量最终 flush | `AppDeps.shutdown` 钩子（入口传 `usage_service.flush`），在任务收束**之后**调用 | 应用退出 | 否（顺序与原 `_lifespan` finally 一致） | `test_PY01D_退出时先收束任务再做最终落盘`、既有 `test_usage_flush_boundaries.py::test_应用正常退出时收尾落盘` |
| 后台任务登记 `_spawn` / `_background_tasks` | 唯一登记入口 `backend/app.py::TaskRegistry`；入口 `_spawn` 委托给它，并**按模块级名字现读集合** | 7 处 `_spawn` 调用点（三个 start、monitor、startup 三处） | 否 | `test_兼容_替换_background_tasks_仍改变取消范围`、`test_兼容_替换_spawn_仍拦截真实注册` |
| 52 条路由注册（模块导入时装饰器） | 入口 `_ROUTE_TABLE`（49 条）+ 工厂 include 鉴权 3 条，由 `_register_routes` 注册到**同一个 app** | 全部 HTTP 路由 | 否（集合与顺序完全一致） | `cmd-08-route-reconcile.json`；`test_兼容_路由表与最终app注册集合一致` |
| `.env` 加载时机（入口 `_load_dotenv` 求值过晚） | 收敛到 `backend/config.py::load_dotenv()`，在该模块常量求值**之前**执行；入口 `_load_dotenv()` 保留为转发 | 数据目录/代理推导 | **是（配置正确性修复，见下节）** | `cmd-05-py01c-config.txt`、`test_PY01C_dotenv在config常量求值之前加载` |

### 保留的兼容转发与原因（状态/资源所有者）

| 兼容转发 | 为什么保留 | 所有者 |
| --- | --- | --- |
| 入口 `login` / `logout` / `check_auth` 模块级名字 | 旧调用方与测试按名字引用；指向 `backend/api/auth.py` 的**同一函数对象** | `backend/api/auth.py` |
| 入口 `_lifespan`（经 `__getattr__`） | 既有 `test_integration_lifecycle.py` 用 `async with bs._lifespan(bs.app)`；转发到当前 app 的真实 lifespan | `backend/app.py::create_app` |
| 入口 `_spawn` / `_background_tasks` | 60 个被 monkeypatch 的名字之一，且是取消范围的观察点；登记时**按名字现读**，替换仍然生效 | `backend/app.py::TaskRegistry` |
| 入口 `_load_dotenv()` | 保留旧名；语义/位置不变，只是提前到底层模块 | `backend/config.py::load_dotenv` |
| 入口 `AUTH_USERNAME` / `AUTH_PASSWORD` | 导入时快照；路由经 `credential_source` 现读，patch 生效 | `backend/services/auth.py`（解析）、`backend/app.py`（注入） |
| 入口 `active_tokens` | 与 `app.state.active_tokens` 同一个 dict | `app.state.active_tokens` |
| 入口 `__getattr__('_exit_generation')` | PY-00 既有转发，行为不变 | `backend/infra/http.py` |

本批**未迁移**的事项明确保留为未完成：52 条业务路由的 handler 仍全部在 `balance_server.py`（只把「注册动作」改成由组合层回调 `_register_routes` 注入）；数据文件路径常量仍由 `backend/config.py` 在导入时求值（未做成「依赖创建前由工厂注入」的完整形态）；线程池/Session 的关闭仍无调用点（PY-07）；provider 的 5 个入口 hook 仍在导入时安装（PY-03）。

### 鉴权状态设计决策（规格要求的取舍说明）

规格原文要求解决「`backend/api/auth.py` 已按 `app.state` 写好，但测试仍 patch `bs.AUTH_*`；入口的中间件与路由从模块全局读」这一冲突。本批的选择：

1. **唯一持有方是 `app.state`**。三条路由与全局中间件都只从 `request.app.state` 取 `auth_username` / `auth_password` / `active_tokens`（`backend/api/auth.py` 原有写法，本批正式接入）。**不存在第二套 token 字典**：模块级 `active_tokens` 与 `app.state.active_tokens` 是同一个 dict（由 `AppDeps.auth_tokens` 注入）。
2. **账号密码的取值改成「经注入的回调现读模块级名字」**，而不是把导入时快照塞进 `app.state` 后就不管。理由：若路由只读构造时的快照，`monkeypatch.setattr(bs, 'AUTH_PASSWORD', ...)` 就变成「测试改了名字、真实依赖没变」——正是规格禁止的空转。现在 `AppDeps.credential_source = bs._current_credentials`（返回 `(AUTH_USERNAME, AUTH_PASSWORD)`），登录时现读；`app.state.auth_username/auth_password` 仍写入并作为无回调时的回退。
3. **拒绝的方案**：
   - 「保留入口内联三条路由、只让 `backend/api/auth.py` 变成未使用的死代码」——规格明确要求解决该冲突，不能保留两套实现。
   - 「auth.py 改成 `from backend import config` 读进程环境」——会绕过测试的 monkeypatch 目标，且把本管理器登录凭据与数据配置混在一个来源。
   - 「把 `AUTH_*` 从入口删掉、测试改为 patch `app.state`」——60 个 monkeypatch 名字约束明确要求模块级名字继续可用；删名字等于抬高兼容成本且改变测试语义。
4. **代价与残留**：模块级 `AUTH_USERNAME/AUTH_PASSWORD` 仍是「导入时解析 + 每次现读」的混合形态，值本身不会因 `.env` 热改而更新（与原实现一致，凭据本来就要求重启）。这个临时形态在后续阶段（配置/凭据由工厂完整注入）应被替换；本报告把它登记为保留的过渡依赖。

### 独立记录的配置正确性修复（区别于代码迁移）

**现象**：`balance_server.py` 原先在模块顶层先 `from backend import config as _cfg`，**之后**才调用自己的 `_load_dotenv()`。`backend.config` 的 `DATA_DIR` / 各路径常量 / `PROXY` 都在导入时求值，于是：

- `.env` 里的 `NEWAPI_DATA_DIR` 对 `DATA_DIR` 不生效——必须重启第二次才生效；
- `.env` 里的 `HTTPS_PROXY` 对 `_cfg.PROXY` 不生效——代理配置被静默忽略，请求打到默认的本机 mihomo。

**修复**（配置时序，不是业务迁移）：把 `.env` 加载收敛到唯一推导者 `backend/config.py::load_dotenv()`，并在该模块**顶层常量求值之前**调用；`PROXY` 因此在 `.env` 写入 `os.environ` 之后才求值。入口保留 `_load_dotenv()` 转发名。

**边界不变**：`.env` 位置仍是 `PROJECT_ROOT / '.env'`；仍是「已存在的环境变量优先」；文件名与数据目录规则未动；未修改任何生产 `.env`（本仓库无 `.env`，探针用的临时 `.env` 运行后已删除并核验仓库根无 `.env`）。

**证明（仅虚构变量，见 `cmd-05-py01c-config.txt`）**：

- 场景 1（仅 `.env` 提供）：`PY01C_MARKER=from_dotenv`，`NEWAPI_DATA_DIR` 生效为 `.env` 指定目录，`PROXY=http://dotenv-proxy.invalid:9999`（**修复前不会被采用**）。
- 场景 2（进程环境与 `.env` 同时提供）：`PY01C_MARKER=from_process`、`NEWAPI_DATA_DIR` 为进程环境值、`PROXY=http://process-proxy.invalid:8888` —— **进程环境优先**。
- 场景 3（不同 cwd 启动）：数据根跟随 `NEWAPI_DATA_DIR`，`FRONTEND_DIST` 固定在包位置，未生成仓库根 `.env`。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY01-A | 经最终 app 的 HTTP：登录 → `check-auth` → 访问 `/api/sites` → 登出 → 再访问；另测错误登录与无令牌登出 | 未登录 `/api/sites` = 401 + `{'success': False, 'error': '未登录'}`；`check-auth` = `{'authenticated': False}`；登录 = 200 + `{'success': True, 'token': ...}`；登录后 `/api/sites` = 200；登出 = 200 + `{'success': True}`；登出后同一 token = 401 且 `check-auth` = `{'authenticated': False}`（**确认撤销本 app 凭据**）；错误登录 = 200 + `{'success': False, 'message': '用户名或密码错误'}`（既有业务失败形状）；无令牌登出 = 200 + `{'success': True}`；登出只撤销该枚 token，另一枚仍 200 | `通过` | `tests/test_py01_app_factory.py::test_PY01A_完整登录登出往返与原始形状一致`、`test_PY01A_错误登录仍是既有业务失败形状`、`test_PY01A_登出无令牌时也返回成功`、`test_PY01A_登出只撤销本次令牌不误伤其它会话` |
| PY01-B | 同一受保护入口分别缺令牌、`Bearer nope`、`Basic abc`；核对路由注册唯一性；核对中间件确实安装 | 缺令牌 = 401 + 「未登录」；无效 token = 401 + 「登录已过期」；`Basic abc` = 401 + 「未登录」；两种失败响应体都不含业务数据；最终 app 的 `(method, path)` 无重复（重复不同实现 = 0）；确证 `login/logout/check_auth` 的 endpoint **就是** `backend/api/auth.py` 的函数对象；未登录访问 `/api/sites/health` = 401（证明中间件在最终 app 上生效，不是只注册了路由没装中间件） | `通过` | `tests/test_py01_app_factory.py::test_PY01B_缺令牌与无效令牌语义保持`、`test_PY01B_受保护接口在缺令牌与无效令牌下都不泄露内容`、`test_PY01B_同一路由没有公开注册与受保护注册两份`、`test_PY01B_鉴权路由由api模块提供且被同一app安装`、`test_PY01B_全局中间件确实挂在最终app上` |
| PY01-C | 虚构 `.env` 与进程环境两种提供顺序；不同 cwd 启动；核对数据根与静态资源根 | 场景 1 仅 `.env`：marker=`from_dotenv`，`NEWAPI_DATA_DIR` 生效，`PROXY=http://dotenv-proxy.invalid:9999`；场景 2 两者并存：marker=`from_process`、数据根与代理均取进程环境值（**进程环境优先**）；场景 3 不同 cwd：`app_deps.data_dir` 跟随 `NEWAPI_DATA_DIR`，`NEWAPI_SITES_FILE` 落在其中，`FRONTEND_DIST` 固定 `…/newapi-checkin-anx/frontend/dist`，仓库根 `.env` 未生成；静态证据：`load_dotenv()` 调用位置 < `DATA_DIR = ` < `PROXY = ` | `通过` | `cmd-05-py01c-config.txt`、`py01c_env_probe.py`；`test_PY01C_进程环境优先于dotenv`、`test_PY01C_dotenv在config常量求值之前加载`、`test_PY01C_数据根由config提供不随cwd漂移`、`test_PY01C_静态资源根独立于数据目录`、`test_PY01C_入口不再自行推导路径` |
| PY01-D | 分开观察（a）导入模块（b）`create_app`（c）进入/退出 lifespan | (a) 导入后入口受管任务数 = 0，未发上游请求、未启动调度；(b) `create_app` 后 startup 调用次数 = 0、登记任务数 = 0；(c) 进入后 startup 恰好 1 次、已登记替身任务未完成，退出后任务已完成且替身 `finally` 收尾已执行、startup 仍为 1 次；`shutdown` 钩子顺序为 `['task-cleaned', 'flush']`（先收束后落盘） | `通过` | `cmd-06-py01de-lifecycle.txt`；`tests/test_py01_app_factory.py::test_PY01D_导入与组装不发请求不启动调度`、`test_PY01D_生命周期启动恰好一次并收束已登记任务`、`test_PY01D_退出时先收束任务再做最终落盘`、`test_PY01D_入口lifespan别名驱动真实app` |
| PY01-E | 顺序创建并关闭两个测试 app/生命周期；核对配置/状态共享与隔离约定 | 两个 app 的 `active_tokens` 与任务表**不是**同一对象；A 退出后 B 的任务表仍为空（无泄漏）；两轮任务互不登记在对方表里、都已结束；在 A 登录得到的 token 在 B 上 `check-auth=False` 且 `/api/sites` = 401（不继承上一次认证状态）；同一 app 顺序进入两次：startup 各一次、两轮之间登记集合清空（不累积） | `通过` | `cmd-06-py01de-lifecycle.txt`；`tests/test_py01_app_factory.py::test_PY01E_两个app的任务不互相泄漏`、`test_PY01E_两个app的登录态互相隔离`、`test_PY01E_入口app与独立app的登录态不共享`、`test_PY01E_顺序进入两次生命周期调度不重复` |

### 兼容性约束核对（recon §8 的 60 个 monkeypatch 名字 + 13 个 Path 常量）

| 核对项 | 方法 | 结果 |
| --- | --- | --- |
| 60 个被 patch 的模块级名字仍可解析 | 逐名 `hasattr(balance_server, name)`（含 61 个实测名字） | 缺失 = `[]` |
| `bs._exit_generation` 仍经 `__getattr__` 可读 | `bs._exit_generation == http.exit_generation()` 且为 int | 通过 |
| `bs.datetime`（`test_newapi_sites.py:348` patch） | `hasattr(bs, 'datetime')` | 存在（入口仍 `from datetime import datetime`，该文件本批未改） |
| 13 个 Path 常量仍是 `Path` | 逐名 `isinstance(..., Path)` | 13/13 为 `Path`（`SITES_FILE`/`AGENTROUTER_SESSIONS_FILE`/`DATA_DIR` 从未是入口属性，与 HEAD 基线一致，非回归） |
| `NewapiSite.accounts_path` / `state_path` 仍无参存在 | `hasattr` + 既有测试通过 | 通过 |
| 13 个可变对象仍是同一别名 | 既有测试直接读写（`active_tokens`/`waf_cache`/`checkin_state` 等）全部通过 | 通过 |

**反空转证据（变异测试）**：为确认测试不是「绿而没测到真实依赖」，本批实施 4 次定向变异并验证测试确实失败：

| 变异 | 内容 | 是否被捕获 |
| --- | --- | --- |
| B | `TaskRegistry.spawn/close` 改用私有快照集合、忽略模块级 `_background_tasks` | 被捕获（`test_兼容_替换_background_tasks_仍改变取消范围` FAILED） |
| C | `credential_source` 改用构造时快照而非现读模块级名字 | 被捕获（4 例 FAILED，含 PY01-A 与凭据 patch 用例） |
| D | `_run_startup_event` 直接调 `_startup_event_impl`、绕过模块级 `startup_event` 名字 | 被捕获（`test_兼容_替换_startup_event_仍替换真实启动` FAILED） |
| A | `_spawn` 直写模块级集合、绕开 `TaskRegistry` | 未捕获 —— 经分析该变异仍按模块名登记、仍满足「替换生效」语义，不构成空转风险；已记录，不视为缺口 |

变异验证后已逐一还原文件，最终哈希见 `versions.txt`。

## 验证命令

工作目录统一为仓库根 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。导入应用前设置虚构 `AUTH_USERNAME=py01-fake-user` / `AUTH_PASSWORD=py01-fake-pass` 与绝对临时 `NEWAPI_DATA_DIR`。每条命令独立执行并即时读取退出码。

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `uv run python -X utf8 -m pytest tests/ -q`（仓库根） | `0` | **370 passed** in 25.6s（= PY-00 基线 340 + 本批新增 30 例）；无 failed、无 skipped | `cmd-01-pytest.txt` |
| `uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | `0` | `All checks passed!`；无任何诊断 | `cmd-02-ruff.txt` |
| `node --test tests/*.mjs`（仓库根） | `0` | `# tests 8 / # pass 8 / # fail 0 / # skipped 0` | `cmd-03-node-test.txt` |
| `git diff --check`（仓库根） | `0` | 仅 4 条 `LF will be replaced by CRLF` 提示（`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`，均为工作树既有状态）；无空白错误 | `cmd-04-git-diff-check.txt` |
| `uv run python -X utf8 docs/reports/PY-00-2026-09-24/route_reconcile.py`（仓库根，隔离 env） | `0` | 显式 52 条、框架 4 条；与 `routes-baseline.json` 的 52 条 (method, path, handler) **完全一致**（missing=[] extra=[]，`EXACT MATCH: True`） | `cmd-08-route-reconcile.json`（本轮实际输出副本）、`cmd-08-route-reconcile.stdout.txt`（脚本控制台输出）、`.note.txt` |
| PY01-C 配置探针（3 个场景） | 见文件内各 `probe exit=` | 见验收结果 PY01-C | `cmd-05-py01c-config.txt`、`py01c_env_probe.py` |
| PY01-D/E 生命周期探针 | `0` | 见验收结果 PY01-D/E | `cmd-06-py01de-lifecycle.txt`、`py01de_lifecycle_probe.py` |
| PY-07 前置：两条入口路径（不占端口） | `0` | `import_from_string('balance_server:app')` → FastAPI、56 路由、lifespan 已设置、是模块级 `app`；`__main__` 分支为 `uvicorn.run(app, host='127.0.0.1', port=8003)`；未调用 `uvicorn.run` | `cmd-07-entry-paths.txt`、`py01_entry_probe.py` |

### 缺失工具、跳过用例与既存错误

- 缺失工具：无（Python/uv/ruff/node 均在位）。
- 跳过用例：pytest 无 skip；`tests/test_waf.py` 是 `pyproject.toml` 明确排除的手动联网脚本（设计如此）。node 无 skipped。
- 前置旧错误：包内无前置 pytest/ruff 失败；PY-00 记录的仓库根 `.env` 写入漏洞已在 PY-00 修复，本批复核未复现。
- 本轮新增错误：pytest/ruff/node/route reconcile 均无新增错误。
- 覆盖率口径未变，既有 336 例基线用例全部保留，无删减、无削弱断言。

## 正确性与实际限制

- 本批是否修改路由、数据格式、凭据用途或运行副作用；若有，依据和兼容方式：
  - **路由**：集合与顺序完全不变（52 条与 PY-00 基线逐条一致）；注册机制由导入时装饰器改为工厂回调 `_register_routes`，所有路由注册在**同一个 app**，不存在公开/受保护两份。
  - **数据格式**：未改。JSON 文件名、字段、`ref` 协议、日期与用量基线均未动。
  - **凭据用途**：未改。本管理器登录令牌仍由 `backend/services/auth.py` 签发、仅内存持有；未引入任何上游凭据的新用途。
  - **运行副作用**：组装阶段（import / `create_app`）**不**发上游请求、**不**启动调度器（PY01-D 证明）。唯一新增副作用是 `backend/config.py` 在导入时多执行一次 `.env` 读取（原本入口也读一次，位置改为更早），行为契约不变。**配置时序修复**使 `.env` 的 `NEWAPI_DATA_DIR`/`HTTPS_PROXY` 从「第二次重启才生效」变为「立即生效」——这是行为变化，已在「独立记录的配置正确性修复」中单列。
- 是否有真实联网验证：**无**。全部验证离线；网络守卫拦截任何真实出网，入口验证用 `import_from_string` 装载与源码级检查，未启动主服务、未占用端口。因此**不宣称任何真实上游可用性、真实签到、真实代理切换已通过**，也不宣称 `python balance_server.py` 已在真实 8003 端口端到端跑通（本机 8003 由用户既有进程持有）。
- 未通过、部分通过和未执行项及原因：**无未通过、无未执行**。PY01-A—E 全部执行且证据齐全。不涉及真实网络/真实站点的部分按 PY-07/M3 边界处理，不属于本阶段缺口。
- 已发现但本批不处理的问题：
  - 数据路径常量仍在 `backend/config.py` 导入时求值，未实现规格 §3 期望的「配置在依赖资源创建前由工厂注入」的完整形态；本批只交付了可注入的 `AppDeps.data_dir` 接缝与入口注入，文件路径常量的搬迁留给后续阶段。已登记为过渡依赖。
  - `pool.shutdown_upstream_pool()` 与 `http.reset_session_pool()` 仍无调用点（PY-07 范围），本批未改。
  - provider 的 5 个入口 hook（session getter ×3、request sender、status cache）仍在导入时安装（PY-03 范围），本批未改。
  - 一次 runpy 探针曾意外触发真实 `uvicorn.run`（因端口已被用户进程占用而未绑定）；已改写探针并在报告中如实记录，未对本机服务造成影响。
- 需要用户决定的具体差异及建议：**无**。本批未触碰任务范围、外部契约、数据迁移或真实资源行为的实质分歧。鉴权状态的取舍已在本报告「鉴权状态设计决策」中说明理由与代价，供编排方复核。

## 回退与阶段结论

- 本批回退方法、前置版本以及数据可读性：本批改动集中在 4 个源文件与 1 个新测试文件：`balance_server.py`（组装/路由注册/鉴权边界）、`backend/app.py`（新增）、`backend/api/auth.py`（凭据取用点）、`backend/config.py`（`.env` 时序）、`tests/test_py01_app_factory.py`（新增）。回退方式为：撤销上述 4 个源文件的改动、删除 `backend/app.py`、`tests/test_py01_app_factory.py` 与 `docs/reports/PY-01-2026-09-24/`。**不使用** `reset --hard`、`clean`、`checkout` 等破坏性操作（本批未执行任何此类命令），不修改 `.git/config`。前置版本为 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`。**数据可读性不受影响**：本批未改任何 JSON 文件名/字段/路径规则，回退后旧数据原地可读；配置时序修复会让 `.env` 的 `NEWAPI_DATA_DIR`/`HTTPS_PROXY` 再次「第二次重启才生效」，但不改数据位置或内容。
- 结论（通过 / 未通过 / 部分通过 / 未执行）：**通过**。PY01-A—E 五个场景全部执行并通过；340 例基线用例零回归；52 条路由与 PY-00 基线逐条一致；60 个 monkeypatch 名字与 13 个 Path 常量全部仍可用；4 次定向变异验证测试确实拦截真实依赖（其中 1 次不构成空转风险，已说明）。
- 该结论是否满足下一阶段前置：PY-02 的硬前置是「PY-01 建立可注入的组装边界且旧入口继续导出可运行 app」。当前已满足：工厂 `backend/app.py::create_app(deps, register_routes)` 可被测试显式注入配置/依赖；`backend/app.py` 不反向 import 入口（无 `import balance_server`，依赖由组合层传入）；入口继续导出可运行 `app`；鉴权路由与中间件已接入最终 app 且状态唯一。**是否开启 PY-02 由编排方按门槛判断，本报告不自动宣称已获授权。**
- 路线图已更新的条目与报告链接：**未更新路线图状态文件**（按任务约束由编排方统一维护）。报告路径：`docs/reports/PY-01-2026-09-24/report.md`。
- 用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围：本批授权范围为 PY-01，**已完成**（含一处配置正确性独立修复）。不据此启动 PY-02 或任何路由搬迁、Go/SQLite/Playwright/前端改版动作。
