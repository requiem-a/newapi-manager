"""
AnyRouter 余额查询服务
使用 FastAPI + curl_cffi（模拟 Chrome TLS 指纹 + 求解 acw_sc__v2 挑战）绕过阿里云 WAF 查询账号余额
"""

import asyncio
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

# ── 配置加载时序与显式默认配置边界（PY-01 配置正确性修复；R05.1 / R11-a）─────
# 原先本文件先 `from backend import config as _cfg`、再调用自己的 `_load_dotenv()`，
# 于是 `_cfg` 里的常量在 `.env` 写入 `os.environ` **之前**就算好了：
#   · `.env` 里的 `NEWAPI_DATA_DIR` 对 `DATA_DIR` / 各路径常量不生效（要重启第二次才生效）；
#   · `.env` 里的 `HTTPS_PROXY` 对 `_cfg.PROXY` 不生效，请求静默打到默认的本机 mihomo。
#
# R11-a：`.env` 的加载**不在任何模块的导入期发生**（`import backend.app` 只定义）。
# 本文件作为默认入口，在导入任何 provider/服务模块**之前**显式调用唯一推导者
# `backend.config.load_default_config_boundary()`：
#   ① `load_dotenv()`（已存在的环境变量优先）→ ② 解析出不可变的 `DefaultConfig`
#   → ③ 把 `backend.config` 的兼容名字绑定到冻结配置。
# 因此 `.env` 提供的路径与代理对本文件与全部下层模块的导入期快照仍然生效
# （PY-01 的行为目标），而显式传入 AppDeps 的调用方不受这里影响。
from backend import config as _cfg

_cfg.load_default_config_boundary()

from backend import app as app_factory  # noqa: E402
from backend import checkin as checkin_domain  # noqa: E402
from backend import monitor as monitor_domain  # noqa: E402
from backend import query as query_domain  # noqa: E402
from backend import runtime as runtime_mod  # noqa: E402
from backend import static_site as static_site_domain  # noqa: E402
from backend import system as system_domain  # noqa: E402
from backend import upstream  # noqa: E402
from backend import usage_schedule as usage_domain  # noqa: E402
from backend.api import auth as auth_api  # noqa: E402
from backend.infra import http  # noqa: E402
from backend.models import (  # noqa: E402
	AccountItem,
	EmailConfig,
	LoginAccountItem,
	MonitorStartRequest,
	NewapiAccountItem,
	NewapiSite,
	QueryRequest,
	SiteCheckinConfirmation,
	SiteCheckinSyncRequest,
	SiteCookieCheckinRequest,
	TokenAccountItem,
	TokenQueryRequest,
)
from backend.providers import agentrouter as agentrouter_provider  # noqa: E402
from backend.providers import anyrouter as anyrouter_provider  # noqa: E402
from backend.providers import newapi as newapi_provider  # noqa: E402
from backend.repositories import accounts as accounts_repo  # noqa: E402
from backend.repositories import locations as locations_repo  # noqa: E402
from backend.repositories import settings as settings_repo  # noqa: E402
from backend.repositories import sites as sites_repo  # noqa: E402
from backend.services import accounts as accounts_service  # noqa: E402
from backend.services import auth as auth_service  # noqa: E402
from backend.services import health as health_service  # noqa: E402
from backend.services import keys as keys_service  # noqa: E402
from backend.services import observations as observations_service  # noqa: E402
from backend.services import usage as usage_service  # noqa: E402
from backend.storage import json_store  # noqa: E402

# 兼容名清单：既有测试按本模块名字引用这些模型类/模块对象。
# 实现与权威归属在 backend.models，这里只是名空间兼容。
# · `datetime`：各域服务经 `*Deps.datetime` 注入的时钟（组合层指向本模块名字，
#   `monkeypatch.setattr(bs, 'datetime', 假时钟)` 因此仍然生效）；
# · `time` / `asyncio`：既有用例按 `bs.time.time`、`bs.asyncio.sleep` 打桩（PY-03 的
#   session/轮换用例），入口继续持有这两个标准库模块对象本身。
# R04-f 起不再有「实现按入口名现读」的第三条理由 —— 依赖方向已改为服务实例注入。
__compat_exports__ = (SiteCheckinConfirmation, datetime, time, asyncio)


# anyrouter.top 与 agentrouter.org 现均需经本地代理（mihomo 7890）访问，且需浏览器级 TLS 指纹。
# 代理地址统一在 backend.config 定义，这里重新绑定成旧名字，老调用方不受影响。
_LOCAL_PROXY = _cfg.LOCAL_PROXY
_PROXY = _cfg.PROXY
_AGENTROUTER_PROXY = _cfg.AGENTROUTER_PROXY


# ── 鉴权与组装边界（PY-01）──────────────────────────────────────────────────
# 本管理器登录态的唯一持有方是 **app.state**：`backend/api/auth.py` 的三条路由与
# 全局中间件都从 `request.app.state` 读取 `auth_username` / `auth_password` /
# `active_tokens`。下面这些模块级名字是给既有测试与调用方用的**兼容别名**：
#   · `active_tokens`：与 `app.state.active_tokens` 是同一个 dict，测试 `.clear()` 有效；
#   · `AUTH_USERNAME` / `AUTH_PASSWORD`：显式边界解析出的快照，登录/中间件经
#     `app.state` + `credential_source`（每次现读本模块名字）使用。
# 凭据解析属于「默认入口的显式组装边界」（R11-a）：发生在
# `load_default_config_boundary()` 之后，写回目标显式取冻结配置的项目根。
# 取舍见 docs/reports/PY-01-2026-09-24/report.md「鉴权状态设计决策」。
AUTH_USERNAME, AUTH_PASSWORD = auth_service.load_credentials(_cfg.PROJECT_ROOT)

active_tokens: dict = {}


# 后台任务强引用：事件循环对 task 只持弱引用，不保存随时可能被 GC 静默杀掉。
# **R04-f：本模块不再有 `_background_tasks`，也不再 `bind` 入口模块** ——
# `TaskRegistry` 由组合层（本文件）创建并注入 `AppDeps.tasks`，任务集合就是
# `_task_registry.tasks`（唯一权威持有方）。迁移前 `TaskRegistry.owner`/`bind`/
# `_live_tasks` 会按入口模块名回读 `_background_tasks`，那是「工厂回读入口」的
# 反向依赖，已随 owner 安装链一并删除（计划 §R04.4、R04-a U-3）。
_task_registry = app_factory.TaskRegistry()


def _spawn(coro):
	"""create_task 并持有引用，结束后自动清理。所有长生命周期调度器都该走这里。

	**兼容转发（显式调用者清单）**：① 各域服务的注入依赖（`CheckinDeps._spawn` /
	`MonitorDeps._spawn` / `UsageDeps._spawn`，取用时现读本名字，测试替换仍生效）；
	② 既有测试直接调 `bs._spawn`。

	登记去向是**当前 app 本轮 lifespan 的任务表**（R05.1：每轮独立 registry）。没有激活的
	runtime（导入期、纯工厂用例）时退回模块级默认 registry，兼容旧调用方与既有测试；
	测试要隔离取消范围可替换 `bs._task_registry`。

	`label` 取协程的 `__name__`（`daily_checkin_scheduler` / `monitor_loop` / …）：这是
	§R05.3 要求的可读标签，用于「每轮调度恰一份」的核对，也让退出时的取消范围可诊断。
	签名保持单参，兼容既有 `_spawn` 替换点与调用方。
	"""
	runtime = runtime_mod.current_runtime()
	registry = getattr(runtime, 'tasks', None) if runtime is not None else None
	if registry is None:
		registry = _task_registry
	return registry.spawn(coro, label=getattr(coro, '__name__', ''))


async def startup_event():
	"""进入 lifespan 时的启动逻辑（真实实现在文件尾部）。

	工厂通过名字间接调用本函数，使既有测试的
	`monkeypatch.setattr(bs, 'startup_event', ...)` 仍能替换真实启动逻辑。
	"""
	return await _startup_event_impl()


# ── 路由登记表（PY-01）──────────────────────────────────────────────────────
# 本批不改任何 handler 实现，只把「注册动作」从模块导入时的装饰器换成一张显式表：
# `_register_routes(app)` 遍历它注册到工厂创建的那个 app 上。
# 这样做让路由注册集合可被静态核对（数量、路径、顺序不会因搬迁悄悄变化），
# 也给后续阶段「每搬一条路由就在这里删一行」留出明确接缝。


class _Route:
	"""一条已暂存路由的注册描述。"""

	__slots__ = ('verb', 'registered_path', 'endpoint', 'response_class', 'name', 'operation_id')

	def __init__(self, verb: str, registered_path: str, endpoint, response_class=None):
		self.verb = verb
		self.registered_path = registered_path
		self.endpoint = endpoint
		self.response_class = response_class
		self.name = endpoint.__name__
		self.operation_id = endpoint.__name__

	@property
	def method(self) -> str:
		return self.verb.upper()


_ROUTE_TABLE: list[_Route] = []


def _route(verb: str, path: str, endpoint, response_class=None) -> _Route:
	"""登记一条路由（只入表，不注册；注册由 `_register_routes` 统一做）。"""
	entry = _Route(verb, path, endpoint, response_class)
	_ROUTE_TABLE.append(entry)
	return entry


# ── 通用工具 ────────────────────────────────────────────────────────────────

# 存储层已抽出到 backend.storage；这里保留同名薄包装，入口自己的三处写盘包装
# （save_token_accounts / save_login_accounts / save_agentrouter_sessions）与既有测试按名引用。
def _atomic_write_json(path: Path, data, indent: int | None = None) -> None:
	"""原子写 JSON：先写临时文件再 os.replace。"""
	json_store.atomic_write_json(path, data, indent)


# ── 当前 app 的 runtime（R05.1/R05.2）───────────────────────────────────────
# 每个 app（以及同一 app 的每一轮 lifespan）都有自己的 `AppRuntime`：它持有该 app 的
# 数据根、路径绑定、仓储、服务、任务表与资源租约。**路由与服务的取用点一律经当前
# runtime 解析**，所以同一个 `_register_routes` 注册到两个不同 `data_dir` 的 app 上时，
# 各自读写各自的文件（S03 的正题）。
#
# 下面的模块级路径名字（DATA_DIR / CONFIG_FILE / …）保留为**兼容名字**：默认 app 的
# runtime 把路径 provider 指向它们，既有 `monkeypatch.setattr(bs, 'CONFIG_FILE', ...)`
# 因此继续拦截真实读写。它们不再控制其它 app 的数据根 —— 那是各自 AppDeps 的事。
DATA_DIR = _cfg.DATA_DIR
CONFIG_FILE = _cfg.CONFIG_FILE
NEW_ACCOUNTS_FILE = _cfg.NEW_ACCOUNTS_FILE
USAGE_FILE = _cfg.USAGE_FILE
AGENTROUTER_ACCOUNTS_FILE = _cfg.AGENTROUTER_ACCOUNTS_FILE
CHECKIN_STATE_FILE = _cfg.CHECKIN_STATE_FILE
ANYROUTER_CHECKIN_STATE_FILE = _cfg.ANYROUTER_CHECKIN_STATE_FILE
CHECKIN_SETTINGS_FILE = _cfg.CHECKIN_SETTINGS_FILE
# 通用 new-api 站点注册表。gorouter.app / tabitoken.com 这类同构站点都登记在这里，
# 新增站点只需往这个文件里加一条（前端「站点管理」即可完成），后端无需改代码。
NEWAPI_SITES_FILE = _cfg.SITES_FILE
KEYS_CACHE_FILE = _cfg.KEYS_CACHE_FILE
AGENTROUTER_SESSION_FILE = _cfg.AGENTROUTER_SESSIONS_FILE


def _runtime() -> runtime_mod.AppRuntime:
	"""当前 app 的 runtime（唯一权威取用点）。

	未进入任何生命周期时（例如直接 import 后调一个兼容转发函数）退回**默认 app 的
	runtime**：那是入口在导入期组装出来的那一个，路径 provider 指向本模块的兼容名字。
	这不是「隐式全局回退」—— 它是默认 app 自己的 runtime，与显式 `AppDeps` 建的
	其它 app 的 runtime 是两个对象，互不覆盖。
	"""
	runtime = runtime_mod.current_runtime()
	if runtime is None:
		return _default_runtime
	return runtime


def _paths() -> runtime_mod.PathBinder:
	"""当前 app 的路径绑定（显式根或组合层现读回调）。"""
	return _runtime().paths


# ── 仓储按 app 路径绑定（R04-b / R05.2）─────────────────────────────────────
# 每个仓储实例在构造时绑定「数据根 + 文件路径」；路径 provider 经**当前 runtime** 现读，
# 因此两个 app 各自建一套仓储（`build_runtime` 做的），而既有
# `monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', ...)` / `bs.CONFIG_FILE` 等替换点仍拦截
# 真实调用链（默认 app 的 provider 就指向这些模块级名字）。
_sites_repo = sites_repo.SitesRepository(
	data_dir=lambda: _paths().root(),
	sites_file=lambda: _paths().sites_file,
	seed=lambda: NEWAPI_SEED_SITES,
)
_accounts_repo = accounts_repo.AccountsRepository(
	new_accounts_file=lambda: _paths().new_accounts_file,
	agentrouter_accounts_file=lambda: _paths().agentrouter_accounts_file,
	config_file=lambda: _paths().config_file,
)
_settings_repo = settings_repo.SettingsRepository(
	config_file=lambda: _paths().config_file,
	checkin_settings_file=lambda: _paths().checkin_settings_file,
)

# Login 账号签到节奏：每个账号之间随机等待 30~60 分钟，避免登录接口按 IP 限流（429）
CHECKIN_MIN_DELAY = _cfg.CHECKIN_MIN_DELAY
CHECKIN_MAX_DELAY = _cfg.CHECKIN_MAX_DELAY


def checkin_gap_seconds() -> int:
	"""缓慢签到模式的账号间隔（秒），实现归 backend.checkin（PY-05）。

	保留本模块同名函数：既有测试与调用方按 `bs.checkin_gap_seconds` 引用；实现按
	**本模块名字现读** `checkin_settings` / `CHECKIN_MIN_DELAY` / `CHECKIN_MAX_DELAY`，
	因此对这些名字的 monkeypatch 仍拦截真实调用链。
	"""
	return checkin_domain.checkin_gap_seconds()
# WAF / Turnstile 共享缓存与 WAF cookie 的生产已迁到 backend.upstream（PY-03）。
# 这里保留 `waf_cache` 模块级名字，指向**同一个 dict 对象**（backend.upstream.waf_cache
# 就是 anyrouter_provider.waf_cache），既有测试直接读写 `bs.waf_cache` 继续有效。
waf_cache: dict = upstream.waf_cache

ANYROUTER_CONFIG = _cfg.ANYROUTER_CONFIG

AGENTROUTER_ORG_CONFIG = _cfg.AGENTROUTER_ORG_CONFIG

