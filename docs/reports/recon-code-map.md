# Python 拆分代码地图（只读侦察报告）

日期：2026-09-24。性质：**只读侦察产物**，未修改任何业务文件。唯一新增文件为本报告。
依据：`docs/acceptance/python-refactor.md`、`docs/deepseek-handoff.md`、`CONTEXT.md`、`AGENTS.md`。
核对方式：`grep -n` + 逐段 `Read` 实际文件；所有行号来自当前工作树实测（非 HEAD 快照）。

## 0. 静态起点与口径

| 项 | 实测值 |
| --- | --- |
| `balance_server.py` 行数 | 4253 |
| `@app.*` 装饰器数 | 53（含 1 个 `@app.middleware("http")`，见 1.3；52 条显式路由 = 50 API + 2 页面，与规格一致） |
| `backend/` Python 文件数 | 19（含 6 个空 `__init__.py`），合计 1526 行 |
| 应用工厂 | **不存在**。`app = FastAPI(...)` 在模块级第 98 行创建，全部路由在导入时注册到该单例 |
| 本轮已迁移量 | 无。`balance_server.py` 中 52 条路由全部仍定义在入口 |

**关键结构性事实**：入口在**导入时**（import 时）就完成了「读取 `.env` → 计算配置 → 创建 app → 注册全部路由 → 建线程池 → 安装 provider hook → 生成随机 AUTH_PASSWORD」这一整套副作用。只有 `startup_event()` 的内才是 startup 时执行。

---

## 1. PY-01：app 工厂、鉴权与生命周期边界

### 1.1 代码位置

| 职责 | 行范围 | 说明 / 触碰的状态 |
| --- | --- | --- |
| `_load_dotenv()` 定义 | 58-71 | 读 `_cfg.PROJECT_ROOT / '.env'`，**只写 `os.environ`**（不覆盖已存在的键）。异常静默 `except OSError: pass` |
| `_load_dotenv()` **调用**（导入时副作用） | 74 | 模块导入即执行 |
| `_lifespan` | 77-95（装饰器 77） | `async with` 进入时 `await startup_event()`（82）；finally 中取消 `_background_tasks` 中所有未完成任务（89-94）再 `usage_service.flush()`（95） |
| `app = FastAPI(...)` | 98 | 模块级单例，`title='New API Balance Manager'`, `lifespan=_lifespan` |
| `AUTH_USERNAME, AUTH_PASSWORD` | 102 | **导入时**调 `auth_service.load_credentials()`；该方法在无 `AUTH_PASSWORD` 时会**生成随机密码并追加写入真实 `.env`**（`backend/services/auth.py:36-38`）——导入即写盘 |
| `TOKEN_EXPIRE_SECONDS` | 103 | `= auth_service.TOKEN_EXPIRE_SECONDS`（30 天） |
| `active_tokens: dict` | 105 | 唯一登录态持有方。登录签发、登出撤销、中间件校验全部直接引用该模块级名字 |
| `login` | 108-113 | POST `/api/login`；读 `AUTH_USERNAME/AUTH_PASSWORD`，写 `active_tokens` |
| `logout` | 116-119 | POST `/api/logout`；`revoke_token(active_tokens, Authorization)` |
| `check_auth` | 122-125 | GET `/api/check-auth`；**刻意无 `success` 外层**，只返回 `{'authenticated': bool}` |
| `auth_middleware` | 128-136 | `@app.middleware("http")`；先 `is_public_path(request.url.path)` 放行，否则 `require_authentication(active_tokens, ...)`，失败返回 `401 + {'success': False, 'error': reason}` |
| `startup_event` | 4021-4091 | 见 1.2 |
| `__getattr__` 兼容垫片 | 230-238 | 仅转发 `_exit_generation` → `http.exit_generation()`；其余抛 `AttributeError` |
| `main` 入口 | 4252-4253 | `if __name__ == '__main__': uvicorn.run(app, host='127.0.0.1', port=8003)` |

**目标态已有雏形**：`backend/api/auth.py` 已实现同形 router（`router = APIRouter()`，`backend/api/auth.py:17`；三条路由 20-38；`auth_middleware` 41-51），且已改为从 **`request.app.state`** 读取 `auth_username` / `auth_password` / `active_tokens`（`backend/api/auth.py:22-23,30,37,47`）。**但入口完全未使用它**——入口的三条路由与中间件是独立实现，状态从模块全局读。这是 PY-01 的核心落差。

### 1.2 `startup_event()` 做的事（4021-4091，全部是 startup 时副作用）

按顺序：
1. `run_usage_key_migration()`（4024）——读+可能写 `daily_usage.json`
2. `load_agentrouter_sessions()`（4026）——读 `agentrouter_sessions.json`
3. `load_keys_list_cache()`（4028）——读 `keys_cache.json`（**会整体重绑定 `_keys_list_cache`**，见 §9）
4. `load_usage_data()`（4031），若 `today not in usage_data` → `_spawn(take_daily_snapshot())`（4032-4034）
5. `_spawn(daily_snapshot_scheduler())`（4035）
6. `load_checkin_settings()`（4039）——读 `checkin_settings.json`，可能把旧 `<id>_auto` 迁移写进 `newapi_sites.json` 并回写 `checkin_settings.json`（888-917）
7. `load_newapi_sites()`（4040）
8. `load_checkin_state()`（4046）→ `_spawn(daily_checkin_scheduler())`（4047）
9. 补签判定与触发：`checkin_state`（4050-4061）、`anyrouter_checkin_state`（4064-4075）、每站点 `load_newapi_checkin_state` + `start_newapi_checkin`（4078-4091）
10. 注意：**没有** `load_newapi_health()` 调用（健康记录靠 `/api/sites/health` 首次读取时懒加载）

### 1.3 导入时 vs 启动时（PY01-D 的直接依据）

**导入时（模块 Import 完成前就发生）**：
- `_load_dotenv()`（74）→ 写 `os.environ`
- 全部 `_cfg.*` 常量重绑定（53-55, 166-179, 193-194, 200-202, 214-218, 221）——**含 `DATA_DIR` 派生出的所有路径**
- `AUTH_USERNAME/AUTH_PASSWORD = auth_service.load_credentials()`（102）→ **可能在真实 `.env` 追加密码**
- `_UPSTREAM_POOL = pool.upstream_pool()`（224）→ **导入即创建 32 线程 ThreadPoolExecutor**
- `anyrouter_provider.set_session_getter(...)` / `agentrouter_provider.set_session_getter(...)` / `newapi_provider.set_session_getter(...)`（248-250）→ provider 全局 hook 指向入口函数
- `newapi_provider.set_request_sender(_newapi_request_via_module)`（257）、`newapi_provider.set_status_cache(waf_cache)`（258）
- `app = FastAPI(...)`（98）与 **全部 52 条路由注册**
- 纯常量/正则：`_WAF_CHALLENGE_RE`（197）、`_ESA_DENY_RE`（198）、`_waf_lock`（384）、`_waf_pass_cache`（2099）、`_balances_query_lock`（2100）、`_keys_reveal_lock`（3505）、`_agentrouter_login_lock`（3144）

**启动时（`_lifespan` 进入后）**：仅 `startup_event()` 那 10 步 + finally 的取消/flush。

**结论**：PY01-D「导入/组装不发上游请求或启动调度」当前**成立**（导入只建池与 hook，不发起请求、不 `_spawn`），但「导入不写盘」**不成立**（`load_credentials()` 可能写 `.env`）。PY-00 的 `route_reconcile.py` 正是靠「导入前先校验 `.env` 不存在」来绕开这一点（`docs/reports/PY-00-2026-09-24/route_reconcile.py:31-34`）。

### 1.4 app 工厂注入点在哪

现状没有任何注入点。可注入的接缝有四处：

| 接缝 | 现状 | 注入建议 |
| --- | --- | --- |
| 配置对象 | 入口 24 个 `_cfg.*` 模块级重绑定（53-224） | 把 `_cfg` 对象作为工厂参数传入，工厂内建 `AppDeps`（data paths、proxy 配置、并发数） |
| 登录态 | 模块级 `active_tokens: dict`（105），三个路由 + 中间件直接闭包引用 | 工厂内创建 dict 并写入 `app.state.active_tokens`（`backend/api/auth.py` 已按此写好） |
| 后台任务集 | 模块级 `_background_tasks: set`（153），`_spawn`（156-161）闭包引用 | 工厂注入 TaskRegistry；`startup_event` 内的 `_spawn` 调用点共 3 处（4034, 4035, 4047） |
| 凭据 | `AUTH_USERNAME/AUTH_PASSWORD` 模块级（102） | `app.state.auth_username/auth_password`（`backend/api/auth.py` 已按此写好） |

`backend/api/auth.py` 的三条路由签名已带 `request: Request`（`backend/api/auth.py:21,29,35`），可直接 `app.include_router(router)`；但**中间件不能靠 include_router 接入**，`auth_middleware` 必须由工厂显式 `app.middleware("http")(backend.api.auth.auth_middleware)`。

### 1.5 循环导入风险

**现状：无 `import balance_server`**（`grep` 整个 `backend/` 无此字符串，符合 PY07-F 的静态判据）。但存在等价的反向依赖，共 **5 类、7 处**：

| # | 位置 | 形态 | 方向 |
| --- | --- | --- | --- |
| 1 | `balance_server.py:248` | `anyrouter_provider.set_session_getter(lambda ...)` | provider 持有入口 lambda |
| 2 | `balance_server.py:249` | `agentrouter_provider.set_session_getter(lambda ...)` | 同上 |
| 3 | `balance_server.py:250` | `newapi_provider.set_session_getter(lambda ...)` | 同上 |
| 4 | `balance_server.py:257` | `newapi_provider.set_request_sender(_newapi_request_via_module)` | provider 持有入口**函数对象** |
| 5 | `balance_server.py:258` | `newapi_provider.set_status_cache(waf_cache)` | provider 持有入口 dict **同一对象** |
| 6 | `balance_server.py:193` | `waf_cache: dict = anyrouter_provider.waf_cache` | 入口别名指向 provider 对象 |
| 7 | `balance_server.py:1172` | `_newapi_health: dict = health_service._newapi_health` | 入口别名指向 service 对象 |

