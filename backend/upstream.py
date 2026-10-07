"""上游会话、共享缓存、provider 上下文与共享资源租约的协调层。

本模块是「provider 通过什么取 Session / 发请求 / 读共享缓存」与「进程级共享上游资源
（线程池 + Session 注册表）如何被多个 app 借用与回收」的**唯一所有者**。

## provider 上下文（R04-c）

迁移前 provider 的三个钩子（session getter / request sender / 共享缓存）是 provider
模块上的**全局槽位**，由本模块的 `configure(owner)` 写入，并按组合层模块名现读入口的
兼容访问器 —— 那是模块级 `set_*` 全局 hook，后创建的 app 再 configure 一次就会覆盖
前一个（计划 §R04.1「WAF/协议上下文」行）。

现在存储改成 `backend.providers.context.ProviderContext` **实例**（每个 provider 一个
`context` 对象）：`configure()` 只写实例属性，不再有 `set_*` 模块函数，也不再在本模块
按名回读入口（`_owner` / `_owner_attr` 已删除）。未注入时 `session_getter is None` →
每次调用现读 `backend.infra.http.get_session`（infra 默认实现）。
默认传输访问器保留在各 provider 的 context 上；`status_cache` 按当前 runtime 取该 app
的缓存。`build_runtime` 为显式 app 创建独立缓存与 WAF 锁，默认入口沿用兼容缓存与锁。

## 共享资源租约（R04-c，计划 §R06.3）

租约接口实现在 `backend.infra.lease`（infra 职责内，供 provider 直接借用而不反向依赖本
模块）。本模块重新导出并作为**应用生命周期退出**时的进程级回收入口：

- `acquire(app_id, lifecycle_id)` → `ResourceLease`；`submit` 登记**原始** Future；
  `run` 是 async 适配（`shield(wrap_future(raw))`：等待者取消**不代表** worker 完成）；
- `release(lease, timeout)` 只收束本租约 —— **非最后租约绝不全局关池/关 Session**；
- `release_resources()` 先按租约收束：存在其它未收束租约时拒绝全局回收，不再无条件关掉
  别人的池与 Session（计划 §R06.4 第 6 条）。

## 一次性 Session（R04-c）

`get_waf_cookies` 的挑战页请求**刻意新建独立 Session**（需要干净 cookie jar）：它不在全局
注册表里，所以由**同步 worker 自己**在 `try/finally` 关闭（R06.3 明确点名）。
"""

import asyncio
import contextlib
import re
import time
from types import ModuleType

from backend import config as cfg
from backend.infra import http, lease
from backend.providers import agentrouter as agentrouter_provider
from backend.providers import anyrouter as anyrouter_provider
from backend.providers import context as provider_context
from backend.providers import newapi as newapi_provider

# 默认兼容入口共用的缓存别名；显式 app 通过 provider context 访问自己的缓存。
# 同一 app 内的 WAF cookie 与 Turnstile 探测必须共享对象，避免读到分叉的旧值。
waf_cache: dict = provider_context.shared_status_cache

WAF_CACHE_TTL = cfg.WAF_CACHE_TTL

# 阿里云挑战页会把待求解的参数写成 var arg1='...'（与 provider 内同名正则等价）
_WAF_CHALLENGE_RE = re.compile(r"arg1='([0-9A-Fa-f]+)'")

# WAF cookie 的 singleflight 锁：缓存过期瞬间，warmup / 查询 / 签到等并发调用
# 只放一个去打挑战页，其余等结果 —— 挑战页请求是要省着用的配额。
_waf_lock = asyncio.Lock()

# 租约接口（§R06.3）在本模块可按下述名字使用；实现与状态在 backend.infra.lease。
ResourceLease = lease.ResourceLease
ResourceLeaseClosed = lease.ResourceLeaseClosed
ResourceOperation = lease.ResourceOperation
OperationCredential = lease.OperationCredential
POOL_DRAIN_TIMEOUT = lease.POOL_DRAIN_TIMEOUT
acquire = lease.acquire
default_lease = lease.default_lease
active_leases = lease.active_leases
submit = lease.submit
operation_of = lease.operation_of
submit_operation = lease.submit_operation
run = lease.run
run_operation = lease.run_operation
begin_stop = lease.begin_stop
finish_operation = lease.finish_operation
release = lease.release
process_in_flight = lease.process_in_flight


def reset_waf_cache() -> None:
	"""清空共享缓存（测试用）。就地 clear，保持对象同一性。"""
	anyrouter_provider.context.clear_status_cache()