# ========== 通用 new-api 站点 ==========
# gorouter.app / tabitoken.com 这类站点跑的都是较新版 new-api，接口完全同构，只有域名不同，
# 所以不再为每个站点写一份代码，而是由 newapi_sites.json 驱动。与 anyrouter 的差异（均已实测）：
#   1. 签到接口是 POST /api/user/checkin（旧的 /api/user/sign_in 返回 404），奖励区间由站点配置
#   2. GET /api/user/checkin 额外返回签到配置与历史（enabled / min_quota / max_quota / stats）
#   3. 站点在 Cloudflare 后而非阿里云盾，无需 WAF cookies、无需代理、无需 TLS 指纹
#   4. access_token 可直接签到（anyrouter 的签到只认 session cookie）
#   5. POST 挂了 Cloudflare Turnstile 中间件时服务器侧签不了；GET 没挂，随时可读状态
#      （见 new-api 的 router/api-router.go：POST 带 middleware.TurnstileCheck()，GET 不带）
# AnyRouter 与 AgentRouter 不在此列：前者要过阿里云 WAF + 走代理，后者只能账号密码登录。
NEWAPI_DEFAULTS = _cfg.NEWAPI_DEFAULTS

# 首次运行时写入 newapi_sites.json 的内容。gorouter 的数据文件名沿用历史命名，
# 这样升级到通用实现后旧账号与签到状态原地可用，不需要迁移。
NEWAPI_SEED_SITES = _cfg.NEWAPI_SEED_SITES


USER_AGENT = _cfg.USER_AGENT

# 上游请求专用线程池。curl_cffi 是同步库，靠线程池并发；容量与理由见 backend.config。
# **本模块不保存池的实例快照，也不再暴露池名**（R04-c）：唯一持有方是
# `backend.infra.pool` 的惰性单例，调用方经 `backend.infra.lease` 的共享资源租约
# （`acquire/submit/run/release`）借用，每次提交现读池，关停重建后不会拿旧快照。
# 迁移前这里是 `_UPSTREAM_POOL = pool.upstream_pool()`（一次快照）加一个
# `__getattr__` 活代理 —— 属性访问与整名替换两套机制并存，正是 R04-a §3.3 item 3 的隐患。

ANYROUTER_CONCURRENCY = _cfg.ANYROUTER_CONCURRENCY
NEWAPI_CONCURRENCY = _cfg.NEWAPI_CONCURRENCY


# Session 池与出口代数已抽出到 backend.infra.http；下面这些薄包装保持旧名字可用。
def __getattr__(name: str):
	"""兼容转发：移出本模块或由工厂持有的名字仍可按属性访问。

	· `_exit_generation`：出口代数现在由 backend.infra.http 持有，直接读这里的同名变量
	  会拿到过期副本，所以按属性访问转发过去，而不是在本地维护一份拷贝。
	· `_lifespan`：生命周期现在由工厂按注入的依赖生成（backend/app.py::create_app）。
	  转发到**当前 app**实际使用的那个 lifespan 函数，既有测试
	  `async with bs._lifespan(bs.app)` 因此仍然驱动真实组装出来的 app。
	（R04-c 已删除 `_UPSTREAM_POOL` 活代理：线程池的唯一权威持有方是 `backend.infra.pool`，
	调用方经 `backend.infra.lease` 的租约接口借用；入口不再暴露池名，避免
	「属性访问拿到活池、整名替换拿到真实全局」两套机制并存。）
	"""
	if name == '_exit_generation':
		return http.exit_generation()
	if name == '_lifespan':
		return app.router.lifespan_context
	raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def _get_cffi_session(key: str, proxies: dict | None = None):
	"""取当前线程的 curl_cffi Session（按 key 区分不同站点/代理配置）。

	**兼容访问器**：provider 不再直接持有本函数对象（provider 上下文实例注入的是本函数），
	既有测试 `monkeypatch.setattr(bs, '_get_cffi_session', ...)` 仍然拦住真实调用链。

	R06.3：共享池 Session 的缓存键还带**租约/必要认证上下文**（当前 app 的租约 scope），
	防残留 cookie 串 app/账号；出口代数由 `http.session_key` 叠加。
	"""
	return http.get_session(key, proxies, scope=_keys_service().current_lease().session_scope)


# provider 钩子的安装已迁到 backend.upstream（PY-03）：唯一安装者是 `upstream.configure`，
# 它在组装阶段（本文件末尾的组装块）被显式调用一次，把本模块作为「兼容访问器所在模块」注入。
# 这样 provider 侧不再持有入口的 lambda/函数对象，而测试对
# `bs._get_cffi_session` / `bs.newapi_request` 的替换依然生效（按名字现读，不做导入期快照）。


def _ar_session_key(base: str) -> str:
	"""agentrouter 专用连接池 key，带出口代数。

	mihomo 切换节点**不会杀掉已建立的 keep-alive 隧道**，复用 Session 会继续从旧出口
	出去（2026-08-22 实测：连切三个节点，复用连接的出口 IP 纹丝不动，新建连接才跟随切换）。
	ExitRotator 每次切换出口把代数 +1 逼请求重新建连 —— 不带代数的话轮换形同虚设，
	所有批次都从第一个出口 IP 出去，那个 IP 的 WAF 预算瞬间打满。代数状态归 http 层。
	"""
	return http.session_key(base)


# ── 签到/监控/查询运行态（R04-e/f：全部迁到各域服务实例）──────────────────────
# 迁移前这里建着 `monitor_state` / `checkin_state` / `anyrouter_checkin_state` /
# `newapi_checkin_states` / `checkin_settings` / `_waf_pass_cache` /
# `_balances_query_lock` 七个模块级状态对象，各域按入口模块名现读 —— 那是
# 「入口持有业务状态 + 下层回读入口」的 S02/S06 形态。R04-e 起状态归服务实例：
#   · `backend.checkin.CheckinService`（三套签到状态 + 签到设置）；
#   · `backend.monitor.MonitorService`（监控运行态，纯内存）；
#   · `backend.query.QueryService`（出口探测缓存 + 轮换独占锁）。
# 入口不再有这些名字，也没有对应的兼容别名（测试迁移见 R04-e/f 报告）。
# 状态字典的对象**唯一持有方**就是上面三个服务实例。
#
# 签到状态的通用操作已抽出到 backend.services.checkin_state（三套状态机同构）。
async def anyrouter_request(method: str, url: str, headers: dict, cookies: dict | None = None, json_body=None):
	"""向 anyrouter.top 发请求（协议细节见 backend.providers.anyrouter）。"""
	return await anyrouter_provider.request(method, url, headers, cookies, json_body)


def anyrouter_block_reason(resp) -> tuple[str, str] | None:
	"""判断 anyrouter.top 的响应是否被拦截，返回 (kind, 人话原因)；正常返回 None。"""
	return anyrouter_provider.block_reason(resp)




async def _get_waf_cookies_if_needed() -> dict:
	"""获取 WAF cookies（实现与缓存所有者见 backend.upstream）。"""
	return await upstream.get_waf_cookies_if_needed()


async def waf_warmup():
	"""预热 WAF cookies 缓存，前端页面加载时调用（实现见 backend.upstream.waf_warmup）。"""
	return await upstream.waf_warmup()


def _solve_acw_sc_v2(arg1: str) -> str:
	"""根据挑战页的 arg1 计算阿里云 WAF 的 acw_sc__v2 cookie。"""
	return anyrouter_provider.solve_acw_sc_v2(arg1)


_waf_lock = upstream._waf_lock


def _anyrouter_account_deps() -> anyrouter_provider.AccountCallDeps:
	"""单账号余额/签到的注入依赖：每次现读本模块的替换点，不做导入期快照。"""
	return anyrouter_provider.AccountCallDeps(
		request=anyrouter_request,
		block_reason=anyrouter_block_reason,
		config=ANYROUTER_CONFIG,
		user_agent=USER_AGENT,
	)


async def query_balance(account: AccountItem, waf_cookies: dict) -> dict:
	"""查询单个账号余额（cookie 方式，anyrouter.top）"""
	return await anyrouter_provider.query_balance(account, waf_cookies, _anyrouter_account_deps())


async def query_balance_with_token(account: TokenAccountItem, waf_cookies: dict) -> dict:
	"""使用 access_token 查询单个账号余额（anyrouter.top）"""
	return await anyrouter_provider.query_balance_with_token(account, waf_cookies, _anyrouter_account_deps())


async def sign_in(account: AccountItem, waf_cookies: dict) -> dict:
	"""为单个账号执行签到（cookie 方式，anyrouter.top）"""
	return await anyrouter_provider.sign_in(account, waf_cookies, _anyrouter_account_deps())


async def sign_in_with_token(account: TokenAccountItem, waf_cookies: dict) -> dict:
	"""使用 access_token 为单个账号执行签到（anyrouter.top）"""
	return await anyrouter_provider.sign_in_with_token(account, waf_cookies, _anyrouter_account_deps())


def load_token_accounts() -> list[TokenAccountItem]:
	"""从 new_accounts_config.json 加载 access_token（PAT）账号列表。

	实现已迁到 `backend.repositories.accounts`；路径由组合层按 app 绑定，
	`monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', ...)` 仍拦截真实调用链。
	"""
	return _accounts_repo.load_token_accounts()


def agentrouter_block_reason(resp) -> str | None:
	"""判断 agentrouter.org 的响应是否被拦截，返回人话原因；正常返回 None。"""
	return agentrouter_provider.block_reason(resp)




async def agentrouter_real_balance(cookies: dict, user_id: str) -> tuple[dict | None, str | None]:
	"""读 /api/user/self 取真实余额（登录响应里的 quota 恒为 0，不能用）。"""
	return await agentrouter_provider.real_balance(cookies, user_id)




async def query_balance_login(account: LoginAccountItem) -> dict:
	"""通过账号密码登录查询 agentrouter.org 余额（走代理绕过 WAF）"""
	return await agentrouter_provider.query_balance(account)


async def sign_in_login(account: LoginAccountItem) -> dict:
	"""通过账号密码登录自动签到（agentrouter.org 登录即签到）"""
	return await agentrouter_provider.sign_in(account, on_log=add_checkin_log)



def load_login_accounts() -> list[LoginAccountItem]:
	"""从 agentrouter_accounts.json 加载登录方式账号列表。

	实现已迁到 `backend.repositories.accounts`；路径按 app 绑定，patch 仍生效。
	"""
	return _accounts_repo.load_login_accounts()


# ========== 通用 new-api 站点（access_token 方式）==========
# 这一段是站点无关的：所有函数都以 NewapiSite 为第一个参数，站点清单来自 newapi_sites.json。
# 加一个新站点不需要改这里的任何代码，只要在前端「站点管理」里填域名即可。


def normalize_site_domain(domain: str) -> str:
	"""规范化站点根地址（实现归 `backend.repositories.sites`，纯函数无状态）。

	**兼容转发（显式调用者清单）**：本模块 `save_sites` / `probe_site` 的 `normalize=`
	实参，以及既有测试按名引用。
	"""
	return sites_repo.normalize_site_domain(domain)


def load_newapi_sites() -> list[NewapiSite]:
	"""读取 newapi_sites.json；文件不存在时用 NEWAPI_SEED_SITES 初始化后再读。

	实现已迁到 `backend.repositories.sites`；路径与种子都按**模块级名字**传入，
	使 `monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE' / 'NEWAPI_SEED_SITES', ...)` 仍生效。
	"""
	return _sites_repo.load_sites()


def save_newapi_sites(sites: list[NewapiSite]):
	"""写回站点清单（实现归 `backend.repositories.sites`）"""
	_sites_repo.save_sites(sites)


def get_newapi_site(site_id: str) -> NewapiSite | None:
	"""按 id 取站点配置，找不到返回 None"""
	return _sites_repo.get_site(site_id)


def load_newapi_accounts(site: NewapiSite) -> list[NewapiAccountItem]:
	"""从站点自己的 accounts_file 加载账号列表（实现归 `backend.repositories.sites`）。

	数据根由组合层显式绑定（`DATA_DIR`，R04-b），模型/仓储都不读隐式全局默认根。
	"""
	return _sites_repo.load_accounts(site)


def _validate_newapi_accounts(accounts: list[NewapiAccountItem]) -> None:
	"""同站内 name 唯一性校验（实现归 `backend.repositories.sites`）"""
	return sites_repo._validate_newapi_accounts(accounts)


def save_newapi_accounts(site: NewapiSite, accounts: list[NewapiAccountItem]):
	"""保存账号列表到站点自己的 accounts_file（实现归 `backend.repositories.sites`）"""
	_sites_repo.save_accounts(site, accounts)


def _newapi_headers(site: NewapiSite, account: NewapiAccountItem) -> dict:
	"""查询、签到和密钥管理共用认证；两种凭据不能混发（编码规则见 provider）。"""
	return newapi_provider.headers_for(site, account)


async def newapi_request(site: NewapiSite, method: str, path: str, headers: dict, json_body=None):
	"""向 new-api 站点发请求（协议细节见 backend.providers.newapi）。"""
	return await newapi_provider.request(site, method, path, headers, json_body)


async def _proxied_newapi_request(site: NewapiSite, method: str, path: str, headers: dict, json_body=None):
	"""经本地 mihomo 出口发一次性请求（不复用 Session 池）。"""
	return await newapi_provider.proxied_request(site, method, path, headers, json_body)


async def query_balance_newapi(site: NewapiSite, account: NewapiAccountItem) -> dict:
	"""使用账号配置的认证方式查询余额（reason 分类见 provider）。"""
	return await newapi_provider.query_balance(site, account)


async def newapi_turnstile_status(site: NewapiSite) -> dict:
	"""探测站点当前是否开着 Turnstile 人机校验，带 5 分钟缓存。"""
	return await newapi_provider.turnstile_status(site)


async def sign_in_newapi(site: NewapiSite, account: NewapiAccountItem, turnstile_token: str = '') -> dict:
	"""为单个账号签到（POST /api/user/checkin）；带一次性 Turnstile token 时第三参数完整转发。"""
	return await newapi_provider.sign_in(site, account, turnstile_token)


async def newapi_checkin_info(site: NewapiSite, account: NewapiAccountItem) -> dict:
	"""读取单个账号的签到状态（GET /api/user/checkin），不触发签到"""
	return await newapi_provider.checkin_info(site, account)



def add_checkin_log(msg: str):
	"""兼容转发：日志落到本模块的 checkin_state（实现归 backend.checkin）。"""
	checkin_domain.add_checkin_log(msg)
def save_checkin_state():
	"""持久化签到状态到文件（实现归 backend.checkin，路径按本模块名现读）"""
	checkin_domain.save_checkin_state()
def load_checkin_state():
	"""服务启动时从文件恢复签到状态（实现归 backend.checkin）"""
	checkin_domain.load_checkin_state()
async def run_login_checkin(trigger: str = 'manual'):
	"""Login 账号签到流程（实现归 backend.checkin）。

	保留本模块同名兼容函数：既有测试按 `bs.run_login_checkin` 引用/替换，且
	`start_login_checkin` 必须先按本模块名现读它再登记任务。
	"""
	return await checkin_domain.run_login_checkin(trigger)
def start_login_checkin(trigger: str = 'manual') -> bool:
	"""启动签到任务，若已在运行则返回 False（实现归 backend.checkin）。

	按**本模块名字现读** `run_login_checkin`，使 `monkeypatch.setattr(bs,
	'run_login_checkin', ...)` 仍决定真实登记的任务体。
	"""
	return checkin_domain.start_login_checkin(trigger)
# ========== 每日自动签到开关 ==========

# AnyRouter / AgentRouter 是否开启每日 0 点自动签到（持久化到 checkin_settings.json）。
# 通用 new-api 站点的开关不在这里，而是各站点配置里的 auto_checkin，以免新增站点还要改这个字典。
# R04-e：内存字典的唯一持有方是 `backend.checkin.CheckinService.settings`；
# 本模块只保留两个兼容函数（读/写都作用在服务实例字段上）。