另有 4 个「入口持有 provider/service 函数」的转发包装，**这些是测试 monkeypatch 的替换点，迁移时必须保留**（详见 §8）：
`anyrouter_request`(350-352)、`anyrouter_block_reason`(355-357)、`agentrouter_real_balance`(593-595)、`query_balance_login`(600-602)、`sign_in_login`(605-607)、`newapi_request`(696-698)、`_proxied_newapi_request`(701-703)、`_classify_query_error`(706-708)、`query_balance_newapi`(711-713)、`newapi_turnstile_status`(716-718)、`sign_in_newapi`(721-723)、`newapi_checkin_info`(726-728)。

**PY-03 的硬约束**：`newapi_provider.send()`（`backend/providers/newapi.py:95-99`）优先走 `_request_sender`，所以第 4 项迁移后**必须仍能拦截真实调用链**（`query_balance` / `sign_in` / `checkin_info` / `turnstile_status` 全走 `send`）。

### 1.6 入口从 `backend/` 重绑定的**每一个**模块级名字（monkeypatch 兼容清单）

来源列写「模块:行」。左列是入口的名字，右列是真正持有的对象。

**来自 `backend/config.py`（`_cfg`，共 24 个）**

| 入口名 | 入口行 | 来源 |
| --- | --- | --- |
| `_LOCAL_PROXY` | 53 | `_cfg.LOCAL_PROXY` (63) |
| `_PROXY` | 54 | `_cfg.PROXY` (64) |
| `_AGENTROUTER_PROXY` | 55 | `_cfg.AGENTROUTER_PROXY` (65) |
| `CONFIG_FILE` | 166 | `_cfg.CONFIG_FILE` (36) |
| `NEW_ACCOUNTS_FILE` | 167 | `_cfg.NEW_ACCOUNTS_FILE` (37) |
| `USAGE_FILE` | 168 | `_cfg.USAGE_FILE` (38) |
| `AGENTROUTER_ACCOUNTS_FILE` | 169 | `_cfg.AGENTROUTER_ACCOUNTS_FILE` (39) |
| `CHECKIN_STATE_FILE` | 170 | `_cfg.CHECKIN_STATE_FILE` (40) |
| `ANYROUTER_CHECKIN_STATE_FILE` | 171 | `_cfg.ANYROUTER_CHECKIN_STATE_FILE` (41) |
| `CHECKIN_SETTINGS_FILE` | 172 | `_cfg.CHECKIN_SETTINGS_FILE` (42) |
| `NEWAPI_SITES_FILE` | 175 | `_cfg.SITES_FILE` (47) —— **名字不同名，易漏** |
| `CHECKIN_MIN_DELAY` | 178 | `_cfg.CHECKIN_MIN_DELAY` (140) |
| `CHECKIN_MAX_DELAY` | 179 | `_cfg.CHECKIN_MAX_DELAY` (141) |
| `WAF_CACHE_TTL` | 194 | `_cfg.WAF_CACHE_TTL` (143) |
| `ANYROUTER_CONFIG` | 200 | `_cfg.ANYROUTER_CONFIG` (67) |
| `AGENTROUTER_ORG_CONFIG` | 202 | `_cfg.AGENTROUTER_ORG_CONFIG` (76) |
| `NEWAPI_DEFAULTS` | 214 | `_cfg.NEWAPI_DEFAULTS` (90) |
| `NEWAPI_SEED_SITES` | 218 | `_cfg.NEWAPI_SEED_SITES` (103) |
| `USER_AGENT` | 221 | `_cfg.USER_AGENT` (122) |
| `ANYROUTER_CONCURRENCY` | 226 | `_cfg.ANYROUTER_CONCURRENCY` (135) |
| `NEWAPI_CONCURRENCY` | 227 | `_cfg.NEWAPI_CONCURRENCY` (137) |
| `FRONTEND_DIST` | 1575 | `_cfg.FRONTEND_DIST` (58) |
| `LEGACY_INDEX` | 1576 | `_cfg.LEGACY_INDEX` (59) |
| `KEYS_CACHE_FILE` | 3112 | `_cfg.KEYS_CACHE_FILE` (43) |
| `AGENTROUTER_SESSION_FILE` | 3143 | `_cfg.AGENTROUTER_SESSIONS_FILE` (44) —— **单数/复数不同名，易漏** |

**来自 `backend/infra/pool.py`（1 个）**

| 入口名 | 入口行 | 来源 |
| --- | --- | --- |
| `_UPSTREAM_POOL` | 224 | `pool.upstream_pool()` 返回的**实例快照**（非惰性转发） |

**来自 `backend/providers/anyrouter.py`（1 个）**

| 入口名 | 入口行 | 来源 |
| --- | --- | --- |
| `waf_cache` | 193 | `anyrouter_provider.waf_cache`（`providers/anyrouter.py:21`）对象别名 |

**来自 `backend/services/health.py`（2 个）**

| 入口名 | 入口行 | 来源 |
| --- | --- | --- |
| `NEWAPI_HEALTH_FILE` | 1171 | `health_service.NEWAPI_HEALTH_FILE`（经 `cfg.NEWAPI_HEALTH_FILE`） |
| `_newapi_health` | 1172 | `health_service._newapi_health` 对象别名（`services/health.py:25`） |

另：`AGENTROUTER_SESSION_TTL`（3142）、`TOKEN_PAGE_SIZE`（3099）、`TOKEN_LIST_PATH`（3098）、`WAF_*` 七个常量（2090-2098）、`MIHOMO_*`（2086-2089）、`KEYS_REVEAL_*`（3501-3503）、`LOG_LIMIT` 语义——这些是入口自有的普通常量，测试也会 patch（见 §8）。

---

## 2. PY-02：账号/站点/设置仓储

### 2.1 按数据文件分组

#### `saved_config.json`（`CONFIG_FILE`，165）

| 函数 | 行 | 职责 | 触碰状态 |
| --- | --- | --- | --- |
| `load_cookie_accounts` | 967-977 | 读 `{'accounts': [...]}` 或裸数组 → `list[AccountItem]`；文件缺失/损坏返回 `[]` 并 print | `CONFIG_FILE`（模块级） |
| `save_renewed_sessions` | 1368-1380 | 续期回写：按 `name` 匹配，`a.setdefault('cookies', {})['session'] = updates[a['name']]`，**整文件原子写** | `CONFIG_FILE` |
| `get_config` | 1606-1615 | GET `/api/config`：直接透传整份 JSON（不解析模型） | `CONFIG_FILE` |
| `save_config` | 1618-1625 | POST `/api/config`：**整份覆盖写**（`_atomic_write_json(CONFIG_FILE, req, indent=2)`） | `CONFIG_FILE` |
| `take_daily_snapshot` 内联读 | 3921-3926 | 快照时直接 `json.loads(CONFIG_FILE...)` 取 `accounts`（**未走 `load_cookie_accounts`**） | `CONFIG_FILE` |

#### `new_accounts_config.json`（`NEW_ACCOUNTS_FILE`，167）——旧 PAT 桶

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `load_token_accounts` | 581-583 | `_read_json_models(NEW_ACCOUNTS_FILE, TokenAccountItem, 'TOKEN')` |
| `get_token_accounts` | 1692-1699 | GET `/api/token/accounts` |
| `save_token_accounts` | 1702-1711 | POST `/api/token/accounts`：逐条 `TokenAccountItem(**acc)` 校验后原子写 |

#### `agentrouter_accounts.json`（`AGENTROUTER_ACCOUNTS_FILE`，169）——账密桶

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `load_login_accounts` | 611-613 | `_read_json_models(..., LoginAccountItem, 'LOGIN')` |
| `get_login_accounts` | 1796-1800 | GET `/api/login-accounts/accounts` |
| `save_login_accounts` | 1803-1812 | POST `/api/login-accounts/accounts`：逐条 `LoginAccountItem(**acc)` 后原子写 |

#### `newapi_sites.json`（`NEWAPI_SITES_FILE` = `_cfg.SITES_FILE`，175）

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `load_newapi_sites` | 621-635 | 文件不存在时用 `NEWAPI_SEED_SITES` 初始化落盘（623-629）；逐站 `normalize_site_domain`（632-634） |
| `save_newapi_sites` | 638-640 | 原子写 `[s.model_dump() for s in sites]` |
| `get_newapi_site` | 643-648 | 线性查找 `site_id`，找不到 `None` |
| `normalize_site_domain` | 651-671 | 纯函数：保 scheme（仅 http/https）、裸域名补 `https://`、`urlparse().hostname` 校验、`rstrip('/')`；非法抛 `ValueError` |
| `_site_or_error` | 2615-2620 | 统一错误体包装 `f'站点 {site_id} 不存在'` |
| `get_sites` | 2623-2626 | GET `/api/sites` |
| `save_sites` | 2629-2648 | POST `/api/sites`：构造 `NewapiSite`、查重 id、**id 只允许字母数字与 `-_`**（2642）、`normalize_site_domain`、写盘 |
| `probe_site` | 2651-2684 | POST `/api/sites/probe`：用 `NewapiSite(id='__probe__')` 打 `status_path`；**不写文件**；返回 version/system_name/checkin_enabled/turnstile_check/quota_per_unit |

#### 站点账号文件（`site.accounts_path()` → `backend/storage/paths.py:12-14`，文件名 `{accounts_file}` 或 `{id}_accounts.json`）

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `load_newapi_accounts` | 674-676 | `_read_json_models(site.accounts_path(), NewapiAccountItem, site.id.upper())` |
| `_validate_newapi_accounts` | 679-682 | **仅查同名**：`len(set(names)) != len(names)` → `ValueError('同一站点内账号 name 不能重复…')` |
| `save_newapi_accounts` | 685-688 | 先 `_validate_newapi_accounts` 再原子写 |
| `active_newapi_accounts` | 3799-3806 | 站点 `disabled` → `[]`；否则滤 `not a.disabled`。**禁用口径唯一入口** |
| `get_site_accounts` | 2687-2693 | GET `/api/site/{site_id}/accounts` |
| `post_site_accounts` | 2696-2707 | POST `/api/site/{site_id}/accounts` |