# ── provider 上下文注入（R04-c）──────────────────────────────────────────────
# 唯一安装动作：把组合层提供的访问器写进 **provider 的 context 实例**。
# 不再有 `set_session_getter` / `set_request_sender` / `set_status_cache` 这类模块级
# 全局 setter；也没有 `_owner` 按名回读。


def provider_contexts() -> dict:
	"""显式接线的 provider 上下文；缓存取用按当前 app 隔离。"""
	return {
		'anyrouter': anyrouter_provider.context,
		'agentrouter': agentrouter_provider.context,
		'newapi': newapi_provider.context,
	}


def validate_provider_contexts() -> dict:
	"""核对显式清单与本装配器实际导入的 provider；不扫描或加载外部插件。"""
	modules = {
		module.__name__.rsplit('.', 1)[-1]: module
		for module in globals().values()
		if isinstance(module, ModuleType)
		and module.__name__.startswith('backend.providers.')
		and module is not provider_context
	}
	contexts = provider_contexts()
	missing = modules.keys() - contexts.keys()
	extra = contexts.keys() - modules.keys()
	if missing or extra:
		raise RuntimeError(f'provider wiring mismatch: missing={sorted(missing)}, unexpected={sorted(extra)}')
	for name, module in modules.items():
		ctx = contexts[name]
		if not isinstance(ctx, provider_context.ProviderContext) or ctx is not getattr(module, 'context', None):
			raise RuntimeError(f'provider {name} must wire its own ProviderContext')
	if len({id(ctx) for ctx in contexts.values()}) != len(contexts):
		raise RuntimeError('provider contexts must be distinct instances')
	return contexts


def configure(*, session_getter=provider_context._UNSET, request_sender=provider_context._UNSET,
              status_cache=provider_context._UNSET) -> dict:
	"""组装时显式注入 provider 上下文（写实例属性，不写模块全局）。

	`session_getter` / `request_sender` 是可调用对象（组合层注入的兼容访问器，
	调用时按组合层模块名现读）；**只写显式传入的字段**，省略的字段保持原值
	（传 `None` 才是「退回 infra 默认实现」）。
	"""
	contexts = validate_provider_contexts()
	provider_context.ProviderContext.validate_dependencies(
		session_getter=session_getter, request_sender=request_sender, status_cache=status_cache,
	)
	for ctx in contexts.values():
		ctx.configure(session_getter=session_getter, request_sender=request_sender, status_cache=status_cache)
	return contexts


def get_session(key: str, proxies: dict | None = None, *, scope: str = ''):
	"""provider 取 Session 的兼容访问器：**显式走 infra 默认实现**（不再按名回读入口）。

	组合层若需要拦截 provider 的取 Session，应把访问器注入 provider 上下文
	（`configure(session_getter=...)`）；本函数自身就是 infra 的薄包装。
	"""
	return http.get_session(key, proxies, scope=scope)


async def send_newapi_request(site, method: str, path: str, headers: dict, json_body=None):
	"""newapi provider 的请求发送点：**显式走 provider 真实实现**（不再按名回读入口）。"""
	return await newapi_provider.request(site, method, path, headers, json_body)


async def release_resources(timeout: float | None = None) -> dict:
	"""应用退出时的进程级资源回收入口（PY-07；R04-c 起按租约收束，R06 起超时移交）。

	行为：

	- 存在未收束的默认租约时：先收束它；若还有别的租约或其它在途实际工作，**拒绝全局
	  回收**并把事实写进报告（计划 §R06.4 第 6 条：B 仍持 lease 时不全局 close/shutdown）；
	- 没有默认租约、也没有别的租约时：直接做进程级回收（既有语义与报告形状保持）；
	- **池里仍有在途任务时（S05 修复）**：不关 Session、不关池（恢复 PUT 还要用这个池），
	  报告 `pending=True` 并把收尾移交给进程级 CleanupCoordinator（§R06.5），由它等真正
	  结束后再关闲置 Session、关池。`shutdown(wait=False)` 的返回**不是**排空证据。

	报告形状对既有调用方保持兼容：`{'pool': ..., 'sessions': ...}`（额外键只增不改）。
	"""
	bound = POOL_DRAIN_TIMEOUT if timeout is None else timeout
	current = lease.default_lease() if lease.active_leases() else None
	if current is not None and not current.released:
		return await lease.release(current, bound)
	if lease.process_in_flight() > 0:
		return {
			'pool': {'drained': False, 'timed_out': True, 'waited_seconds': 0.0, 'timeout': bound,
			         'pending': lease.process_in_flight()},
			'sessions': {'closed': 0, 'skipped': 0, 'threads': 0, 'errors': [],
			             'skipped_reason': 'raw-in-flight'},
			'global_reclaimed': False,
			'pending': True,
			'error': '仍有未收束的租约在途，拒绝全局回收',
		}
	reclaim = await lease.global_reclaim(bound)
	if reclaim.get('pending'):
		# 池里还有在途任务：保持 draining，把「等结束 → 关 Session → 关池」交给协调者。
		reclaim['handoff'] = lease.handoff_timeout(
			lease=None, app_id='process', lifecycle_id='process',
			reason='process-reclaim-timeout', timeout=bound,
		)
	return reclaim