def load_checkin_settings():
	"""从 checkin_settings.json 恢复自动签到开关（实现归 backend.repositories.settings）。

	就地更新**当前 app 签到服务**的设置字典（`CheckinService.settings`，经
	`_checkin_service()` 取当前 runtime 的实例 —— R05.1：设置不跨 app 共享）。
	"""
	_settings_repo.load_checkin_settings_into(
		_checkin_service().settings, load_newapi_sites, save_newapi_sites
	)
def save_checkin_settings():
	"""持久化自动签到开关（实现归 backend.repositories.settings）。

	同样经 `_checkin_service()` 取**当前 app** 的设置字典：显式 app 的写入落在自己的
	`checkin_settings.json`，不会把 A 的开关写进默认根或别的 app。
	"""
	_settings_repo.save_checkin_settings_data(_checkin_service().settings)
async def daily_checkin_scheduler():
	"""每日 0 点自动启动三类签到（实现归 backend.checkin，PY-07 迁入）。

	依赖经注入现读 `seconds_until_midnight` / 站点清单 / 三套状态 / 三个 `start_*`，
	既有替换点不变。
	"""
	await checkin_domain.daily_checkin_scheduler()


# ========== AnyRouter（cookie/session 方式）签到与续期 ==========


def load_cookie_accounts() -> list[AccountItem]:
	"""从 saved_config.json 加载 cookie/session 方式账号列表。

	实现已迁到 `backend.repositories.accounts`；路径按 app 绑定，patch 仍生效。
	"""
	return _accounts_repo.load_cookie_accounts()


def _session_expiry_info(session: str) -> dict | None:
	"""解码 gorilla securecookie 算过期时间（实现归 backend.checkin）。

	`datetime` 按本模块名现读（测试用假时钟 patch `bs.datetime`）。
	"""
	return checkin_domain._session_expiry_info(session)
def _session_is_authenticated(session: str) -> bool | None:
	"""从 session cookie 本地判断它是否代表已登录身份。True/False 为确定结论，None 表示判不出来。

	gorilla securecookie 的载荷是 base64(时间戳|gob|HMAC)，gob 里是 gin session 的键值对明文
	（只签名不加密）。2026-08-09 实测两种 cookie 的差别很干净：

	  匿名（未登录时调 /api/oauth/state 得到）：176 字节，只有 oauth_state
	  已登录：496 字节，含 id / username / role / status / group / aff

	所以有 `id` 键即已登录。这样就不必为每个账号多打一次 /api/user/self —— 请求数直接决定
	会不会撞上 ESA 的 IP 限流，27 个账号能从 54 个请求降到 27 个。

	判不出来时返回 None 而不是 False：new-api 换了 session 结构的话，宁可退回打接口核实，
	也不要把好账号误报成"已失效，请重新登录"。

	**实现归 `backend.checkin`（PY-07 迁入）**；本模块保留同名薄包装，既有
	`bs._session_is_authenticated` 引用与测试不变。
	"""
	return checkin_domain._session_is_authenticated(session)


def load_anyrouter_checkin_state():
	"""服务启动时恢复 AnyRouter 签到状态（实现归 backend.checkin）。

	**兼容转发（显式调用者清单）**：入口 `_startup_event_impl`（恢复顺序与原实现一致）。
	"""
	checkin_domain.load_anyrouter_checkin_state()
async def run_anyrouter_checkin(trigger: str = 'manual'):
	"""AnyRouter cookie 账号签到（实现归 backend.checkin）。"""
	return await checkin_domain.run_anyrouter_checkin(trigger)
def start_anyrouter_checkin(trigger: str = 'manual') -> bool:
	"""启动 AnyRouter 签到任务（实现归 backend.checkin；按本模块名现读任务体）"""
	return checkin_domain.start_anyrouter_checkin(trigger)
# ========== 通用 new-api 站点签到调度 ==========
# 每个站点一份独立状态，存在 newapi_checkin_states[site_id]，持久化到站点自己的 state_file。


def newapi_state(site: NewapiSite) -> dict:
	"""取（或初始化）某站点的签到状态（实现归 backend.checkin；容器在服务实例上）"""
	return checkin_domain.newapi_state(site)
def load_newapi_checkin_state(site: NewapiSite):
	"""服务启动时恢复签到状态（实现归 backend.checkin）"""
	checkin_domain.load_newapi_checkin_state(site)
# 站点最近一次余额查询的结论。健康点原先只存组件本地，刷新/切页就丢（BUG#1）；
# 落盘后站点页/账号页一进来就能看到「上次检查时间 + 上次结论」。
# 实现与唯一缓存归 backend.services.health；这里保留同名薄包装与共享别名，
# 既有调用方与测试引用不受影响，两边看到的是同一份 dict。
_newapi_health: dict = health_service._newapi_health


def load_newapi_health() -> dict:
	"""读站点健康记录（内存优先）。结构：{site_id: {time, use_proxy, running, total, results, error}}"""
	return _health_service().load()


def record_site_health(
	site: NewapiSite,
	results: list[dict],
	running: bool = False,
	site_error: str | None = None,
	total: int | None = None,
):
	"""记下某站点最近一次查询的结论（见 health_service）。

	R05.1：经 `_health_service()` 取**当前 app** 的实例 —— 显式 app 的结论落在自己的
	`newapi_health.json`；未激活时退回模块默认实例（既有夹具按名重定向仍生效）。
	"""
	_health_service().record(site, results, running, site_error, total)


async def run_newapi_checkin(site: NewapiSite, trigger: str = 'manual'):
	"""通用站点签到（实现归 backend.checkin）。

	这是本批最长最危险的一条：站点与账号身份在**每个 await 前后**都必须重查，
	同名换身份不得继承旧成功。实现见 backend/checkin.py::run_newapi_checkin。
	"""
	return await checkin_domain.run_newapi_checkin(site, trigger)
def start_newapi_checkin(site: NewapiSite, trigger: str = 'manual') -> bool:
	"""启动某站点的签到任务（实现归 backend.checkin；按本模块名现读任务体）"""
	return checkin_domain.start_newapi_checkin(site, trigger)
def save_renewed_sessions(updates: dict):
	"""把续期得到的新 session 批量写回 saved_config.json（按账号名匹配）。

	实现已迁到 `backend.repositories.settings`；路径按模块级名字传入，patch 仍生效。
	这是 `/api/config` 覆盖写语义下的读改写路径，只改命中账号的 session，不动其它字段。
	写成功后 cookie 账号的凭据变了 → 推进 scope 并定向失效旧 owner（R02.4.6）。
	"""
	_settings_repo.save_renewed_sessions(updates)
	if updates:
		# R11-b：失效必须作用于**当前 app 的服务实例**（显式 app 的 owner 登记在它自己身上；
		# 默认 app 的实例就是模块默认实例，既有直接调用语义不变）。
		svc = _keys_service()
		svc.bump_config_revision('anyrouter:cookie')
		svc.invalidate_scope('anyrouter:cookie')


async def renew_one_cookie(account: AccountItem, waf_cookies: dict) -> dict:
	"""续期单个 cookie 账号的 session（实现归 backend.checkin）。

	显式传入本模块的兼容名（`anyrouter_request` / `anyrouter_block_reason` /
	`_session_expiry_info` / `_session_is_authenticated` / `ANYROUTER_CONFIG` /
	`USER_AGENT`），使既有 monkeypatch 仍拦截真实调用链。
	"""
	return await checkin_domain.renew_one_cookie(
		account, waf_cookies,
		require=anyrouter_request,
		block_reason=anyrouter_block_reason,
		expiry_info=_session_expiry_info,
		is_authenticated=_session_is_authenticated,
		config=ANYROUTER_CONFIG,
		user_agent=USER_AGENT,
	)
# ========== 余额监控（实现归 backend.monitor，PY-06）==========
# 3 条监控路由、监控循环与告警邮件都搬进 `backend.monitor`。这里保留同名兼容名：
# 路由表注册的是下面这些薄转发，既有测试与旧调用方按 `bs.<name>` 引用/替换也照旧生效
# （`backend.monitor` 对 `_spawn` / `query_balance` / `send_alert_email` / `monitor_state` /
# `datetime` 等一律按本模块名现读，不做导入期快照）。
# 状态所有者：`monitor_state` 是**纯内存运行态**（不落盘），与用量、健康两个持久化域
# 不是同一事务 —— 见 backend/monitor.py 的模块说明。


def add_monitor_log(msg: str):
	"""添加监控日志，最多保留 50 条（实现归 backend.monitor）"""
	monitor_domain.add_monitor_log(msg)


def send_alert_email(email_cfg: EmailConfig, subject: str, body: str):
	"""发送告警邮件（同步阻塞，实现归 backend.monitor；测试用替身替换本名字）"""
	monitor_domain.send_alert_email(email_cfg, subject, body)


async def monitor_loop(config: MonitorStartRequest):
	"""监控主循环（实现归 backend.monitor）"""
	return await monitor_domain.monitor_loop(config)


# ── 前端入口 ────────────────────────────────────────────────────────────────
# frontend/ 是 Vite + React 工程，构建产物落在 frontend/dist/。
# 有构建产物就服务它，没有就回退到 templates/index.html（旧的单文件前端），
# 这样没装 Node 的环境 clone 下来依然开箱即用。
# 实现归 `backend.static_site`（PY-07）。**R04-f：两个路径参数来自当前 app runtime**
# （`app.state.static_sources`，组合层在 `app_deps` 里注入的现读取用点），
# 入口薄 handler 只向它取参数 —— 不再直接读本模块的模块级常量。
# 既有 `monkeypatch.setattr(bs, 'FRONTEND_DIST' / 'LEGACY_INDEX', ...)` 仍生效：
# 注入的取用点就是 `lambda: (FRONTEND_DIST, LEGACY_INDEX)`。
FRONTEND_DIST = _cfg.FRONTEND_DIST
LEGACY_INDEX = _cfg.LEGACY_INDEX


def _static_sources() -> tuple[Path, Path]:
	"""当前 app 的静态资源根（runtime 取用点优先，未挂时用本模块常量）。"""
	sources = getattr(getattr(app, 'state', None), 'static_sources', None)
	if sources is None:
		return FRONTEND_DIST, LEGACY_INDEX
	return sources()


def frontend_index() -> Path | None:
	"""当前该用哪个前端入口。构建产物优先，其次旧前端，都没有则 None。

	每次调用都重新判断（不缓存）—— 这样 `pnpm build` 完不必重启服务，
	与旧前端「改完刷新即可」的开发体验保持一致。
	"""
	return static_site_domain.frontend_index(*_static_sources())


async def index():
	"""`GET /`：返回入口文件内容，或「前端资源缺失」提示页（503）。"""
	return await static_site_domain.index_response(*_static_sources())


async def get_config():
	"""读取保存的配置（读取原语归 `backend.repositories.settings`）"""
	return _settings_repo.read_config()


async def save_config(req: dict):
	"""保存配置。

	契约不变：**整份覆盖写**。账号页的 cookie 保存与续期都自行做读改写/合并，
	服务端不改成部分更新协议（见 `backend.repositories.settings` 模块说明）。
	保存成功才推进 cookie scope 并定向失效旧 owner（保存失败不当变更）。
	"""
	result = _settings_repo.write_config(req)
	if result.get('success'):
		# R11-b：失效作用于当前 app 的服务实例（默认 app 即模块默认实例）。
		svc = _keys_service()
		svc.bump_config_revision('anyrouter:cookie')
		svc.invalidate_scope('anyrouter:cookie')
	return result


async def query(req: QueryRequest):
	"""批量查询账号余额（实现归 backend.query，PY-06）。

	`_get_waf_cookies_if_needed` / `query_balance` / `ANYROUTER_CONCURRENCY` 由实现按
	**本模块名现读**，既有 monkeypatch 仍拦截真实调用链。
	"""
	return await query_domain.query(req)


async def checkin(req: QueryRequest):
	"""批量签到（旧桶 cookie 账号；编排归 backend.checkin）。

	`sign_in` 与 `_get_waf_cookies_if_needed` 由实现按**本模块名现读**，既有
	monkeypatch 仍拦截真实调用链。
	"""
	return await checkin_domain.checkin(req)
# ========== Access Token 方式的接口 ==========


async def get_token_accounts():
	"""获取 new_accounts_config.json 中的账号列表（含完整信息，用于管理）。

	出参编排归 `backend.services.accounts`（PY-07 迁入）；读取仍按本模块名现读。
	"""
	return accounts_service.token_accounts_payload(load_token_accounts())


async def save_token_accounts(req: dict):
	"""保存 token 账号列表到 new_accounts_config.json（校验与写盘编排归 backend.services.accounts）。

	**保存成功**才推进 PAT scope 的配置 revision 并定向失效旧 owner（R02.4.6）：
	删除/换身份/改凭据后，旧归属的列表与明文缓存立即作废；保存失败不算变更。
	"""
	result = accounts_service.save_token_accounts(req, path=NEW_ACCOUNTS_FILE, write=_atomic_write_json)
	if result.get('success'):
		# R11-b：失效作用于当前 app 的服务实例（默认 app 即模块默认实例）。
		svc = _keys_service()
		svc.bump_config_revision('anyrouter:pat')
		svc.invalidate_scope('anyrouter:pat')
	return result


async def query_with_token(req: TokenQueryRequest | None = None):
	"""使用 access_token 批量查询账号余额（实现归 backend.query，PY-06）
	如果不传 accounts，则从 new_accounts_config.json 读取
	"""
	return await query_domain.query_with_token(req)


async def checkin_with_token(req: TokenQueryRequest | None = None):
	"""使用 access_token 批量签到（旧桶 PAT 账号；编排归 backend.checkin）。

	依赖（`sign_in_with_token` / `_get_waf_cookies_if_needed` / `load_token_accounts`）
	按本模块名现读，既有替换点不变。
	"""
	return await checkin_domain.checkin_with_token(req)
# ========== Login 方式的接口（agentrouter.org）==========


async def get_login_accounts():
	"""获取 agentrouter_accounts.json 中的账号列表（出参编排归 backend.services.accounts）"""
	return accounts_service.login_accounts_payload(load_login_accounts())


async def save_login_accounts(req: dict):
	"""保存登录方式账号列表（校验与写盘编排归 backend.services.accounts）。

	保存成功才推进 AgentRouter 账密 scope 并定向失效旧 owner（凭据变化 → 换 session_epoch）。
	"""
	result = accounts_service.save_login_accounts(req, path=AGENTROUTER_ACCOUNTS_FILE, write=_atomic_write_json)
	if result.get('success'):
		# R11-b：失效作用于当前 app 的服务实例（默认 app 即模块默认实例）。
		svc = _keys_service()
		svc.bump_config_revision('agentrouter:password')
		svc.invalidate_scope('agentrouter:password')
	return result


async def query_login_accounts():
	"""查询所有 agentrouter.org 账号余额（实现归 backend.query，PY-06）"""
	return await query_domain.query_login_accounts()


async def login_checkin_fast():
	"""一键全签（实现归 backend.checkin）。"""
	return await checkin_domain.login_checkin_fast()
async def login_checkin_start():
	"""启动 Login 账号签到流程（实现归 backend.checkin）"""
	return await checkin_domain.login_checkin_start()
async def login_checkin_stop():
	"""停止正在运行的 Login 账号签到流程（实现归 backend.checkin）"""
	return await checkin_domain.login_checkin_stop()
