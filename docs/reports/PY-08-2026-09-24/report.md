# PY-08 最终验收报告：全量回归、数据兼容、依赖审查与拆分完成门槛

报告日期：2026-09-24。对应[验收规格 §13 PY-08](../../acceptance/python-refactor.md)（PY08-A—F）与 §14（拆分停止条件）。本报告是 M0—M1（PY-00—PY-08）的**最终验收**，包含对前置阶段的独立复验，不重复引用前置报告结论代替证据。

执行者声明：本报告中所有数字均为**本次在最终修订上重新测量**所得；凡与前置报告一致者，均注明由本次命令独立确认。

## 本次范围与版本

- 阶段/工作项：PY-08 最终验收与 Go 前置门槛。执行 PY08-A—F 六项检查、在最终修订上复验 PY00-A、完成一处精确修复与文档收尾。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权。本次只执行 PY-08。允许：全量验证、证据补齐、精确修复、文档收尾。**不做**：Go/SQLite/Playwright、前端改版、M2 及以后任何功能、部署模式改动。**未开始 M2**。
- 前置验收报告及结论（本次逐份复核报告文本并独立复验关键项）：

  | 阶段 | 报告 | 报告结论 | 本次复验 |
  | --- | --- | --- | --- |
  | PY-00 | [report.md](../PY-00-2026-09-24/report.md) | **部分通过**（PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞记部分通过） | **在最终修订上重跑 PY00-A：通过**（见 PY00-A 复验节） |
  | PY-01 | [report.md](../PY-01-2026-09-24/report.md) | 通过 | 确认：`backend/app.py` 工厂 + `AppDeps` + `TaskRegistry`；`create_app` 是唯一建 app 处 |
  | PY-02 | [report.md](../PY-02-2026-09-24/report.md) | 通过 | 确认：四类账号/站点仓储与往返；`active_accounts` 口径唯一 |
  | PY-03 | [report.md](../PY-03-2026-09-24/report.md) | 通过 | 确认：provider hook 归 `backend/upstream.py`，扫描无 lambda/入口函数 |
  | PY-04 | [report.md](../PY-04-2026-09-24/report.md) | 通过 | 确认：缓存同一性（4 组 `is` 断言）；明文缓存 key 历史不足仍在（见「已发现但不处理」） |
  | PY-05 | [report.md](../PY-05-2026-09-24/report.md) | 通过 | 确认：签到状态/记录/取消保留在本次生命周期探针中被独立复现 |
  | PY-06 | [report.md](../PY-06-2026-09-24/report.md) | 通过 | 确认：用量 `used0` 基线与快照/flush 在本次数据与生命周期探针中复现 |
  | PY-07 | [report.md](../PY-07-2026-09-24/report.md) | 通过 | 确认：52 条路由注册集合逐条一致；资源收尾报告 `pool/sessions` 结构在本次独立探针中复现 |

- 开始与最终代码提交/未提交改动标识：`HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`（分支 `codex/python-refactor-deepseek`，与规格 §2 静态起点一致，本次用 `git rev-parse HEAD` 核对）。**PY-00—PY-08 的全部改动仍未提交**，本批未提交、未推送、未改动 `.git/config`、未重启主服务。
- 当前源码副本的变更文件摘要或哈希（最终修订，全部哈希见同目录 `hashes.txt`）：
  - `balance_server.py`：sha256 `9ead2c7c3fc55b36c6f5069ffe6c6e3dd393963dcd7a9a68623c31ad7755acb4`，**1852 行**（PY-00 起点 4253 行）。
  - `backend/`：**35 个 Python 文件、7639 行**（PY-00 起点 19 个文件、1526 行）。
  - `tests/`：28 个 `test_*.py`（其中 10 个为本批新增的 `test_py0*.py`）+ 8 个 `test_*.mjs`；`tests/conftest.py` 本批修改（`+54 / -0`）。
  - 已跟踪文件的改动：`balance_server.py`、`backend/{api/auth,config,infra/http,infra/pool,providers/anyrouter}.py`、`tests/conftest.py`（`git diff --stat`：11 个文件，+1413/−3444，其中入口净减 2401 行）。
  - 新增（未跟踪）：`backend/{app,checkin,monitor,query,static_site,system,upstream,usage_schedule}.py`、`backend/repositories/*`、`backend/services/{accounts,keys}.py`、10 个 `tests/test_py0*.py`、`docs/reports/PY-0*/`、`docs/acceptance/`、`docs/adr/` 等。
  - **非本批产生且未触碰**：`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`（PY-00 已登记；mtime 分别为 2026-09-24 10:24 / 09-21 11:54 / 09-24 10:33，均早于 PY-00 开始时刻）。
- 执行日期、系统、Python/Node/包管理器与依赖版本（见 `env.txt`）：
  - 2026-09-24（+08:00）；`MINGW64_NT-10.0-26200`（win32 10.0.26200 x64），Git Bash 5.2.37。
  - Python 3.12.11、uv 0.11.30、Node v22.22.3、pnpm 11.25.0、Git 2.48.1.windows.1。
  - fastapi 0.128.0、starlette 0.50.0、uvicorn 0.40.0、curl-cffi 0.15.0、pydantic 2.12.5、python-dotenv 1.2.1、httpx 0.28.1、pytest 9.0.2、pytest-mock 3.15.1、ruff 0.14.14；前端 eslint 10.6.0、vite 8.2.2、typescript ^6.0.2。