#### `checkin_settings.json`（`CHECKIN_SETTINGS_FILE`，172）

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `load_checkin_settings` | 888-917 | 只覆盖 `checkin_settings` 骨架中已存在的键（bool 或 int，898-902）；`<id>_auto` 旧键一次性迁移到 `newapi_sites.json`（903-913）；迁移后回写（915） |
| `save_checkin_settings` | 920-925 | 原子写 `checkin_settings` |
| `_all_checkin_settings` | 2019-2028 | `dict(checkin_settings)` + 各站 `<id>_auto` 展平 |
| `get_checkin_settings` | 2031-2034 | GET `/api/checkin/settings` |
| `update_checkin_settings` | 2037-2076 | POST：bool 开关入 `checkin_settings`，`agentrouter_gap_min/max` 夹到 1~1440 且反向自动对调（2049-2060），站点 `<id>_auto` 入 `newapi_sites.json` |

#### 其他由入口直接读写的文件

| 文件 | 入口常量/行 | 读写点 |
| --- | --- | --- |
| `daily_usage.json` | `USAGE_FILE`(168) | 入口仅作转发（3784-3791），真实持有方 `backend/services/usage.py:23,66-96` |
| `checkin_state.json` | `CHECKIN_STATE_FILE`(170) | 736-743 |
| `anyrouter_checkin_state.json` | `ANYROUTER_CHECKIN_STATE_FILE`(171) | 1033-1040 |
| `{id}_checkin_state.json` | `site.state_path()` | 1157-1164 |
| `newapi_health.json` | `NEWAPI_HEALTH_FILE`(1171) | 1175-1181 转发到 service |
| `keys_cache.json` | `KEYS_CACHE_FILE`(3112) | 3117-3135 |
| `agentrouter_sessions.json` | `AGENTROUTER_SESSION_FILE`(3143) | 3147-3167 |

### 2.2 `ref` 解析（`resolve_key_ctx`，3235-3333）

**唯一入口**：`resolve_key_ctx(ref: str) -> tuple[KeyCtx | None, str | None]`，3235-3333。索引解析用内部闭包 `_idx(pos)`（3243-3247）：`int(parts[pos])`，`IndexError/ValueError` → `None`。

四种形式，按 `parts = str(ref).split(':')`、`kind = parts[0]` 分派：

| `kind` | 形式 | 行 | 索引位 | 桶来源 | 越界/非法 | `KeyCtx.provider` |
| --- | --- | --- | --- | --- | --- | --- |
| `token` | `token:i` | 3249-3279 | `parts[1]` | `load_token_accounts()`（3251） | `f'账号引用 {ref} 无效'`（3253） | `'AnyRouter'` |
| `cookie` | `cookie:i` | 同上 | `parts[1]` | `load_cookie_accounts()`（3251） | 同上 | `'AnyRouter'` |
| `login` | `login:i` | 3281-3310 | `parts[1]` | `load_login_accounts()`（3283） | 同上（3285） | `'AgentRouter'` |
| `site` | `site:site_id:i` | 3312-3331 | `parts[2]` | `get_newapi_site(parts[1])` → `load_newapi_accounts(site)`（3315,3318） | `len(parts)<3` → 无效（3313-3314）；站点缺失 → `f'站点 {parts[1]} 不存在'`（3317）；`_idx(2)` 越界 → 无效（3321） | `site.label` |
| 其他 | — | 3333 | — | — | `f'未知的账号类型：{ref}'` | — |

**细节**：
- `token`/`cookie` 分支在解析时**就 `await _get_waf_cookies_if_needed()`**（3256）——纯定位被污染成联网上下文准备（正是 PY-02「网络无关定位与后续联网上下文分开」的目标）。
- `login` 分支在解析时 `await _agentrouter_session(account)`（3289），可能触发真实登录。
- `site` 分支的 `KeyCtx` 带 `quota_per_unit=site.quota_per_unit`（3331）**与** `proxied_request=_proxied`（3325-3329, 3331）；其他三类 `proxied_request=None`。
- 闭包捕获：`token`/`cookie` 捕获 `_h=headers,_c=cookies`（3272）；`login` 捕获 `_h,_c,proxies`（3300-3308）；`site` 捕获 `_s=site,_h=headers`（3325-3329）。

**全部调用者**（`grep -n resolve_key_ctx`）：

| 调用点 | 行 | 场景 |
| --- | --- | --- |
| `keys_list` | 3648 | 每个 ref 一次，并发信号量 6 |
| `keys_create` | 3663 | 单个 ref |
| `keys_delete` | 3709 | 单个 ref |

除此之外无调用者（前端 ref 只在 `/api/keys/*` 使用）。`_reveal_scope`（3548-3551）**直接切 `ctx.ref` 字符串**，不经过解析：`site` 取前两段（`site:<id>`），其余取 `parts[0]`。

---

## 3. PY-03：上游、会话、缓存与代理资源

### 3.1 会话与 hook

| 项 | 行 | 说明 |
| --- | --- | --- |
| `backend/infra/http.py` | 1-66 | 全部内容。`_thread_local`(18) 持 `sessions` dict；`_exit_generation`(20) 模块级 int；`new_session`(23-27)、`reset_session_pool`(30-32)、`exit_generation`(35-37)、`bump_exit_generation`(40-44)、`session_key`(47-49) = `f'{base}:g{gen}'`、`get_session`(52-66) 每次取用 `sess.cookies.clear()`(65) |
| `_get_cffi_session` | 241-243 | 入口薄包装：`http.get_session(key, proxies)`。**测试主替换点** |
| `_ar_session_key` | 261-269 | `http.session_key(base)`，即 `f'{base}:g{exit_generation}'` |
| `__getattr__('_exit_generation')` | 230-238 | 转发 `http.exit_generation()`（因出口代数归 http 层） |
| `backend/infra/pool.py` | 1-34 | `_pool`(14) 模块级单例；`_make_pool`(17-18) `max_workers=cfg.UPSTREAM_POOL_SIZE`(32)、`thread_name_prefix='upstream'`；`upstream_pool`(21-26)；`shutdown_upstream_pool(wait=True)`(29-34) |

### 3.2 provider hook 安装点（**全部 5 处，全在入口导入时执行**）

| 行 | 调用 | 目标函数 | 是否指向入口模块 |
| --- | --- | --- | --- |
| 248 | `anyrouter_provider.set_session_getter(lambda key, proxies=None: _get_cffi_session(key, proxies))` | 入口 `_get_cffi_session`(241) | **是** |
| 249 | `agentrouter_provider.set_session_getter(lambda key, proxies=None: _get_cffi_session(key, proxies))` | 同上 | **是** |
| 250 | `newapi_provider.set_session_getter(lambda key, proxies=None: _get_cffi_session(key, proxies))` | 同上 | **是** |
| 257 | `newapi_provider.set_request_sender(_newapi_request_via_module)` | 入口 `_newapi_request_via_module`(252-254) → 入口 `newapi_request`(696) | **是** |
| 258 | `newapi_provider.set_status_cache(waf_cache)` | 入口 `waf_cache`(193) 对象 | **是（共享 dict 对象）** |

对应 hook 槽位：`providers/anyrouter.py:78,81-88`（`_session_getter`/`set_session_getter`/`get_session`）；`providers/agentrouter.py:29,32-38`；`providers/newapi.py:36,39-45`（session）、`86,89-99`（`_request_sender`/`send`）、`34,48-51`（`status_cache`/`set_status_cache`）。

**过渡依赖性质**：这 5 处是「provider 持入口对象」的运行时反向依赖。字符串 grep 无 `import balance_server`，但依赖确实存在（符合 PY07-F 的警告）。迁移时 provider 应改为默认走 `backend.infra.http` / `backend.infra.pool`（各 provider 已写好默认值：`anyrouter.py:78`、`agentrouter.py:29`、`newapi.py:36,93-95`），hook 只保留给测试注入。

### 3.3 WAF / Turnstile 缓存共享

| 项 | 行 | 说明 |
| --- | --- | --- |
| `waf_cache` | 193 | `= anyrouter_provider.waf_cache`（`providers/anyrouter.py:21` 的 `{}`）。**唯一对象**，两个语义共用同一 dict：key `'anyrouter'`（WAF cookies）与 key `'turnstile:<site>:<domain>:<proxy|direct>'`（Turnstile 探测） |
| `WAF_CACHE_TTL` | 194 | 300 秒 |
| `_waf_lock` | 384 | `asyncio.Lock()`，`get_waf_cookies` 的 singleflight |
| `get_waf_cookies` | 387-444 | 双检缓存（397-405）→ 锁内 `run_in_executor(_UPSTREAM_POOL, _do)`（434）→ 写 `waf_cache['anyrouter'] = {'cookies', 'expires'}`（436-439）。`_do`(411-430) **刻意新建独立 curl_cffi Session**（416-420，不复用会话池） |
| `_get_waf_cookies_if_needed` | 362-367 | `get_waf_cookies()` → `None` 转 `{}` |
| `_solve_acw_sc_v2` | 379-381 | 转发 `anyrouter_provider.solve_acw_sc_v2` |
| `newapi_provider.set_status_cache(waf_cache)` | 258 | Turnstile 探测缓存写入**同一个 dict** |
| Turnstile 读写 | `providers/newapi.py:211-214,229` | key `f'turnstile:{site.id}:{site.domain}:{"proxy" if use_proxy else "direct"}'` |
| provider 内部回写 WAF cookie | `providers/anyrouter.py:138-143` | 挑战页重试成功后**就地改 `waf_cache['anyrouter']['cookies']`**——即使入口不传 cache，provider 自己的模块级 `waf_cache` 也会被改 |
| `/api/waf/warmup` | 370-376 | GET，调用 `get_waf_cookies()` |

### 3.4 两个代理锁 / 轮换流程

**锁与共享状态**

| 名字 | 行 | 类型 | 保护对象 |
| --- | --- | --- | --- |
| `_balances_query_lock` | 2100 | `asyncio.Lock()` | AgentRouter 出口轮换独占（查询/全签）；**`_reveal_accounts` 也读它**（3583） |
| `_keys_reveal_lock` | 3505 | `asyncio.Lock()` | 取全量 key 的跨账号协调（会切 mihomo 节点） |
| `_agentrouter_login_lock` | 3144 | `asyncio.Lock()` | agentrouter 登录串行 + `sleep(1.5)` |
| `_waf_lock` | 384 | `asyncio.Lock()` | WAF cookie singleflight |
| `_waf_pass_cache` | 2099 | dict `{'ts','nodes','ips'}` | 「哪些节点能过 WAF」（TTL 30 分钟，2098） |
| `_keys_reveal_until` | 3504 | `dict[str, float]` | 按 scope 的限流熔断时间戳 |
| `http._exit_generation` | `infra/http.py:20` | int | 出口代数（唯一持有方在 http 层） |