def _checkin_status_payload() -> dict:
	"""组装 AgentRouter 签到状态返回体（实现归 backend.checkin）"""
	return checkin_domain._checkin_status_payload()
async def login_checkin_status():
	"""获取 Login 账号签到流程的进度状态（实现归 backend.checkin）"""
	return await checkin_domain.login_checkin_status()
def _all_checkin_settings() -> dict:
	"""合成扁平签到设置（实现归 backend.checkin；站点清单按本模块名现读）"""
	return checkin_domain._all_checkin_settings()
async def get_checkin_settings():
	"""获取每日自动签到开关（实现归 backend.checkin）"""
	return await checkin_domain.get_checkin_settings()
async def update_checkin_settings(req: dict):
	"""更新每日自动签到开关与缓慢签到间隔（实现归 backend.checkin）"""
	return await checkin_domain.update_checkin_settings(req)
# ==== AgentRouter 余额查询的出口 IP 轮换（实现归 backend.query，PY-06）====
# 阿里云 WAF 对 agentrouter 的拦截（2026-08-22 实测）：同一出口 IP 连续 ~8 个 /api/user/self
# 触发滑块页；**吃过滑块页的 session cookie 换到任何 IP 依旧被拦，重登换新 cookie 立即恢复**；
# 被拦后快速重试还会升级成丢包（连接超时）。应对：ExitRotator 查询期间轮换 mihomo 出口
# （切到能过 WAF 的节点、结束后恢复原节点 —— 期间经 7890 的其它流量出口会跟着变），每轮每 IP 只查
# WAF_BATCH_SIZE 个账号，被拦的下一轮换 IP 重登再试。
#
# 实现（`ExitRotator` / `_MihomoGroupSwitcher` / `_run_with_rotation` / `_login_balance_one` /
# `_query_login_balances` / `_sign_in_one` / mihomo 控制器读取与出口探测 / 5 条查询路由）已搬到
# `backend.query`。本模块保留两类东西：
#   1. **常量**：`MIHOMO_*` / `WAF_*` 常量（值来自 `backend.query`，与 `backend.config` 同源）。
#      实现在取用时经 `QueryDeps` 按**本模块名现读**，所以
#      `monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)`、`bs.ExitRotator`、`bs._mihomo_call`、
#      `bs._mihomo_controller`、`bs._query_egress_ip`、`bs._probe_exit_passes_waf` 这些既有
#      替换点仍决定真实行为，不做导入期快照（快照 = 测试改了名字、真实依赖没变）。
#   2. **兼容转发名**：旧调用方、既有测试与 `backend.checkin` 的 fast 全签按 `bs.<name>` 引用。
# 状态所有者（R04-e）：出口代数归 `backend.infra.http`；出口探测缓存 `_waf_pass_cache` 与
# 轮换独占锁 `_balances_query_lock` 归 `backend.query.QueryService` 的**实例字段**
# （本模块不再建同名模块级对象，见 §R04.1 的「query 状态 → 当前 app 查询服务」）。
MIHOMO_CONFIG_FILE = query_domain.MIHOMO_CONFIG_FILE
MIHOMO_GROUP = query_domain.MIHOMO_GROUP
MIHOMO_NODE_SKIP = query_domain.MIHOMO_NODE_SKIP
WAF_BATCH_SIZE = query_domain.WAF_BATCH_SIZE
WAF_ROUND_GAP = query_domain.WAF_ROUND_GAP
WAF_DEGRADED_GAP = query_domain.WAF_DEGRADED_GAP
WAF_IP_BUDGET = query_domain.WAF_IP_BUDGET
WAF_COOLDOWN = query_domain.WAF_COOLDOWN
WAF_MAX_ATTEMPTS = query_domain.WAF_MAX_ATTEMPTS
WAF_DEADLINE = query_domain.WAF_DEADLINE
WAF_ABORT_STREAK = query_domain.WAF_ABORT_STREAK
WAF_PASS_CACHE_TTL = query_domain.WAF_PASS_CACHE_TTL
_FATAL_LOGIN_MARKS = query_domain._FATAL_LOGIN_MARKS
# R04-e：出口探测缓存与轮换独占锁的唯一持有方是 `backend.query.QueryService`
# 默认实例；本模块不再建同名模块级对象（也没有别名 —— 测试要复位/断言请走
# `bs._query_service().waf_pass_cache` / `.balances_query_lock`）。
_MihomoGroupSwitcher = query_domain._MihomoGroupSwitcher
ExitRotator = query_domain.ExitRotator


def _mihomo_controller() -> tuple[str, str] | None:
	"""从 mihomo 配置读 (controller 地址, secret)；读不到返回 None（实现归 backend.query）。"""
	return query_domain._mihomo_controller()


def _mihomo_call(method: str, url: str, secret: str, body: dict | None = None):
	"""同步调 mihomo controller；异常返回 None（实现归 backend.query）。"""
	return query_domain._mihomo_call(method, url, secret, body)


async def _query_egress_ip() -> str | None:
	"""当前代理出口的公网 IP（实现归 backend.query）。"""
	return await query_domain._query_egress_ip()


async def _probe_exit_passes_waf() -> bool:
	"""匿名探测当前出口能否过 agentrouter 的 WAF（实现归 backend.query）。"""
	return await query_domain._probe_exit_passes_waf()


async def _login_balance_one(account: LoginAccountItem, force: bool) -> dict:
	"""查单个账号余额；fatal=True 的失败换 IP 重试也没用（实现归 backend.query）。"""
	return await query_domain._login_balance_one(account, force)


async def _run_with_rotation(
	accounts: list, work, initial_force: bool = False, on_result=None, should_stop=None
) -> tuple[list[dict], bool]:
	"""分批 + 轮换出口 IP 地跑 work(account, force)（实现归 backend.query）。

	`backend.checkin` 的 fast 全签按本模块名现读这个函数，因此既有替换点不变。
	"""
	return await query_domain._run_with_rotation(
		accounts, work, initial_force=initial_force, on_result=on_result, should_stop=should_stop,
	)


async def _query_login_balances(accounts: list, live: bool) -> list[dict]:
	"""余额查询的轮换封装（实现归 backend.query）。"""
	return await query_domain._query_login_balances(accounts, live)


async def _sign_in_one(account: LoginAccountItem, force: bool) -> dict:
	"""一键全签轮换调度里的单个账号（实现归 backend.query）。"""
	return await query_domain._sign_in_one(account, force)


async def login_accounts_balances(live: bool = False, names: str = ''):
	"""返回每个 agentrouter（Login）账号的余额（实现归 backend.query，PY-06）。

	复用缓存 session 只打 /api/user/self；`live=true` 强制全部重登；`names=a,b` 只查指定账号
	（按名字精确匹配，逗号分隔）。结果写进今日快照当基线，今日用量从第二次查询起就能算出来。

	因为 WAF 按出口 IP + cookie 拦截（见上面的注释），这里不能全量并发：
	`_query_login_balances` 分批轮换出口 IP，一轮全量约 1~2 分钟。轮换是全局动作，
	同一时刻只允许一轮查询（重复点击会收到「查询进行中」）。
	"""
	return await query_domain.login_accounts_balances(live, names)


# ========== AnyRouter（cookie）签到与续期接口 ==========


async def anyrouter_checkin_start():
	"""启动 AnyRouter cookie 账号签到（实现归 backend.checkin）"""
	return await checkin_domain.anyrouter_checkin_start()
async def anyrouter_checkin_status():
	"""获取 AnyRouter 签到进度状态（实现归 backend.checkin）"""
	return await checkin_domain.anyrouter_checkin_status()
async def anyrouter_cookie_status():
	"""返回每个 cookie 账号 session 的过期时间与剩余天数（实现归 backend.checkin）"""
	return await checkin_domain.anyrouter_cookie_status()
async def anyrouter_renew(req: dict | None = None):
	"""续期 AnyRouter cookie 账号的 session（实现归 backend.checkin）。

	`renew_one_cookie` / `save_renewed_sessions` / `_get_waf_cookies_if_needed` 与
	`load_cookie_accounts` 都按本模块名现读，使既有 monkeypatch 仍拦截真实调用链。
	"""
	return await checkin_domain.anyrouter_renew(req)
# ========== 通用 new-api 站点接口 ==========
# 路径里的 {site_id} 对应 newapi_sites.json 里的 id。加站点不需要新增路由。


def _site_or_error(site_id: str) -> tuple[NewapiSite | None, dict | None]:
	"""取站点配置，找不到时返回统一的错误体"""
	site = get_newapi_site(site_id)
	if site is None:
		return None, {'success': False, 'error': f'站点 {site_id} 不存在'}
	return site, None


async def get_sites():
	"""返回所有通用 new-api 站点配置，供前端渲染切换器与站点管理（编排归 backend.services.accounts）"""
	return accounts_service.sites_payload(load_newapi_sites())


async def save_sites(req: dict):
	"""保存站点清单。前端「站点管理」用它增删改站点，后端无需改代码即可支持新站点。

	删除站点时保留其账号文件与签到状态文件，避免误删后账号丢失（重新添加同 id 即可恢复）。
	校验与写盘编排归 `backend.services.accounts`（PY-07 迁入）；站点仓储与域名规范化
	仍按本模块名现读后传入。保存成功才按站点定向失效旧 owner（域名/额度单位变化生效）。
	"""
	result = accounts_service.save_sites(req, save=save_newapi_sites, normalize=normalize_site_domain)
	if result.get('success'):
		# R11-b：按站点定向失效必须作用于**当前 app 的服务实例**（否则显式 app 的
		# 保存动作会去写默认实例的缓存文件）。
		_keys_service().invalidate_sites(result.get('sites'))
	return result


async def probe_site(req: dict):
	"""探测一个域名是否是 new-api 站点，供前端在添加前确认域名填对了（编排归 backend.services.accounts）。

	读 `GET /api/status`：能返回 `data.version` 就是 new-api，顺带把站点名、签到是否开启、
	Turnstile 状态、quota 换算单位一并回给前端做默认值。此接口不写任何文件。
	"""
	return await accounts_service.probe_site(
		req,
		normalize=normalize_site_domain,
		request=newapi_request,
		user_agent=USER_AGENT,
		defaults=NEWAPI_DEFAULTS,
	)


async def get_site_accounts(site_id: str):
	"""获取某站点的账号列表（站点定位仍走本模块 `_site_or_error`，patch 不变）"""
	site, err = _site_or_error(site_id)
	if err:
		return err
	return accounts_service.site_accounts_payload(load_newapi_accounts(site))


async def post_site_accounts(site_id: str, req: dict):
	"""保存某站点的账号列表（校验与写盘编排归 backend.services.accounts）。

	保存成功才推进该站点的配置 revision 并定向失效旧 owner（换身份/改凭据立即生效）。
	"""
	site, err = _site_or_error(site_id)
	if err:
		return err
	result = accounts_service.save_site_accounts(req, save=lambda accounts: save_newapi_accounts(site, accounts))
	if result.get('success'):
		# R11-b：失效作用于当前 app 的服务实例（默认 app 即模块默认实例）。
		svc = _keys_service()
		svc.bump_config_revision(f'newapi:{site.id}')
		svc.invalidate_scope(f'newapi:{site.id}')
	return result


async def query_site(site_id: str):
	"""批量查询某站点账号余额（实现归 backend.query，PY-06）。

	禁用站点/账号的过滤口径与健康记录的四个写入时点（开始 running=True、逐账号增量、
	结束 running=False、错误体前 site_error）都与迁移前逐字一致。
	"""
	return await query_domain.query_site(site_id)


async def site_checkin_start(site_id: str):
	"""启动某站点的账号签到（实现归 backend.checkin）"""
	return await checkin_domain.site_checkin_start(site_id)
async def site_turnstile(site_id: str):
	"""返回某站点当前的 Turnstile 状态（实现归 backend.checkin）"""
	return await checkin_domain.site_turnstile(site_id)
async def sites_health():
	"""所有站点最近一次余额查询的结论（时间 / 出口 / 逐账号结果）（实现归 backend.query）。

	健康点的颜色推导在前端 site-health.ts，这里只给事实。前端据此种子出
	「上次检查时间 + 上次结论」，刷新页面不再回到灰点（BUG#1）。
	事实来源是 `backend.services.health` 的唯一缓存，本模块只保留兼容别名。
	"""
	return await query_domain.sites_health()


async def site_checkin_status(site_id: str):
	"""获取某站点的签到进度状态（实现归 backend.checkin）"""
	return await checkin_domain.site_checkin_status(site_id)
async def site_checkin_confirm(site_id: str, req: SiteCheckinSyncRequest):
	"""逐个接收浏览器已收到的明确成功（实现归 backend.checkin）"""
	return await checkin_domain.site_checkin_confirm(site_id, req)
async def site_cookie_checkin(site_id: str, req: SiteCookieCheckinRequest):
	"""用服务器保存的 Cookie + 一次性 Turnstile 结果提交签到（实现归 backend.checkin）"""
	return await checkin_domain.site_cookie_checkin(site_id, req)
async def site_checkin_sync(site_id: str, req: SiteCheckinSyncRequest | None = None):
	"""浏览器签完后从站点核对真实签到状态（实现归 backend.checkin）"""
	return await checkin_domain.site_checkin_sync(site_id, req)
async def site_checkin_info_all(site_id: str):
	"""读取某站点各账号的签到状态与奖励区间（实现归 backend.checkin）"""
	return await checkin_domain.site_checkin_info_all(site_id)
# ========== 密钥管理（new-api 的「令牌」/api/token/） ==========
# 实现已迁到 `backend.services.keys`（PY-04）。R04-d 起**状态与依赖都在服务实例上**：
#   · 模块级名字只是默认实例字段的兼容别名（同一对象，永不重绑）；
#   · 三条路由直接调 `app.state.keys_service` 的实例方法，不再有 `_SERVICE_*` 槽位、
#     不再有 `_sync_key_deps()` 的每次调用重装、也没有 `_install_entry_hooks` 的
#     生产函数覆盖（计划 §R04.2 禁止的形态）。
#
# 四类账号（anyrouter token / anyrouter cookie / agentrouter login / 通用站点）跑的都是
# new-api，密钥接口完全同名，差别只在三处，全部收敛进 `KeyCtx` 那一层：
#   1. 怎么认证：Bearer access_token（token/site）还是 session cookie（cookie/login）
#   2. 列表形态：旧版 `data` 直接是数组（anyrouter v0.0.0），新版是 {page,total,items}
#   3. key 是否脱敏：新版列表只给 `U8rl**********sRVH`，要再打一次才拿得到全量

# 列表缓存：**权威对象是 `keys_service._default.keys_cache.items`（永不重绑）**，
# 下面这个名字只是同一个 dict 的兼容别名（R04-b 起状态在服务实例上）。
_keys_list_cache: dict = keys_service.keys_cache.items
# 明文 key 缓存：同样只是服务实例字段的别名（同一对象，非拷贝）。
_key_value_cache: dict = keys_service.key_value_cache
# 缓存文件路径：按模块级名字现读（既有 `monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', ...)` 生效）。
KEYS_CACHE_FILE = _cfg.KEYS_CACHE_FILE

