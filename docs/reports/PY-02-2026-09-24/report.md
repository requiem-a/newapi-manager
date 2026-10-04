# PY-02 阶段验收报告：账号、站点与设置仓储

报告日期：2026-09-24。对应[验收规格 §7 PY-02](../acceptance/python-refactor.md#7-py-02账号站点与设置仓储)与 [PY02-A—E](../acceptance/python-refactor.md#7-py-02账号站点与设置仓储)。本报告只覆盖 PY-02，不含其他域的路由/响应搬迁。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-02 账号、站点与设置仓储（网络无关的账号定位与凭据描述与后续联网上下文准备分离）。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-02。允许：账号/站点/设置仓储、纯引用解析、对应服务/API。不做：稳定 ID 迁移、JSON 重命名、合并认证桶、隐藏功能与新停用语义、前端改版、Go/SQLite/Playwright。
- 前置验收报告及结论：`docs/reports/PY-01-2026-09-24/report.md`，结论 `通过`（PY01-A—E 全部执行且证据齐全；340 例基线零回归；52 条路由逐条一致）。PY-02 的硬前置「PY-01 建立可注入的组装边界且旧入口继续导出可运行 app」已满足。
- 开始与最终代码提交/未提交改动标识：起点 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`（与规格 §2 静态起点一致，`git rev-parse HEAD` 核对）。分支 `codex/python-refactor-deepseek`。工作树含未提交源码改动，**本批未做任何提交**。
- 当前源码副本的变更文件摘要或哈希（完整 sha256 见 `versions.txt`）：
  - `balance_server.py`：sha256 `f1b940c67e9afc60020d6bbd5b900ab31cbf1453c079489ba1f56c0ff9e79898`，4269 行（修改：新增仓储 import 4 行 + 17 处 load/save/config/ref 转发）。
  - `backend/repositories/__init__.py`：sha256 `6863b4ef011bfeca3d13d0fedf764ec0c9671770e8fcff7939d04631bcc5e6ee`，16 行（**本批新增**）。
  - `backend/repositories/accounts.py`：sha256 `9e79d8b4e344cf12c24a4d012dd7d262396a79c564073eea2d246dbeac2e3259`，60 行（**本批新增**）。
  - `backend/repositories/sites.py`：sha256 `36defbbbc12150133515831e4d32297f7f73c7d419d932af3e762118c35c215b`，109 行（**本批新增**）。
  - `backend/repositories/settings.py`：sha256 `47d0436da2a855b7f822c165b535b87f42f370f6432e394e2a8c68b52c0b37ed`，141 行（**本批新增**）。
  - `backend/repositories/ref.py`：sha256 `42ffcaee179395a28cc652a0f5f30d711d835d78f333a80f646524ae448f347d`，143 行（**本批新增**）。
  - `tests/test_py02_repositories.py`：sha256 `20cbf82138006fccfe3c956319f9f207845cc9c2d7c87a33bbfd4c33734175af`，503 行（**本批新增**，23 例）。
  - **并行工作树警示**：本工作树同时有 PY-03 代理在修改 `balance_server.py` 与新增 `backend/upstream.py`（详见「正确性与实际限制」）。PY-02 的 15 个目标 load/save 函数体在改动前后与 `HEAD` 逐字节核对无 PY-03 触碰；416 例总测试同时覆盖两阶段。
- 执行日期、系统、Python/Node/包管理器与依赖版本：
  - 日期：2026-09-24；系统：`Windows-11-10.0.26200-SP0`（win32 x64）。
  - Python 3.12.11（uv 管理）；Node v22.22.3；ruff 0.14.14；pytest 9.0.2；fastapi 0.128.0；pydantic 2.12.5。
- 实际工作目录、验证副本、临时数据目录、测试端口：
  - 工作目录：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。
  - 验证副本：本工作树本身（含未提交源码，未用 `git archive HEAD`）。
  - 临时数据目录：`NEWAPI_DATA_DIR` 指向 `mktemp -d` 生成的绝对临时目录（对账/探针）与 pytest `tmp_path`（单测）。
  - 测试端口：**本批未启动任何服务、未占用任何端口**。
  - 证据目录：`docs/reports/PY-02-2026-09-24/`。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| `load_token_accounts`（读 `new_accounts_config.json`，PAT 桶） | `backend/repositories/accounts.py::load_token_accounts(path)` | GET/POST `/api/token/accounts` | 否 | `test_PY02A_*`、`cmd-06-roundtrip.txt` |
| `load_login_accounts`（读 `agentrouter_accounts.json`，账密桶） | `accounts.py::load_login_accounts(path)` | GET/POST `/api/login-accounts/accounts` | 否 | `test_PY02A_*` |
| `load_cookie_accounts`（读 `saved_config.json` 的 `accounts`，两种文件形态） | `accounts.py::load_cookie_accounts(path)` | GET/POST `/api/config`、AnyRouter cookie 流程 | 否 | `test_PY02D_*` |
| `load_newapi_sites` / `save_newapi_sites` / `get_newapi_site`（站点注册表，含种子初始化与域名规范化） | `sites.py::load_newapi_sites(path, seed)` / `save_newapi_sites(sites, path)` / `get_newapi_site(site_id, path)` | GET/POST `/api/sites` | 否 | `test_PY02C_*`、`cmd-06-roundtrip.txt` |
| `normalize_site_domain`（纯函数：保 scheme、补 https、hostname 校验） | `sites.py::normalize_site_domain` | POST `/api/sites`、POST `/api/sites/probe` | 否 | `test_PY02D_非法域名*` |
| `load_newapi_accounts` / `save_newapi_accounts` / `_validate_newapi_accounts`（站点账号文件，同站 name 唯一） | `sites.py::load_newapi_accounts(site)` / `save_newapi_accounts(site, accounts)` / `_validate_newapi_accounts` | GET/POST `/api/site/{site_id}/accounts` | 否 | `test_PY02A_*`、`test_PY02D_*` |
| `load_checkin_settings` / `save_checkin_settings`（签到设置，含旧 `<id>_auto` 一次性迁移） | `settings.py::load_checkin_settings_into(...)` / `save_checkin_settings_data(...)` | GET/POST `/api/checkin/settings`（PY-05，但仓储归 PY-02） | 否 | `test_backend_service_*` 既有回归、`cmd-01-pytest.txt` |
| `get_config` / `save_config`（`/api/config` 覆盖写） | `settings.py::read_config(path)` / `write_config(path, payload)` | GET/POST `/api/config` | 否（**仍整份覆盖写**） | `test_PY02B_服务端仍是整份覆盖不改成部分更新` |
| `save_renewed_sessions`（续期读改写，只改命中账号 session） | `settings.py::save_renewed_sessions(path, updates)` | 续期流程（POST `/api/anyrouter/renew`） | 否 | `test_PY02B_续期读改写只改session不动其它字段` |
| `ref` 解析的**纯网络无关定位**（四形式形状、下标、命中记录、provider 标签） | `ref.py::locate(ref, ...)` / `parse_ref` / `reveal_scope` | POST `/api/keys/*`（入口 `resolve_key_ctx` 调用） | 否（错误文案逐字一致） | `test_PY02E_*` |
| `resolve_key_ctx` 的**联网上下文准备**（WAF 预热、上游会话、请求闭包） | 仍留在入口 `balance_server.py`（PY-04 范围） | POST `/api/keys/*` | 否 | `test_keys.py` 既有用例全过、`test_PY02E_入口resolve_key_ctx仍用同一套定位` |
| 11 条 PY-02 路由的注册与 handler | 仍全部在入口 `balance_server.py`，注册到同一 app | 见下「路由集合对账」 | 否 | `cmd-05-route-reconcile.txt` |

### 逐个 load/save 的原函数 → 仓储归属映射

| 原函数（入口） | 新归属 | 入口保留的转发形态 |
| --- | --- | --- |
| `load_token_accounts` | `accounts.py::load_token_accounts(path)` | 传 `NEW_ACCOUNTS_FILE`（模块级名字） |
| `load_login_accounts` | `accounts.py::load_login_accounts(path)` | 传 `AGENTROUTER_ACCOUNTS_FILE` |
| `load_cookie_accounts` | `accounts.py::load_cookie_accounts(path)` | 传 `CONFIG_FILE` |
| `load_newapi_sites` | `sites.py::load_newapi_sites(path, seed)` | 传 `NEWAPI_SITES_FILE` + `NEWAPI_SEED_SITES` |
| `save_newapi_sites` | `sites.py::save_newapi_sites(sites, path)` | 传 `NEWAPI_SITES_FILE` |
| `get_newapi_site` | `sites.py::get_newapi_site(site_id, path)` | 传 `NEWAPI_SITES_FILE` |
| `normalize_site_domain` | `sites.py::normalize_site_domain` | 直接转发（纯函数） |
| `load_newapi_accounts` | `sites.py::load_newapi_accounts(site)` | 直接转发（路径由 `site.accounts_path()` 现算） |
| `_validate_newapi_accounts` | `sites.py::_validate_newapi_accounts` | 直接转发 |
| `save_newapi_accounts` | `sites.py::save_newapi_accounts(site, accounts)` | 直接转发 |
| `load_checkin_settings` | `settings.py::load_checkin_settings_into(checkin_settings, load_sites, save_sites)` | 传**入口的 dict 与站点读写函数对象**（就地更新，patch 生效） |
| `save_checkin_settings` | `settings.py::save_checkin_settings_data(checkin_settings)` | 传入口 dict |
| `get_config` | `settings.py::read_config(path)` | 传 `CONFIG_FILE` |
| `save_config` | `settings.py::write_config(path, req)` | 传 `CONFIG_FILE` |
| `save_renewed_sessions` | `settings.py::save_renewed_sessions(path, updates)` | 传 `CONFIG_FILE` |
| `resolve_key_ctx`（纯定位部分） | `ref.py::locate(ref, load_token=..., …)` | 传**入口的桶读取函数对象**（`load_token_accounts` 等） |
| `_reveal_scope`（纯字符串） | `ref.py::reveal_scope(ref)` | 直接转发 |

### 路由集合对账（PY-02 的 11 条，见 `cmd-05-route-reconcile.txt`）

| (method, path) | handler | 注册 | 重复 |
| --- | --- | --- | --- |
| GET `/api/config` | `get_config` | 是 | 无 |
| POST `/api/config` | `save_config` | 是 | 无 |
| GET `/api/token/accounts` | `get_token_accounts` | 是 | 无 |
| POST `/api/token/accounts` | `save_token_accounts` | 是 | 无 |
| GET `/api/login-accounts/accounts` | `get_login_accounts` | 是 | 无 |
| POST `/api/login-accounts/accounts` | `save_login_accounts` | 是 | 无 |
| GET `/api/site/{site_id}/accounts` | `get_site_accounts` | 是 | 无 |
| POST `/api/site/{site_id}/accounts` | `post_site_accounts` | 是 | 无 |
| GET `/api/sites` | `get_sites` | 是 | 无 |
| POST `/api/sites` | `save_sites` | 是 | 无 |
| POST `/api/sites/probe` | `probe_site` | 是 | 无 |

结果：`py02_route_count=11, registered=11, missing=[], duplicates=[], handler_mismatch=[]`；explicit 路由总数 60（基线 52 + PY-03 并行新增）。`POST /api/sites/probe` 按规格**本批只做 API 归属登记**，其内部实现仍调用既有适配边界（`newapi_request`），未提前重写上游逻辑——PY-03 迁移内部实现。

### 保留的兼容转发与原因（状态/资源所有者）

| 兼容转发 | 为什么保留 | 所有者 |
| --- | --- | --- |
| 入口 15 个 load/save/config 模块级名字 | 60 个被 monkeypatch 的名字之一；测试按名替换真实依赖 | `backend/repositories/*`（实现）、入口（名字） |
| 入口 `resolve_key_ctx` | 仍含联网上下文准备（WAF/会话），PY-04 才迁；纯定位已拆到 `ref.locate` | 入口（联网）、`ref.py`（定位） |
| 入口 `_reveal_scope` | 旧调用方按名引用；实现转发到 `ref.reveal_scope` | `ref.py` |
| 入口 `NEWAPI_SITES_FILE` / `NEW_ACCOUNTS_FILE` / `CONFIG_FILE` / `AGENTROUTER_ACCOUNTS_FILE` / `CHECKIN_SETTINGS_FILE` | conftest 按名重定向 `Path`；仓储函数经参数注入读取入口名字 | `backend.config`（值），入口（可 patch 别名） |
| `checkin_settings` 模块级 dict | 被多处直接引用/替换、`checkin_settings.json` 就地更新；未改成新类 | 入口模块级（同一 dict） |
| `backend.repositories.*` 的模块级 `Path` 常量 | 使 conftest 遍历 `backend.*` 时能自动重定向；与 `config` 同值 | `backend.config`（值），仓储模块（可重定向别名） |

本批**未迁移**的事项明确保留为未完成：`resolve_key_ctx` 的联网上下文准备仍在入口（PY-04）；站点账号/状态的既有 JSON 文件名、字段与 `ref` 协议未改；稳定 ID、JSON 重命名、认证桶合并、停用新语义均未做（规格明确禁止）。

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY02-A | 四类虚构账号（PAT / 账密 / 站点 token+cookie / 旧 cookie）经 HTTP 保存后重新 GET；旁证 PAT 不进 sk-key、校验失败行为、旧模型无 disabled | PAT 桶保存 `[pat-b,pat-a]` 读回顺序完全一致，`access_token`/`user_id` 保留，响应 JSON 不含 `sk-`；账密桶读回 `[{'name','username','password'}]`；站点桶读回 `[site-tok, site-cookie]`，`disabled=True`/`auth=cookie`/`api_user` 保留；旧 cookie 桶读回 `[cookie-a]`。旧专用模型 `TokenAccountItem` 无 `disabled` 键（不自动补），站点模型有且默认 False；缺字段/重复名/`auth=cookie` 缺 api_user 均业务失败且不落盘 | `通过` | `tests/test_py02_repositories.py::test_PY02A_四类账号经HTTP保存再加载字段与顺序保留`、`test_PY02A_旧专用账号模型不自动获得disabled与站点模型保留disabled`、`test_PY02A_校验失败行为与基线一致`；`cmd-06-roundtrip.txt` |
| PY02-B | `/api/config` 预置虚构 `email`/`monitor`/未知字段；按前端实际流程 GET→只替换 accounts→整份 POST；另测服务端覆盖语义与续期读改写 | 保存后 `accounts` 更新，`email`/`monitor`/`future_setting` 逐字段相同（未被清空）；`POST /api/config` 只发 accounts 时其余字段消失（证明**仍是整份覆盖写**，未擅自改部分更新）；续期读改写只改命中账号的 `cookies.session`，未命中账号与 email/monitor 不变 | `通过` | `test_PY02B_保存cookie账号后email与monitor逐字段不变`、`test_PY02B_服务端仍是整份覆盖不改成部分更新`、`test_PY02B_续期读改写只改session不动其它字段` |
| PY02-C | 两站点同名账号各自 POST/GET；`accounts_file`/`state_file` 自定义文件名（gorouter 历史名）；切换 cwd | sitea/siteb 同名 `same` 分别保存 `A-TOK`/`B-TOK`，互不覆盖，两账号文件路径不同；自定义文件名落盘为 `gorouter_accounts.json`/`gorouter_checkin_state.json`（非默认名）且可读回；换 cwd 后 `site_accounts_path`/`accounts_path` 仍指向 `DATA_DIR` 下同一路径 | `通过` | `test_PY02C_两站点同名账号互不覆盖`、`test_PY02C_用户自定义账号与状态文件名继续可读`、`test_PY02C_切换cwd仍落同一约定数据目录` |
| PY02-D | 缺失文件、损坏 JSON、字段缺失、非法域名、非法站点 ID、重复站点 ID、重复账号、未知站点、损坏 config | 缺失/损坏/字段缺失按各桶基线返回 `[]` 且留日志（不静默跳过、不伪造成统一空列表）；`GET /api/config` 损坏返回 `success:false`（非空成功）；非法域名（`ftp://`、`https://`、空）与非法 id（`bad id!`）被拒绝且不写盘；重复站点 id/重复账号 name 拒绝；未知站点返回 `success:false` + `站点 nope 不存在`（统一错误体） | `通过` | `test_PY02D_缺失文件与损坏JSON不伪造统一空列表`、`test_PY02D_GETconfig损坏返回业务失败而非空成功`、`test_PY02D_非法域名被拒绝且不写盘`、`test_PY02D_非法站点ID被拒绝`、`test_PY02D_重复账号与未知站点按基线报错`、`test_PY02D_站点id重复被拒绝` |
| PY02-E | 四种 ref 纯定位；格式非法/越界；删除重排后的下标；入口 `resolve_key_ctx` 同一套定位；`reveal_scope` | `token:0`/`cookie:0`/`login:0`/`site:demo:0` 分别定位到正确 name 与 provider（AnyRouter/AgentRouter/Demo）；`token:5`/`token:abc`/`token:-1`/`token`/`site:demo:9`/`site:demo` 报 `账号引用 … 无效`，`site:nope:0` 报 `站点 nope 不存在`，`wat`/`` 报 `未知的账号类型：…`；删除首条后 `token:1` 越界、`token:0` **按当前数组**改指原 second（不加稳定 ID、不宣称旧 ref 恒指原账号）；`reveal_scope` 与基线一致（`site:demo:0`→`site:demo`，其余取首段） | `通过` | `test_PY02E_四种ref的纯定位解析`、`test_PY02E_非法与越界ref被拒绝`、`test_PY02E_删除重排后下标按当前数组解析可能指向另一记录`、`test_PY02E_入口resolve_key_ctx仍用同一套定位`、`test_PY02E_reveal_scope与基线一致` |

### 兼容性约束核对（recon §8 的 60 个 monkeypatch 名字 + 13 个 Path 常量）

| 核对项 | 方法 | 结果 |
| --- | --- | --- |
| 60 个被 patch 的模块级名字仍可解析 | 逐名 `hasattr(balance_server, name)`（含 `_Lifespan` 实为 `_lifespan`） | 缺失 = `[]` |
| 13 个 Path 常量仍是 `Path` | 逐名 `isinstance(..., Path)` | `SITES_FILE`/`AGENTROUTER_SESSIONS_FILE` 非 `bs` 属性（与 HEAD 基线一致，非回归）；其余 11 个为 `Path`，含 `NEWAPI_SITES_FILE` |
| 新仓储模块的 `Path` 常量被 conftest 自动重定向 | 逐名 `assert ….parent == tmp_path` | 通过（`test_新仓储模块的路径常量被conftest自动重定向`） |
| `bs._exit_generation` 经 `__getattr__` 可读 | `isinstance(bs._exit_generation, int)` | 通过 |
| `bs.datetime` / `_lifespan` / `NewapiSite.accounts_path`/`state_path` | `hasattr` + 既有测试 | 通过 |

**反空转证据（变异测试）**：为确认「测试绿但没测到真实依赖」不成立，本批实施 3 次定向变异并验证测试确实失败：

| 变异 | 内容 | 是否被捕获 |
| --- | --- | --- |
| A | `load_token_accounts` 忽略模块级 `NEW_ACCOUNTS_FILE`、改用仓储默认路径 | 被捕获（4 例 FAILED，含 `test_仓储路径注入使patch仍拦截真实调用链`） |
| B | `load_newapi_sites` 忽略模块级 `NEWAPI_SITES_FILE`/`NEWAPI_SEED_SITES` | 被捕获（`test_仓储路径注入使站点patch仍生效` FAILED） |
| C | `accounts.py::load_cookie_accounts` 忽略传入 path、强行用自身 `CONFIG_FILE` | 被捕获（2 例 FAILED，PY02-D/E） |

变异验证后已逐一还原文件，最终哈希见 `versions.txt`。

## 验证命令

工作目录统一为仓库根 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。导入应用前设置虚构 `AUTH_USERNAME=py02-fake-user` / `AUTH_PASSWORD=py02-fake-pass` 与绝对临时 `NEWAPI_DATA_DIR`。每条命令独立执行并即时读取退出码。

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `uv run python -X utf8 -m pytest tests/ -q`（仓库根） | `0` | **416 passed** in 23.6s（= PY-00 基线 340 + PY-01 新增 30 + 本批新增 23 + 并行 PY-03 新增 23）；无 failed、无 skipped | `cmd-01-pytest.txt` |
| `uv run ruff check --no-fix backend/ balance_server.py`（仓库根） | `0` | `All checks passed!`；无任何诊断 | `cmd-02-ruff.txt` |
| `node --test tests/*.mjs`（仓库根） | `0` | `# tests 8 / # pass 8 / # fail 0 / # skipped 0` | `cmd-03-node-test.txt` |
| `git diff --check`（仓库根） | `0` | 仅 4 条 `LF will be replaced by CRLF` 提示（`README.md`、`REFACTOR_NOTES.md`、`docs/API_REFERENCE.md`、`docs/frontend-contract.md`，均为工作树既有状态）；无空白错误 | `cmd-04-git-diff-check.txt` |
| `uv run python -X utf8 docs/reports/PY-02-2026-09-24/route-reconcile-py02.py`（隔离 env） | `0` | PY-02 的 11 条路由 `registered=11, missing=[], duplicates=[], handler_mismatch=[]` | `cmd-05-route-reconcile.txt` |
| `uv run python -X utf8 docs/reports/PY-02-2026-09-24/roundtrip-probe.py`（隔离 env） | `0` | 站点注册表/站点账号/PAT 桶/cookie 桶+config/ref 定位 5 组往返样例全部 `equal: true` 或字段保留 | `cmd-06-roundtrip.txt` |

### 缺失工具、跳过用例与既存错误

- 缺失工具：无（Python/uv/ruff/node 均在位）。
- 跳过用例：pytest 无 skip；`tests/test_waf.py` 是 `pyproject.toml` 明确排除的手动联网脚本（设计如此）。node 无 skipped。
- 前置旧错误：包内无前置 pytest/ruff 失败。
- 本轮新增错误：无。
- 覆盖率口径未变，既有基线用例全部保留，无删减、无削弱断言。

## 正确性与实际限制

- 本批是否修改路由、数据格式、凭据用途或运行副作用；若有，依据和兼容方式：
  - **路由**：集合、方法、路径、handler 完全不变；PY-02 的 11 条逐条对账通过，无重复注册。
  - **数据格式**：未改。JSON 文件名、字段、`ref` 协议、站点账号/状态文件名规则均未动；仓储只是把读/写与规范化逻辑搬了个位置，并通过参数注入读入口模块级名字。
  - **凭据用途**：未改。PAT 仍只写入 PAT 字段；本层不新增任何凭据读写点，也未接触 sk-key。
  - **运行副作用**：未新增。仓储是纯文件读写（无网络、无调度）；`load_newapi_sites` 的种子初始化落盘行为与基线一致（仅文件缺失时）。
  - **`/api/config` 语义**：**仍是整份覆盖写**，未改成部分更新协议；PY02-B 通过前端实际的 GET→合并→POST 与续期读改写两条路径验证其它字段不丢。
- 是否有真实联网验证：**无**。全部验证离线；网络守卫拦截任何真实出网（含本机代理端口）。因此**不宣称任何真实上游、真实签到、真实代理切换已通过**，也不宣称 `POST /api/sites/probe` 已对真实站点验证（其内部实现属 PY-03）。
- 未通过、部分通过和未执行项及原因：**无未通过、无未执行**。PY02-A—E 全部执行且证据齐全。
- **并行工作树风险（需编排方知晓）**：本工作树同时有 PY-03 代理在编辑 `balance_server.py` 并新增 `backend/upstream.py`。本批实施期间实测到 PY-03 多次写入同一文件（mtime 14:20/14:25/14:28）。为降低互相覆盖风险：
  1. 本批改动**严格限定**在 PY-02 的 15 个 load/save/config 函数体、4 行仓储 import、`resolve_key_ctx` 的纯定位拆分与 `_reveal_scope` 转发；改动前后逐函数与 `HEAD` 核对，确认这 15 个函数体不含 PY-03 触碰。
  2. 变异测试的备份/还原基于同一份工作树快照，还原后已核对 PY-03 的 `backend.upstream` 引用、`upstream.configure`、`/api/waf/warmup` 转发均仍在位，416 例（含 PY-03 的 23 例）全绿。
  3. **仍建议编排方复核**：若 PY-03 在本报告落盘后继续编辑 `balance_server.py`，应重跑全量验证再判阶段结论。PY-02 的结论绑定 `versions.txt` 中的 `balance_server.py` sha256。
- 已发现但本批不处理的问题：
  - `resolve_key_ctx` 的联网上下文准备（WAF 预热、上游会话换取、请求闭包）仍在入口，属 PY-04 范围，本批只拆出纯定位。
  - `POST /api/sites/probe` 内部实现仍调 `newapi_request`（PY-03 迁移），本批按规格只登记 API 归属与过渡依赖。
  - 数据文件路径常量的权威推导仍在 `backend.config`（PY-01 已登记为过渡依赖），本批仓储同样经参数注入读取，未改成「工厂在依赖创建前注入路径」的完整形态。
- 需要用户决定的具体差异及建议：**无**。本批未触碰任务范围、外部契约或数据迁移的实质分歧。

## 回退与阶段结论

- 本批回退方法、前置版本以及数据可读性：本批改动集中在 1 个源文件与 5 个新源文件：`balance_server.py`（17 处转发 + 4 行 import）、`backend/repositories/`（新增 5 文件）、`tests/test_py02_repositories.py`（新增）。回退方式为：删除 `backend/repositories/` 与 `tests/test_py02_repositories.py`、还原 `balance_server.py` 的上述转发。**不使用** `reset --hard`、`clean`、`checkout` 等破坏性操作（本批未执行任何此类命令），不修改 `.git/config`。前置版本为 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`。**数据可读性不受影响**：未改任何 JSON 文件名/字段/路径规则，回退后旧数据原地可读。
- 结论（通过 / 未通过 / 部分通过 / 未执行）：**通过**。PY02-A—E 五个场景全部执行并通过；基线 370 例零回归（当前 416 例全绿，含并行 PY-03 的 23 例）；11 条 PY-02 路由逐条对账一致；60 个 monkeypatch 名字与 13 个 Path 常量兼容性核对通过；3 次定向变异证明测试确实拦截真实依赖。
- 该结论是否满足下一阶段前置：PY-03 的硬前置是「PY-01、PY-02」。PY-02 已交付网络无关的账号定位与凭据描述仓储（`backend/repositories/{accounts,sites,settings,ref}.py`），入口保留兼容转发、外部行为不变、读写全部走约定路径。**是否开启 PY-04 由编排方按门槛判断，本报告不自动宣称已获授权**；且需先解决本工作树上 PY-02/PY-03 同文件并行的复核问题。
- 路线图已更新的条目与报告链接：**未更新路线图状态文件**（按任务约束由编排方统一维护）。报告路径：`docs/reports/PY-02-2026-09-24/report.md`。
- 用户授权范围是否已经完成；不能仅凭通过结论自动扩张范围：本批授权范围为 PY-02，**已完成**。不据此启动 PY-04/PY-05/PY-06 或任何稳定 ID 迁移、JSON 重命名、认证桶合并、前端改版、Go/SQLite/Playwright 动作。