**代理常量与常量**：`MIHOMO_CONFIG_FILE`(2086)、`MIHOMO_GROUP`(2087)、`MIHOMO_NODE_SKIP`(2089)、`WAF_BATCH_SIZE=4`(2090)、`WAF_ROUND_GAP=4`(2091)、`WAF_DEGRADED_GAP=20`(2092)、`WAF_IP_BUDGET=6`(2093)、`WAF_COOLDOWN=45`(2094)、`WAF_MAX_ATTEMPTS=3`(2095)、`WAF_DEADLINE=420`(2096)、`WAF_ABORT_STREAK=8`(2097)、`WAF_PASS_CACHE_TTL`(2098)。

**流程 A：`ExitRotator`（agentrouter WAF 出口轮换）**

| 成员 | 行 |
| --- | --- |
| `_mihomo_controller` | 2103-2121 |
| `_mihomo_call` | 2124-2133 |
| `_query_egress_ip` | 2136-2153 |
| `_probe_exit_passes_waf` | 2156-2185 |
| `_MihomoGroupSwitcher`（基类） | 2188-2225：`_api`(2202-2213)、`_select`(2215-2219)、`restore`(2221-2225，内含 `http.bump_exit_generation()` 2224) |
| `ExitRotator` | 2228-2306：`start`(2248-2293，缓存路径 2258-2265 / 探测路径 2266-2293，写 `_waf_pass_cache` 2290)、`next_ip`(2295-2301，含 `http.bump_exit_generation()` 2301)、`current`(2303-2306) |
| `_run_with_rotation` | 2348-2429：`rotator.start()`(2365)、预算记账 `ip_use`(2371,2404)、`should_stop`(2377)、冷却(2389-2391)、分批(2393)、`consec_fail`/中止(2414-2416)、`finally: await rotator.restore()`(2427-2428) |

调用者：`_query_login_balances`(2432-2435)、`login_checkin_fast`(1918-1920)。

**流程 B：`_KeysExitRotator`（取全量 key 撞限流换出口）**

| 成员 | 行 |
| --- | --- |
| `_KeysExitRotator` | 3508-3545：`prepare`(3520-3531)、`next_exit`(3533-3545，按出口 IP 去重) |
| `_reveal_scope` | 3548-3551 |
| `KEYS_REVEAL_CONCURRENCY=4` | 3501 |
| `KEYS_REVEAL_MAX_SWITCHES=6` | 3502 |
| `KEYS_REVEAL_LIMIT_WINDOW=1200` | 3503 |
| `_reveal_accounts` | 3563-3628：熔断检查(3577-3582)、**与 `_balances_query_lock` 互斥**（3583-3588）、批推进(3594-3625)、`finally: rotator.restore()`(3626-3628) |

两流程共用 `_MihomoGroupSwitcher`(2188) 的 `_select`/`restore`/`bump_exit_generation`。

### 3.5 `_UPSTREAM_POOL` 使用点（全部 `run_in_executor(_UPSTREAM_POOL, ...)`）

| 行 | 用途 |
| --- | --- |
| 434 | `get_waf_cookies` 的挑战页请求 |
| 2153 | `_query_egress_ip` |
| 2185 | `_probe_exit_passes_waf` |
| 2203-2205 | `_MihomoGroupSwitcher._api` → `_mihomo_call` |
| 3209 | `_agentrouter_session` 登录 |
| 3308 | `resolve_key_ctx` 的 `login` 分支请求 |

`providers/*` 各自调 `pool.upstream_pool()`（`anyrouter.py:91-95,113,144`；`agentrouter.py:79,117`；`newapi.py:117,139`）——**同一实例**，由 `test_integration_lifecycle.py:16` 断言。

---

## 4. PY-04：密钥服务与三条路由

### 4.1 缓存与归属

| 项 | 行 | 说明 |
| --- | --- | --- |
| `TOKEN_LIST_PATH='/api/token/'` | 3098 | — |
| `TOKEN_PAGE_SIZE=100` | 3099 | — |
| `_key_value_cache` | 3104 | `dict[str,str]`，**纯内存不落盘**。key = `f'{ctx.ref}:{token_id}'` |
| `KEYS_CACHE_FILE` | 3112 | `_cfg.KEYS_CACHE_FILE` |
| `KEYS_CACHE_MAX_AGE` | 3113 | 30 天 |
| `_keys_list_cache` | 3114 | `dict`，key = `f'{ctx.ref}\|{ctx.name}'`，值 `{'ts','result'}`。**是可变对象的模块级绑定，会被 `load_keys_list_cache` 整体重绑**（见 §9） |
| `load_keys_list_cache` | 3117-3125 | **`global _keys_list_cache`** 后 `_keys_list_cache = data`（重绑定，3123）；异常则 `= {}`（3125） |
| `save_keys_list_cache` | 3128-3135 | 先按 `ts` 清理超 30 天条目，再原子写 |
| `_keys_cache_store_if_complete` | 3554-3560 | 全量齐全才回写；深拷贝并剔除 `warning/cached/cached_at` |

### 4.2 缓存 key 方案汇总

| 缓存 | key 形态 | 失效方式 |
| --- | --- | --- |
| `_key_value_cache`（明文） | `f'{ctx.ref}:{token_id}'` | 仅在 `keys_delete` 成功时 `pop(f'{ref}:{key_id}')`（3724）；**进程重启即全丢** |
| `_keys_list_cache`（列表成品） | `f'{ctx.ref}|{ctx.name}'`（ref 是下标，故带名字做防错位） | `keys_delete` 成功 `pop(f'{ref}|{ctx.name}')`（3725）；`refresh=True` 绕过；`KEYS_CACHE_MAX_AGE` 定期清理 |
| `_keys_reveal_until`（熔断） | `_reveal_scope(ctx)`：`site:<id>` 或 `parts[0]` | 时间到点（1200 秒） |

### 4.3 三条路由体

**`/api/keys/list`（3631-3656）**：`refs = req.get('refs')`，非 list 或空 → `{'success': False, 'error': '没有指定账号'}`（3642）；`refresh = bool(req.get('refresh'))`（3643）；`asyncio.Semaphore(6)`（3645）内并发 `resolve_key_ctx` + `list_account_keys(ctx, refresh, reveal=False)`（3652）；`await _reveal_accounts(pairs)`（3655）；返回 `{'success': True, 'accounts': [...]}`（3656）。

**`/api/keys/create`（3659-3699）**：`ref` → `resolve_key_ctx`（3663）；`name` 空 → 报错（3669）、超 50 字 → 报错（3671）；`unlimited_quota` 默认 `True`（3673）；`remain_quota = int(float(美元) * ctx.quota_per_unit)`（3678）；`ctx.request('POST', TOKEN_LIST_PATH, body)`（3687）；成功后 `list_account_keys(ctx, refresh=True)`（3699）——**默认 `reveal=True`**。

**`/api/keys/delete`（3702-3726）**：`id` 缺失 → 报错（3708）；`ctx.request('DELETE', f'{TOKEN_LIST_PATH}{key_id}')`（3713）；成功后 `_key_value_cache.pop(...)`（3724）+ `_keys_list_cache.pop(...)`（3725），再 `list_account_keys(ctx, refresh=True)`（3726）。

### 4.4 服务层

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `_parse_token_items` | 3336-3342 | 兼容 `dict['items']` 与裸 list |
| `_token_row` | 3345-3364 | 按 `unit` 换算 `remain_quota`/`used_quota`；`masked = '*' in key` |
| `reveal_key_values` | 3367-3438 | 优先 `POST /api/token/batch/keys`（3391）；429→提示（3394-3395）；401/403→明确返回且**不走逐个兜底**（3396-3403）；旧版无 batch 且 `len(need)>5` → 拒绝（3424-3425），否则逐个 `POST /api/token/{id}/key`（3429） |
| `list_account_keys` | 3441-3494 | 缓存命中→深拷贝返回并带 `cached/cached_at`（3454-3464）；未命中 `GET /api/token/?p=1&page_size=100`（3466）；写缓存（3492-3493） |
| `KeyCtx` | 3170-3181 | `ref/name/provider/request/quota_per_unit/proxied_request` |
| `_agentrouter_session` | 3184-3232 | session 缓存（3190-3192）、`_agentrouter_login_lock` + `sleep(1.5)`（3208-3210）、429/非 JSON/无 user id 分类报错（3213-3225）、写 `_agentrouter_key_sessions` + `save_agentrouter_sessions()`（3226-3231） |
| `load_agentrouter_sessions` | 3147-3160 | 读盘 + 过滤过期 + `_agentrouter_key_sessions.update(kept)` |
| `save_agentrouter_sessions` | 3163-3167 | 原子写 |

---

## 5. PY-05：签到编排、确认与续期（19 条路由）

### 5.1 19 条签到相关路由（完整路径 + handler）

| # | method + 完整路径 | 行 | handler | 子域 |
| --- | --- | --- | --- | --- |
| 1 | POST `/api/checkin` | 1659 | `checkin` | 旧桶 anyrouter cookie 批量签到（**无状态机**） |
| 2 | POST `/api/token/checkin` | 1754 | `checkin_with_token` | 旧桶 anyrouter PAT 批量签到（**无状态机**） |
| 3 | POST `/api/login-accounts/checkin/fast` | 1842 | `login_checkin_fast` | agentrouter fast 路径 |
| 4 | POST `/api/login-accounts/checkin/start` | 1951 | `login_checkin_start` | agentrouter slow 启动 |
| 5 | POST `/api/login-accounts/checkin/stop` | 1965 | `login_checkin_stop` | agentrouter 停止 |
| 6 | GET `/api/login-accounts/checkin/status` | 2013 | `login_checkin_status` | agentrouter 状态 |
| 7 | GET `/api/checkin/settings` | 2031 | `get_checkin_settings` | 设置 |
| 8 | POST `/api/checkin/settings` | 2037 | `update_checkin_settings` | 设置 |
| 9 | POST `/api/anyrouter/checkin/start` | 2505 | `anyrouter_checkin_start` | anyrouter 启动 |
| 10 | GET `/api/anyrouter/checkin/status` | 2522 | `anyrouter_checkin_status` | anyrouter 状态 |
| 11 | GET `/api/anyrouter/cookie-status` | 2528 | `anyrouter_cookie_status` | cookie 过期信息 |
| 12 | POST `/api/anyrouter/renew` | 2544 | `anyrouter_renew` | 续期 |
| 13 | POST `/api/site/{site_id}/checkin/start` | 2758 | `site_checkin_start` | 通用站点启动 |
| 14 | GET `/api/site/{site_id}/turnstile` | 2785 | `site_turnstile` | Turnstile 探测 |
| 15 | GET `/api/site/{site_id}/checkin/status` | 2808 | `site_checkin_status` | 状态 |
| 16 | POST `/api/site/{site_id}/checkin/confirm` | 2881 | `site_checkin_confirm` | 前端逐条确认 |
| 17 | POST `/api/site/{site_id}/checkin/cookie` | 2900 | `site_cookie_checkin` | 带一次性 turnstile 提交 |
| 18 | POST `/api/site/{site_id}/checkin/sync` | 2934 | `site_checkin_sync` | 浏览器签完后的状态核对 |
| 19 | GET `/api/site/{site_id}/checkin/info` | 3069 | `site_checkin_info_all` | 读签到状态与奖励区间 |