# 取全量 key 的跨账号协调参数（实现已迁到服务；保留名字供测试引用）
KEYS_REVEAL_CONCURRENCY = keys_service.KEYS_REVEAL_CONCURRENCY
KEYS_REVEAL_MAX_SWITCHES = keys_service.KEYS_REVEAL_MAX_SWITCHES
KEYS_REVEAL_LIMIT_WINDOW = keys_service.KEYS_REVEAL_LIMIT_WINDOW
_keys_reveal_until: dict[str, float] = keys_service._keys_reveal_until
_keys_reveal_lock = keys_service._keys_reveal_lock

# agentrouter 会话：唯一持有方是服务实例（`_agentrouter_key_sessions` 永不重绑）。
_agentrouter_key_sessions: dict[str, dict] = keys_service._agentrouter_key_sessions
AGENTROUTER_SESSION_TTL = keys_service.AGENTROUTER_SESSION_TTL
AGENTROUTER_SESSION_FILE = _cfg.AGENTROUTER_SESSIONS_FILE
_agentrouter_login_lock = keys_service._agentrouter_login_lock

# 兼容类型与纯函数：既有测试直接构造 `bs.KeyCtx` 并调这些名字（保留有调用者的四个）。
KeyCtx = keys_service.KeyCtx
_parse_token_items = keys_service._parse_token_items
_token_row = keys_service._token_row
list_account_keys = keys_service.list_account_keys


# 密钥接口的分页常量（实现归 `backend.services.keys`；既有测试按名引用）。
TOKEN_PAGE_SIZE = keys_service.TOKEN_PAGE_SIZE


def _keys_service() -> keys_service.KeysService:
	"""当前 app 的密钥服务实例（唯一权威状态持有方）。

	R05.1：优先取**显式 app** 自己 runtime 的实例（缓存路径指向该 app 的数据根）；
	默认入口 app（路径 provider 就指向模块级兼容名字）与未激活时都退回
	`app.state.keys_service` / 模块默认实例，既有夹具的 `reset_cache()` 与按名
	替换因此精确作用在唯一那份缓存上。路由与 `_agentrouter_session` 都经这里取实例，
	不再有模块级 `_deps` 重装或函数覆盖。
	"""
	service = runtime_mod.current_service('keys')
	if service is not None:
		return service
	service = getattr(getattr(app, 'state', None), 'keys_service', None)
	if service is None:
		return keys_service._default
	return service


def _usage_service() -> usage_service.UsageService:
	"""当前 app 的用量服务实例（内存缓存 + 绑定路径的唯一权威持有方，R04-b）。

	R05.1：优先取**显式 app** 自己 runtime 的实例（缓存/落盘指向该 app 的数据根）；
	默认入口 app（路径 provider 就指向模块级兼容名字）与未激活时都用模块默认实例，
	既有夹具的 `reset_cache()` / 按名重定向因此精确作用在唯一那份缓存上。
	"""
	return runtime_mod.current_service('usage') or usage_service._default


def _health_service() -> health_service.HealthService:
	"""当前 app 的健康记录服务实例（R04-b；语义与回退规则同 `_usage_service`）。"""
	return runtime_mod.current_service('health') or health_service._default


def _observations():
	"""当前 app 的确认提交点（R06.1）。

	未激活 runtime（导入期、纯单测、兼容转发）时返回模块默认提交点，使既有直接调用
	（`bs.login_accounts_balances()` / `bs.query_site()` 等）也走同一条确认路径。
	"""
	current = runtime_mod.current_observations()
	if current is not None:
		return current
	return _default_observations


_default_observations = observations_service.ObservationCommitter(app_id='default', lifecycle_id='process')


def _configure_observations(committer, usage=None) -> None:
	"""给确认提交点注入同步合并回调（组合层装配阶段调用，不新增 HTTP 接口）。

	`usage_record` 取用时按模块名现读 `record_account_usage`（既有 monkeypatch 仍生效）；
	`flush` 经 `_usage_service()` 现取当前 app 的实例。
	"""
	if usage is not None:
		committer.configure(usage_record=usage.record, flush=usage.flush)
		return
	committer.configure(
		usage_record=lambda provider, name, used, quota, tier=None: record_account_usage(
			provider, name, used, quota, tier
		),
		flush=lambda: usage_service._default.flush(),
		# 日期感知（R14）：默认 app 的 `usage_record` 是 lambda，无法按绑定方法识别实例，
		# 必须显式给出服务实例，迟到观测才会按 `Observation.date` 落桶而不是提交当天。
		usage_service=usage_service._default,
	)


def _query_service() -> query_domain.QueryService:
	"""当前 app 的查询服务实例（出口探测缓存 + 轮换独占锁的唯一权威持有方，R04-e）。

	R05.1：优先取**当前激活 runtime** 上该 app 自己的实例；未激活（导入期、兼容转发）
	退回模块默认实例。取用点本身也走 `service_of`（同一份判定），不另建一套回退。
	"""
	return query_domain.service_of()


def _monitor_service() -> monitor_domain.MonitorService:
	"""当前 app 的监控服务实例（监控运行态的唯一权威持有方，R04-e）。"""
	return monitor_domain.service_of()


def _checkin_service() -> checkin_domain.CheckinService:
	"""当前 app 的签到服务实例（三套状态机 + 签到设置的唯一权威持有方，R04-e）。"""
	return checkin_domain.service_of()


# ── 各域依赖的组装（R04-e）───────────────────────────────────────────────────
# 每个字段都是 `lambda: <本模块名字>`：取用时现读，不做导入期快照。这样既有测试对
# 入口名字的 monkeypatch（`bs.query_balance` / `bs.ExitRotator` / `bs.WAF_ROUND_GAP` /
# `bs._spawn` / `bs.datetime` / `bs.CONFIG_FILE` …）仍然决定真实行为，
# 同时下层模块不再持有入口模块对象、也不再按名回读入口（R04.2 的固定依赖方向）。


def _build_query_deps() -> query_domain.QueryDeps:
	"""查询域依赖集合（`backend.query.QueryDeps` 的字段与本模块名字一一对应）。"""
	return query_domain.QueryDeps(
		MIHOMO_CONFIG_FILE=lambda: MIHOMO_CONFIG_FILE,
		MIHOMO_GROUP=lambda: MIHOMO_GROUP,
		MIHOMO_NODE_SKIP=lambda: MIHOMO_NODE_SKIP,
		WAF_PASS_CACHE_TTL=lambda: WAF_PASS_CACHE_TTL,
		_mihomo_controller=lambda: _mihomo_controller,
		_mihomo_call=lambda: _mihomo_call,
		_query_egress_ip=lambda: _query_egress_ip,
		_probe_exit_passes_waf=lambda: _probe_exit_passes_waf,
		_LOCAL_PROXY=lambda: _LOCAL_PROXY,
		_AGENTROUTER_PROXY=lambda: _AGENTROUTER_PROXY,
		AGENTROUTER_ORG_CONFIG=lambda: AGENTROUTER_ORG_CONFIG,
		USER_AGENT=lambda: USER_AGENT,
		agentrouter_block_reason=lambda: agentrouter_block_reason,
		_agentrouter_session=lambda: _agentrouter_session,
		agentrouter_real_balance=lambda: agentrouter_real_balance,
		_agentrouter_key_sessions=lambda: _agentrouter_key_sessions,
		_FATAL_LOGIN_MARKS=lambda: _FATAL_LOGIN_MARKS,
		sign_in_login=lambda: sign_in_login,
		ExitRotator=lambda: ExitRotator,
		WAF_BATCH_SIZE=lambda: WAF_BATCH_SIZE,
		WAF_IP_BUDGET=lambda: WAF_IP_BUDGET,
		WAF_ROUND_GAP=lambda: WAF_ROUND_GAP,
		WAF_DEGRADED_GAP=lambda: WAF_DEGRADED_GAP,
		WAF_COOLDOWN=lambda: WAF_COOLDOWN,
		WAF_MAX_ATTEMPTS=lambda: WAF_MAX_ATTEMPTS,
		WAF_ABORT_STREAK=lambda: WAF_ABORT_STREAK,
		WAF_DEADLINE=lambda: WAF_DEADLINE,
		_login_balance_one=lambda: _login_balance_one,
		_run_with_rotation=lambda: _run_with_rotation,
		_query_login_balances=lambda: _query_login_balances,
		_get_waf_cookies_if_needed=lambda: _get_waf_cookies_if_needed,
		query_balance=lambda: query_balance,
		query_balance_with_token=lambda: query_balance_with_token,
		query_balance_login=lambda: query_balance_login,
		query_balance_newapi=lambda: query_balance_newapi,
		load_token_accounts=lambda: load_token_accounts,
		load_login_accounts=lambda: load_login_accounts,
		load_newapi_accounts=lambda: load_newapi_accounts,
		ANYROUTER_CONCURRENCY=lambda: ANYROUTER_CONCURRENCY,
		NEWAPI_CONCURRENCY=lambda: NEWAPI_CONCURRENCY,
		record_account_usage=lambda: record_account_usage,
		flush_usage=lambda: _usage_service().flush,
		_site_or_error=lambda: _site_or_error,
		record_site_health=lambda: record_site_health,
		load_newapi_health=lambda: load_newapi_health,
		_validate_newapi_accounts=lambda: _validate_newapi_accounts,
		# R06.1：确认提交点（受锁保护的合并 + 认领标记防重复记账）
		committer=lambda: _observations(),
	)


def _build_monitor_deps() -> monitor_domain.MonitorDeps:
	"""监控域依赖集合（`backend.monitor.MonitorDeps` 的字段与本模块名字一一对应）。"""
	return monitor_domain.MonitorDeps(
		datetime=lambda: datetime,
		add_monitor_log=lambda: add_monitor_log,
		_spawn=lambda: _spawn,
		monitor_loop=lambda: monitor_loop,
		_get_waf_cookies_if_needed=lambda: _get_waf_cookies_if_needed,
		query_balance=lambda: query_balance,
		send_alert_email=lambda: send_alert_email,
		ANYROUTER_CONCURRENCY=lambda: ANYROUTER_CONCURRENCY,
	)


def _build_usage_deps() -> usage_domain.UsageDeps:
	"""用量域依赖集合（`backend.usage_schedule.UsageDeps` 的字段与本模块名字一一对应）。"""
	return usage_domain.UsageDeps(
		datetime=lambda: datetime,
		CONFIG_FILE=lambda: CONFIG_FILE,
		load_usage_data=lambda: load_usage_data,
		save_usage_data=lambda: save_usage_data,
		usage_key=lambda: usage_key,
		_merge_usage_entry=lambda: _merge_usage_entry,
		load_newapi_sites=lambda: load_newapi_sites,
		load_newapi_accounts=lambda: load_newapi_accounts,
		active_newapi_accounts=lambda: active_newapi_accounts,
		load_token_accounts=lambda: load_token_accounts,
		load_cookie_accounts=lambda: load_cookie_accounts,
		load_login_accounts=lambda: load_login_accounts,
		disabled_usage_keys=lambda: disabled_usage_keys,
		_usage_providers_by_name=lambda: _usage_providers_by_name,
		migrate_usage_keys=lambda: migrate_usage_keys,
		_get_waf_cookies_if_needed=lambda: _get_waf_cookies_if_needed,
		query_balance=lambda: query_balance,
		query_balance_with_token=lambda: query_balance_with_token,
		query_balance_newapi=lambda: query_balance_newapi,
		record_site_health=lambda: record_site_health,
		_spawn=lambda: _spawn,
		take_daily_snapshot=lambda: take_daily_snapshot,
		daily_snapshot_scheduler=lambda: daily_snapshot_scheduler,
		seconds_until_midnight=lambda: seconds_until_midnight,
		ANYROUTER_CONCURRENCY=lambda: ANYROUTER_CONCURRENCY,
		NEWAPI_CONCURRENCY=lambda: NEWAPI_CONCURRENCY,
		# R06.1：确认提交点（受锁保护的合并 + 认领标记防重复记账）
		committer=lambda: _observations(),
		record_account_usage=lambda: record_account_usage,
		flush_usage=lambda: _usage_service().flush,
	)


def _build_checkin_deps() -> checkin_domain.CheckinDeps:
	"""签到域依赖集合（`backend.checkin.CheckinDeps` 的字段与本模块名字一一对应）。"""
	return checkin_domain.CheckinDeps(
		CHECKIN_STATE_FILE=lambda: CHECKIN_STATE_FILE,
		ANYROUTER_CHECKIN_STATE_FILE=lambda: ANYROUTER_CHECKIN_STATE_FILE,
		DATA_DIR=lambda: DATA_DIR,
		NewapiSite=lambda: NewapiSite,
		datetime=lambda: datetime,
		_spawn=lambda: _spawn,
		checkin_gap_seconds=lambda: checkin_gap_seconds,
		load_login_accounts=lambda: load_login_accounts,
		load_cookie_accounts=lambda: load_cookie_accounts,
		load_token_accounts=lambda: load_token_accounts,
		load_newapi_sites=lambda: load_newapi_sites,
		load_newapi_accounts=lambda: load_newapi_accounts,
		active_newapi_accounts=lambda: active_newapi_accounts,
		_site_or_error=lambda: _site_or_error,
		_validate_newapi_accounts=lambda: _validate_newapi_accounts,
		save_newapi_sites=lambda: save_newapi_sites,
		load_newapi_checkin_state=lambda: load_newapi_checkin_state,
		save_checkin_settings=lambda: save_checkin_settings,
		_get_waf_cookies_if_needed=lambda: _get_waf_cookies_if_needed,
		sign_in=lambda: sign_in,
		sign_in_with_token=lambda: sign_in_with_token,
		sign_in_login=lambda: sign_in_login,
		sign_in_newapi=lambda: sign_in_newapi,
		newapi_turnstile_status=lambda: newapi_turnstile_status,
		newapi_checkin_info=lambda: newapi_checkin_info,
		query_balance_newapi=lambda: query_balance_newapi,
		newapi_request=lambda: newapi_request,
		record_account_usage=lambda: record_account_usage,
		flush_usage=lambda: _usage_service().flush,
		_run_with_rotation=lambda: _run_with_rotation,
		_sign_in_one=lambda: _sign_in_one,
		_balances_query_lock=lambda: _query_service().balances_query_lock,
		seconds_until_midnight=lambda: seconds_until_midnight,
		# R06.1：确认提交点（受锁保护的合并 + 认领标记防重复记账）
		committer=lambda: _observations(),
		run_login_checkin=lambda: run_login_checkin,
		run_anyrouter_checkin=lambda: run_anyrouter_checkin,
		run_newapi_checkin=lambda: run_newapi_checkin,
		start_login_checkin=lambda: start_login_checkin,
		start_anyrouter_checkin=lambda: start_anyrouter_checkin,
		start_newapi_checkin=lambda: start_newapi_checkin,
		renew_one_cookie=lambda: renew_one_cookie,
		save_renewed_sessions=lambda: save_renewed_sessions,
		_session_expiry_info=lambda: _session_expiry_info,
		_session_is_authenticated=lambda: _session_is_authenticated,
		ANYROUTER_CONCURRENCY=lambda: ANYROUTER_CONCURRENCY,
		NEWAPI_CONCURRENCY=lambda: NEWAPI_CONCURRENCY,
		CHECKIN_MIN_DELAY=lambda: CHECKIN_MIN_DELAY,
		CHECKIN_MAX_DELAY=lambda: CHECKIN_MAX_DELAY,
	)


