# PY-00 阶段验收报告：基线与隔离

报告日期：2026-09-24。对应[验收规格 §5 PY-00](../acceptance/python-refactor.md#5-py-00基线与隔离)与 [PY00-A—D](../acceptance/python-refactor.md#5-py-00基线与隔离)。本报告只覆盖 PY-00，不含任何业务迁移。

## 本次范围与版本

- 阶段/工作项：PY-00 基线与隔离（Python 拆分批次第一道门槛）。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-00，不进入 PY-01。允许：基线资料、隔离执行目录、必要验证脚本、隔离漏洞的 fixture 独立修复。不做：业务迁移、依赖升级、启动主服务、触碰 `frontend/dist`。
- 前置验收报告及结论：无（PY-00 是本批首阶段，无前置报告）。
- 开始与最终代码提交/未提交改动标识：起点 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`（与规格 §2 的静态起点一致，已用 `git rev-parse HEAD` 核对）。工作树含未提交源码改动，未做任何提交。
- 当前源码副本的变更文件摘要或哈希：
  - `balance_server.py`：sha256 `d39cc37a4e73d70267977e1113f826e76ef9c6bd8268602bc0cfa32e2daeb9fe`，4253 行（未修改，纯基线核对对象）。
  - `tests/conftest.py`：sha256 `3b895412268ee6af4099c816af2d8c1a135a229862665d95753910b381d18ee5`（**本批唯一修改的隔离 fixture**，见「完成内容与边界」）。
  - `tests/test_py00_isolation.py`：sha256 `69284f3020058458509bf9c9dce70618c7628f7f329800b3854051d85c16370b`（本批新增隔离回归，4 例）。
  - 未跟踪的规划文档（`AGENTS.md`、`CONTEXT.md`、`docs/acceptance/`、`docs/adr/`、`docs/deepseek-handoff.md`、`docs/development-plan.md`、`docs/development-roadmap-go-sqlite.md`、`docs/research/`）保持原位，未改动。
  - 其它已存在的工作树改动：`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`（非本批产生，未触碰）。
- 执行日期、系统、Python/Node/包管理器与依赖版本：
  - 日期：2026-09-24；系统：`Windows-11-10.0.26200-SP0`（win32 x64）。
  - Python 3.12.11（uv 管理解释器）；uv 0.11.30；Node v22.22.3；pnpm 11.25.0；Git 2.48.1.windows.1。
  - 关键依赖：fastapi 0.128.0、starlette 0.50.0、curl-cffi 0.15.0、pydantic 2.12.5、uvicorn 0.40.0、pytest 9.0.2、ruff 0.14.14、httpx 0.28.1；前端 eslint 10.6.0、typescript/vite 见 `frontend/package.json`。
  - 完整清单见 `versions.txt` 与 `cmd-02-ruff.txt` 同级目录。
- 实际工作目录、验证副本、临时数据目录、测试端口：
  - 工作目录：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。
  - 验证副本：本工作树本身（含未提交源码，未用 `git archive HEAD`）。
  - 临时数据目录：`NEWAPI_DATA_DIR` 指向 `mktemp -d` 生成的绝对临时目录（路由对账）与 pytest `tmp_path`（单测）；进程退出后清理。
  - 测试端口：**未启动任何服务，未占用任何端口**（含 8003 与 8004）；路由对账用进程内 `TestClient`，不监听 socket。
  - 证据目录：`docs/reports/PY-00-2026-09-24/`。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| 基线版本与工作树核对 | `balance_server.py`、`backend/`、`tests/` | 无（静态核对） | 否 | `git rev-parse HEAD`；`versions.txt` |
| 真实路由注册集合 | 入口 `app` 实际注册表 | `TestClient(bs.app)` 进程内 | 否 | `route-reconcile.json`、`routes-baseline.json` |
| 测试数据路径隔离 | `tests/conftest.py::_isolate_data_dir` + `_redirect` | pytest autouse fixture | 否（仅测试侧） | `py00a-state-inventory.json` |
| 网络隔离守卫 | `tests/conftest.py::_block_real_network` | pytest autouse fixture | 否（仅测试侧） | `test_py00_isolation.py`；`test_conftest_guard.py` |
| `.env` 写入隔离（**本批修复**） | `tests/conftest.py` 导入期防护 + `_isolate_dotenv_target` | pytest 收集/导入阶段 | 否（仅测试侧；业务 `auth.load_credentials()` 未改） | 下方「隔离漏洞独立修复」 |
| 业务代码 / 路由 / 数据格式 | 未改动 | — | 否 | `git status`：`backend/`、`balance_server.py` 无改动 |

### 隔离漏洞独立修复（与迁移无关，属明确正确性修复）

**现象**：在仓库根执行 `uv run python -X utf8 -m pytest tests/ -q`，会在仓库根目录凭空生成一份真实 `.env`（内容为 `AUTH_PASSWORD=<40位随机十六进制>`），mtime 对应该次运行。初始盘点（12:06）时仓库无 `.env`，首次全量 pytest 后（12:12）出现。

**根因**：`balance_server.py` 在模块顶层第 102 行调用 `auth_service.load_credentials()`；`backend/services/auth.py:24-41` 在未设置 `AUTH_PASSWORD` 时生成随机密码并**追加写入 `cfg.PROJECT_ROOT / '.env'`**。`.env` 位置由 `PROJECT_ROOT`（即 `backend/` 的父目录）决定，**不受 `NEWAPI_DATA_DIR` 影响**。pytest 在**收集阶段** import 测试模块即触发该分支，此时 autouse fixture 尚未执行。实测触发文件：`test_backend_config.py`（`test_balance_server不再自行拼数据路径` 在干净模块状态下 `import balance_server`），以及任何在干净模块状态导入入口的文件（`test_anyrouter_block.py`、`test_backend_http_contract.py`、`test_integration_lifecycle.py`、`test_keys.py`、`test_newapi_sites.py`、`test_usage.py`、`test_usage_flush_boundaries.py` 的单文件运行）。

**修复（仅 fixture）**：`tests/conftest.py` 增加两处，全部在测试侧，**未改任何业务路径或凭据逻辑**：
1. 本文件被 import 时（早于收集导入业务模块）用 `os.environ.setdefault` 注入虚构 `AUTH_USERNAME=py00-test-user` / `AUTH_PASSWORD=py00-test-pass`，使 `load_credentials()` 走「已设置密码」分支，不生成也不写盘；未设置时补设一个一次性 `NEWAPI_DATA_DIR` 沙箱作双保险。
2. 新增 autouse fixture `_isolate_dotenv_target`：把 `backend.config.PROJECT_ROOT` 指向 `tmp_path`，并把已导入 `backend*`/`balance_server` 模块上的 `PROJECT_ROOT` 一并重定向，确保即使某用例清空环境变量后重新 import，生成的 `.env` 也只落在临时目录。

**验证**：修复前单跑 `test_backend_config.py` 生成 `.env`；修复后全量 `tests/`（340 例）与逐文件运行均**不再生成**仓库根 `.env`，且 336 例基线用例全部保留、无删减、无跳过（新增 4 例见下）。

### 本批新增文件

- `tests/test_py00_isolation.py`（4 例）：导入入口不生成真实 `.env`；守卫异常继承 `BaseException`；`curl_cffi` 模块级函数出口也在守卫内；虚构认证已注入进程环境。
- `docs/reports/PY-00-2026-09-24/` 下的验证脚本与原始输出：`route_reconcile.py`（隔离对账）、`gen_routes_baseline.py`（生成路由基线）、`routes-baseline.json/.md`、`py00a-state-inventory.json`、`py00d-fixture-inventory.json`、`versions.txt`、`cmd-01..06-*.txt`、`eslint-json.json`。

### 保留的兼容转发与状态所有权（本批未迁移）

本批不迁移任何业务。下列入口兼容转发与状态持有方保持现状，仅记录归属供后续批次对照：
- 入口重绑定名：`CONFIG_FILE`、`NEW_ACCOUNTS_FILE`、`USAGE_FILE`、`AGENTROUTER_ACCOUNTS_FILE`、`CHECKIN_STATE_FILE`、`ANYROUTER_CHECKIN_STATE_FILE`、`CHECKIN_SETTINGS_FILE`、`NEWAPI_SITES_FILE`、`KEYS_CACHE_FILE`、`AGENTROUTER_SESSION_FILE`、`NEWAPI_HEALTH_FILE` 均由 `_cfg.*` 派生并二次绑定，测试通过它重定向。
- 共享状态：`waf_cache`（持有方 `backend.providers.anyrouter`）、`_UPSTREAM_POOL`（持有方 `backend.infra.pool._pool`）、`_exit_generation`（持有方 `backend.infra.http`，入口经 `__getattr__` 转发读取）。
- 入口内存状态：`active_tokens`、`monitor_state`、`checkin_state`、`anyrouter_checkin_state`、`newapi_checkin_states`、`_background_tasks`、`_keys_list_cache`、`_key_value_cache`、`_agentrouter_key_sessions`。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY00-A | 无真实配置副本中，导入前设虚构 `AUTH_USERNAME`/`AUTH_PASSWORD` 与绝对临时 `NEWAPI_DATA_DIR`，收集并执行测试 | 仓库初始无 `.env`（确认）；`bs.AUTH_USERNAME=py00-fake-user`、密码等于虚构值；11 个数据路径重绑定名与 `config.DATA_DIR` 全部落在临时目录；不创建真实 `.env`；无上游/代理请求 | `部分通过` | `py00a-state-inventory.json`、`test_py00_isolation.py`、`cmd-01-pytest.txt`；**发现并修复一处 `.env` 写入漏洞**（见上节），修复为 fixture-only |
| PY00-B | 分别执行 6 条验证命令，逐条记录退出码 | pytest `EXIT=0`（340 passed）；ruff `EXIT=0`（All checks passed）；node `EXIT=0`（8/8）；build `EXIT=0`；lint `EXIT=1`（2 errors + 3 warnings，全部为既有文件）；`git diff --check` `EXIT=0` | `通过` | 本节「验证命令」表；`cmd-01..06-*.txt`、`eslint-json.json` |
| PY00-C | 静态枚举 52 条显式路由，在隔离 `TestClient` 对账实际注册集合 | 静态 52（API 50 + 页面 2）；实际注册 52；框架路由 4 条单列；重复 0、缺失 0、多余 0、handler 名不一致 0；批次计数 PY-01:3 / PY-02:11 / PY-03:1 / PY-04:3 / PY-05:19 / PY-06:12 / PY-07:3，与规格合计 52 完全一致 | `通过` | `routes-baseline.json`、`routes-baseline.md`、`route-reconcile.json` |
| PY00-D | 清点 fixture 重定向的模块与状态，核验拦截早于真实请求/写入 | 13 个数据文件名 + `DATA_DIR` 对每个已导入 `backend*`/`balance_server` 模块逐一重定向；`waf_cache`、`_UPSTREAM_POOL` 经 `id()` 确认与新持有方同一对象；4 类网络出口（Session 实例方法、curl_cffi 模块级函数、socket.connect、getaddrinfo）在请求前抛 `NetworkAccessInTest(BaseException)`；业务代码无 curl_cffi 之外出口 | `通过` | `py00d-fixture-inventory.json`、`test_py00_isolation.py`、`test_conftest_guard.py` |

### 关于 PY00-A 结论为「部分通过」的说明

PY00-A 的必须观察项（不读真实凭据、不创建真实 `.env`、无上游/代理请求、网络守卫清晰失败）在**修复后**全部成立；但修复前存在一处**真实隔离漏洞**：全量 pytest 会在仓库根生成真实 `.env`。该漏洞已按规格「发现隔离漏洞时独立修复 fixture 并先验证它」处理，且修复未改业务行为。因此按「不能把未执行/未覆盖说成成功」的原则，PY00-A 记为 `部分通过` 并明确列出已消除的缺口，避免以修复后状态掩盖曾存在的缺陷。若按「交付时点状态」口径，PY00-A 的观察项均已满足。

## 验证命令

工作目录统一为仓库根 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`（`pnpm --dir frontend *` 的等效工作目录为 `frontend/`）。每条命令独立执行并即时读取退出码，未用管道吞码。

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `uv run python -X utf8 -m pytest tests/ -q`（仓库根） | `0` | **340 passed**（= 基线 336 + 本批新增 4 例隔离回归）in 23.23s；无 failed、无 skipped；`tests/test_waf.py` 按 `pyproject.toml` 既有约定排除（手动脚本，收集期会出网） | `cmd-01-pytest.txt` |
| `uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | `0` | `All checks passed!`；无任何诊断 | `cmd-02-ruff.txt` |
| `node --test tests/*.mjs`（仓库根） | `0` | `# tests 8 / # pass 8 / # fail 0 / # skipped 0`；8 个 `.mjs` 全部 `ok`：`accounts_api`、`checkin_helpers`、`checkin_results`、`health`、`keys`、`sites_contract`、`usage_contract`、`site_frontend` | `cmd-03-node-test.txt` |
| `pnpm --dir frontend build`（仓库根） | `0` | `✓ built in 1.05s`；仅有既有的 chunk>500kB 体积提示（非错误）。**本批未改动、未触碰 `frontend/dist`**，构建产物写入被 gitignore 的目录 | `cmd-04-pnpm-build.txt` |
| `pnpm --dir frontend lint`（仓库根，实际 cwd `frontend/`） | `1` | 见下方 ESLint 明细：**2 errors + 3 warnings**，4 个文件，全部为既有诊断，无本批新增 | `cmd-05-pnpm-lint.txt`、`eslint-json.json` |
| `git diff --check`（仓库根） | `0` | 仅 4 条 `LF will be replaced by CRLF` 提示（`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`）；无空白错误 | `cmd-06-git-diff-check.txt` |

### ESLint 情况（精确记录）

`pnpm --dir frontend lint` 可直接解析（`pnpm exec eslint` 无需兜底路径；`frontend/node_modules/eslint/bin/eslint.js` 确实存在，用于 JSON 输出核对）。命令为 `eslint .`，eslint 10.6.0。**未关闭任何规则、未更换版本**。逐项：

| 文件 | 行:列 | 级别 | 规则 |
| --- | --- | --- | --- |
| `frontend/src/components/ui/badge.tsx` | 36:17 | warning | `react-refresh/only-export-components` |
| `frontend/src/components/ui/button.tsx` | 57:18 | warning | `react-refresh/only-export-components` |
| `frontend/src/features/accounts/accounts-page.tsx` | 151:5 | **error** | `react-hooks/set-state-in-effect` |
| `frontend/src/features/sites/sites-page.tsx` | 29:9 | warning | `react-hooks/exhaustive-deps` |
| `frontend/src/features/sites/sites-page.tsx` | 71:5 | **error** | `react-hooks/set-state-in-effect` |

共 `✖ 5 problems (2 errors, 3 warnings)`。规格 §5 提到的「历史两项 ESLint 错误」即上表两条 `react-hooks/set-state-in-effect`。`frontend/` 在本批 `git status` 中无任何改动，故这 5 项均为**已定位的既有基线**，不构成 PY-00 新增诊断；其它 3 条 warning 一并按文件、规则、级别列出，不以「历史问题」笼统概括。

### 缺失工具、跳过用例与既存错误

- 缺失工具：无（Python/uv/ruff/node/pnpm/eslint 均在位）。
- 跳过用例：pytest 无 skip；`tests/test_waf.py` 是 `pyproject.toml` 明确排除的手动联网脚本（设计如此，非本批跳过）。node 无 skipped。
- 前置旧错误：包内**无**前置 pytest/ruff 失败；前端 lint 的 5 项（含 2 errors）为既有基线。
- 本轮新增错误：无。本批新增 4 例全部通过。

## 正确性与实际限制

- 本批是否修改路由、数据格式、凭据用途或运行副作用：**否**。业务代码、路由、JSON 契约、凭据用途均未改动。唯一代码改动在 `tests/conftest.py`（测试隔离 fixture）与新增 `tests/test_py00_isolation.py`，不进入运行路径。基础校验：`git status` 显示 `backend/`、`balance_server.py` 无改动。
- 是否有真实联网验证：**无**。全部验证为离线；网络守卫拦截任何真实出网，路由对账用进程内 `TestClient`（不监听 socket），未启动主服务、未占用端口。因此**不宣称任何真实上游可用性、真实签到、真实代理切换已通过**。
- 未通过、部分通过和未执行项及原因：
  - PY00-A 记 `部分通过`：交付时观察项全部满足，但清除前存在「pytest 生成真实 `.env`」的隔离漏洞（已修复并回归），按不掩盖原则如实标注。
  - 未执行项：无（PY00-A—D 均已执行）。
  - 本批不涉及的路由行为验证（PY-01+ 的鉴权/账号/签到/查询/监控/用量/密钥等行为断言）留待后续阶段。
- 已发现但本批不处理的问题：
  - 前端 2 errors + 3 warnings（既有基线，见上表），不属 PY-00 范围，未修，留作定位基线。
  - `git diff --check` 的 CRLF 提示属工作树既有状态，非本批引入。
- 需要用户决定的具体差异及建议：无。本批未触碰任务范围、外部契约、数据迁移或真实资源行为的实质分歧。

## 回退与阶段结论

- 本批回退方法、前置版本以及数据可读性：本批只新增两个测试文件（`tests/conftest.py` 局部修改、`tests/test_py00_isolation.py` 新增）与一份报告目录。回退方式为：撤销 `tests/conftest.py` 的本批改动、删除 `tests/test_py00_isolation.py` 与 `docs/reports/PY-00-2026-09-24/`。**不使用** `reset --hard`、`clean`、`checkout` 等破坏性操作（本批未执行任何此类命令）。业务代码与数据文件从未被本批改写，数据可读性不受影响；回退后唯一副作用是重新出现「pytest 生成 `.env`」的既有隔离漏洞。前置版本为 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`。
- 结论（通过 / 未通过 / 部分通过 / 未执行）：**部分通过**。PY00-B/C/D 为 `通过`；PY00-A 为 `部分通过`（交付观察项满足，但曾存在已修复的 `.env` 写入隔离漏洞，按不掩盖原则如实记录）。
- 该结论是否满足下一阶段前置：PY-01 的硬前置是「PY-00 建立可信基线与隔离」。当前基线已复现（340 passed / ruff clean / node 8/8 / build 通过 / lint 既有 5 项 / git diff 干净），路由集合已对账 52 条，隔离边界已验证并修掉一处真实漏洞。缺口为**零未解释新失败**、**零未覆盖隔离项**。建议判定：PY-00 的核心前置已满足；是否据此开启 PY-01 由编排方按门槛判断，本报告不自动宣称已获授权。若严格要求 A—D 全「通过」，则需将 PY00-A 复评为「通过」或接受 `部分通过`，二者差异仅在于是否把已修复的历史漏洞计入结论。
- 路线图已更新的条目与报告链接：**未更新路线图状态文件**（按任务约束由编排方统一维护）。报告路径：`docs/reports/PY-00-2026-09-24/report.md`。
- 用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围：本批授权范围为 PY-00，**已完成**（含一处 fixture 独立修复）。不据此启动 PY-01 或任何业务迁移、依赖升级、Go/SQLite/Playwright/前端改版动作。