对照规格 §2 的 PY-05 分组：2（旧桶）+ 4（AgentRouter 流程）+ 2（设置）+ 4（AnyRouter 流程）+ 7（通用站点）= 19 ✓。

### 5.2 三套状态机

| 状态机 | 变量 | 定义行 | 骨架键 | 持久化文件 | 恢复函数 |
| --- | --- | --- | --- | --- | --- |
| AgentRouter（Login） | `checkin_state` | 285-300 | 含 `mode`、`done`、`order`、`current`、`next_at` | `CHECKIN_STATE_FILE`(170) | `load_checkin_state`(741-743) |
| AnyRouter（cookie） | `anyrouter_checkin_state` | 303-317 | 含 `signed/already/failed/manual` 计数，**无 `current/next_at`** | `ANYROUTER_CHECKIN_STATE_FILE`(171) | `load_anyrouter_checkin_state`(1038-1040) |
| 通用站点 | `newapi_checkin_states: dict[str, dict]` | 321 | `_blank_checkin_state()`(325-327)→`checkin_state_service.blank_state()` | `site.state_path()` | `load_newapi_checkin_state`(1162-1164) |

**共用的薄封装（转发到 `backend/services/checkin_state.py`）**：`_blank_checkin_state`(325-327)、`_checkin_add_log`(330-332)、`_checkin_save`(335-337)、`_checkin_load`(340-342)。
**日志/持久化包装**：`add_checkin_log`(732-733)、`save_checkin_state`(736-738)、`load_checkin_state`(741-743)、`add_anyrouter_checkin_log`(1029-1030)、`save_anyrouter_checkin_state`(1033-1035)、`load_anyrouter_checkin_state`(1038-1040)、`newapi_state`(1144-1150)、`add_newapi_checkin_log`(1153-1154)、`save_newapi_checkin_state`(1157-1159)、`load_newapi_checkin_state`(1162-1164)。

`backend/services/checkin_state.py`：`LOG_LIMIT=100`(18)、`blank_state`(21-39)、`add_log`(42-48)、`save`(51-57，剔除 `task`)、`load`(60-81，只覆盖骨架已有键 + 强制复位 `running/task/current/next_at` 74-79)。

### 5.3 三个 `run_*` 与 `start_*`

**`run_login_checkin(trigger)`（746-865）—— slow，唯一用 `_wait_between` 的流程**
- 751 `load_login_accounts()`；757-775 初始化 `checkin_state`（含 `mode` 不设、`order`、`accounts` 全 `pending`）；777 落盘
- 787-798 `_wait_between()`：`checkin_gap_seconds()`(790) → 设 `next_at` → 每秒 `asyncio.sleep(1)` 检查 `running`
- 核心循环 800-855：`deque` 队列 + `MAX_ATTEMPTS=3`(783) 重试排尾；820 `await sign_in_login(acc)`；823-837 成功写 `signed/already` + `record_account_usage('agentrouter', ...)`(836)；838-851 失败重排或 `failed`
- **853-855**：每个账号结束后 `usage_service.flush()`（进入长等待前的检查点）
- finally 856-859：`flush()` + `running=False`；860-865 收尾落盘

**`run_anyrouter_checkin(trigger)`（1043-1105）—— 并发数秒完成**
- 1078 `_get_waf_cookies_if_needed()`，失败则全标 `failed`（1079-1085）
- 1087 `Semaphore(ANYROUTER_CONCURRENCY)`；1089-1101 `_one` 内 `sign_in(acc, waf_cookies)` 并逐账号 `save_anyrouter_checkin_state()`（1101）
- 1103 `asyncio.gather`；**1104 `usage_service.flush()`**（本批一次）；1105 `_finish()`

**`run_newapi_checkin(site, trigger)`（1195-1328）—— 通用站点，最长最危险**
- 1205 `accounts = [] if site.disabled else [...]`
- 1208 `previous`（当天记录复用）；1218-1222 用 `_confirmed_checkin` 决定复用还是重置
- 1228-1250 `_finish()`：守卫 `date`(1229-1232) 与**站点 domain 变化**（1233-1236），再按 `active_newapi_accounts(current)` 重算（1237-1250）
- 1258 `newapi_turnstile_status(site)`；1259-1261 跨日提前 `_finish`
- 1262-1274 Turnstile 开启 → 未完成账号标 `manual`（**不是 `failed`**）后 `_finish`
- 1276 `Semaphore(site.concurrency or NEWAPI_CONCURRENCY)`
- 1278-1305 `_one`：4 处 `await` 前后**重查站点与账号身份**（1282-1288、1303-1304），`_confirmed_checkin` 单调保护（1294、1296）
- 1301-1305 成功后 `query_balance_newapi` + `record_account_usage(site.id, ...)`
- 1307-1319 `create_task` + `gather(return_exceptions=True)`，**BaseException 继续抛出**（1312-1315）
- 1319-1328 finally：`suppress(CancelledError)` 后再 `gather`（1323-1324）→ `usage_service.flush()`(1326) → `_finish()`(1328)

**`start_*` 与 `_spawn` 全部调用点**

| `start_*` | 行 | `_spawn` 位置 | 守护条件 |
| --- | --- | --- | --- |
| `start_login_checkin` | 868-873 | 872 | `checkin_state['running']` |
| `start_anyrouter_checkin` | 1108-1113 | 1112 | `anyrouter_checkin_state['running']` |
| `start_newapi_checkin` | 1331-1337 | 1336 | `newapi_state(site)['running']` |

**`_spawn`（156-161）全部调用点共 6 处**：872、1112、1336（三个 start）、3745（`monitor_start`）、4034 / 4035 / 4047（`startup_event`）。→ 实测共 7 处 `_spawn(`。定义 156；调用 872, 1112, 1336, 3745, 4034, 4035, 4047。

### 5.4 fast vs slow 路径（PY05-H 的核心）

| | fast | slow |
| --- | --- | --- |
| 入口 | POST `/api/login-accounts/checkin/fast`（1842） | POST `/api/login-accounts/checkin/start`（1951）→ `start_login_checkin`(1959) |
| 执行位置 | **在请求内 await**（`await _run_with_rotation(...)` 1918-1920） | **后台任务**（`_spawn(run_login_checkin(...))` 872） |
| 账号间隔 | 无（分批 + 换出口，`WAF_ROUND_GAP`=4s） | `checkin_gap_seconds()` 默认 30~60 分钟（790） |
| `checkin_state['mode']` | `'fast'`（1872） | 不设 → `_checkin_status_payload` 回退 `'slow'`（1999） |
| 状态写入者 | 请求协程经 `_on_result`（1889-1910） | 后台任务本体（827-851） |
| 停止 | `login_checkin_stop` 置 `running=False`，`should_stop`(1919) 每轮检查 | 循环内检查 `running`（796, 802, 811） |
| 记账提交点 | `usage_service.flush()` in finally（1922-1923） | 每账号 `flush()`(855) + finally `flush()`(858) |
| 互斥 | 与 `_balances_query_lock` 独占（1915）；`checkin_state['running']` 前置检查（1852） | 无锁，靠 `running` 标志 |

**风险点（PY05-H）**：fast 路径整体在请求协程内，客户端断开/请求取消会走 `finally`（1921-1923）但**不会**把 `checkin_state['running']` 交给 `_lifespan` 的 `_background_tasks`（因为不是 `_spawn` 的任务）。slow 路径的任务句柄存在 `checkin_state['task']`（872）——`_lifespan`(89-94) 只遍历 `_background_tasks`，因此 `_spawn` 已登记的句柄能被取消；`monitor_state['task']`(3745) 与三个 `checkin_state['task']` 都在 `_background_tasks` 里，可被取消。

### 5.5 确认/核对/续期辅助

| 函数 | 行 | 职责 |
| --- | --- | --- |
| `_confirmed_checkin` | 2817-2823 | `status in ('signed','already') and auth == account.auth and user_id == account.identity` |
| `_current_checkin_records` | 2826-2836 | 只复用当天 + 未禁用 + 身份匹配的记录 |
| `_recount_checkin` | 2839-2842 | 重算 `total` 与 `signed/already/failed/manual` |
| `_persist_checkin_confirmations` | 2845-2878 | 先整批验证（2850-2858）再落盘；`status != 'signed'` 才覆盖（2872）；`trigger='browser'`（2876） |
| `_checkin_status_payload` | 1975-2010 | AgentRouter 状态体，按 `order` 排序（1989-1990） |
| `_anyrouter_checkin_status_payload` | 1116-1137 | AnyRouter 状态体 |
| `_newapi_checkin_status_payload` | 1340-1365 | 站点状态体（含 `manual`） |
| `_session_expiry_info` | 980-997 | 解 base64url 时间戳，`+2592000` 秒 |
| `_session_is_authenticated` | 1000-1026 | 本地解码判 `\x02id`；判不出返回 `None`（保守） |
| `save_renewed_sessions` | 1368-1380 | 按 name 写回 `saved_config.json` |
| `renew_one_cookie` | 1383-1449 | `GET /api/oauth/state` 触发重发 cookie；校验新 cookie 身份（1415-1438）；返回 `new_session` |
| `checkin_gap_seconds` | 182-189 | 读 `checkin_settings` 的 `agentrouter_gap_min/max`，坏值回退常量 |

### 5.6 签到相关 flush 调用链