def load_keys_list_cache():
	"""启动时恢复密钥列表缓存（与其它数据文件一样，读写都容错）。

	**就地**写入缓存对象，不重新赋值 —— 这是 PY-04 的核心修复（见 `backend.services.keys`
	模块文档「缓存身份的修复」与 `docs/reports/PY-04-2026-09-24/ownership.md`）。
	"""
	_keys_service().load_keys_list_cache()


def load_agentrouter_sessions():
	"""启动时恢复缓存的 agentrouter session，避免重启后的第一次查询打满登录限流。

	路径按**当前 app 的 `PathBinder`** 现取：显式 app 读它自己根下的
	`agentrouter_sessions.json`（R11-b：不再读模块级默认根）；默认 app 的 binder provider
	仍指向模块级兼容名字，使既有 `monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', ...)`
	继续拦截真实读写。
	"""
	_keys_service().load_agentrouter_sessions(_paths().agentrouter_sessions_file)


def save_agentrouter_sessions():
	"""保存 agentrouter session 缓存到模块级路径（patch 仍生效）。

	**直接**用本模块的 `_atomic_write_json` 写模块级路径，不转手服务 —— 否则服务的
	`save_sessions` 回调又指回本函数，构成无限递归。落盘用服务定义的 v2 envelope
	（`{version, entries}`，条目带 `login_binding` 与 `session_epoch`，R02.3/R02.6）。
	"""
	try:
		_atomic_write_json(AGENTROUTER_SESSION_FILE, keys_service.session_cache_payload(_keys_service()), indent=2)
	except Exception as e:
		print(f'[AGENTROUTER] 保存 session 缓存失败: {e}')


async def _agentrouter_session(account: LoginAccountItem, force: bool = False) -> tuple[dict, str]:
	"""登录 agentrouter 换 session cookie，带缓存（实现与缓存所有者见 backend.services.keys）。

	账密账号只带 username/password；域名与登录路径由 `locations_repo` 按站点配置补出。
	服务实例经 `_keys_service()` 现取（R04-d：状态归当前 app 的服务实例）。
	"""
	endpoint = locations_repo.prepare_agentrouter_account(account, None)
	return await keys_service._agentrouter_session(endpoint, force, service=_keys_service())


async def resolve_key_ctx(ref: str) -> tuple[KeyCtx | None, str | None]:
	"""把前端的账号引用（token:3 / cookie:0 / login:2 / site:tabitoken:0）解析成 KeyCtx。

	网络无关定位在 `backend.repositories.ref.locate()`（PY-02），联网上下文准备与
	请求闭包在 `backend.services.keys.resolve_key_ctx`（PY-04）。R04-d 起依赖与状态
	都在**当前 app 的服务实例**上：不再有 `_sync_key_deps()` 重装，也没有
	`_install_entry_hooks` 的函数覆盖。
	"""
	return await keys_service.resolve_key_ctx(ref, _keys_service())


def _key_session_io(service=None) -> keys_service.AgentrouterSessionIO:
	"""agentrouter 登录所需的联网动作：Session / 租约 / 落盘。

	`save_sessions` 现读本模块的 `save_agentrouter_sessions`，这样测试替换
	`bs.AGENTROUTER_SESSION_FILE` 依然生效（落盘写到补丁后的路径）。
	Session 取用经 `_get_cffi_session`（既有替换点）；提交经共享资源租约（§R06.3）。

	**只用于默认实例**：`session_scope` 在构造时快照（默认 app 的兼容语义）。
	显式 app 走 `_app_session_io`（scope 每轮现读，R11-b）。
	"""
	svc = service if service is not None else _keys_service()
	return keys_service.AgentrouterSessionIO(
		get_session=lambda key, proxies=None: _get_cffi_session(key, proxies),
		run_in_pool=lambda fn: keys_service.lease_infra.run(svc.current_lease(), 'keys:agentrouter-login', fn),
		save_sessions=save_agentrouter_sessions,
		# R06.3：Session 缓存键带租约上下文（防残留 cookie 串 app/账号）。
		session_scope=svc.current_lease().session_scope,
	)


class _AppAgentrouterSessionIO(keys_service.AgentrouterSessionIO):
	"""显式 app 的 AgentRouter 会话 IO：`session_scope` 每次现读**当前轮**租约。

	`AgentrouterSessionIO.__slots__` 里的 `session_scope` 是构造期快照；显式 app 在
	`create_app` 组装时还没有本轮租约，若快照就会把进程默认租约/上一轮 scope 带进来
	（R11-b §3 禁止）。子类用 property 覆盖基类槽位，取用时现算。
	"""

	__slots__ = ('_service',)

	def __init__(self, service):
		self._service = service

	@property
	def session_scope(self) -> str:
		return self._service.current_lease().session_scope


def _app_session_io(service, binder) -> keys_service.AgentrouterSessionIO:
	"""显式 app 的登录 IO：Session/租约现读本 app，落盘写**本 app** 的会话文件。"""
	io = _AppAgentrouterSessionIO(service)
	io.get_session = lambda key, proxies=None: _get_cffi_session(key, proxies)
	io.run_in_pool = lambda fn: keys_service.lease_infra.run(service.current_lease(), 'keys:agentrouter-login', fn)
	io.save_sessions = lambda: _save_app_agentrouter_sessions(binder, service)
	return io


def _save_app_agentrouter_sessions(binder, service) -> None:
	"""把显式 app 的会话缓存写进**它自己**的 `agentrouter_sessions.json`（不读模块级路径）。"""
	try:
		_atomic_write_json(binder.agentrouter_sessions_file, keys_service.session_cache_payload(service), indent=2)
	except Exception as e:
		print(f'[AGENTROUTER] 保存 session 缓存失败: {e}')


def _build_app_key_deps(runtime) -> keys_service.KeyDeps:
	"""按**显式 app 的 runtime** 构造密钥依赖集合（R11-b / F02）。

	与 `_build_key_deps` 的差别只在四处归属，其余（传输/WAF/mihomo/登录实现）仍按
	模块级兼容名现读，使既有 monkeypatch 替换点继续拦截真实调用链：

	· 缓存路径、会话落盘 → 该 app 的 `PathBinder`；
	· 四类账号桶与站点查找 → 该 app 的 `AccountsRepository` / `SitesRepository`
	  （`load_site_accounts` 经仓储显式传该 app 的数据根）；
	· `agentrouter_session_io.session_scope` / `run_in_pool` → 每次现读当前轮租约
	  （不传 `lease`，`KeyDeps.current_lease()` 因此取本轮绑定，而不是构造期快照）；
	· `run` / `submit` → 经**服务实例**的 `current_lease()`：请求/启动期取当前轮绑定，
	  退出后服务保留的是已关闭的本轮句柄，提交被拒 —— 不静默落回进程默认租约（§R11-b §3）。
	"""
	binder = runtime.paths
	accounts = runtime.accounts
	sites = runtime.sites
	svc = runtime.keys
	return keys_service.KeyDeps(
		keys_cache_path=lambda: binder.keys_cache_file,
		load_token_accounts=lambda: accounts.load_token_accounts(),
		load_cookie_accounts=lambda: accounts.load_cookie_accounts(),
		load_login_accounts=lambda: accounts.load_login_accounts(),
		get_newapi_site=lambda site_id: sites.get_site(site_id),
		load_site_accounts=lambda site: sites.load_accounts(site),
		waf_cookies_if_needed=lambda: _get_waf_cookies_if_needed(),
		anyrouter_request=lambda method, url, headers, cookies=None, json_body=None: anyrouter_request(
			method, url, headers, cookies=cookies, json_body=json_body
		),
		anyrouter_block_reason=lambda resp: anyrouter_block_reason(resp),
		newapi_request=lambda site, method, path, headers, json_body=None: newapi_request(
			site, method, path, headers, json_body=json_body
		),
		proxied_newapi_request=lambda site, method, path, headers, json_body=None: _proxied_newapi_request(
			site, method, path, headers, json_body=json_body
		),
		newapi_headers=lambda site, account: _newapi_headers(site, account),
		# 共享资源租约：**不传实例**（不捕获构造期/上一轮 lease）；提交经服务现读本轮。
		run=lambda operation_id, fn, *args: keys_service.lease_infra.run(
			svc.current_lease(), operation_id, fn, *args
		),
		submit=lambda operation_id, fn, *args: keys_service.lease_infra.submit(
			svc.current_lease(), operation_id, fn, *args
		),
		mihomo_controller=lambda: _mihomo_controller(),
		mihomo_call=lambda method, url, secret, body=None: _mihomo_call(method, url, secret, body),
		query_egress_ip=lambda: _query_egress_ip(),
		select_node=lambda node: query_domain._mihomo_select_via_module(node),
		mihomo_node_skip=MIHOMO_NODE_SKIP,
		mihomo_group=MIHOMO_GROUP,
		in_rotation=lambda: _query_service().balances_query_lock.locked(),
		agentrouter_session_io=_app_session_io(svc, binder),
		login_session=lambda account: _agentrouter_session(account),
	)


def _build_key_deps(service=None) -> keys_service.KeyDeps:
	"""按**当前 app 的服务实例**构造依赖集合（不安装到模块全局，不重装）。

	每个字段都是**可调用对象**（取用时现读模块级名字）：测试对 `bs.load_token_accounts`、
	`bs._get_waf_cookies_if_needed`、`bs.anyrouter_request`、`bs._get_cffi_session`、
	`bs.KEYS_CACHE_FILE` 等替换点因此仍然拦住真实调用链。
	"""
	svc = service if service is not None else _keys_service()
	return keys_service.KeyDeps(
		keys_cache_path=lambda: KEYS_CACHE_FILE,
		load_token_accounts=lambda: load_token_accounts(),
		load_cookie_accounts=lambda: load_cookie_accounts(),
		load_login_accounts=lambda: load_login_accounts(),
		get_newapi_site=lambda site_id: get_newapi_site(site_id),
		load_site_accounts=lambda site: load_newapi_accounts(site),
		waf_cookies_if_needed=lambda: _get_waf_cookies_if_needed(),
		anyrouter_request=lambda method, url, headers, cookies=None, json_body=None: anyrouter_request(
			method, url, headers, cookies=cookies, json_body=json_body
		),
		anyrouter_block_reason=lambda resp: anyrouter_block_reason(resp),
		newapi_request=lambda site, method, path, headers, json_body=None: newapi_request(
			site, method, path, headers, json_body=json_body
		),
		proxied_newapi_request=lambda site, method, path, headers, json_body=None: _proxied_newapi_request(
			site, method, path, headers, json_body=json_body
		),
		newapi_headers=lambda site, account: _newapi_headers(site, account),
		# 共享资源租约（R04-c）：不传实例快照 —— `KeyDeps.current_lease()` 每次现读
		# 服务/进程当前租约，池关停重建后不会继续用旧租约（U-5）。
		mihomo_controller=lambda: _mihomo_controller(),
		mihomo_call=lambda method, url, secret, body=None: _mihomo_call(method, url, secret, body),
		query_egress_ip=lambda: _query_egress_ip(),
		# 出口切换收敛到 **backend.query 的唯一实现**（R04-a §3.3 item 4）：
		# 迁移前入口与 query 各有一份等价实现，`_sync_key_deps` 指入口那份而
		# `ExitRotator` 用 query 那份，patch `bs._mihomo_call` 只能拦住其中一条链。
		select_node=lambda node: query_domain._mihomo_select_via_module(node),
		mihomo_node_skip=MIHOMO_NODE_SKIP,
		mihomo_group=MIHOMO_GROUP,
		in_rotation=lambda: _query_service().balances_query_lock.locked(),
		agentrouter_session_io=_key_session_io(svc),
		# agentrouter 登录实现：按本模块名字现读，既有测试替换 `bs._agentrouter_session`
		# 仍拦得住真实调用链（服务的 login 分支走这个取用点）。
		login_session=lambda account: _agentrouter_session(account),
	)


async def keys_list(req: dict):
	"""`POST /api/keys/list`：列出若干账号的密钥（实现见 backend.services.keys.keys_list）。"""
	return await _keys_service().keys_list(req)


async def keys_create(req: dict):
	"""`POST /api/keys/create`：给某个账号新建一个密钥（实现见 backend.services.keys.keys_create）。

	输入形状与基线一致：`{'ref', 'name', 'unlimited_quota', 'remain_quota', 'expired_time', 'group'}`，
	`remain_quota` 前端传美元、上游要原始额度。
	"""
	return await _keys_service().keys_create(req)


async def keys_delete(req: dict):
	"""`POST /api/keys/delete`：删除某个账号下的一个密钥（实现见 backend.services.keys.keys_delete）。"""
	return await _keys_service().keys_delete(req)


async def monitor_start(req: MonitorStartRequest):
	"""启动余额监控（实现归 backend.monitor）。

	`monitor_state` / `_spawn` / `monitor_loop` 由实现按本模块名现读，既有替换点不变。
	"""
	return await monitor_domain.monitor_start(req)


async def monitor_stop():
	"""停止余额监控（实现归 backend.monitor）。

	停止只置运行标记并取消调度协程；**不撤销也不等待**已在途的同步 SMTP 发送
	（见 backend/monitor.py 的「停止与在途发送的显式规则」）。
	"""
	return await monitor_domain.monitor_stop()


async def monitor_status():
	"""获取监控状态（实现归 backend.monitor；契约例外：不带 success 外层）"""
	return await monitor_domain.monitor_status()


# ========== 每日用量统计 ==========

# 用量数据内存缓存。record_account_usage 每记一个账号都读写一次文件，
# 29 个账号就是 29 次全量 IO 且随历史变肥；缓存后进程内合并，落盘走写穿。
# 按路径做 key 是为了测试里 monkeypatch USAGE_FILE 指到 tmp_path 时能正确失效。
# 用量记账已抽出到 backend.services.usage；这里保留同名薄包装。
# 内存缓存由 usage 模块持有，避免两边各持一份（阶段3 已踩过这个坑）。
def load_usage_data() -> dict:
	"""读取用量历史数据（带内存缓存；本服务是单进程独占该文件，无外部写入方）"""
	return _usage_service().load()


def save_usage_data(data: dict):
	"""保存用量历史数据（原子写 + 同步内存缓存）"""
	_usage_service().save(data)


def usage_key(provider: str, name: str) -> str:
	"""今日用量快照的 key：`站点:账号名`。"""
	return usage_service.usage_key(provider, name)


def _merge_usage_entry(day: dict, key: str, used: float, quota: float, tier: Literal['public', 'paid'] | None = None):
	"""把一个账号的余额并入某天的快照条目（used0 语义见 backend.services.usage）。"""
	usage_service.merge_entry(day, key, used, quota, tier)


def record_account_usage(
	provider: str,
	name: str,
	used: float,
	quota: float,
	tier: Literal['public', 'paid'] | None = None,
):
	"""把单个账号的余额写入今日用量快照（Login / 站点账号在签到时增量记录）

	只改内存并标脏；`flush()` 才是落盘点。既有批量写语义保持不变（100 个账号 1 次写）。
	R05.1：经 `_usage_service()` 取**当前 app** 的实例 —— 显式 app 的记账落在自己的
	`daily_usage.json`；未激活时退回模块默认实例（既有夹具按名重定向仍生效）。
	"""
	_usage_service().record(provider, name, used, quota, tier)


def active_newapi_accounts(site: NewapiSite) -> list[NewapiAccountItem]:
	"""参与查询/签到/统计的账号：站点禁用则整站为空，否则剔除逐账号禁用的。

	所有「完全跳过禁用对象」的入口都走这里，口径只此一处，不会有的地方跳、有的不跳。
	**实现归 `backend.repositories.sites`（PY-07 迁入）**；这里按本模块名现读
	`load_newapi_accounts` 传入，既有 patch 仍决定真实读取路径。
	"""
	return sites_repo.active_accounts(site, load=lambda s: load_newapi_accounts(s))
