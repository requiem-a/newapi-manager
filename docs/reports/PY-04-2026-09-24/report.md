# PY-04 阶段验收报告：调用密钥服务与三条路由

报告日期：2026-09-24。对应[验收规格 §9 PY-04](../acceptance/python-refactor.md#9-py-04调用密钥服务与路由)与 [PY04-A—E](../acceptance/python-refactor.md#9-py-04调用密钥服务与路由)。本报告只覆盖 PY-04（`resolve_key_ctx`、list/reveal、密钥列表与明文缓存、create/delete 与三条 `/api/keys/*` 路由），不含 PY-05 的签到编排、PY-06 的查询/监控/用量、PY-07 的路由与资源收尾。工作状态由编排方统一维护在路线图，本报告不自行更新。

## 本次范围与版本

- 阶段/工作项：PY-04 调用密钥（sk-key）服务与三条路由。核心目标：把入口里「上游 `/api/token/` 记录的本地管理」整块（账号引用解析的联网部分、列表/取全量明文、两级缓存、建/删业务、三条路由）收敛到 `backend/services/keys.py` 单一所有者，并**逐条保留已验证行为**；同时按规格 §3 修复 `_keys_list_cache` 的**重绑定**隐患。
- 用户授权的范围：M0—M1 / PY-00—PY-08 整批授权；本次只执行 PY-04。允许：`resolve_key_ctx`、list/reveal、缓存、create/delete 的业务及三条路由归属。不做：缓存先返回的新协议、分页扩展、编辑令牌、高级限制、UI 改动、稳定 ID 迁移、Go/SQLite/Playwright。
- 前置验收报告及结论：
  - `docs/reports/PY-00-2026-09-24/report.md`：结论 `部分通过`（PY00-A 因交付前曾存在已修复的 `.env` 写入隔离漏洞记部分通过）。
  - `docs/reports/PY-01-2026-09-24/report.md`：结论 `通过`（提供 `backend/app.py::create_app` + `AppDeps` 注入模式与「按组合层模块名现读」范式）。
  - `docs/reports/PY-02-2026-09-24/report.md`：结论 `通过`（提供 `backend/repositories/ref.py::locate` 与 `reveal_scope`，本批的纯定位直接复用）。
  - `docs/reports/PY-03-2026-09-24/report.md`：结论 `通过`（提供 `backend/upstream.py` 的 session/请求 hook 归属；该报告把 `_keys_reveal_lock`、`_keys_reveal_until`、`_agentrouter_key_sessions`、`_agentrouter_login_lock` 明确留为「PY-04 范围」，本批已接管）。
  - **PY-05 正并发执行**（同工作树）。本批**未编辑** `backend/checkin.py`、`tests/test_py05_checkin_orchestration.py`，也未重排其代码。
- 开始与最终代码提交/未提交改动标识：起点 `HEAD = 29226ab6d5c825f36fcccb580891850797a4fb3a`（`git rev-parse HEAD` 核对，与规格 §2 静态起点一致）。分支 `codex/python-refactor-deepseek`。工作树含未提交源码改动，**本批未做任何提交**。
- 当前源码副本的变更文件摘要或哈希（完整列表见 `hashes.txt`；**结论只绑定这一组**）：
  - `backend/services/keys.py`：sha256 `914a749d34b28dde2e674deb85e6a5febc517452542da723e2ab306d660aee17`，1051 行。**本批复跑修正 1 处**（见「正确性与实际限制」第 1 条）：agentrouter 登录的连接池 key 恢复出口代数。
  - `tests/test_py04_keys_service.py`：sha256 `cb47882c176a8a8a77215aa9f09db2d1ca7b11c3fb793ac649076c09dff08891`，1043 行，**44 例**（上一版 22 例；本批补强 22 例，未删除或放宽任何既有断言）。
  - `balance_server.py`：sha256 `706fa8d5eea25b25e3d8cac1366f648525839247c6310c99fb631f9807cf7542`，2839 行。**本批未编辑**（哈希与编排方给出的值一致；上一版 `hashes.txt` 记的 `9985421d…` 是 PY-05 修改前的旧副本）。
  - `backend/repositories/locations.py`（102 行）、`backend/repositories/ref.py`（PY-02，本批未改）、`backend/checkin.py`、`backend/app.py`、`backend/upstream.py`：非本批产物。
  - 证据目录内的脚本：`py04_ownership_probe.py`、`py04_cache_identity_probe.py`、`route_reconcile_py04.py`。
- 执行日期、系统、Python/Node/包管理器与依赖版本：2026-09-24；Windows-11-10.0.26200-SP0（win32 x64）；Python 3.12.11（uv 0.11.30）；Node v22.22.3；fastapi 0.128.0、starlette 0.50.0、curl-cffi 0.15.0、pydantic 2.12.5、uvicorn 0.40.0、pytest 9.0.2、httpx 0.28.1、ruff 0.14.14。详见 `env.txt`。
- 实际工作目录、验证副本、临时数据目录、测试端口：
  - 工作目录：`C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`。
  - 验证副本：本工作树本身（含未提交源码，未用 `git archive HEAD`）。
  - 临时数据目录：导入前设置绝对临时 `NEWAPI_DATA_DIR=C:/Users/ytz/AppData/Local/Temp/py04-resume-data` 与虚构 `AUTH_USERNAME=py04-resume-user` / `AUTH_PASSWORD=py04-resume-pass`；三个探针脚本各自另起 `mktemp -d`（`py04-probe-*` / `py04-identity-*` / `py04-route-*`）。
  - 测试端口：**本批未启动任何服务、未占用任何端口**（TestClient 走进程内 ASGI，不监听 socket）。

## 完成内容与边界

| 原职责/行为 | 当前归属/实现 | 对应外部入口 | 本批是否改变语义 | 证据 |
| --- | --- | --- | --- | --- |
| `resolve_key_ctx`：把 `token:i`/`cookie:i`/`login:i`/`site:<id>:i` 解析成 `KeyCtx` | 纯定位在 `backend/repositories/ref.py::locate`（PY-02，本批未改）；**联网上下文准备**（WAF 预热、上游会话换取、请求闭包构造、配额单位）在 `backend/services/keys.py::resolve_key_ctx`；入口 `resolve_key_ctx` 是薄包装，调用前 `_sync_key_deps()` + `_install_entry_hooks()` | 内部（三条密钥路由 + 余额查询共用） | 否（错误文案与分支顺序逐字一致；`token`/`cookie` 的 PAT/cookie 头不互串） | `test_PY04A_四类账号都能经HTTP列出密钥且引用与provider标签一致`、`test_PY04A_建删两条入口在anyrouter两类账号上都可用且凭据不互串`、`cmd-07-ownership-probe.txt` |
| `list_account_keys`（列出一个账号的密钥，可选取全量明文） | `backend/services/keys.py::list_account_keys` | 内部（三条路由调用） | 否（分页、`total`/`truncated`、额度换算、`cached`/`cached_at`、脱敏回退与 warning 逐字保留） | `test_PY04B_*`（5 例）、`test_PY04C_首次列出落缓存_第二次零上游且带命中标识`、`test_keys.py` 全绿 |
| `reveal_key_values`（脱敏换全量：批量优先、逐条兜底） | `backend/services/keys.py::reveal_key_values`；明文进 `_key_value_cache` | 内部 | 否（429/401-403/404/500/部分失败的边界与 warning 文案一致；**不导出脱敏值**；无新增重试） | `test_PY04D_*`（7 例） |
| `_reveal_accounts` / `_keys_cache_store_if_complete`（跨账号协调取全量、撞限流换出口、熔断） | `backend/services/keys.py`（`_MihomoSwitcherBase` / `_KeysExitRotator` 也随实现迁入，入口保留 `_KeysExitRotator` 名字作测试替换点） | 内部（`/api/keys/list` 调用） | 否（批大小、并发、换出口上限、熔断窗口、「另一个轮换在跑就退化直连」全部未变） | `test_PY04C_补取等待策略常量与基线一致`、`test_PY04C_撞限流换出口重试并回写缓存`、`test_PY04C_出口用尽则熔断且窗口内零上游`、`test_PY04C_另一个轮换在跑时不切节点`、`test_keys.py::test_撞限流自动换出口重试并回写缓存` |
| 密钥列表缓存 `_keys_list_cache`（落盘 `keys_cache.json`，30 天清理） | **唯一所有者** `backend/services/keys.py::KeyCacheStore`（`keys_cache.items`，**永不重绑**）；入口 `_keys_list_cache` 只是同一 dict 的兼容别名 | 内部（服务读写，落盘） | **是（修复重绑定隐患）**：`load()/reset()` 一律就地 `clear()+update()`，不再 `global` 重绑 | `test_PY04C_列表缓存身份在加载后与重置后都不变`、`test_PY04C_缓存写入与落盘都指向同一对象`、`cmd-07-ownership-probe.txt` |
| 明文 key 缓存 `_key_value_cache`（纯内存，`ref:token_id` -> 明文） | `backend/services/keys.py::_key_value_cache`；入口 `_key_value_cache` 是别名 | 内部 | 否（键方案与失效点未动；进程重启即全丢是既有行为） | `test_PY04C_明文缓存与熔断状态都只有一份对象`、`test_PY04C_刷新时明文缓存命中不再花限流配额` |
| `agentrouter` 登录会话 `_agentrouter_key_sessions`（唯一保存者、TTL、落盘） | `backend/services/keys.py`；入口 `_agentrouter_key_sessions` / `save_agentrouter_sessions` / `load_agentrouter_sessions` 保留兼容名（按模块级路径现读） | 内部（`login:i` 账号解析） | 否（TTL 6h、串行锁 + `sleep(1.5)`、429/非 JSON/无 user id 分类文案一致） | `test_PY04A_agentrouter登录的连接池key带出口代数`、`test_keys.py::test_agentrouter复用缓存的session不重复登录` |
| `_keys_reveal_lock` / `_keys_reveal_until`（取全量串行锁与按 scope 熔断） | `backend/services/keys.py`；入口同名别名 | 内部 | 否 | `test_PY04C_补取等待策略常量与基线一致`、`test_PY04C_出口用尽则熔断且窗口内零上游` |
| `POST /api/keys/list` handler | 入口薄包装 `keys_list` -> `_SERVICE_KEYS_LIST`（服务实现）；路由注册未变 | `POST /api/keys/list` | 否（入参 `{refs, refresh}`、出参 `{success, accounts[]}` 逐字一致） | `cmd-08-route-reconcile.json`、`test_PY04A_HTTP入口实际调用服务实现` |
| `POST /api/keys/create` handler | 入口薄包装 `keys_create` -> `_SERVICE_KEYS_CREATE` | `POST /api/keys/create` | 否（美元→原始额度换算、名称校验、建后 `refresh=True` 重列） | `cmd-08-route-reconcile.json`、`test_PY04A_create与delete也实际调用服务实现`、`test_PY04E_创建成功只更新正确账号的缓存` |
| `POST /api/keys/delete` handler | 入口薄包装 `keys_delete` -> `_SERVICE_KEYS_DELETE` | `POST /api/keys/delete` | 否（成功后按 `ref:id` 与 `ref\|账号名` 精确失效，再 `refresh=True` 重列；失败不碰缓存） | `cmd-08-route-reconcile.json`、`test_PY04E_删除成功只清正确账号的两个缓存`、`test_PY04E_删除失败时上游只打一次且缓存全保` |
| `TOKEN_LIST_PATH` / `TOKEN_PAGE_SIZE` / `KEYS_CACHE_MAX_AGE` / `KEYS_REVEAL_*` 常量 | 值定义在服务；入口保留同名常量（`TOKEN_PAGE_SIZE` 由 `bs.TOKEN_PAGE_SIZE` 现读，测试用 `bs.TOKEN_PAGE_SIZE` 断言仍生效） | 内部 | 否（值未变：`/api/token/`、100、30 天、4/6/1200） | `test_PY04B_只取第一页不扩分页也不悄悄拉全量`、`test_PY04C_补取等待策略常量与基线一致` |

### 保留的兼容转发与原因（状态/资源所有者）

| 兼容转发（入口 `balance_server`） | 为什么保留 | 所有者 |
| --- | --- | --- |
| `keys_list` / `keys_create` / `keys_delete` | 路由表按名注册；`test_py04_keys_service.py` 与旧调用方按名引用；包装负责每次调用前安装入口侧依赖 | `backend/services/keys.py`（实现） |
| `_keys_list_cache` / `_key_value_cache` / `_keys_reveal_until` / `_keys_reveal_lock` / `_agentrouter_key_sessions` / `_agentrouter_login_lock` | `tests/test_keys.py` 直接 `.clear()` / 下标读写这些名字；别名与服务的对象**同一个**，不是拷贝 | `backend/services/keys.py` |
| `KeyCtx` / `_parse_token_items` / `_token_row` / `reveal_key_values` / `list_account_keys` / `_reveal_scope` / `_reveal_accounts` | 既有测试直接构造/调用（`tests/test_keys.py` 的 `RecordingCtx(bs.KeyCtx)` 等） | `backend/services/keys.py` |
| `load_keys_list_cache` / `save_keys_list_cache` / `load_agentrouter_sessions` / `save_agentrouter_sessions` | 启动生命周期与既有测试按名调用；内部转发到服务，路径仍按本模块名字现读 | `backend/services/keys.py` |
| `_agentrouter_session` / `resolve_key_ctx` | `tests/test_keys.py:241/422/433` 用 `monkeypatch.setattr(bs, 'resolve_key_ctx', 替身)`；`test_usage.py` 等替换 `bs._agentrouter_session`。服务里对应的名字被 `_install_entry_hooks` 换成「按入口名现读」的代理，**不做导入期快照** | 服务的 `_SERVICE_RESOLVE_KEY_CTX` / `_SERVICE_*`（原始实现）+ 入口包装 |
| `_KeysExitRotator` | `tests/test_keys.py:477/491/507` 用 `lambda: 替身` 替换 | `backend/services/keys.py::_KeysExitRotator` |

### 状态与资源归属（规格 §3 交付项）

规格 §3 要求每个对象**只有一个权威持有方**，创建/共享/更新/关闭责任可追踪。本批负责的行是「密钥快照与明文缓存」，同批接管的相邻行一并列出：

| 对象 | 权威持有方（唯一） | 创建 | 共享方式 | 更新 / 失效 | 本批是否改动 |
| --- | --- | --- | --- | --- | --- |
| 密钥**列表**缓存 `keys_cache.items`（`ref\|账号名` -> `{ts,result}`，落盘 `keys_cache.json`） | `backend/services/keys.py::keys_cache`（`KeyCacheStore`） | `KeyCacheStore.__init__` 一次绑定，`__slots__` 固定 | 入口 `_keys_list_cache` 是同一 dict 的**别名**（赋值，非拷贝）；服务每次取用经 `keys_list_cache_items()` **按入口名现读** | 写：`_store_cache()` / `_keys_cache_store_if_complete()`（就地）；失效：`discard(ref\|名)`、`save()` 的 30 天清理、`load()/reset()` 的就地 clear+update | **是**：消灭 `global` 重绑（recon §9-1） |
| 密钥**明文**缓存 `_key_value_cache`（`ref:token_id` -> 明文，纯内存） | `backend/services/keys.py::_key_value_cache` | 模块导入时一次绑定（模块级 dict） | 入口同名别名（同一对象）；`key_value_cache` 也是同一对象的第二别名 | 写：`reveal_key_values` 取到明文时；失效：`keys_delete` 成功时按 `ref:id` 精确 `pop` | 否（键方案与失效点保持） |
| 取全量串行锁 `_keys_reveal_lock` | `backend/services/keys.py` | 模块导入 | 入口同名别名 | 无（`asyncio.Lock` 生命周期 = 进程） | 否（所有权从入口登记到服务） |
| 限流熔断 `_keys_reveal_until`（按 scope 时间戳） | `backend/services/keys.py` | 模块导入 | 入口同名别名 | 就地 `[scope] = ts`（出口用尽时），**无重绑** | 否（所有权登记） |
| agentrouter 登录会话 `_agentrouter_key_sessions` | `backend/services/keys.py` | 模块导入 | 入口同名别名 | 登录成功 `[name] = {...}`（就地）；过期过滤在 `load_agentrouter_sessions`；失效删除在入口 `balance_server.py:1489`（`pop(account.name)`） | 否（所有权登记） |
| agentrouter 登录串行锁 `_agentrouter_login_lock` | `backend/services/keys.py` | 模块导入 | 入口同名别名 | 无 | 否（所有权登记） |

**读、变更、失效来自同一所有者、不暴露多份拷贝的证明**（规格 §3 原文：「缓存检查还须包含加载/重置后的对象一致性；只在初始化时比较对象相等，无法发现重新赋值造成的新旧模块状态分裂」）：

1. `cmd-07-ownership-probe.txt`：在 **import 后 → `load()`（有磁盘文件）后 → `_store_cache()` 写入后 → `reset()` 后 → 二次 `load()` 后** 五个时点，`keys_cache.items is bs._keys_list_cache is keys.keys_list_cache_items()` 恒为 `True`；加载的条目在**入口别名**与**服务读路径**两侧同时可见；`_store_cache()` 的写入在入口别名里可见且**磁盘内容与内存逐键相等**。
2. AST 扫描：`backend/services/keys.py` 里 `self.items` 只在 `__init__` 绑定一次（第 108 行），无 `_keys_list_cache` 名字赋值，`global` 只出现在 `configure()` 的 `_deps, _owner`（依赖注入点）；`balance_server.py` 里**没有任何** `global _keys_list_cache`。
3. `tests/test_py04_keys_service.py` 的对应断言：`test_PY04C_列表缓存身份在加载后与重置后都不变`、`test_PY04C_缓存写入与落盘都指向同一对象`、`test_PY04C_明文缓存与熔断状态都只有一份对象`（`bs._key_value_cache is keys.key_value_cache is keys._key_value_cache` 等 5 组同一性）。

### 三条路由对账（规格 §9 交付项）

`cmd-08-route-reconcile.json`（脚本 `route_reconcile_py04.py`，退出码 0）在隔离环境对账：

| 方法 | 路径 | 注册次数 | handler | endpoint 归属 | 服务实现 |
| --- | --- | --- | --- | --- | --- |
| POST | `/api/keys/list` | 1 | `keys_list` | 入口包装（`table[(POST,/api/keys/list)] is bs.keys_list`） | `keys_service.keys_list`，入口以 `_SERVICE_KEYS_LIST` 保存同一对象 |
| POST | `/api/keys/create` | 1 | `keys_create` | 入口包装 | `keys_service.keys_create`（`_SERVICE_KEYS_CREATE`） |
| POST | `/api/keys/delete` | 1 | `keys_delete` | 入口包装 | `keys_service.keys_delete`（`_SERVICE_KEYS_DELETE`） |

同一脚本另核对：全量**显式路由 52 条**（API 50 + 页面 2），与规格 §2 静态起点一致；框架自动路由 8 条（`/docs`、`/docs/oauth2-redirect`、`/openapi.json`、`/redoc` 各带 HEAD）单列，未混入基线。**本批只搬实现，未新增/删除/重复注册任何路由。**

### 缓存与会话归属图（规格 §9 交付项）

```
写/读路径（全部经同一个所有者）
  HTTP /api/keys/*  →  balance_server 薄包装（每次调用装依赖 + 装 hook）
                        ↓ _SERVICE_KEYS_*（服务原始实现）
                      backend/services/keys.py
                        ├── resolve_key_ctx ──→ backend.repositories.ref.locate（纯定位，PY-02）
                        │                    └─→ backend.repositories.locations（头/cookie 纯描述）
                        ├── list_account_keys ─┬→ keys_cache.items（列表成品，落盘）
                        │                      └→ _key_value_cache（明文，纯内存）
                        ├── _reveal_accounts ──→ _KeysExitRotator（mihomo 出口，restore 在 finally）
                        ├── keys_create / keys_delete（上游写，无重试）
                        └── _agentrouter_key_sessions（上游会话，落盘，唯一保存者）

对象同一性（探针实测，全部 True）
  bs._keys_list_cache      is  keys.keys_cache.items          （服务按入口名现读，别名不重绑）
  bs._key_value_cache      is  keys._key_value_cache          （不是列表缓存的别名）
  bs._keys_reveal_until    is  keys._keys_reveal_until
  bs._keys_reveal_lock     is  keys._keys_reveal_lock
  bs._agentrouter_key_sessions is keys._agentrouter_key_sessions
  bs._agentrouter_login_lock   is keys._agentrouter_login_lock
  bs._UPSTREAM_POOL        is  pool.upstream_pool()           （PY-03 已登记，本批未动）

入口不再持有的东西
  · 无 `global _keys_list_cache`（旧重绑点已删）
  · 无独立的列表缓存 dict、无明文缓存副本、无第二把取全量锁、无第二份熔断表
```

### test_keys.py 与 HTTP 行为映射（规格 §9 交付项）

既有 `tests/test_keys.py`（613 行，40 例，全绿）直接调用 `bs.*` 模块级名字；本批新增的 HTTP 级用例（44 例）走真实 `/api/keys/*`。两者互补，映射如下：

| 行为 | `tests/test_keys.py`（模块级调用） | `tests/test_py04_keys_service.py`（HTTP 入口） |
| --- | --- | --- |
| 旧数组/新分页形态解析 | `test_新版分页形态与旧版数组形态都能解析` | `test_PY04B_旧数组形态与新分页形态都保留total与truncated`、`test_PY04B_旧数组形态的total按返回条数且不标截断` |
| 页容量与截断 | `test_超过一页时标记截断` | `test_PY04B_只取第一页不扩分页也不悄悄拉全量`、`test_PY04B_超过单页容量时只回一页并标记截断` |
| 额度换算 / 脱敏识别 | `test_额度按站点单位换算成美元且识别脱敏`、`test_明文key不标记脱敏`、`test_列表带出全部可展示字段` | `test_PY04B_额度按站点单位换算且脱敏标记保留` |
| 失败形态 | `test_上游报错原样透出`、`test_非JSON响应不抛异常` | `test_PY04B_列表失败形态与基线一致`、`test_PY04A_未指定账号与create名称为空的失败形状与基线一致`、`test_PY04A_create与delete的坏引用失败形状与基线一致` |
| 取全量：批量 / 逐个 / 拒绝 | `test_默认就取全量key`、`test_批量接口一次取完`、`test_没有批量接口时退回逐个取`、`test_没有批量接口且密钥过多时拒绝逐个取` | `test_PY04D_批量端点不可用且密钥不多时逐个回退`、`test_PY04D_批量端点不可用且密钥过多时拒绝逐个取`、`test_PY04D_批量端点500也走既有回退` |
| 限流与 warning 边界 | `test_限流时给出人话提示而不是静默失败` | `test_PY04D_限流时保持脱敏只给warning且不新增重试`、`test_PY04D_批量部分失败只标注未取到的数量`、`test_PY04D_逐条兜底部分失败只标注数量`、`test_PY04D_认证失败不落入逐个兜底` |
| 缓存命中 / refresh / 重启 | `test_列表结果落缓存_第二次零上游`、`test_refresh参数绕过缓存`、`test_缓存里存全量列表_第二次零上游直接可见`、`test_旧缓存里的脱敏条目读取时自动补全并回写`、`test_缓存落盘重启后仍可用`、`test_缓存按ref加账号名隔离`、`test_失败的结果不进缓存` | `test_PY04C_首次列出落缓存_第二次零上游且带命中标识`、`test_PY04C_refresh绕过列表缓存重查列表`、`test_PY04C_模拟重启后缓存从磁盘恢复且明文值可见`、`test_PY04C_旧缓存里的脱敏条目读取时补全并回写`、`test_PY04C_刷新时明文缓存命中不再花限流配额`、`test_PY04C_缓存写入与落盘都指向同一对象`、`test_PY04C_列表缓存身份在加载后与重置后都不变` |
| 撞限流换出口 / 熔断 | `test_撞限流自动换出口重试并回写缓存`、`test_撞限流出口用尽则熔断且期间零上游`、`test_agentrouter轮换进行时不切节点` | `test_PY04C_撞限流换出口重试并回写缓存`、`test_PY04C_出口用尽则熔断且窗口内零上游`、`test_PY04C_另一个轮换在跑时不切节点`、`test_PY04C_补取等待策略常量与基线一致` |
| 建 / 删 | `test_创建密钥把美元额度换算成原始额度`、`test_创建无限额度密钥不写额度`、`test_创建后重新列出以便拿到新key的完整值`、`test_创建时名称为空或过长被拦下`、`test_删除后清掉该key的缓存`、`test_删除失败时不清缓存`、`test_删除必须带id` | `test_PY04E_创建成功只更新正确账号的缓存`、`test_PY04E_创建失败不改任何缓存且不新增重试`、`test_PY04E_删除成功只清正确账号的两个缓存`、`test_PY04E_删除失败不误删另一个账号的缓存`、`test_PY04E_删除成功只失效被删账号的列表缓存键`、`test_PY04E_两个账号同名时缓存仍按下标隔离`、`test_PY04E_创建成功不触碰另一个账号的缓存`、`test_PY04E_删除失败时上游只打一次且缓存全保` |
| 引用解析 / 凭据不互串 | `test_未知或越界的ref给出明确错误`、`test_站点账号的ref解析出该站点的单位与显示名`、`test_anyrouter两类账号都能解析且cookie账号不带Bearer`、`test_agentrouter复用缓存的session不重复登录`、`test_agentrouter登录失败时不抛异常而是返回错误`、`test_anyrouter被限流时报错而不是当成空列表` | `test_PY04A_四类账号都能经HTTP列出密钥且引用与provider标签一致`、`test_PY04A_失败的账号引用返回错误占位而不影响其它账号`、`test_PY04A_建删两条入口在anyrouter两类账号上都可用且凭据不互串`、`test_PY04_入口resolve_key_ctx仍按模块名字现读四类桶` |
| 批量列出顺序 / 坏账号隔离 | `test_批量列出时坏账号不影响好账号`、`test_批量列出保持传入顺序`、`test_没有refs时直接报错` | `test_PY04A_四类账号都能经HTTP列出密钥且引用与provider标签一致`（顺序）、`test_PY04A_失败的账号引用返回错误占位而不影响其它账号`、`test_PY04A_未指定账号与create名称为空的失败形状与基线一致` |
| 归宿（新增） | — | `test_PY04_三条路由的endpoint实际是入口包装且落到服务实现`、`test_PY04A_HTTP入口实际调用服务实现`、`test_PY04A_create与delete也实际调用服务实现` |

## 验收结果

| 场景编号 | 测试输入与触发方式 | 实际观察/数值 | 结论 | 用例、命令输出或截图 |
| --- | --- | --- | --- | --- |
| PY04-A | 经三条 `/api/keys/*` HTTP 入口调用四类账号替身（`token:0` PAT、`cookie:0` 会话、`login:0` 账密、`site:demo:0` 通用站点），上游全部为虚构替身 | `POST /api/keys/list` 返回 4 个账号，`ref` 顺序与传入一致，`name=[pat0,ck0,ar0,st0]`、`provider=[AnyRouter,AnyRouter,AgentRouter,Demo]`，每条 key 行含 `id/name/key/masked/status/remain_quota/used_quota`；坏 ref 返回 `{'ref':'nope','name':'nope','provider':'','success':False,'error':'未知的账号类型：nope'}` 且不影响其它账号；create/delete 在 PAT 与 cookie 账号上分别发出 `Authorization: Bearer <PAT>` 与「无 Authorization + `api_user` cookie」，两类凭据不互串；`/api/keys/list` 的 HTTP 路径实测调用到服务模块的 `list_account_keys`（spy 记录 `('list_account_keys','token:0',False,False)` + `('_reveal_accounts',1)`） | 通过 | `test_PY04A_*`（5 例）、`test_PY04_三条路由的endpoint实际是入口包装且落到服务实现`、`test_PY04A_HTTP入口实际调用服务实现`、`cmd-07-ownership-probe.txt` |
| PY04-B | 上游分别返回旧数组形态 / 新分页形态 / 明文 / 脱敏 / 单页 100 条而 `total=300` | 旧数组：`total=len(items)`、`truncated=False`；新分页 `total=300` 且返回 100 行时 `truncated=True`；`quota_per_unit=1000000` 下 `remain_quota=1500000 → 1.5`、`used_quota=250000 → 0.25`；`masked` 按 `'*' in key` 判定；**全过程只发 1 次 `GET /api/token/?p=1&page_size=100`**，未翻页、未拉全量；500 / 非 JSON / `success:false` 三种失败形态逐字保留且失败结果不进缓存 | 通过 | `test_PY04B_*`（5 例）、`cmd-05-py04-newtests.txt` |
| PY04-C | 首次列出 → 第二次命中 → 显式 `refresh:true` → 清内存后 `load_keys_list_cache()` 模拟重启 → 再列出；另注入 429 与熔断窗口 | 首次 `cached` 缺失，第二次 `cached=True` 且 `cached_at` 有值、上游零请求；`refresh=true` 重列（GET 计数 1→2）且不算缓存命中；重启后命中磁盘缓存、明文直接可见、零上游；`load()`/`reset()` 后入口别名、服务读路径与 `keys_cache.items` **仍是同一对象**，磁盘内容与内存逐键相等；补取等待策略常量 `4 / 6 / 1200` 未变，撞 429 后换出口重试 1 次成功并回写缓存、`restore()` 被调用 1 次；出口用尽则记 `_keys_reveal_until['site:demo']` 且窗口内再打开零上游取明文；另一个轮换在跑时**不构造轮换器、不走代理出口** | 通过 | `test_PY04C_*`（9 例）、`cmd-07-ownership-probe.txt`（41/41） |
| PY04-D | 批量明文端点返回 404 / 500 / 429 / 401 / 部分缺失；旧版无 batch 且待取 7 条 | 404/500 且待取 ≤5 时逐个回退（每次只取一次，无新增重试）；404 且待取 7 条时拒绝并给「请逐个查看」，**保持脱敏、不发任何逐个请求**；429 时保持脱敏原值 + 限流文案，批量调用次数 1（无重试）；401 时不落入逐个兜底且提示 access_token 可能失效；批量缺 1 条 → `1 个密钥未取到完整值`，未取到的行保持 `masked=True` 与原脱敏串；逐条兜底部分失败同理，失败值**绝不进 `_key_value_cache`** | 通过 | `test_PY04D_*`（7 例） |
| PY04-E | 建/删成功与失败；两个账号（`site:demo:0` / `site:demo:1`）共用同一上游 key id=5；另构造两账号**同名** | 创建成功：`remain_quota` 由美元换算（5 → 5×quota_per_unit）、`unlimited_quota=False`、`expired_time=-1`；只写入 `site:demo:0\|st0` 一个列表缓存键，另一账号的列表缓存与明文缓存逐字段未动；创建失败（`success:false`）→ `{'success': False, 'error': '额度不足'}`，上游 POST 只 1 次，两个缓存原样；删除成功：只 `pop('site:demo:0:5')` + `discard('site:demo:0\|st0')`，另一账号的 `site:demo:1:5`/`site:demo:1\|st1`（含其 `ts`）完好；删除失败（HTTP 500 / `success:false`）→ 不重试、不重列、两侧缓存全保；两账号同名时仍按 ref 下标隔离 | 通过 | `test_PY04E_*`（8 例） |
| PY04-归属 | 观察加载后/重置后的对象一致性（规格 §3 强制项） | 见「状态与资源归属」一节的 5 时点证据；AST 扫描确认服务里 `self.items` 仅 `__init__` 绑定一次、无 `_keys_list_cache` 名字赋值，入口无 `global _keys_list_cache` | 通过 | `cmd-07-ownership-probe.txt`、`test_PY04C_列表缓存身份在加载后与重置后都不变`、`test_PY04C_缓存写入与落盘都指向同一对象` |
| PY04-路由 | 隔离环境对账 52 条显式路由与三条密钥路由 | 显式 52（API 50 + 页面 2）、框架 8 条单列；三条密钥路由各注册 1 次、endpoint 为入口包装、入口持有服务原始实现 | 通过 | `cmd-08-route-reconcile.json`、`cmd-08-route-reconcile.note.txt` |
| PY04-登录key | 两次 agentrouter 登录，中间 `http.bump_exit_generation()`，记录 `bs._get_cffi_session` 收到的 key | 修复前 `['agentrouter-keys','agentrouter-keys']`（**不含出口代数**，与基线不一致）；修复后 `['agentrouter-keys:g0','agentrouter-keys:g1']`，与 `http.session_key` / 基线 `_ar_session_key` 一致 | 通过 | `test_PY04A_agentrouter登录的连接池key带出口代数`、`cmd-07-ownership-probe.txt`（含 HEAD 基线逐字对账） |
| PY04-身份记录 | 模拟「账号 A 被移除、B 变成同一 ref 下标且恰好共用同一上游 token id」 | 复现既有不足：列表缓存因键含账号名而未命中（安全），**明文缓存 `site:demo:0:5` 键不含账号名，把 A 的明文回给了 B 且零上游请求**；逐字核对 HEAD 基线证实键方案一致（历史不足，非本批引入） | 通过（按规格只记录） | `cmd-09-cache-identity-probe.txt`、`py04_cache_identity_probe.py` |

## 验证命令

工作目录统一为 `C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx`；每个命令前导出虚构 `AUTH_USERNAME`/`AUTH_PASSWORD` 与绝对临时 `NEWAPI_DATA_DIR`（见 `env.txt`）。**每条命令的退出码单独记录在对应输出文件末行**（格式 `EXIT=<码>`）。

| 命令与工作目录 | 退出码 | 关键结果 | 完整输出位置 |
| --- | --- | --- | --- |
| `uv run python -X utf8 -m pytest tests/ -q` | 0 | **483 passed**（含 PY-04 的 44 例与 PY-05 的 23 例） | `cmd-01-pytest.txt` |
| `uv run ruff check --no-fix backend/ balance_server.py tests/test_py04_keys_service.py docs/reports/PY-04-2026-09-24/` | 0 | All checks passed | `cmd-02-ruff.txt` |
| `node --test tests/*.mjs` | 0 | 8/8 pass，0 fail | `cmd-03-node.txt` |
| `git diff --check` | 0 | 无空白错误；仅 5 条 CRLF 提示（既有） | `cmd-04-git-diff-check.txt` |
| `uv run python -X utf8 -m pytest tests/test_py04_keys_service.py -q` | 0 | 44 passed（上一版 22 例） | `cmd-05-py04-newtests.txt` |
| `uv run python -X utf8 -m pytest tests/test_keys.py tests/test_newapi_sites.py tests/test_usage.py tests/test_backend_http_contract.py tests/test_integration_lifecycle.py tests/test_py03_upstream_resources.py tests/test_py02_repositories.py -q` | 0 | 227 passed（本批改动未影响任何前置/邻接回归） | `cmd-06-prereq-regressions.txt` |
| `uv run python -X utf8 docs/reports/PY-04-2026-09-24/py04_ownership_probe.py` | 0 | 41/41 项符合预期（对象同一性 5 时点、AST 扫描、路由归属、反空转、登录 key 代数） | `cmd-07-ownership-probe.txt` |
| `uv run python -X utf8 docs/reports/PY-04-2026-09-24/route_reconcile_py04.py` | 0 | 显式路由 52（API 50 + 页面 2）；三条密钥路由各 1 次注册；`keys_route_problems=[]` | `cmd-08-route-reconcile.json` / `cmd-08-route-reconcile.note.txt` |
| `uv run python -X utf8 docs/reports/PY-04-2026-09-24/py04_cache_identity_probe.py` | 0 | 复现并记录明文缓存身份的既有不足；HEAD 基线逐字对账 3/3 | `cmd-09-cache-identity-probe.txt` |
| （补充）`uv run python -X utf8 -m pytest tests/ -q --ignore=tests/test_py05_checkin_orchestration.py` | 0 | 460 passed —— 见下方说明 | `cmd-11-pytest-py05-ignored.txt` |

说明与豁免：

- **`cmd-11` 的由来**：本批复跑开始时，PY-05 测试文件存在并发代理正在修复的挂起/失败（`tests/test_py05_checkin_orchestration.py::test_PY05H_*`，一次全量运行在 339s 报告 `2 failed, 457 passed` 后于 teardown 卡住，被 `timeout` 以 124 结束）。按编排方指示，先用 `--ignore=tests/test_py05_checkin_orchestration.py` 取本阶段独立信号（460 passed，退出码 0）。随后并发代理完成修复：在本报告绑定的哈希下，**含 PY-05 的全量 `tests/ -q` 为 483 passed、退出码 0**（`cmd-01-pytest.txt`）。本报告不评估 PY-05 的验收结论。
- 全量 483 = 本批前 438（含 PY-04 的 22 例）+ 本批新增 22 例 + PY-05 的 23 例；相对「基线 416」无任何失败项。
- 未执行前端 `pnpm build` / `pnpm lint`：本批未改 `frontend/`，按规格 §1「不在本批」处理；ESLint 的 2 条既有诊断状态不因本批改变。
- 网络：全部用例只使用虚构替身（`FakeResponse` / `FakeUpstream` / `_FakeSession`），`tests/conftest.py` 的离线守卫（DNS、`socket.connect`、curl_cffi Session/模块函数）全程生效；任何漏配替身都会以 `NetworkAccessInTest` 明确失败。

## 正确性与实际限制

- **本批是否修改路由、数据格式、凭据用途或运行副作用**：
  - 路由：**未改**（52 条显式路由的数量、方法、路径、handler、注册顺序与基线一致，`cmd-08` 证据）。
  - 数据格式：**未改**（`keys_cache.json` 的文件名与结构、`{ts,result}` 条目形状、`ref:` 引用协议、请求/响应 JSON 形状均保持）。
  - 凭据用途：**未改**。本模块管理的对象是上游 **sk-key**；发往上游的凭据是该账号的 **PAT（`Authorization: Bearer`）或上游会话 cookie** —— 两者不互换、不互串（`CONTEXT.md` §2）。本批**未新增**任何把 PAT 当 sk-key、或把 sk-key 当管理凭据的路径；明文缓存只存 sk-key 明文且仅在 `ref:id` 命中时回填。
  - 运行副作用：**未新增**。上游写操作（create/delete）保持「一次请求、无重试」；补取全量仍会切 mihomo 出口（既有行为），`restore()` 仍在 `finally` 中执行。
- **本批复跑修了 1 处代码**（`backend/services/keys.py`，2 处小改，均在本阶段范围内）：
  1. **agentrouter 登录的连接池 key 丢失出口代数**（正确性回归修复）。迁移前 `_agentrouter_session` 在入口用 `_get_cffi_session(_ar_session_key('agentrouter-keys'), proxies)`，即 key 形如 `agentrouter-keys:g<N>`；抽取后服务把裸 key `'agentrouter-keys'` 传给注入的 `get_session`，代数被丢掉。后果：mihomo 切节点后 keep-alive 隧道不断，登录会继续从**旧出口**出去；而登录接口按**出口 IP 限流**，轮换失效、预算集中打在一个 IP 上。修复：服务内显式用代数持有方 `backend.infra.http.session_key('agentrouter-keys')`（与 `backend/providers/agentrouter.py` 的既有写法一致），并保留 `io.get_session` 注入点（`bs._get_cffi_session` 的 monkeypatch 仍生效）。**注意**：`resolve_key_ctx` 里 **请求闭包** 的 key `'agentrouter-keys-req'` 基线本就不带代数，按「保持兼容」原则**未改**，并在用例中固定为基线契约。
  2. 顺带给 `_request_login` 的取 Session 加了 `io.get_session or http.get_session` 兜底（未注入依赖的纯模块场景不再 `None(...)` 崩溃），不影响入口路径。
  除以上外，实现是逐字等价搬迁（`keys_list`/`keys_create`/`keys_delete`/`list_account_keys`/`reveal_key_values`/`_reveal_accounts`/`_token_row`/`_parse_token_items` 与 HEAD 基线逐字比对一致）。
- **是否有真实联网验证**：**没有**。全部结论只覆盖「离线替身下的行为一致性」。**未验证**：真实上游 `/api/token/` 的实际返回差异、真实 mihomo 节点切换后登录确实走新出口（`_KeysExitRotator` 在用例中是替身）、真实限流阈值（20 次/20 分钟/IP）与真实 429 表现、真实站点是否提供 `POST /api/token/batch/keys`。这些属于联网 e2e，需用户手动在受控环境执行。
- **已发现但本批不处理的问题**：
  1. **明文缓存身份的既有不足（记录，未修复）**：`_key_value_cache` 的键是 `ref:token_id`，**不含账号名**（列表缓存的键 `ref|账号名` 含名字）。当配置中的账号被删除/重排、同一个 ref 下标指向另一条记录、且新记录恰好有同一上游 token id 时，会把这个账号上一次的明文回给新账号（`cmd-09-cache-identity-probe.txt` 复现：B 拿到 A 的明文且零上游请求）。逐字核对 HEAD 证实键方案与迁移前一致，属**历史不足**；修复需要稳定账号 ID，规格 §9 明确「M2 再独立改变策略」、PY-02-E 明确「不在纯迁移中新增稳定 ID 或陈旧引用识别」，故**本批只记录**。建议 M2 把账号名（或稳定 ID）并入明文缓存键，与列表缓存对齐。
  2. `agentrouter` 登录会话 `_agentrouter_key_sessions` 以 `account.name` 为键（单站点命名空间）；改名/换密码重建同名账号时会复用旧会话。同属「身份键不含稳定 ID」一类，记录在案，本批未改。
  3. `_UPSTREAM_POOL` 仍是实例快照（`shutdown_upstream_pool` 置空后入口变量陈旧）、Session 池无 close-all、`reset_session_pool()` 只清调用线程 —— 均属 PY-07。
  4. 密钥列表「缓存先返回 + 后台刷新」的新协议、编辑令牌、分页扩展、高级限制：规格 §9 明确**不做**，本批未引入。
- **需要用户决定的具体差异及建议**：无阻塞性差异。唯一建议是上面第 1 条的 M2 修复范围（是否在稳定 ID 迁移时一并改明文缓存键）。此外，若用户希望「重启后明文仍可复制」，需要把明文缓存落盘 —— 这改变安全面（磁盘上出现 sk-key 明文），本批按基线保持「纯内存、重启即失效」，**不建议**在本批或 M2 轻易改变。

## 回退与阶段结论

- **本批回退方法**：
  - 代码：本批只改了 `backend/services/keys.py`（登录 session key 1 处 + 兜底 1 行）与 `tests/test_py04_keys_service.py`。回退 = 把 `keys.py` 的那两行改回 `sess = io.get_session('agentrouter-keys', account.proxies)`（或直接取上一个副本 `c556c674…`），并删除新增的 22 条用例；`balance_server.py`、`backend/repositories/`、`backend/checkin.py` 本批未动，无需回退。
  - 数据：**无迁移、无格式变化**。`keys_cache.json`（`{ref|账号名: {ts, result}}`）与旧版互读；回退后仍可读。本批验证全程使用临时数据目录，**未触碰真实数据目录**。
- **结论（通过 / 未通过 / 部分通过 / 未执行）**：**通过**。
  - 依据：PY04-A—E 五个场景全部有可复现证据且符合预期；规格 §3 的「加载后/重置后对象一致性」强制项有 5 时点实测证据；三条路由对账无重复/遗漏/错挂；全量 483 passed、ruff 0、node 8/8、`git diff --check` 0；无新增失败项。
  - 绑定版本：本结论只对 `hashes.txt` 中 17:24 记录的那组哈希成立（`balance_server.py 706fa8d5…`、`backend/services/keys.py 914a749d…`、`tests/test_py04_keys_service.py cb47882c…`）。若其后并发批次再次修改入口或服务，应以重新复核后的结论为准。
- **该结论是否满足下一阶段前置**：满足 PY-05/PY-06 对密钥域的依赖（三条路由行为可回归、缓存归属唯一、`resolve_key_ctx` 供余额查询复用）。**但本结论不覆盖 PY-05** —— PY-05 的验收结论以其自身报告为准。
- **路线图已更新的条目与报告链接**：本报告**不直接修改**路线图（由编排方统一回写）。报告路径：`docs/reports/PY-04-2026-09-24/report.md`。
- **用户授权范围是否已经完成**：PY-04 授权范围内的实现归属、行为保持、缓存身份修复与证据交付已完成；**未越界**执行 PY-05/PY-06/PY-07 的工作，也未做规格 §1「不在本批」的性能策略升级、前端改版、Go/SQLite/Playwright。记录在案的两条身份键不足（明文缓存、agentrouter 会话）留待 M2，**不构成本批未完成项**。