`usage_service.flush()`（`backend/services/usage.py:126-130`）全部调用点：
855、858（`run_login_checkin`）、1104（`run_anyrouter_checkin`）、1326（`run_newapi_checkin`）、1923（`login_checkin_fast`）、2484（`login_accounts_balances`）、3052（`site_checkin_sync`）、95（`_lifespan`）。
批量写语义：`record_account_usage`(105-123) 只标 `_dirty`，`flush()` 一次写盘（`save_usage_data` 89-96）。

---

## 6. PY-06：查询、监控、健康与用量

### 6.1 5 条查询路由

| # | method + 路径 | 行 | handler | 实现 |
| --- | --- | --- | --- | --- |
| 1 | POST `/api/query` | 1628 | `query` | `_get_waf_cookies_if_needed` → `Semaphore(ANYROUTER_CONCURRENCY)` → `query_balance(acc, waf)`(1639) |
| 2 | POST `/api/token/query` | 1714 | `query_with_token` | 缺 `accounts` 时 `load_token_accounts()`(1722)；`query_balance_with_token`(1734) |
| 3 | POST `/api/login-accounts/query` | 1815 | `query_login_accounts` | **顺序**逐个 + `sleep(1.5)`(1826)；`query_balance_login`(1827) |
| 4 | GET `/api/login-accounts/balances` | 2456 | `login_accounts_balances` | `names` 过滤(2468-2470)；`_balances_query_lock`(2477-2479)；`_query_login_balances`(2480)；`record_account_usage('agentrouter',...)`(2483) + `flush()`(2484) |
| 5 | POST `/api/site/{site_id}/query` | 2710 | `query_site` | 站点/账号错误 → `record_site_health(..., site_error=...)`(2718,2723,2728)；`record_site_health(running=True)`(2732)；**逐账号增量健康**（2739-2741）；结束 `running=False`(2744) |

支撑：`_query_balance_impl`(447-483)、`query_balance`(485-498)、`query_balance_with_token`(501-514)、`_sign_in_impl`(517-544)、`sign_in`(547-561)、`sign_in_with_token`(564-578)、`_query_login_balances`(2432-2435)、`_login_balance_one`(2312-2345)、`_sign_in_one`(2438-2453)。

### 6.2 监控

| 项 | 行 | 说明 |
| --- | --- | --- |
| `monitor_state` | 273-281 | `running/task/config/last_check/next_check/alerted_accounts/logs` |
| `add_monitor_log` | 1452-1458 | 上限 50 条（1456-1457） |
| `send_alert_email` | 1461-1471 | **同步阻塞** `smtplib.SMTP_SSL(..., timeout=30)`；含 `msg['From']` 硬编码 `AnyRouter Monitor` |
| `monitor_loop` | 1474-1568 | `while monitor_state['running']`(1481)；`_get_waf_cookies_if_needed`(1486)；`Semaphore`+`query_balance`(1490-1494)；阈值与去重（1514-1521）；邮件经 **默认** 线程池 `run_in_executor(None, ...)`(1547-1549)；分段睡眠(1563-1566) |
| POST `/api/monitor/start` | 3729-3746 | 设 `running=True`、重置 `alerted_accounts`/`logs`(3735-3737)、`config`(3738-3743)、`_spawn(monitor_loop(req))`(3745) |
| POST `/api/monitor/stop` | 3749-3761 | `running=False`；**`task.cancel()`**(3757) —— 注意注释警告：协程取消无法撤销已在途的 SMTP 发送 |
| GET `/api/monitor/status` | 3764-3774 | **无 `success` 外层**（契约例外） |

### 6.3 健康

| 项 | 行 | 说明 |
| --- | --- | --- |
| `NEWAPI_HEALTH_FILE` | 1171 | 别名 → `health_service.NEWAPI_HEALTH_FILE`（`services/health.py:21` → `cfg.NEWAPI_HEALTH_FILE`） |
| `_newapi_health` | 1172 | 别名 → `health_service._newapi_health`（`services/health.py:25`，**唯一内存缓存**） |
| `load_newapi_health` | 1175-1177 | 转发；内存优先（`services/health.py:35-43`） |
| `save_newapi_health` | 1180-1181 | 转发 |
| `record_site_health` | 1184-1192 | 转发；`services/health.py:50-82` 每次调用整文件写（原样保留 main 行为） |
| GET `/api/sites/health` | 2798-2805 | `{'success': True, 'health': load_newapi_health()}` |
| 调用点 | 2718, 2723, 2728, 2732, 2740, 2744, 3970 | `query_site`(6 处) + `take_daily_snapshot`(1 处) |

### 6.4 用量

| 函数 | 行 | 说明 |
| --- | --- | --- |
| `load_usage_data` | 3784-3786 | 转发 `usage_service.load_usage_data` |
| `save_usage_data` | 3789-3791 | 转发 |
| `usage_key` | 3794-3796 | `f'{provider}:{name}'` |
| `disabled_usage_keys` | 3809-3818 | 站点禁用 → 其下全部 key；否则仅禁用账号的 key |
| `_usage_providers_by_name` | 3821-3838 | 名字 → 站点列表，用于迁移归属 |
| `migrate_usage_keys` | 3841-3876 | 裸名 → `站点:账号名`，返回 `(新数据, 迁移数, 无法归属数)` |
| `run_usage_key_migration` | 3879-3888 | 启动时跑一次 |
| `_merge_usage_entry` | 3891-3893 | 转发 `usage_service.merge_entry`（`used0` 语义在此） |
| `record_account_usage` | 3896-3904 | 转发 |
| `take_daily_snapshot` | 3907-3994 | 见下 |
| `seconds_until_midnight` | 3997-4005 | `timedelta(days=1)` 替换 `hour=0` |
| `daily_snapshot_scheduler` | 4008-4018 | `sleep(wait+5)` 后 `take_daily_snapshot()` |
| GET `/api/usage/today` | 4094-4123 | `day = load_usage_data().get(today)`；过滤 `disabled_usage_keys()`；`base = v.get('used0', v.get('used'))`(4115) |
| GET `/api/usage/history` | 4126-4139 | 最近 90 天（4131）并过滤禁用 key |
| POST `/api/usage/snapshot` | 4142-4146 | `await take_daily_snapshot()` |

**`take_daily_snapshot`（3907-3994）批次写盘**：WAF(3913-3915) → 旧桶 `saved_config.json` 内联读 + `query_balance`(3921-3937) → `load_token_accounts` + `query_balance_with_token`(3940-3950) → 每站点 `active_newapi_accounts` + `query_balance_newapi` + **`record_site_health`**(3957-3971) → `snapshot` dict(3979) → **合并而非覆盖**(3982-3987) → 裁剪 90 天(3989-3990) → **一次 `save_usage_data`**(3991)。
入口自有 flush 全部点见 §5.6；真实落盘在 `usage_service.save_usage_data`（`services/usage.py:89-96`）。

**用量域持久化边界（不可与健康/监控视为同一事务）**：`daily_usage.json`（usage 服务，内存 `_cache`+`_dirty` 延迟写）、`newapi_health.json`（health 服务，每次 `record_site_health` 立即整写）、`monitor_state`（**纯内存不落盘**）。

---

## 7. PY-07：剩余路由、启动与关闭

### 7.1 剩余路由

| 项 | 行 | 说明 |
| --- | --- | --- |
| GET `/api/waf/warmup` | 370-376 | 预热 `get_waf_cookies()` |
| `frontend_index()` | 1579-1590 | **每次调用重新判断**（不缓存）：`FRONTEND_DIST/'index.html'` → `LEGACY_INDEX` → `None` |
| GET `/` | 1593-1603 | 无资源 → `HTMLResponse(..., status_code=503)`(1597-1602) |
| GET `/{full_path:path}` | 4227-4249 | 见下 |
| GET `/api/system/proxy-info` | 4183-4221 | `source`(4194-4198)、`probe=True` 时 `probe_tcp`(4201-4204)、`mask_proxy_url(_PROXY)`(4209)、`mihomo` 段(4214-4220) |
| `mask_proxy_url` | 4149-4168 | 按**最后一个** `@` 切分；host/port 保留 |
| `probe_tcp` | 4171-4180 | `asyncio.open_connection` + `wait_for(timeout)` |

**catch-all（4227-4249）行为**：`full_path == 'api' or startswith('api/')` → `JSONResponse(..., 404)`(4236-4237)；`FRONTEND_DIST.is_dir()` 且 `candidate.is_file() and candidate.is_relative_to(FRONTEND_DIST.resolve())` → `FileResponse`（目录穿越防护，4240-4244）；`frontend_index() is None` → `JSONResponse(..., 503)`(4247-4248)；否则返回 index.html 内容(4249)。
**注册顺序约束（注释 4224-4226）**：catch-all 必须最后注册（实测 4227 是最后一个 `@app.`）。

### 7.2 `__getattr__` 兼容垫片（230-238）

只处理 `_exit_generation`（转发到 `http.exit_generation()`）；其他名字抛 `AttributeError`。存在的理由是「出口代数由 http 层持有，直接读本地副本会过期」。

### 7.3 `main` 入口（4252-4253）

`python balance_server.py` → `uvicorn.run(app, host='127.0.0.1', port=8003)`。
uvicorn `balance_server:app` 装载路径直接拿模块级 `app` 对象。
**两条路径共用同一个 `app` 对象**，因此共用同一组装流程（当前 trivial 满足；工厂化后需保证模块级 `app = build_app()` 仍存在）。

### 7.4 资源清理现状（规格判定：**不足**）

`_lifespan` finally（86-95）实际做的：
1. 收集 `_background_tasks` 中未完成任务并 `cancel()`（89-91）
2. `gather(..., return_exceptions=True)` 等待（92-94）
3. `usage_service.flush()`（95）

**未做的**（对应 PY07-E 缺口）：
- **从不调用 `pool.shutdown_upstream_pool()`**（`backend/infra/pool.py:29-34` 已实现但**全仓无调用点**）→ 32 个 `upstream` 线程不会被关闭
- **从不关闭任何 curl_cffi Session**：`backend/infra/http.py` **没有** `close_all()`/`shutdown()`；`reset_session_pool()`(30-32) 只清**调用线程**的 dict，且**也无调用点**
- **不调用 `http.reset_session_pool()`** 或任何等价收尾
- `_background_tasks` 只覆盖经 `_spawn` 登记的任务；`asyncio.create_task` 的裸任务（`run_newapi_checkin` 内 1307）不在其中
- `login_checkin_fast` 的 fast 路径整个在请求协程内，不在 `_background_tasks`
- `monitor_stop` 的 `task.cancel()`(3757) 不能撤销已在默认线程池里执行的 SMTP 发送（`run_in_executor(None, ...)` 1547-1549）
- `asyncio.open_connection` 的 writer（`probe_tcp` 4174-4177）用后即关，无泄漏