# 用量接口的禁用过滤、旧 key 迁移、每日快照与调度（实现归 backend.usage_schedule，PY-06）。
# 内存缓存仍由 `backend.services.usage` 独占（上面的 `load_usage_data` / `save_usage_data` /
# `usage_key` / `_merge_usage_entry` / `record_account_usage` 是它的薄包装）；本模块保留：
#   1. **禁用的账号口径 `active_newapi_accounts`**：唯一入口，checkin/查询/快照/统计都走它；
#   2. **兼容转发名**：既有的 `bs.disabled_usage_keys` / `bs.migrate_usage_keys` /
#      `bs.take_daily_snapshot` / `bs.get_today_usage` / ... 全部按名可用；
#   3. **状态所有者**：用量内存缓存与落盘归 usage 服务，健康记录归 health 服务，
#      监控运行态归 monitor（纯内存）—— 三者不是一个事务，见 backend/usage_schedule.py 的说明。


def disabled_usage_keys() -> set[str]:
	"""被禁用对象在用量快照里的全部 key（实现归 backend.usage_schedule）。"""
	return usage_domain.disabled_usage_keys()


def _usage_providers_by_name() -> dict[str, list[str]]:
	"""账号名 -> 拥有该名字的站点列表（实现归 backend.usage_schedule）。"""
	return usage_domain._usage_providers_by_name()


def migrate_usage_keys(usage_data: dict) -> tuple[dict, int, int]:
	"""旧裸名条目改写成 `站点:账号名`（实现归 backend.usage_schedule）。"""
	return usage_domain.migrate_usage_keys(usage_data)


def run_usage_key_migration():
	"""启动时跑一次 key 迁移（实现归 backend.usage_schedule）。

	**兼容转发（显式调用者清单）**：入口 `_startup_event_impl`（顺序：迁移必须在判断
	今日快照之前）。
	"""
	usage_domain.run_usage_key_migration()


async def take_daily_snapshot():
	"""执行每日 0 点快照（实现归 backend.usage_schedule）。"""
	await usage_domain.take_daily_snapshot()


def seconds_until_midnight() -> float:
	"""计算距离下一个 0 点的秒数（实现归 backend.usage_schedule）。"""
	return usage_domain.seconds_until_midnight()


async def daily_snapshot_scheduler():
	"""每日快照调度器（实现归 backend.usage_schedule）。"""
	await usage_domain.daily_snapshot_scheduler()


async def _startup_event_impl():
	"""服务启动时初始化定时任务（经模块级 `startup_event` 薄包装被 lifespan 调用）"""
	# 先把用量快照的 key 迁移成「站点:账号名」，再判断今日有没有快照 —— 顺序反了会用旧 key 判断
	run_usage_key_migration()
	# 恢复 agentrouter 的 session 缓存，避免重启后第一次查余额就是 18 次登录（会被 429）
	load_agentrouter_sessions()
	# 恢复密钥列表缓存：密钥很少变，打开弹窗默认走缓存，零上游请求
	load_keys_list_cache()
	# 用量侧启动动作（缺今日快照就补一次 + 每轮只登记一次每日调度器）归 backend.usage_schedule；
	# 它把当前日期返回给签到补签判定，保证两处看到同一个时钟读数（测试用假时钟推进时尤其重要）。
	today = usage_domain.startup_snapshot_tasks()

	# 恢复 Login 签到状态并启动每日签到调度器
	load_checkin_settings()
	_sites = load_newapi_sites()
	_site_flags = ' '.join(f'{s.label}={"开" if s.auto_checkin else "关"}' for s in _sites)
	print(
		f'[CHECKIN] 自动签到开关: AgentRouter={"开" if _checkin_service().settings["agentrouter_auto"] else "关"} '
		f'AnyRouter={"开" if _checkin_service().settings["anyrouter_auto"] else "关"} {_site_flags}'
	)
	load_checkin_state()
	_spawn(daily_checkin_scheduler())
	print('[CHECKIN] 每日签到调度器已启动')
	# 恢复 AnyRouter（cookie）签到状态（原顺序：在登记调度器之后）
	load_anyrouter_checkin_state()
	# 三套签到状态各自按既有条件补签一轮（实现归 backend.checkin，PY-07 迁入）
	await checkin_domain.startup_checkin_tasks(today)


async def get_today_usage():
	"""返回今日已用量基线（daily_usage.json 当天条目的 used0），供前端算今日用量。

	今日用量 = 当前 used − 今日基线，由前端拿到余额结果后即时相减得出。基线是当天第一次
	记录到该账号时的已用量（0 点快照，或账号当天首次签到/首次入库的时刻），之后不再变动。

	原先是逐账号打 /api/log/self/stat：81 个 anyrouter 账号就是 81 个上游请求，占一次
	AnyRouter 查询总请求量的一半，且是三个并行请求里最慢的一个（14~17s）。改读本地快照后
	此接口零上游请求、毫秒级返回，代价是数据口径从「实时」变成「以当天基线为准」。

	当天还没有快照时返回空基线，前端显示 "--"。
	"""
	return await usage_domain.get_today_usage()


async def get_usage_history():
	"""获取历史用量数据（最近 90 天，出参前过滤禁用对象）（实现归 backend.usage_schedule）"""
	return await usage_domain.get_usage_history()


async def manual_snapshot():
	"""手动触发快照（用于测试或补录）（实现归 backend.usage_schedule）"""
	return await usage_domain.manual_snapshot()


# ── 系统诊断（PY-07）─────────────────────────────────────────────────────────
# `GET /api/system/proxy-info` 的实现归 `backend.system`：只读展示代理配置，默认读取
# **不发探测请求**，`?probe=true` 才连一次代理端口；凭据在响应里始终打码。
# **R04-f：三个参数来自当前 app runtime**（`app.state.proxy_info_sources`，
# 组合层在 `app_deps` 里注入的现读取用点），入口薄 handler 只向它取参数 ——
# 不再直接读本模块的模块级常量。既有 `monkeypatch.setattr(bs, '_PROXY' /
# 'MIHOMO_GROUP' / 'MIHOMO_CONFIG_FILE', ...)` 仍生效（取用点就是本模块名字）。
# `probe_tcp` 同样经取用点现读，使 `monkeypatch.setattr(bs, 'probe_tcp', ...)` 有效。


def _proxy_info_sources() -> dict:
	"""当前 app 的代理诊断参数取用点（runtime 优先，未挂时用本模块常量）。"""
	sources = getattr(getattr(app, 'state', None), 'proxy_info_sources', None)
	if sources is None:
		return {'proxy': _PROXY, 'mihomo_group': MIHOMO_GROUP, 'mihomo_config': MIHOMO_CONFIG_FILE}
	values = sources()
	values['probe_tcp_fn'] = probe_tcp
	return values


async def probe_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
	"""探测 TCP 端口是否可连（实现归 backend.system）。"""
	return await system_domain.probe_tcp(host, port, timeout)


async def get_proxy_info(probe: bool = False):
	"""只读展示代理相关配置，供前端「设置」页做诊断。

	这些值来自环境变量 / .env，前端改不了（改完要重启服务），所以纯只读。
	之所以值得暴露：访问 anyrouter / agentrouter 必须走本地代理，代理没起来时
	表现为一句藏在服务端日志里的 `[WAF] Failed to connect to 127.0.0.1:7890`，
	用户在界面上完全看不到，只会觉得"查询莫名其妙失败"。

	带 ?probe=true 时会实际连一下代理端口确认是否在跑。
	"""
	return await system_domain.proxy_info(probe, **_proxy_info_sources())


# ── 前端静态资源与 SPA 路由回退 ──────────────────────────────────────────────
# 必须注册在所有 /api 路由之后：FastAPI 按注册顺序匹配，这个 catch-all 放前面
# 会把所有接口都吃掉。实现归 `backend.static_site`（PY-07）。
async def frontend_catch_all(full_path: str):
	"""服务构建产物里的静态文件，其余路径交还给前端路由。

	新前端用 react-router 的 BrowserRouter，/dashboard、/accounts 这类路径在服务端
	并不存在，直接访问或刷新会 404，所以要回退到 index.html 由前端接管。
	静态根同样来自当前 app runtime（R04-f，见 `_static_sources`）。
	"""
	return await static_site_domain.catch_all_response(full_path, *_static_sources())


# ── 应用组装（PY-01）────────────────────────────────────────────────────────
# `app` 由工厂组装：鉴权路由与中间件由 backend/api/auth.py 提供，其余全部已暂存路由
# 通过 `_register_routes` 注册到**同一个 app**。组装阶段不做任何 IO：
# 不发上游请求、不启动调度器、不读 `.env`（`.env` 已在本文件顶部的显式配置边界加载）。
#
# 组装期的依赖全部显式传入：
#   · 登录账号密码 = 本文件顶部显式边界解析出的 `AUTH_USERNAME/AUTH_PASSWORD`（快照）；
#   · 登录态 = 下面传给 `app.state` 的 `active_tokens`，与模块级名字是同一个 dict；
#   · 任务登记 = `_task_registry`，与模块级 `_background_tasks` 是同一个 set；
#   · startup = 工厂用名字间接调用模块级 `startup_event`（见文件上方薄包装）。
app_deps = app_factory.AppDeps(
	data_dir=_cfg.DATA_DIR,
	auth_username=AUTH_USERNAME,
	auth_password=AUTH_PASSWORD,
	frontend_dist=FRONTEND_DIST,
	legacy_index=LEGACY_INDEX,
	local_proxy=_PROXY,
	tasks=_task_registry,
	auth_tokens=active_tokens,
	credential_source=None,
	startup=None,
	shutdown=None,
	# 密钥服务实例（R04-d）：组合层当前使用的 app 服务，路由经 `app.state.keys_service` 取。
	keys_service=keys_service._default,
	# 静态资源根与代理诊断参数的**取用点**（R04-f）：每次现读本模块名字，
	# 使 `monkeypatch.setattr(bs, 'FRONTEND_DIST' / '_PROXY' / 'MIHOMO_*', ...)` 仍生效，
	# 同时下层不再直接读入口全局 —— 参数经 app runtime 传入（S03 的「工厂数据根」方向）。
	static_sources=lambda: (FRONTEND_DIST, LEGACY_INDEX),
	proxy_info_sources=lambda: {
		'proxy': _PROXY,
		'mihomo_group': MIHOMO_GROUP,
		'mihomo_config': MIHOMO_CONFIG_FILE,
	},
)
# 默认 app 的路径 provider：键名是 `PathBinder.FILE_KEYS` 的 snake_case 形式（`DATA_DIR`
# 单独用大写，与 `AppDeps` 同名）。**现读**下面的模块级兼容名字，因此
# `monkeypatch.setattr(bs, 'CONFIG_FILE', ...)` 等替换点继续拦截真实读写。
# 其它 app（显式 `AppDeps` + 显式 `data_dir`）走 `PathBinder.from_root`，各建一套 —— 这正是
# S03 的修复点：默认名字不再控制别的 app 的数据根。
app_deps.path_providers = {
	'DATA_DIR': lambda: DATA_DIR,
	'config_file': lambda: CONFIG_FILE,
	'new_accounts_file': lambda: NEW_ACCOUNTS_FILE,
	'usage_file': lambda: USAGE_FILE,
	'agentrouter_accounts_file': lambda: AGENTROUTER_ACCOUNTS_FILE,
	'checkin_state_file': lambda: CHECKIN_STATE_FILE,
	'anyrouter_checkin_state_file': lambda: ANYROUTER_CHECKIN_STATE_FILE,
	'checkin_settings_file': lambda: CHECKIN_SETTINGS_FILE,
	'sites_file': lambda: NEWAPI_SITES_FILE,
	'keys_cache_file': lambda: KEYS_CACHE_FILE,
	'agentrouter_sessions_file': lambda: AGENTROUTER_SESSION_FILE,
	'health_file': lambda: health_service.NEWAPI_HEALTH_FILE,
}
# 默认 app 的 runtime：入口自己的那一个，导入期组装一次。不经 lifespan 的兼容转发调用
# （例如直接 `await bs.get_config()`）也经 `_runtime()` 取到它。
# `service_wiring` 与默认 runtime 的域服务装配放在文件尾部（`_wire_runtime_services`
# 定义之后），因为装配要用到各域的依赖集合构造器。
_default_runtime = runtime_mod.build_runtime(app_deps)
# `_lifespan` 进入时走本模块的 `startup_event` 名字，使既有测试的 monkeypatch 继续生效。
app_deps.startup_calls = []


async def _run_startup_event():
	"""工厂 startup 钩子：模块级名字解析，保证 monkeypatch 生效。

	**兼容转发（显式调用者清单）**：`AppDeps.startup` 的唯一调用者（工厂 lifespan 进入时），
	以及 `monkeypatch.setattr(bs, 'startup_event', ...)` 的既有测试。
	"""
	return await startup_event()


app_deps.startup = _run_startup_event


def _current_credentials() -> tuple[str, str]:
	"""登录/鉴权取凭据的唯一入口：按**模块级名字**现读，而不是导入时的快照。

	`AUTH_USERNAME/AUTH_PASSWORD` 仍是模块级名字（测试直接 monkeypatch 它们），
	但取用点必须是「每次现读」——否则测试改了名字、路由却还在用旧快照，
	会出现「测试绿但没测到真实依赖」。
	"""
	return AUTH_USERNAME, AUTH_PASSWORD


app_deps.credential_source = _current_credentials


# 退出收尾等待在途邮件发送的上界（秒）。`smtplib` 自己的超时是 30s，这里给足一次
# 完整发送的时间：关闭时只等待、不撤销在途调用（R14.5）。
SMTP_SHUTDOWN_TIMEOUT = 35.0


def _final_usage_flush() -> None:
	"""退出收尾的宿主钩子：最后一次用量落盘 + 接管剩余邮件发送。

	在工厂的退出序列里被调用，位置是**受管任务收束之后、资源租约释放之前**：
	  1. 工厂 `TaskRegistry.close()` 取消并等待**本轮**登记的受管任务；
	  2. 本函数 `_usage_service().flush()` —— 被取消的签到会在自己的收尾里 flush，
	     先等它们结束再最后写一次，保证「退出前一刻还在记账的内存条目」也落盘；
	     经 `_usage_service()` 现取，所以显式 app 落的是**它自己**的 `daily_usage.json`
	     （未激活 runtime 时退回模块默认实例，默认入口行为不变）；
	  3. 监控的独立同步发送设施收口（R14.5）：关闭登记入口并**有界等待**已开始的
	     同步发送结束；不取消整个 ASGI server task，也不撤销在途 `smtplib` 调用。
	     经 `_monitor_service()` 现取，所以显式 app 收的是它自己的发送责任；
	  4. 工厂释放本轮资源租约：非最后租约不全局关池/关 Session。
	强制结束进程/断电不在此承诺内。
	"""
	_usage_service().flush()
	_monitor_service().shutdown_sends(SMTP_SHUTDOWN_TIMEOUT)


app_deps.shutdown = _final_usage_flush