# ── WAF cookies（挑战页，一次性 Session）────────────────────────────────────


async def get_waf_cookies() -> dict | None:
	"""获取 WAF cookies（curl_cffi 求解 acw_sc__v2 挑战），带缓存 + singleflight。

	阿里云 WAF 现已按 TLS 指纹（JA3）拦截无头 Chromium，导致 Playwright 直接握手失败
	（net::ERR_SSL_VERSION_OR_CIPHER_MISMATCH），拿不到 cookie。改用 curl_cffi 模拟
	Chrome 指纹访问登录页，提取 acw_tc/cdn_sec_tc 并解析 arg1 计算 acw_sc__v2 即可通过校验。

	加锁做 singleflight：缓存过期瞬间，warmup/查询/签到等并发调用只放一个去打挑战页，
	其余等结果 —— 挑战页请求是要省着用的配额。

	挑战页请求刻意新建**独立 Session**（需要干净 cookie jar），它不在全局注册表里，
	因此由同步 worker 自己在 `try/finally` 关闭（R06.3：不能只修 close_all_sessions）。
	"""
	from backend.runtime import current_runtime

	runtime = current_runtime()
	cache = anyrouter_provider.context.status_cache
	lock = _waf_lock if runtime is None else runtime.provider_waf_lock
	cached = cache.get('anyrouter')
	if cached and cached['expires'] > time.time():
		return cached['cookies']

	async with lock:
		# 双检：排队等锁期间可能已有同伴刷新了缓存
		cached = cache.get('anyrouter')
		if cached and cached['expires'] > time.time():
			return cached['cookies']

		config = cfg.ANYROUTER_CONFIG
		login_url = f'{config["domain"]}{config["login_path"]}'
		required = config['waf_cookie_names']

		def _do() -> dict:
			from curl_cffi import requests as cffi_requests

			# 这里刻意新建独立 Session（不复用 Session 池）：需要一个干净的 cookie jar
			# 来收集登录页下发的 Set-Cookie。每 5 分钟才走一次，握手开销可忽略。
			sess = cffi_requests.Session(
				impersonate='chrome131',
				proxies={'https': cfg.LOCAL_PROXY, 'http': cfg.LOCAL_PROXY},
				timeout=30,
			)
			try:
				resp = sess.get(login_url, headers={'User-Agent': cfg.USER_AGENT})
				waf_cookies = {}
				for name in required:
					val = sess.cookies.get(name)
					if val:
						waf_cookies[name] = val
				m = _WAF_CHALLENGE_RE.search(resp.text)
				if m:
					waf_cookies['acw_sc__v2'] = anyrouter_provider.solve_acw_sc_v2(m.group(1))
				return waf_cookies
			finally:
				# 一次性 Session 由**同步 worker 自己**关闭（不在全局注册表里）
				closer = getattr(sess, 'close', None)
				if closer is not None:
					with contextlib.suppress(Exception):
						closer()

		try:
			waf_cookies = await lease.run_operation('waf:challenge', _do)
			if waf_cookies:
				cache['anyrouter'] = {
					'cookies': waf_cookies,
					'expires': time.time() + WAF_CACHE_TTL,
				}
				return waf_cookies
			return None
		except Exception as e:
			print(f'[WAF] Error: {e}')
			return None


async def get_waf_cookies_if_needed() -> dict:
	"""获取 WAF cookies；拿不到时返回空 dict（调用方按「没有 WAF cookie」继续）。"""
	cookies = await get_waf_cookies()
	if cookies is None:
		return {}
	return cookies


async def waf_warmup():
	"""`GET /api/waf/warmup` 的响应体：预热 WAF cookies 缓存，前端页面加载时调用。"""
	cookies = await get_waf_cookies()
	if cookies:
		return {'success': True, 'message': 'WAF cookies 已就绪'}
	return {'success': False, 'message': 'WAF cookies 获取失败'}