---

## 8. 测试依赖图（关键：迁移后必须继续生效的 monkeypatch 目标）

### 8.1 `tests/conftest.py`（autouse，全局）

| 目标 | 行 | 作用 |
| --- | --- | --- |
| `curl_cffi.requests.Session.request/get/post` | 124-126 | 拦真实出网 |
| `curl_cffi.requests.request/get/post` | 129-131 | 拦模块级一次性请求（如 `proxied_request`） |
| `socket.create_connection` / `socket.socket.connect` / `socket.getaddrinfo` | 133-135 | 拦网络；回环放行 |
| `_DATA_FILE_NAMES`（13 个名字） | 143-157 | **把模块级路径常量重定向到 `tmp_path`**：`CONFIG_FILE, NEW_ACCOUNTS_FILE, USAGE_FILE, AGENTROUTER_ACCOUNTS_FILE, CHECKIN_STATE_FILE, ANYROUTER_CHECKIN_STATE_FILE, CHECKIN_SETTINGS_FILE, NEWAPI_SITES_FILE, SITES_FILE, KEYS_CACHE_FILE, AGENTROUTER_SESSIONS_FILE, AGENTROUTER_SESSION_FILE, NEWAPI_HEALTH_FILE` |
| `DATA_DIR`（若有） | 165-167 | 站点账号/状态文件按 `DATA_DIR` 现算，必须一起改 |
| 遍历模块 | 179-186 | 对 `balance_server`、`backend` 及**所有 `backend.*` 子模块**逐个重定向 |
| `usage_service.reset_cache()` / `health_service.reset_cache()` | 191-195 | 路径换目录后清内存缓存 |

**迁移影响**：conftest 靠「模块里存在同名属性 → 就改它」工作（`getattr` + `isinstance(Path)`）。因此**只要新模块里仍有这些 Path 常量名，就会被自动隔离**；反之若变成函数内局部路径，隔离会静默失效。conftest 也遍历 `backend.*`，所以新模块必须落在这个命名空间下才被覆盖。

### 8.2 按测试文件的 `balance_server` 依赖

**`tests/test_backend_http_contract.py`（319 行）**
- 导入：`import balance_server as bs`(20)；`from tests.test_newapi_sites import FakeResponse`(21)
- patch：`bs.AUTH_USERNAME`(32)、`bs.AUTH_PASSWORD`(33)、`bs._spawn`(39)、`bs.newapi_request`(213,300)、`bs.sign_in_newapi`(268,280)
- 直接改：`bs.active_tokens.clear()`(40,43)、`bs.newapi_checkin_states.clear()`(185)、`bs.NEWAPI_SITES_FILE.write_text`(181)
- 用：`bs.app`(41,315)、`bs.save_newapi_accounts`(184)、`bs.NewapiSite`(180)、`bs.NewapiAccountItem`(183,258)、`bs.app.routes`(315)
- 断言契约：`monitor/status` 与 `check-auth` 无 `success` 外层；业务失败返回 200；鉴权失败 401

**`tests/test_integration_lifecycle.py`**
- `bs._UPSTREAM_POOL is pool.upstream_pool()`(16) —— **同一线程池的硬断言**
- patch：`_background_tasks`(21)、`checkin_state`(22)、`anyrouter_checkin_state`(23)、`monitor_state`(24)、`newapi_checkin_states`(25)、`startup_event`(30)、`run_login_checkin`/`run_anyrouter_checkin`/`run_newapi_checkin`/`monitor_loop`(44)、`_site_or_error`(81,101)、`load_newapi_accounts`(82,102)、`newapi_turnstile_status`(91,115)、`sign_in_newapi`(92,116)
- 用：`bs._lifespan(bs.app)`(47)、`bs.start_login_checkin`(49)、`bs.checkin_state['task']`(50)、`bs.start_anyrouter_checkin`(52)、`bs.start_newapi_checkin`(56)、`bs.newapi_state(site)['task']`(57)、`bs.monitor_start`(62)、`bs.run_newapi_checkin`(94,117)、`bs.NewapiSite/NewapiAccountItem/MonitorStartRequest/EmailConfig`
- **这组测试直接驱动 `_lifespan`，是 PY-01/PY-07 生命周期的核心回归**

**`tests/test_newapi_sites.py`（sandbox fixture 39-56）**
- patch：`bs.NEWAPI_SITES_FILE`(39)、`bs.NEWAPI_SEED_SITES`(40)、`bs.NewapiSite.accounts_path`/`state_path`(42-43)、**`bs.datetime`**(348，跨午夜时钟)、`bs.newapi_request`(95,120,156)、`bs.load_cookie_accounts`(142)、`bs.load_token_accounts`(143)、`bs._get_waf_cookies_if_needed`(149)、`bs.newapi_checkin_info`(366)、`bs.query_balance_newapi`(376)、`bs.record_account_usage`(377)
- 另 patch：`usage_service.USAGE_FILE`(45)、`health_service.NEWAPI_HEALTH_FILE`(48)
- 用：`bs._newapi_health`、`bs._usage_cache`、`bs.checkin_settings`、`bs.newapi_checkin_states`、`bs.waf_cache`、`bs.resolve_key_ctx`、`bs.site_checkin_*`、`bs.take_daily_snapshot`、`bs.get_today_usage`、`bs.get_usage_history`、`bs._all_checkin_settings`、`bs.load_checkin_settings`、`bs.update_checkin_settings`、`bs.save_sites`、`bs.probe_site`、`bs.active_newapi_accounts`、`bs._newapi_headers`
- **`bs.datetime`(348) 意味着 `site_checkin_sync` 等函数必须继续用模块级 `datetime` 名（而非 `from datetime import datetime as _dt` 之类）**

**`tests/test_usage.py`**
- patch：`bs.ExitRotator`(302,482,513)、`bs.WAF_ROUND_GAP`(308)、`bs.WAF_DEGRADED_GAP`(309)、`bs.WAF_COOLDOWN`(310)、`bs.MIHOMO_CONFIG_FILE`(556,561)、`bs._mihomo_call`(568,589)、`bs._mihomo_controller`(590)、`bs._query_egress_ip`(601)、`bs._probe_exit_passes_waf`(602)、`bs.save_checkin_state`(662)、`bs.record_account_usage`、`bs.get_today_usage` 等
- 用：`bs._exit_generation`（**经 `__getattr__` 转发**）、`bs._waf_pass_cache`、`bs._agentrouter_key_sessions`、`bs._agentrouter_session`、`bs._ar_session_key`、`bs._checkin_status_payload`、`bs._merge_usage_entry`、`bs._sign_in_one`、`bs.agentrouter_block_reason`、`bs.agentrouter_real_balance`、`bs.checkin_gap_seconds`、`bs.checkin_settings`、`bs.checkin_state`、`bs.load_agentrouter_sessions`、`bs.load_usage_data`、`bs.login_accounts_balances`、`bs.login_checkin_fast`、`bs.migrate_usage_keys`、`bs.query_balance_login`、`bs.sign_in_login`、`bs.update_checkin_settings`、`bs.usage_key`
- **`bs._exit_generation` 必须继续可读**（`__getattr__` 垫片的价值所在）

**`tests/test_usage_flush_boundaries.py`**
- patch：`bs.NEWAPI_SITES_FILE`(51,73,213)、`bs.newapi_request`(61,96,240)、`bs.load_login_accounts`(105,123,145,171)、`bs._query_login_balances`(110)、`bs._run_with_rotation`(134,154)、`bs.CHECKIN_STATE_FILE`(172)、`bs.sign_in_login`(177)、`bs.checkin_gap_seconds`(178)、`bs.sign_in_newapi`(257)、`bs.query_balance_newapi`(262)、`bs.startup_event`(298)、`bs._spawn`(299)
- 另 patch：`usage_service.USAGE_FILE`(30)、`json_store.atomic_write_json`(89,231)
- 用：`bs.app`(304)、`bs.checkin_state`(124,180,197)、`bs.newapi_checkin_states`(54,79,216)、`bs.waf_cache`(125)、`bs.run_login_checkin`(183)、`bs.run_newapi_checkin`(241,265)、`bs.login_checkin_fast`(135,155)、`bs.login_accounts_balances`(111)、`bs.site_checkin_sync`(62,97)、`bs.save_newapi_accounts`(53,75,215)、模型类

**`tests/test_keys.py`（613 行）**
- patch：`bs.KEYS_CACHE_FILE`(59)、`bs.resolve_key_ctx`(241,422,433)、`bs.load_token_accounts`(316,333,364)、`bs.load_cookie_accounts`(334)、`bs.get_newapi_site`(326)、`bs.load_newapi_accounts`(327)、`bs.load_login_accounts`(393,403)、`bs._get_waf_cookies_if_needed`(339,369)、`bs.anyrouter_request`(347,374)、`bs.anyrouter_block_reason`(348,375)、`bs._agentrouter_session`(394,408)、`bs._KeysExitRotator`(477,491,507)
- 用：`bs.list_account_keys`、`bs.keys_create`、`bs.keys_delete`、`bs.keys_list`、`bs._parse_token_items`、`bs._token_row`、`bs._key_value_cache`、`bs.KeyCtx`、`bs.resolve_key_ctx`

**`tests/test_anyrouter_block.py`**
- patch：`bs.anyrouter_request`(139)、`bs._get_cffi_session`(218)、`bs.load_cookie_accounts`(298,322)、`bs._get_waf_cookies_if_needed`(299,323)、`bs.save_renewed_sessions`(300,325)、`bs.renew_one_cookie`(310,330)、`bs.ANYROUTER_CONCURRENCY`(311)
- 用：`bs.anyrouter_block_reason`、`bs._session_is_authenticated`、`bs._solve_acw_sc_v2`、`bs.waf_cache`(234,246,250,264)、`bs.anyrouter_request`(235,247,265,275,282,288)、`bs.renew_one_cookie`、`bs.anyrouter_renew`、`bs.AccountItem`
- **`bs._get_cffi_session`(218) 与 `bs.waf_cache` 的直接读写是 PY-03 的两个关键兼容点**