# ── provider 上下文（PY-03 / R04-c）──────────────────────────────────────────
# 迁移前 provider 的三个钩子（session getter / request sender / 共享缓存）是 provider
# 模块上的**全局槽位**，由 `upstream.configure(owner)` 写入并按入口模块名现读 —— 那是
# 模块级 `set_*` 全局 hook，后创建的 app 会覆盖前一个（计划 §R04.1「WAF/协议上下文」行）。
# 现在存储改成 `backend.providers.context.ProviderContext` **实例**：这里把访问器注入
# 实例属性，且**不做导入期快照**（访问器每次现读本模块名字，既有 monkeypatch 仍生效）。
# 入口不再交出模块对象，也没有 `_owner` 按名回读（R04-c 删除）。
upstream.configure(
	session_getter=lambda key, proxies=None: _get_cffi_session(key, proxies),
	request_sender=lambda site, method, path, headers, json_body=None: newapi_request(
		site, method, path, headers, json_body
	),
	status_cache=upstream.waf_cache,
)

# ── 签到域归属（PY-05；R04-e 起状态/依赖在服务实例上）────────────────────────
# 19 条签到路由、三个编排（Login 慢速 / AnyRouter cookie / 通用站点）与三套状态机访问器
# 的实现都在 `backend.checkin`。R04-e 起**状态与依赖都在 `CheckinService` 实例上**：
#   · 三套状态字典（`checkin_state` / `anyrouter_state` / `newapi_states`）与签到设置
#     （`settings`）由服务实例创建并持有 —— 入口不再有这些模块级对象（S06）；
#   · 依赖经 `CheckinDeps` 注入，每个字段是 `lambda: <本模块名字>`（取用时现读），
#     因此 `monkeypatch.setattr(bs, 'sign_in_login', ...)` / `'checkin_state'` 等既有
#     替换仍然决定真实行为，也不存在「测试改了名字、实现还在写旧对象」的空转绿。
# 这里只做组装：把依赖集合注入**当前 app 的签到服务实例**（模块默认实例，见 §R04.1）。
checkin_domain.configure(_build_checkin_deps(), service=checkin_domain.default_service())

# ── 密钥服务归属（PY-04；R04-b 起状态在服务实例上；R04-d 起路由接实例）──────
# 每个 app 的服务实例由组装阶段创建并挂在 `app.state.keys_service` 上（`_keys_service()`
# 现取）。这里只给**模块默认实例**装一次依赖（兼容旧调用方与既有测试的默认路径），
# 且不再有 `_sync_key_deps()` 的每次调用重装、也没有 `_install_entry_hooks` 的函数覆盖。
#   · 列表/明文/会话/熔断状态的权威持有方是服务实例字段；
#   · 启动加载/重置都就地改，不再有「旧引用指向被重绑的新 dict」的分裂（recon §9-1）；
#   · 每个 app 用 `keys_service.build_keys_service(data_dir, deps=...)` 建独立实例，
#     两个 app 的状态互不串（R04-b 门槛，证据见 tests/test_remediation_per_app_state.py）。
keys_service.configure(_build_key_deps(keys_service._default), service=keys_service._default)

# ── 查询 / 监控 / 用量调度归属（PY-06；R04-e 起状态/依赖在服务实例上）────────
# 12 条路由（5 条查询 + 1 条健康读取 + 3 条监控 + 3 条用量）的实现分别在
# `backend.query` / `backend.monitor` / `backend.usage_schedule`。R04-e 起：
#   · 查询域的出口探测缓存与轮换独占锁归 `QueryService` 实例字段；监控运行态归
#     `MonitorService` 实例字段（入口不再有 `_waf_pass_cache` / `_balances_query_lock` /
#     `monitor_state` 这些模块级对象）；
#   · 三个域的依赖经各自的 `*Deps` 注入，字段是 `lambda: <本模块名字>`（取用时现读），
#     因此既有替换仍拦截真实调用链，也没有「测试改了名字、实现还在写旧对象」的空转绿。
# 用量/健康的内存缓存仍分别归 `backend.services.usage` / `backend.services.health`
# （R04-b 已迁实例），本模块只保留同名薄包装。
query_domain.configure(_build_query_deps(), service=query_domain.default_service())
monitor_domain.configure(_build_monitor_deps(), service=monitor_domain.default_service())
usage_domain.configure(_build_usage_deps(), service=usage_domain.default_service())


def _wire_runtime_services(runtime) -> None:
	"""把一个 app 的 runtime 接到**它自己**的域服务实例与路径绑定上（R05.1/R05.2）。

	工厂在 `build_runtime` 之后调用（`wire_domain_services`）。这里的每件事都按
	`runtime` 解析，绝不读模块级默认根：

	1. **路径**：该 app 的 `PathBinder` 决定 11 个业务文件与站点文件；域依赖集合里所有
	   路径字段改指该 runtime 的绑定，因此两个不同 `data_dir` 的 app 各读写各的文件
	   （S03 的正题）。
	2. **服务实例**：该 app 自己的 `UsageService` / `HealthService` / `KeysService`，以及
	   四个域服务（查询/签到/监控/用量调度）实例 —— 状态不再跨 app 共享。
	3. **默认 app 例外**：`provider_bound` 为真（默认入口）时，路径字段仍指模块级兼容名字，
	   使既有 `monkeypatch.setattr(bs, 'CONFIG_FILE', ...)` 等替换点继续拦截真实读写。
	"""
	binder = runtime.paths
	bound = not runtime.provider_bound

	# ── 该 app 的仓储/服务实例：显式 app 用 `build_runtime` 建的那一份（路径冻结在它自己的
	#    `PathBinder` 上）；默认 app 显式指向**模块默认实例** —— 那些实例的路径 provider
	#    本来就指向模块级兼容名字，两者读写同一批文件，但只有一份内存缓存，
	#    既有夹具的 `reset_cache()` / 按名替换因此仍然精确有效。──────────────────────
	if bound:
		runtime.usage = runtime.usage
		runtime.health = runtime.health
		runtime.keys = runtime.keys
	else:
		runtime.usage = usage_service._default
		runtime.health = health_service._default
		runtime.keys = keys_service._default

	# ── 四个域服务实例：显式 app 各建一份，状态（轮换缓存/锁、三套签到状态、监控运行态）
	#    不再跨 app 共享；默认 app 用模块默认实例（既有测试与兼容转发指向它）─────────
	if bound:
		query_service = query_domain.QueryService()
		checkin_service = checkin_domain.CheckinService()
		monitor_service = monitor_domain.MonitorService()
		usage_schedule_service = usage_domain.UsageScheduleService()
	else:
		query_service = query_domain.default_service()
		checkin_service = checkin_domain.default_service()
		monitor_service = monitor_domain.default_service()
		usage_schedule_service = usage_domain.default_service()

	# ── 依赖集合：路径字段按本 runtime 绑定；其余字段仍现读模块级名字（替换点）──────
	def _bind_paths(deps):
		"""把依赖集合里的路径字段换成该 app 的绑定（显式 app 才换）。

		依赖字段都是**零参可调用对象**（`deps.X()` 现读），因此这里注入的也是零参
		lambda。字段与绑定是**显式列名**的（不做 `getattr(binder, name)` 动态取用）：
		`root` 是方法（返回该 app 的根），其余文件属性是 `PathBinder` 现算的 `Path`。
		"""
		if not bound:
			return deps
		for field, provider in (
			('CHECKIN_STATE_FILE', lambda: binder.checkin_state_file),
			('ANYROUTER_CHECKIN_STATE_FILE', lambda: binder.anyrouter_checkin_state_file),
			('CONFIG_FILE', lambda: binder.config_file),
			('DATA_DIR', lambda: binder.root()),
		):
			if hasattr(deps, field):
				setattr(deps, field, provider)
		return deps

	query_domain.configure(_bind_paths(_build_query_deps()), service=query_service)
	checkin_domain.configure(_bind_paths(_build_checkin_deps()), service=checkin_service)
	monitor_domain.configure(_bind_paths(_build_monitor_deps()), service=monitor_service)
	usage_domain.configure(_bind_paths(_build_usage_deps()), service=usage_schedule_service)

	runtime.query_service = query_service
	runtime.checkin_service = checkin_service
	runtime.monitor_service = monitor_service
	runtime.usage_schedule_service = usage_schedule_service

	# ── 密钥服务依赖（R11-b / F02）：显式 app 绑**它自己**的账号/站点仓储、路径与会话
	#    落盘；默认 app 仍用模块级兼容名字构造的依赖（既有 monkeypatch 替换点不变）。
	#    `runtime.keys` 的缓存路径在 `configure` 里同步重绑为该 app 的 keys_cache_file。──
	if bound:
		keys_service.configure(_build_app_key_deps(runtime), service=runtime.keys)

	# ── 确认提交点（R06.1）：给该 app 的实例注入同步合并回调 ──────────────────
	# 默认 app 的提交点显式指向**模块默认提交点**（与仓储/服务的取舍一致：路径 provider
	# 本来就指向模块级兼容名字，两者等价），既有直接调用与兼容转发因此走同一条确认路径。
	committer = runtime.observations if bound else _default_observations
	_configure_observations(committer, runtime.usage if bound else None)
	runtime.observations = committer


app_deps.service_wiring = _wire_runtime_services
_default_runtime.service_wiring = _wire_runtime_services
runtime_mod.wire_domain_services(_default_runtime)


def _register_routes(application: FastAPI) -> None:
	"""把本文件暂存的全部路由注册到给定 app 上。

	本批不做路由搬迁：功能仍在本文件实现，只是注册动作从「模块导入时的装饰器」
	变成「工厂创建 app 时由组合层注入的回调」。因此
	  · 路由仍然只注册一次（同一个 `app`，不会出现公开一份、受保护另一份）；
	  · 后续阶段把某条路由搬进 backend/ 时，只需在这里删掉对应注册，
	    不需要动画面的组装边界。

	**调用时机**：必须等文件末尾的 `_ROUTE_TABLE` 填完，所以 `app` 的创建
	（`app = app_factory.create_app(...)`）放在**路由表之后**，本函数在那一刻被调用。
	"""
	registered: set = set()
	for route in _ROUTE_TABLE:
		# `response_class=None` 不能透传：FastAPI 的 add_api_route 默认是 JSONResponse，
		# 显式传 None 会让它建路由时拿到 content 类为 None，请求时 `None(content)` 直接 TypeError。
		# 只有真正指定了 response_class 的路由（当前只有 `/` 的 HTMLResponse）才带上。
		extra = {'response_class': route.response_class} if route.response_class is not None else {}
		application.add_api_route(
			route.registered_path,
			route.endpoint,
			methods=[route.method],
			name=route.name,
			operation_id=route.operation_id,
			**extra,
		)
		registered.add((route.method, route.registered_path))
	assert len(registered) == len(_ROUTE_TABLE), '同一 app 上不允许注册重复的 (method, path)'


# ── 已暂存路由的实际注册（PY-01）─────────────────────────────────────────────
# 与旧的 `@app.<verb>` 装饰器逐条等价（顺序也保持一致）。原本由装饰器隐式生成的
# OpenAPI 用名字（`name` / `operation_id`）在 `_Route` 里按同样的规则重算：
#   · 函数名就是 operation_id（如 `login_checkin_fast`）；
#   · FastAPI 的 APIRoute 默认以函数名为 route name。
# 所有路由都注册在上面的**同一个 app** 上，不存在公开注册一份、受保护注册另一份。
#
# 鉴权三条路由的实现已迁到 `backend/api/auth.py`（由工厂直接 include），
# 这里只保留既有测试与旧调用方使用的模块级名字，指向同一个函数对象。
login = auth_api.login
logout = auth_api.logout
check_auth = auth_api.check_auth

# PY-03 的唯一路由：`GET /api/waf/warmup` 的 handler 已迁到 backend.upstream.waf_warmup，
# 由本模块的兼容名转发（旧调用方按名引用，且测试会直接调 `bs.waf_warmup()`）。
_route('get', '/api/waf/warmup', waf_warmup)

_route('get', '/', index, response_class=HTMLResponse)

_route('get', '/api/config', get_config)
_route('post', '/api/config', save_config)
_route('post', '/api/query', query)

_route('post', '/api/checkin', checkin)
_route('get', '/api/token/accounts', get_token_accounts)
_route('post', '/api/token/accounts', save_token_accounts)
_route('post', '/api/token/query', query_with_token)
_route('post', '/api/token/checkin', checkin_with_token)

_route('get', '/api/login-accounts/accounts', get_login_accounts)
_route('post', '/api/login-accounts/accounts', save_login_accounts)
_route('post', '/api/login-accounts/query', query_login_accounts)
_route('post', '/api/login-accounts/checkin/fast', login_checkin_fast)
_route('post', '/api/login-accounts/checkin/start', login_checkin_start)
_route('post', '/api/login-accounts/checkin/stop', login_checkin_stop)
_route('get', '/api/login-accounts/checkin/status', login_checkin_status)

_route('get', '/api/checkin/settings', get_checkin_settings)
_route('post', '/api/checkin/settings', update_checkin_settings)

_route('get', '/api/login-accounts/balances', login_accounts_balances)

_route('post', '/api/anyrouter/checkin/start', anyrouter_checkin_start)
_route('get', '/api/anyrouter/checkin/status', anyrouter_checkin_status)
_route('get', '/api/anyrouter/cookie-status', anyrouter_cookie_status)
_route('post', '/api/anyrouter/renew', anyrouter_renew)

_route('get', '/api/sites', get_sites)
_route('post', '/api/sites', save_sites)
_route('post', '/api/sites/probe', probe_site)
_route('get', '/api/site/{site_id}/accounts', get_site_accounts)
_route('post', '/api/site/{site_id}/accounts', post_site_accounts)
_route('post', '/api/site/{site_id}/query', query_site)
_route('post', '/api/site/{site_id}/checkin/start', site_checkin_start)
_route('get', '/api/site/{site_id}/turnstile', site_turnstile)
_route('get', '/api/sites/health', sites_health)
_route('get', '/api/site/{site_id}/checkin/status', site_checkin_status)
_route('post', '/api/site/{site_id}/checkin/confirm', site_checkin_confirm)
_route('post', '/api/site/{site_id}/checkin/cookie', site_cookie_checkin)
_route('post', '/api/site/{site_id}/checkin/sync', site_checkin_sync)
_route('get', '/api/site/{site_id}/checkin/info', site_checkin_info_all)

_route('post', '/api/keys/list', keys_list)
_route('post', '/api/keys/create', keys_create)
_route('post', '/api/keys/delete', keys_delete)

_route('post', '/api/monitor/start', monitor_start)
_route('post', '/api/monitor/stop', monitor_stop)
_route('get', '/api/monitor/status', monitor_status)

_route('get', '/api/usage/today', get_today_usage)
_route('get', '/api/usage/history', get_usage_history)
_route('post', '/api/usage/snapshot', manual_snapshot)

_route('get', '/api/system/proxy-info', get_proxy_info)

# catch-all 必须最后注册：FastAPI 按注册顺序匹配，它放前面会把 /api/* 一起吃掉。
_route('get', '/{full_path:path}', frontend_catch_all)


# 路由表填完后才创建 app：工厂在创建时回调 `_register_routes` 把上面全部路由
# 注册到同一个实例上（含鉴权三条）。`python balance_server.py` 与
# `uvicorn balance_server:app` 两条路径拿到的就是这个对象。
app = app_factory.create_app(app_deps, register_routes=_register_routes)


if __name__ == '__main__':
	uvicorn.run(app, host='127.0.0.1', port=8003)