- 实际工作目录、验证副本、临时数据目录、测试端口：
  - 工作目录 / 验证副本：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`（本工作树即验证副本，含全部未提交改动）。
  - 对照副本：`C:/Users/ytz/AppData/Local/Temp/py08/head`（`git archive HEAD` 解出的**重构前**基线，仅用于 HEAD 对照）与 `C:/Users/ytz/AppData/Local/Temp/py08/final`（最终修订的源码副本，仅用于敌意环境与同静态条件的对照）。
  - 临时数据目录：全部为 `C:/Users/ytz/AppData/Local/Temp/py08/data-*` 绝对路径（通过 `NEWAPI_DATA_DIR` 注入），另有 pytest `tmp_path`。
  - 测试端口：**未占用任何端口**（含 8003 与 8004）。全部 HTTP 用例走进程内 ASGI 传输（`TestClient`），未启动主服务、未探活 8003。
  - 证据目录：`docs/reports/PY-08-2026-09-24/`。

## 完成内容与边界

本阶段**未迁移任何业务、未改任何业务语义**；工作内容为六项独立验证、一处精确修复与文档收尾。

| 编号 | 检查内容 | 本次做法（独立实现） | 结论 | 证据 |
| --- | --- | --- | --- | --- |
| PY08-A | 最终路由对账 + HTTP 契约 | 自写 `py08_routes_probe.py`（静态转录规格 §2 的 52 条 + 读取 PY-00 基线 JSON + 枚举实际注册集合三方比对；再用 AST 求出每条路由应调用的域模块，运行时按模块包记录器验证真实分发）与 `py08_contract_probe.py` + `py08_contract_diff.py`（HEAD 与最终修订跑**同一份** 63 条请求，逐字段比对业务响应） | 通过 | `cmd-10-py08-routes.txt`、`cmd-11-py08-contract-diff.txt`、`py08-contract-{head,final}.json` |
| PY08-B | 状态所有权表 + 依赖扫描 + 入口审阅 | 自写 `py08_ownership_probe.py`：18 组导入期 + 4 组运行期 `is` 同一性断言；AST 反向引用扫描；17 个下层模块的子进程单独导入；provider/服务保存对象的 `__module__`/`__globals__`/闭包检查；反空转哨兵经真实 HTTP 验证；产品代码 AST 扫描（建 app / 注册路由 / `__file__` 推导路径 / 直接写盘） | 通过 | `cmd-12-py08-ownership.txt` |
| PY08-C | 同一份虚构数据副本前后读取 + 回退演练 | 自写 `py08_data_probe.py`：golden 副本 → 工作副本 → 真实 lifespan → 读/改/再读（配置整份覆盖、账号读改写、站点确认签到、用量快照、签到设置）→ 逐项断言文件名/identity/日期/基线/排序/过滤/配置 → 只用 golden 覆盖临时目录做回退演练；HEAD 与最终修订各跑一次并**比对数据文件内容** | 通过 | `cmd-13-py08-data.txt`、`snapshot-c-{head,final}.json` |
| PY08-D | 全量回归、Ruff、类型、构建、lint | 规格 §5 六条命令逐条执行并单独记录退出码；ESLint 与 PY-00 基线 JSON **逐条机器比对**；前端 `tsc -b` 由构建覆盖；构建前后比对主工作区 `frontend/dist` 的哈希与 mtime | 通过 | `cmd-01-pytest.txt`、`cmd-01b-pytest-final.txt`、`cmd-02..06-*`、`cmd-15-eslint-json.txt`、`eslint-json.json` |
| PY08-E | 完整生命周期、并发成功保留与磁盘读回 | 自写 `py08_lifecycle_probe.py`：真实 lifespan（两圈）→ 启动补签真实跑 6 账号并发签到（4 成功/1 失败/1 在途）→ 在途时取消 → 校验内存与磁盘保留、在途账号不被伪成功 → 异常站点整轮收尾 → 退出后任务清空与资源收尾 → 独立进程磁盘读回 → 3 线程 9 个真实 Session 的关闭核对 | 通过 | `cmd-14-py08-lifecycle.txt`、`py08e-report.json` |
| PY08-F | 源码与测试变更审查、文档与回退记录 | 逐项核对 `git status`/`git diff`：每个改动映射到阶段；**无删除的测试、无删除的断言、无 skip 标记**（命令输出为空）；`tests/conftest.py` 改动为 `+54/-0`（纯新增隔离防护）；登记本文档与回退方法 | 通过 | 本报告「变更审查」与「回退」节；`git diff` 原始输出 |

### 本阶段唯一的代码改动（精确修复，测试侧）

PY08-D 的「修改的文件范围 lint 无新问题」检查发现：本批新增的测试文件存在 **5 处 Ruff 诊断**（4 处 `F401` 未使用导入 + 1 处 `I001` 导入排序空白行；`tests/test_py00_isolation.py` 1 处、`tests/test_py01_app_factory.py` 3 处、`tests/test_py02_repositories.py` 1 处）。规格 §5 的门槛命令只检查 `backend/` 与 `balance_server.py`，因此这些诊断此前未被门槛覆盖。

处理方式：按规格 §13「允许：精确修复」用 `uv run ruff check --fix --select F401,I001` 修掉这 5 处，改动仅限**未使用的 import 语句与一个多余空行**，不改任何断言、不改测试逻辑、不新增/删除用例。

| 文件 | 修复前 sha256 | 修复后 sha256 | 改动内容 |
| --- | --- | --- | --- |
| `tests/test_py00_isolation.py` | `de9dcdaa…` | `089f83a6…` | 删除未使用的 `import asyncio` |
| `tests/test_py01_app_factory.py` | `65a943db…` | `56e8e1fd…` | 删除未使用的 `import json`、`from datetime import datetime`、`from backend.services import usage as usage_service` |
| `tests/test_py02_repositories.py` | `20cbf821…` | `a644d5e6…` | 删除一处多余空行（`I001`） |

修复后 `ruff check tests/` 退出码 0；这三个文件 `pytest` 单跑 57 passed；全量 522 passed 不变（修复前后各跑一次，见「验证命令」）。

### 保留的兼容转发与状态所有者（本批未迁移，如实保留）

- 入口仍保留 PY-07 登记的兼容转发与组合层状态对象。本次**未逐条复核「158 个薄转发」这个数字本身**，而是用另一种方法独立确认它要保证的性质：入口 177 个模块级函数中，**161 个 ≤2 条语句**（160 个恰为 2 条、1 个为 1 条），其余为 3/4/5 条语句，仅 `_startup_event_impl` 为 14 条；无任何直接写盘调用；仅 1 处循环（`_register_routes` 的路由表遍历）；模块级字面量容器 8 个（全部为组合层状态）；下层反向引用为 0（`cmd-12-py08-ownership.txt`）。**「158」这一计数本身在本次证据中标记为未独立复核。**
- 状态对象仍建在组合层（入口），各域按模块名现读同一对象：本次 18 组导入期 + 4 组运行期同一性断言全部为 `True`，且运行一次请求/缓存保存加载之后再比一次仍成立（防止「重新赋值造成新旧状态分裂」）。

## 验收结果

### PY00-A 在最终修订上的复验（前置缺口补齐）

规格 §6 对「前置报告标部分通过」的处理是「补前置验证或报告阻塞」，禁止「直接把状态改成通过」。本次在最终修订上重跑 PY00-A 的全部观察项，证据全部为**本次新采集**：

| 观察项 | 本次输入与动作 | 实测结果 | 结论 | 证据 |
| --- | --- | --- | --- | --- |
| 不创建真实 `.env` | 全量 pytest（工作树根） | 运行前后仓库根目录列表逐项相同，`.env` 始终不存在；仓库内最近 10 分钟被写入的文件只有 PY-07 报告（无数据文件、无 `.env`） | 通过 | `cmd-01-pytest.txt`、根目录 before/after 对照 |
| 不创建真实 `.env`（敌意环境） | 在**源码副本**里清空 `AUTH_USERNAME`/`AUTH_PASSWORD`/`NEWAPI_DATA_DIR`/`*_PROXY` 后跑全量 | 522 passed，退出码 0；副本根**未生成** `.env`，工作树也未生成；副本根无任何新数据文件（仅缓存目录） | 通过 | `cmd-09-py00a-hostile-pytest.txt` |
| 导入前设虚构认证 + 绝对临时数据目录；导入不写盘、不出网 | `py08_py00a_probe.py`（自写）：导入前注入，替换 `curl_cffi` Session 出口、`socket.connect`、`getaddrinfo` 为守卫（回环放行）后 `import balance_server` | `.env` 未生成；导入期出网尝试 `{session_request:0, connect:0, getaddrinfo:0}`；登录态与密码等于虚构值 | 通过 | `cmd-08-py00a-reverify.txt` |
| 隔离面清点（含 PY-02/03/06/07 新增模块） | 同上探针：枚举入口上全部 `Path` 属性 | 11 个数据路径名（含 `AGENTROUTER_SESSION_FILE`）**全部**落在注入的临时目录内，2 个静态路径（`FRONTEND_DIST`、`LEGACY_INDEX`）指向代码树，`backend.config.DATA_DIR` = 注入目录 | 通过 | 同上 |
| 无上游/代理请求；守卫异常清晰失败 | 同上探针：组装 app + 请求 `/`、未知 API、真实 `bs.get_waf_cookies()` | app 组装与请求期间出网尝试为 0（登录、`/`、未知 API 均正常返回业务响应）；真实上游链被守卫拦下时抛 `GuardedNetworkAccess`（**继承 `BaseException`**，未被子系统 `except Exception` 吞掉）；conftest 的 `NetworkAccessInTest` 同为目标为 `BaseException` 且不是 `Exception` 子类 | 通过 | 同上 |
| 进入 lifespan 时的上游尝试归属明确 | 同上探针（附注） | 今日无快照时启动补快照链会**尝试**取 WAF cookies（既有基线行为，PY-06 已记录）；本次被守卫拦下 1 次，无真实出网 | 通过（行为有明确归属） | 同上 |

**PY00-A 复验结论：`通过`（本次复验，非沿用 PY-00 结论）。** 原部分通过的原因（导入 `balance_server` 触发 `auth_service.load_credentials()` 追加写入仓库根 `.env`）在最终修订上**不再复现**：正常全量与敌意环境全量均不生成 `.env`，且导入期零出网。原缺口由 PY-00 的 fixture 修复闭合，本次修复后新增模块（PY-02/03/06/07）未重新引入该漏洞。

### PY08-A—F 结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY08-A（路由集合） | 枚举最终 app 的 `APIRoute`，与规格 §2 手工转录 52 条及 PY-00 `routes-baseline.json` 三方比对 | 注册 **52** 条 = API 50 + 页面 2；**重复 0**；对规格与基线均**无缺失、无多余**；handler 名逐条与基线一致（错配 0）；批次数 3/11/1/3/19/12/3 与规格合计一致；catch-all 最后注册；框架路由 4 条单列（`/openapi.json`、`/docs`、`/docs/oauth2-redirect`、`/redoc`），与 PY-00 基线相同 | 通过 | `cmd-10-py08-routes.txt`（`routes` 段） |
| PY08-A（新 app 实际调用服务而非旧入口） | 对每条路由的 endpoint 做 AST 分析求「应调用的域模块」，再把这些域模块的函数包记录器（委派原实现）后按真实 HTTP 打全部 52 条 | **52/52** 条请求都进入了域模块函数（`routes_with_no_domain_call = []`）；静态期望的模块全部命中（`routes_missing_expected_module = []`）；例：站点账号走 `backend.services.accounts`、签到走 `backend.checkin`、页面走 `backend.static_site`、代理信息走 `backend.system` | 通过 | `cmd-10-py08-routes.txt`（`static_forward_targets`、`runtime_dispatch`） |
| PY08-A（业务响应一致 = 与重构前 HEAD 对比） | HEAD 副本与最终修订各跑同一份请求清单（63 条：52 条路由 + 登录/鉴权/错方法/未知路径），同一虚构数据、同一组替身、同一固定时钟；规范化后逐字段比对 | **路由集合完全一致**（52 条方法/路径/handler 名一致；三条鉴权路由的 `handler_module` 按迁移从 `balance_server` 变为 `backend.api.auth`，属已登记迁移）；**63/63 条响应逐字段一致（差异 0）**；替身调用计数逐条相同（13 个替身）；两轮均 0 次真实出网。仅豁免显式列出的动态键（随机 `token`、观测时刻 `time` 等），账号身份、日期、额度、排序、错误字段全部参与比较 | 通过 | `cmd-11-py08-contract-diff.txt`、`py08-contract-{head,final}.json` |
| PY08-B（状态所有权） | 18 组导入期 + 4 组运行期对象同一性断言（`is`，非值比较）；重复状态扫描 | 全部 `True`：登录态 = `app.state.active_tokens`；任务表 = 工厂 `TaskRegistry`；`waf_cache` 三处同一对象；密钥列表/明文缓存与入口别名同一对象；上游会话、用量、健康、线程池、出口代数、Session 取用、签到状态、出口锁、探测缓存、配置常量均唯一；运行一次请求/缓存存取后再比一次仍成立；`backend` 内无第二个 `checkin_state` | 通过 | `cmd-12-py08-ownership.txt` |
| PY08-B（依赖扫描） | AST 扫 `backend/**` 的 import/`__import__`/`import_module`/字符串；17 个下层模块**子进程单独导入**；provider/服务保存对象的 `__module__`/`__globals__`/闭包检查 | 反向引用 **0 命中**；17/17 模块单独导入均 `reverse_loaded = False` 且退出码 0；4 个函数钩子（三处 `_session_getter`、`_request_sender`）的 `__module__` 均为 `backend.upstream`（**不是**入口函数），`status_cache` 是共享 dict；闭包中出现的入口引用只有 `_owner` **模块引用**（按名现读用），无入口业务对象；**反空转探针**：重绑入口 `query_balance_newapi` 后经真实 HTTP 请求站点查询，响应中出现哨兵值 `SENTINEL-NOT-A-SNAPSHOT` | 通过 | 同上 |
| PY08-B（入口审阅 / 无第二个巨型入口） | 对入口与 `backend/**` 做 AST 扫描（建 app、注册路由、`Path(__file__)` 推导、直接写盘、函数规模、模块级容器） | 创建 FastAPI app 的只有 `backend/app.py`（工厂）；`add_api_route` 只出现在 `balance_server.py`；`Path(__file__)` 推导路径只在 `backend/config.py`；入口**无任何直接写盘调用**；入口最大函数 `_startup_event_impl` 14 条语句（无循环、无写盘）；最大模块为 `backend/checkin.py`（1974 行，**无 app、无路由注册、无路径推导**），入口 1852 行 —— 不存在第二个「巨型入口」 | 通过 | 同上（`entry_review`） |
| PY08-C（同一份虚构数据副本前后读取） | golden 副本 → 工作副本 → **真实 lifespan** → 读/改/再读：配置整份覆盖（GET→合并→POST 路径）、站点账号读改写、浏览器确认签到、用量快照、签到设置 | 22 项断言全部为真：文件名集合前后不变（无改名/新桶）；站点账号顺序与名称保留、原 identity 不变、`disabled` 字段未丢；**重复 name 的保存被整体拒绝且文件未变**（既有口径）；站点 B 同名账号未被站点 A 覆盖；昨日用量逐字段未变、`base` 保留；`used0` = 当天首次观测值（规格 PY06-B 口径）；签到状态日期保留、已确认成功记录仍绑定原身份、幂等（后到的重复确认不改写已签成功）、新确认记录带 `confirmed_by_frontend` 来源标记；历史日志未丢；配置未参与变更的 `email`/`monitor`/自定义字段逐字段相同。**HEAD 与最终修订的改动后数据文件内容（含 `daily_usage.json`、站点状态、`saved_config.json`）完全相同**（0 个差异文件） | 通过 | `cmd-13-py08-data.txt`、`snapshot-c-{head,final}.json` |
| PY08-C（回退演练） | 只用 golden 复制覆盖**临时工作目录**，再用真实 app 读取；同时比对本仓库根在演练前后的文件列表与 JSON 哈希 | 回退后逐文件哈希与 golden 完全一致；读回值等于改动前（配置账号、站点账号、状态记录、昨日用量）；**仓库根文件列表与 JSON 哈希前后完全相同**（`file_list_same=true`、`json_hashes_same=true`），回退**未覆盖任何真实数据** | 通过 | 同上（`rollback`、`repo_root_unchanged`） |
| PY08-D（全量回归 / Ruff / 类型 / 构建 / lint） | 规格 §5 六条命令 + 前端 ESLint JSON 逐条比对 + 主工作区 dist 对照 | pytest `0`（522 passed）、ruff `0`（All checks passed）、node `0`（8/8）、build `0`（`tsc -b && vite build` 成功）、lint `1`（**与 PY-00 基线逐条一致**：2 error + 3 warning，新增 0、消失 0）、`git diff --check` `0`；**类型检查由前端 `tsc -b` 覆盖**（Python 侧本仓未配置 mypy/pyright，见「限制」）；主工作区 `frontend/dist` 的文件哈希与 mtime 构建前后未变 | 通过 | `cmd-01..06-*`、`cmd-15-eslint-json.txt`、`eslint-json.json` |
| PY08-E（完整生命周期 + 并发成功保留 + 磁盘读回） | 真实 lifespan 两圈；启动补签路径真实跑站点 6 账号并发签到（替身：4 成功 / 1 失败 / 1 在途阻塞）；在途时取消本轮任务；另一站点账号在替身中抛异常 | 25 项断言全部为真：启动后三个调度器**各登记一次**；同一站再次 start 被拒绝（同时刻只有一轮）；**观测到同时在途 7 个签到调用**（6 站点账号 + 另一站点并发轮），证明并发而非串行；取消后 `running=false` 且有 `finished_at`，**磁盘保留 a1—a4 已成功、a5 失败、a6 仍在途（未被伪造成成功）**，已成功账号用量已落盘；异常站点整轮收尾（`running=false`、账号保持待签到、日志留痕，未标成功）；退出后受管任务清空、`release_resources()` 报告 pool drained；**第二圈可重新组装**（调度器再各登记一次、慢账号放行后整轮完整跑完 a6 记为成功、退出后任务再次清空）；**独立进程磁盘读回**通过真实 `load_newapi_checkin_state`/`load_usage_data` 读出同一状态与用量；另用 3 个线程创建 9 个真实 Session，收尾报告 `sessions.closed=9`、注册表归零、池可重建 | 通过 | `cmd-14-py08-lifecycle.txt`、`py08e-report.json` |
| PY08-F（变更审查） | `git status`/`git diff` 逐项核对；检查删除文件、删除断言、跳过标记、conftest 改动方向 | 无删除文件（`git diff --diff-filter=D` 空）；全工作树 diff 中**无被删除的 `assert`/`expect(`**、**无被删除的测试函数**；`tests/` 下无 `skip`/`xfail` 标记；`tests/conftest.py` 为 `+54/-0`（仅新增导入期防护与 `.env` 目标隔离 fixture）；改动的每个文件都能映射到阶段（conftest→PY-00、auth/config→PY-01、anyrouter/http/pool→PY-03/PY-07、入口→全批、三个测试文件→本阶段的精确修复）；未实施项在「限制」节如实列出 | 通过 | 本报告 + `git diff` 原始输出 |

### 已知历史不足的复核（本批不改，按要求携带）

| 项 | 本次复核 | 状态 |
| --- | --- | --- |
| 明文 key 缓存键 `ref:token_id` 不含账号名 | 亲自读代码确认：`backend/services/keys.py` 的读写/失效三处均用 `f'{ctx.ref}:{r["id"]}'`（第 628/663/682/1049 行）；`ref` 含账号下标，同站同名换身份或删除重排后，指向同上游 token id 的 ref 可能取到上一账号的明文 | 登记为**历史不足（重构前 HEAD 即存在）**，按规格 §9「M2 再独立改变策略」不在本批修 |
| 签到状态 `mode` 保留上一轮的模式 | 亲自对比：最终版 `backend/checkin.py:955` 为 `st.get('mode') or 'slow'`，HEAD 为 `checkin_state.get('mode') or 'slow'`（HEAD 第 1999 行）——语义相同，非本批引入 | 登记为与 HEAD 一致的既有语义，不修 |

## 验证命令

工作目录统一为仓库根。规格 §5 六条命令逐条独立执行、即时读取退出码（未用管道吞码），另有本阶段补充命令。

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `uv run python -X utf8 -m pytest tests/ -q`（仓库根） | **0** | **522 passed in 69.0s**；无 failed / 无 skipped / 无挂起；运行前后**未生成** `.env`（PY00-A 复验项） | `cmd-01-pytest.txt`（本次精确修复前）与 `cmd-01b-pytest-final.txt`（修复后，同 522 passed） |
| `uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | **0** | `All checks passed!` | `cmd-02-ruff.txt` |
| `node --test tests/*.mjs`（仓库根） | **0** | `# tests 8 / # pass 8 / # fail 0 / # skipped 0` | `cmd-03-node.txt` |
| `pnpm --dir frontend build`（仓库根） | **0** | `tsc -b && vite build` 成功，`✓ built in 929ms`；仅既有 chunk>500kB 体积提示。构建前后主工作区 `frontend/dist` 哈希与 mtime **未变** | `cmd-04-pnpm-build.txt` |
| `pnpm --dir frontend lint`（仓库根） | **1** | `✖ 5 problems (2 errors, 3 warnings)`，与 PY-00 基线**逐条一致**（新增 0、消失 0）：error `accounts-page.tsx:151:5`、`sites-page.tsx:71:5`（`react-hooks/set-state-in-effect`）；warning `badge.tsx:36`、`button.tsx:57`（`react-refresh/only-export-components`）、`sites-page.tsx:29`（`react-hooks/exhaustive-deps`）。未关闭规则、未换版本 | `cmd-05-pnpm-lint.txt` |
| `git diff --check`（仓库根） | **0** | 仅 4 条既有 `LF will be replaced by CRLF` 信息（README/REFACTOR_NOTES/两个 docs），无空白错误 | `cmd-06-git-diff-check.txt` |
| `uv run ruff check --no-fix tests/`（补充：本批修改文件范围 lint） | **0** | `All checks passed!`（精确修复后；修复前为 5 处 F401/I001，见上） | `cmd-07-ruff-tests.txt` |
| `uv run python -X utf8 docs/reports/PY-08-2026-09-24/py08_py00a_probe.py <副本> <临时数据目录>` | **0** | PY00-A 复验：`.env` 未生成、导入期 0 出网、11 个数据路径全在临时目录、守卫清晰失败 | `cmd-08-py00a-reverify.txt` |
| `env -u AUTH_USERNAME -u AUTH_PASSWORD -u NEWAPI_DATA_DIR … pytest tests/ -q`（源码副本根，敌意环境） | **0** | 522 passed；副本根与工作树均**未生成** `.env`，无新数据文件 | `cmd-09-py00a-hostile-pytest.txt` |
| `… py08_routes_probe.py <工作树> <临时数据目录> <PY-00 基线 JSON>` | **0** | PY08-A：52 条无重复/无缺失/无多余，handler 一致，52/52 走域模块，guard 拦下 17 次尝试、0 次真实出网 | `cmd-10-py08-routes.txt` |
| `… py08_contract_diff.py py08-contract-head.json py08-contract-final.json` | **0** | PY08-A：路由集合一致、63/63 响应逐字段一致（差异 0） | `cmd-11-py08-contract-diff.txt` |
| `… py08_ownership_probe.py <工作树> <临时数据目录>` | **0** | PY08-B：18+4 组同一性全真、反向引用 0、17/17 子进程无反向加载、入口无写盘、无第二个巨型入口 | `cmd-12-py08-ownership.txt` |
| `… py08_data_probe.py <工作树> <工作目录> <golden> <报告 JSON>`（HEAD 与最终各一次） | **0 / 0** | PY08-C：22 项断言全真、回退哈希与读回值一致、仓库根未变；HEAD 与最终改动后数据文件完全一致 | `cmd-13-py08-data.txt`、两版 `snapshot-c-*.json` |
| `… py08_lifecycle_probe.py <工作树> <临时数据目录> <报告 JSON>` | **0** | PY08-E：25 项断言全真（并发 7、取消保留、异常收尾、两圈生命周期、独立进程读回、9 个 Session 关闭） | `cmd-14-py08-lifecycle.txt`、`py08e-report.json` |
| `node frontend/node_modules/eslint/bin/eslint.js . -f json`（frontend 目录） | **1** | 与基线逐条比对的机器证据（`exact_match: true`） | `cmd-15-eslint-json.txt`、`eslint-json.json` |

**缺失工具、跳过用例与既存错误**：
- 缺失工具：无（Python/uv/ruff/node/pnpm/eslint 均在位）。
- 跳过用例：pytest 无 skip；`tests/test_waf.py` 是 `pyproject.toml` 明确排除的手动联网脚本（既有设计）；node 无 skipped。
- 前置旧错误：前端 ESLint 5 项（含 2 error）为既有基线，逐条保留说明、无新增；本批修改文件范围（`tests/`）在精确修复后 lint 干净。
- 本轮新增错误：无。

## 正确性与实际限制

- **本批是否修改路由、数据格式、凭据用途或运行副作用**：
  - 路由：`(method, path, handler 名)`、注册顺序、总数 52 **未变**（PY08-A 与 HEAD 对比逐条一致；三条鉴权路由的 handler 归属按 PY-01 迁移为 `backend.api.auth`，外部契约不变）。
  - 数据格式：JSON 文件名与字段契约未变；本次数据探针证明 HEAD 与最终修订**改动后写出的数据文件完全相同**。
  - 凭据用途：未新增请求头或凭据类型；探针与报告只使用虚构账号、虚构 PAT/cookie/密码。
  - 运行副作用：本阶段**未改任何产品代码**；唯一代码改动是测试文件的未使用导入清理（不进入运行路径）。
- **是否有真实联网验证：没有。** 全程使用替身 + 网络守卫（回绕回环放行、其余抛 `BaseException`），未启动服务、未占用端口、未探活 8003。因此结论严格限定为「离线行为与重构前一致」，**不构成**对真实 anyrouter/agentrouter/通用站点请求、真实代理切换、真实 SMTP 发信或真实前端构建产物服务行为的验证。真实站点的浏览器验收属 M3。
- **未通过、部分通过和未执行项及原因**：无「未通过」、无「部分通过」、无「未执行」——PY08-A—F 与 PY00-A 复验均已执行且有本次证据。以下为边界说明（描述既有性质，不是本阶段缺口）：
  1. **「158 个兼容转发」计数未独立复核**：本次用另一种方法确认了「薄入口」性质（无业务实现、无写盘、无独立状态、无反向依赖），但没有逐条重数 PY-07 的 158 行清单。若需要该计数本身作为合同，应回到 `cmd-10-py07-compat.txt` 复核。
  2. **Python 侧类型检查未执行**：本仓未配置 mypy/pyright（`pyproject.toml` 与依赖中都没有），PY08-D 的「类型」由前端 `tsc -b`（构建的一部分）覆盖。这是环境事实，不是跳过。
  3. **`/api/waf/warmup` 的批次归属是文档层歧义**：规格 §2 把它列在「WAF / PY-03」分组（`per_py_counts` 亦为 PY-03:1），任务书把它算作 PY-07 的三条之一。本次路由探针按规格 §2 记账：PY-03 1 条、PY-07 3 条，合计 52；**不强行凑数**，请编排方在路线图口径上统一（不影响实现）。
  4. **资源收尾的数字语境**：PY08-E 的 Session/pool 关闭证据来自专门构造的 3 线程 9 Session 场景（`closed=9`）；在替身参与的签到轮里 Session 数为 0（因为从未创建真实 Session），报告不把「0 关闭」当作收尾成功证据。
- **已发现但本批不处理的问题**：
  1. 明文 key 缓存 key 不含账号名（历史不足，M2 再改）——本节上方已复核登记。
  2. 签到状态 `mode` 保留上一轮模式（与 HEAD 一致）。
  3. 入口仍保留兼容转发与组合层状态对象（PY-07 已逐条登记理由）；削减它们需要先改造既有测试的 monkeypatch 目标与 conftest 重定向，属独立工作。
  4. `config` 与数据路径仍在导入时求值（工厂注入路径对象的完整形态未做，PY-07 已登记）。
- **需要用户决定的具体差异及建议**：
  1. `/api/waf/warmup` 的批次归属口径（文档层，建议按规格 §2 = PY-03）。
  2. 是否在 M2 前安排「削减入口兼容转发 / 组合层状态对象」的独立议题（涉及测试改造）。
  3. 是否需要为 Python 侧引入类型检查器（当前无，属新工具链决策，不在本批范围）。

## 回退与阶段结论

- **本批回退方法、前置版本以及数据可读性**：
  - PY-08 本身只新增报告与验证脚本、并做了一处测试侧精确修复。回退本阶段 = 删除 `docs/reports/PY-08-2026-09-24/`，并把 `tests/test_py00_isolation.py`、`tests/test_py01_app_factory.py`、`tests/test_py02_repositories.py` 还原到修复前哈希（`de9dcdaa…` / `65a943db…` / `20cbf821…`）。
  - 回退整个 PY-00—PY-08 批次 = 丢弃工作树改动：把 `balance_server.py`（还原为 HEAD 的 4253 行版本）、`backend/api/auth.py`、`backend/config.py`、`backend/infra/http.py`、`backend/infra/pool.py`、`backend/providers/anyrouter.py`、`tests/conftest.py` 还原到 `HEAD = 29226ab6…`，删除本批新增的 `backend/{app,checkin,monitor,query,static_site,system,upstream,usage_schedule}.py`、`backend/repositories/*`、`backend/services/{accounts,keys}.py`、`tests/test_py0*.py`（10 个）与 `docs/reports/PY-0*/`。
  - **不使用** `git reset --hard` / `git clean` / `git checkout -b` / `git stash`，不改 `.git/config`，不重启主服务、不触碰 8003。数据可读性：本批**未改任何 JSON 文件名/字段、未迁移数据、未写真实数据目录**；PY08-C 的数据探针与回退演练证明「用文件副本回退即可，且不需要覆盖真实数据」。回退后唯一被放弃的是 PY-07 之前记录的既有不足（上游 Session/线程池退出无收尾）与 PY-00 的隔离 fixture 防护。
  - 回退演练的实际证据：PY08-C 中「只用 golden 复制覆盖临时目录 → 读到改动前原始值 → 仓库根文件列表与 JSON 哈希不变」。
- **结论（通过 / 未通过 / 部分通过 / 未执行）**：**通过**。
  - PY08-A—F 六项全部执行并有本次独立证据（其中 PY08-A 含与重构前 HEAD 的 63/63 响应逐字段一致，PY08-B 含 18+4 组所有权同一性与 0 反向引用，PY08-C 含跨版本数据文件一致与回退演练，PY08-D 含六条命令退出码与 ESLint 基线逐条一致，PY08-E 含并发/取消/异常/两圈生命周期/独立进程读回，PY08-F 含无删除测试与断言）。
  - **PY00-A 在最终修订上复验为 `通过`**（本次新证据：正常与敌意环境全量均不生成 `.env`，导入期 0 出网）。因此 PY-00 的前置缺口已补齐；PY-00 报告里的 `部分通过` 结论按规格 §6「补前置验证」处理，**不修改原报告文本**，以本报告的复验证据为准。
- **该结论是否满足 Go 前置门槛**：**满足。** 规格 §13 要求「只有 A—F 全部有充分证据且通过，路线图 PY-08 才能标记完成；部分通过不满足 Go 启动条件」——本次 A—F 全部通过，PY00-A 缺口已在本修订上复验补齐。因此**路线图可将 PY-08 标记为完成，Go/SQLite（M6/ARCH/MIG）的硬前置已满足**。注意：满足前置 ≠ 获得开工授权；是否开始 Go 由用户任务范围决定。
- **用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围**：M0—M1（PY-00—PY-08）**已完成**（PY-08 为最后一项）。**不据此启动 M2、Go、SQLite、Playwright、前端改版或部署模式改动**；本报告交付后停止。

## 路线图应记录的条目（供编排方回写，本报告不直接改路线图）

`docs/development-roadmap-go-sqlite.md` §9.1.1「Python 拆分」表的建议状态（**由编排方执行**，本节只是建议文本）：

| 编号 | 建议记录 |
| --- | --- |
| PY-00 | **部分通过**（PY00-A 缺口已由 PY-08 在最终修订上复验为通过；缺口为交付前曾存在、已修复的 `.env` 写入隔离漏洞）。证据：`docs/reports/PY-00-2026-09-24/report.md` + `docs/reports/PY-08-2026-09-24/report.md` PY00-A 复验节 |
| PY-01 | **通过**。证据：`docs/reports/PY-01-2026-09-24/report.md` |
| PY-02 | **通过**。证据：`docs/reports/PY-02-2026-09-24/report.md` |
| PY-03 | **通过**。证据：`docs/reports/PY-03-2026-09-24/report.md` |
| PY-04 | **通过**。证据：`docs/reports/PY-04-2026-09-24/report.md`；遗留登记：明文缓存 key 不含账号名（历史不足，M2 再改） |
| PY-05 | **通过**。证据：`docs/reports/PY-05-2026-09-24/report.md` |
| PY-06 | **通过**。证据：`docs/reports/PY-06-2026-09-24/report.md` |
| PY-07 | **通过**。证据：`docs/reports/PY-07-2026-09-24/report.md`；归属口径：`/api/waf/warmup` 记 PY-03（规格 §2） |
| PY-08 | **通过（Go 前置门槛已满足）**。证据：`docs/reports/PY-08-2026-09-24/report.md`；含 522 passed / ruff clean / node 8/8 / build 通过 / ESLint 基线逐条不变 / 52 条路由与 HEAD 契约一致 / 数据兼容与回退演练 / 生命周期与并发保留 |
| M6（Go/SQLite） | 前置已满足，**仍未开工**（是否开始由用户授权决定）；`ARCH-01—03`、`MIG-01—03` 保持「待实施」 |

## 附件索引（同目录）

| 文件 | 内容 |
| --- | --- |
| `env.txt` | 解释器/Node/pnpm/依赖版本快照 |
| `hashes.txt` | 最终修订的入口、`backend/`、`tests/` 哈希 |
| `cmd-16-frontend-hashes.txt` | 前端 `src` 逐文件哈希（本批未改的对照） |
| `cmd-01-pytest.txt` / `cmd-01b-pytest-final.txt` | 精确修复前/后的全量 pytest（均 522 passed） |
| `cmd-02-ruff.txt`、`cmd-07-ruff-tests.txt` | Ruff（产品代码 / 测试） |
| `cmd-03-node.txt`、`cmd-04-pnpm-build.txt`、`cmd-05-pnpm-lint.txt`、`cmd-06-git-diff-check.txt` | node / 构建 / lint / 空白检查 |
| `cmd-08-py00a-reverify.txt`、`cmd-09-py00a-hostile-pytest.txt` | PY00-A 复验与敌意环境全量 |
| `cmd-10-py08-routes.txt` | PY08-A 路由对账 + 域分发 |
| `cmd-11-py08-contract-diff.txt`、`py08-contract-{head,final}.json` | PY08-A HEAD/最终契约对比 |
| `cmd-12-py08-ownership.txt` | PY08-B 所有权/依赖/入口审阅 |
| `cmd-13-py08-data.txt`、`snapshot-c-{head,final}.json` | PY08-C 数据前后与回退演练 |
| `cmd-14-py08-lifecycle.txt`、`py08e-report.json` | PY08-E 生命周期/并发/读回 |
| `cmd-15-eslint-json.txt`、`eslint-json.json`、`eslint-stderr.txt` | ESLint 机器比对 |
| `py08_py00a_probe.py`、`py08_routes_probe.py`、`py08_contract_probe.py`、`py08_contract_diff.py`、`py08_ownership_probe.py`、`py08_data_probe.py`、`py08_lifecycle_probe.py` | 本阶段自写探针脚本（哈希见 `hashes.txt`） |