**`tests/test_waf.py`**：playwright 缺失时模块级 skip（8-9），**不依赖 `balance_server`**。

**不依赖入口的测试**：`test_backend_config.py`（重新 import `backend.config`）、`test_backend_storage.py`、`test_backend_models.py`、`test_backend_service_*.py`、`test_backend_provider_*.py`、`test_backend_infra_http.py`、`test_conftest_guard.py`。

### 8.3 必须保持可用的 `balance_server` 属性（合并清单）

**重定向用（conftest，必须仍是 `Path` 实例）**：`CONFIG_FILE`、`NEW_ACCOUNTS_FILE`、`USAGE_FILE`、`AGENTROUTER_ACCOUNTS_FILE`、`CHECKIN_STATE_FILE`、`ANYROUTER_CHECKIN_STATE_FILE`、`CHECKIN_SETTINGS_FILE`、`NEWAPI_SITES_FILE`、`SITES_FILE`、`KEYS_CACHE_FILE`、`AGENTROUTER_SESSIONS_FILE`、`AGENTROUTER_SESSION_FILE`、`NEWAPI_HEALTH_FILE`（+ 可选 `DATA_DIR`）

**patch 为函数/替身的名字（共 60 个）**：
`AUTH_USERNAME`、`AUTH_PASSWORD`、`AGENTROUTER_SESSION_FILE`、`ANYROUTER_CONCURRENCY`、`CHECKIN_SETTINGS_FILE`、`CHECKIN_STATE_FILE`、`ExitRotator`、`KEYS_CACHE_FILE`、`MIHOMO_CONFIG_FILE`、`NEWAPI_SEED_SITES`、`NEWAPI_SITES_FILE`、`USAGE_FILE`、`WAF_COOLDOWN`、`WAF_DEGRADED_GAP`、`WAF_ROUND_GAP`、`_KeysExitRotator`、`_agentrouter_session`、`_background_tasks`、`_get_cffi_session`、`_get_waf_cookies_if_needed`、`_mihomo_call`、`_mihomo_controller`、`_probe_exit_passes_waf`、`_query_egress_ip`、`_query_login_balances`、`_run_with_rotation`、`_site_or_error`、`_spawn`、`agentrouter_real_balance`、`anyrouter_block_reason`、`anyrouter_checkin_state`、`anyrouter_request`、`checkin_gap_seconds`、`checkin_state`、`datetime`、`get_newapi_site`、`load_cookie_accounts`、`load_login_accounts`、`load_newapi_accounts`、`load_newapi_sites`、`load_token_accounts`、`load_usage_data`、`monitor_state`、`newapi_checkin_info`、`newapi_checkin_states`、`newapi_request`、`newapi_turnstile_status`、`query_balance_newapi`、`record_account_usage`、`renew_one_cookie`、`resolve_key_ctx`、`save_checkin_state`、`save_renewed_sessions`、`sign_in_login`、`sign_in_newapi`、`start_newapi_checkin`、`startup_event`、`run_login_checkin`、`run_anyrouter_checkin`、`run_newapi_checkin`、`monitor_loop`（后四者见 8.2 lifecycle）、`_Lifespan` 别名（实为 `_lifespan`）
另 patch **`bs.NewapiSite.accounts_path` / `bs.NewapiSite.state_path`**（类属性，2 处）——这两个**方法必须仍存在于 `NewapiSite` 上且无参数**。

**直接读写的模块级对象（必须仍是同一可变对象/对象别名）**：`active_tokens`、`waf_cache`、`checkin_state`、`anyrouter_checkin_state`、`newapi_checkin_states`、`monitor_state`、`checkin_settings`、`_background_tasks`、`_key_value_cache`、`_keys_list_cache`、`_agentrouter_key_sessions`、`_waf_pass_cache`、`_newapi_health`、`_usage_cache`（历史名）。

**经 `__getattr__` 转发必须可读**：`_exit_generation`。

---

## 9. 共享状态风险（读一处、重绑一处 → 对象同一性检查会漏）

规格 §3 警告「只在初始化时比较对象相等，无法发现重新赋值造成的新旧模块状态分裂」。实测的**重绑定**（非 in-place 修改）点：

| # | 名字 | 定义行 | 重绑定行 | 风险 |
| --- | --- | --- | --- | --- |
| 1 | `_keys_list_cache` | 3114 | **3119-3125**（`global _keys_list_cache`；`= data` 3123；= `{}` 3125） | `load_keys_list_cache()` 在 `startup_event`(4028) 执行 → **任何在导入期/启动前拿到的旧 dict 引用全部失效**。`keys_delete`(3725) 与 `list_account_keys`(3492) 直接 `_keys_list_cache[...]` 访问模块属性，靠名字解析才能跟上重绑 |
| 2 | `checkin_state['task']` | 287 | 872, 1336 等 | dict 内字段被覆盖为 task 句柄；`_checkin_save` 剔除 `task`（`services/checkin_state.py:54`），但 `_lifespan` 只遍历 `_background_tasks` |
| 3 | `newapi_checkin_states[site.id]` | 321 | **1149**（`newapi_checkin_states[site.id] = st`，惰性创建） | dict 容器本身被测试整体替换（`monkeypatch.setattr(bs, 'newapi_checkin_states', {})` 多处） |
| 4 | `monitor_state['task']` / `['alerted_accounts']` / `['logs']` | 273-281 | 3736, 3737, 3745, 3758 | `alerted_accounts` 被**整体替换为新的 `set()`**(3736)；`logs` 亦然(3737) |
| 5 | `checkin_state['accounts']` / `['order']` / `['logs']` | 285-300 | 772-775, 1882-1885, 1057-1058 | 每轮整体替换 |
| 6 | `anyrouter_checkin_state['accounts']` | 303-317 | 1057 | 同上 |
| 7 | `status_cache`（provider 内） | `providers/newapi.py:34` | **`set_status_cache`(48-51) 整体重绑全局**；入口 258 注入 `waf_cache` | provider 模块内 `status_cache` 是**模块全局**，任何 `from ... import status_cache` 式引用会拿旧 dict |
| 8 | `_session_getter`（三 provider） | `anyrouter.py:78`/`agentrouter.py:29`/`newapi.py:36` | `set_session_getter`（81-84 / 32-35 / 39-42）整体重绑 | 同上；入口 248-250 注入 |
| 9 | `_request_sender`（newapi） | `newapi.py:86` | `set_request_sender`(89-92) | 入口 257 注入 |
| 10 | `_UPSTREAM_POOL` | 224 | 无重绑（惰性单例在 pool 模块内，`pool.py:23-26`） | 但 `shutdown_upstream_pool`(29-34) 会把 `_pool = None`，此后入口的 `_UPSTREAM_POOL` 仍指向**已 shutdown 的旧池** —— 这正是 PY07-D「可重新创建可用线程池」的失败点 |
| 11 | `_cache` / `_cache_path` / `_dirty`（usage） | `services/usage.py:28-31` | `reset_cache`(34-39)、`save_usage_data`(91-96)、`load_usage_data`(65-85) | `_cache` 与调用方持有的 `usage_data` 是**同一对象**（`save_usage_data` 94 行赋值）；`record_account_usage` 里 `usage_data.clear()/update()`(121-122) 依赖这一同一性，注释 119 明确警告 |
| 12 | `_exit_generation` | `infra/http.py:20` | **`bump_exit_generation`(40-44) `global` + `+= 1`** | 入口不持有副本（故意），靠 `__getattr__`(230-238) 转发；任何本地缓存副本都会读到过期代数 |
| 13 | `_newapi_health` | 1172 / `services/health.py:25` | 无重绑，仅 `.clear()`(30) / `.update()`(38) / `[site.id] = rec`(81) | **别名方案正确**（同一 dict）；但若新模块改成「首次读取时重建 dict」即会分裂 |
| 14 | `waf_cache` | 193 / `providers/anyrouter.py:21` | 无重绑，仅 `[k] = v` 与就地改 `cached['cookies'][name]`（`anyrouter.py:138-143`） | 别名方案正确；`test_anyrouter_block.py` 直接读写 `bs.waf_cache` |
| 15 | `_keys_reveal_until` | 3504 | 3504 定义 + `_keys_reveal_until[scope] = ...`(3612) | dict 就地改，无重绑 |
| 16 | `_fresh` 外的 `_waf_pass_cache` | 2099 | `.update(...)`(2290) 就地 | 无重绑 |
| 17 | `AUTH_USERNAME/AUTH_PASSWORD` | 102 | 测试 `monkeypatch.setattr(bs, ...)` | 若路由改为读 `app.state.auth_*`，则测试 patch `bs.AUTH_*` **将不再生效** —— 这是 `backend/api/auth.py:22-23` 已引入的接缝冲突，PY-01 必须同时更新测试或让工厂从 `bs.AUTH_*` 取值 |
| 18 | `active_tokens` | 105 | 测试 `.clear()`；无重绑 | 中间件与路由必须共用同一 dict（现为模块全局） |
| 19 | `_agentrouter_key_sessions` | 3141 | `.update()`(3158)、`[name] = {...}`(3226)、`.pop()`(2326) | 无重绑；`test_usage.py` 直接引用 |

---

## 10. 交付给并行子代理的重点提示

1. **PY-01 必须先解决 `AUTH_USERNAME/AUTH_PASSWORD` 的读取路径冲突**（§9-17）：`backend/api/auth.py` 已按 `app.state` 写好，但测试仍 patch `bs.AUTH_*`。
2. **`_spawn` 是 7 处调用的唯一任务登记入口**（§5.3），工厂化时它是 `_background_tasks` 的唯一写入者。
3. **PY-03 的 5 个 hook 安装点（248-250, 257, 258）是唯一「provider 持入口对象」的运行时反向依赖**（§1.5）。
4. **PY-05 的 19 条路由中 4 条（`/api/checkin`、`/api/token/checkin`）无状态机**，仅批量转发；另 15 条对应三套状态机。
5. **PY-07 的资源收尾全仓缺调用点**：`pool.shutdown_upstream_pool()` 与 `http.reset_session_pool()` 均无调用者（§7.4）。
6. **conftest 的自动隔离依赖「模块里存在同名 `Path` 属性」**（§8.1）——新模块若把路径改成函数内局部变量，隔离会静默失效。
