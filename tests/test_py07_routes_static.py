"""PY-07 场景证据：剩余路由、完整启动与关闭、薄入口与资源收尾。

对应 `docs/acceptance/python-refactor.md` §12 的 PY07-A—PY07-G。设计要点：

- **走真实入口**：全部用例经入口 app 的真实 HTTP 路径（`bs.app` + `httpx.ASGITransport`
  跑在同一个事件循环里），不另建平行实现；
- **52 条基线路由逐条对账**：注册集合、方法、handler 名、相对顺序与 PY-00 的静态清单一致；
  再把各域的实现换成探针经真实 HTTP 打一次，证明请求分发到已迁移实现而不是入口残留代码；
- **资源收尾要实际证据**：在线程池里跑受控请求 + 受控 Session 替身，观测「取消等待者 ≠
  线程请求结束」、有界等待、以及关闭顺序（在途请求 → Session → 线程池），不靠函数名推断；
- **离线**：conftest 的 curl_cffi/socket/DNS 守卫全程生效；上游调用、代理探测都是替身，
  PY07-C 的 runner 拦截用子进程，**不占用 8003**（也不占用其它端口：全部 ASGI 进程内）；
- **不挂死**：所有等待都有界（`asyncio.wait_for` + 有界轮询），受控事件在 `finally` 放行。
"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

import backend.services.health as health_service
import backend.services.usage as usage_service
import backend.upstream as upstream
import balance_server as bs

# ═══════════════════════════════════════════════════════════════════════════
# 公共夹具与工具
# ═══════════════════════════════════════════════════════════════════════════


def _async_return(value):
	async def _coro(*args, **kwargs):
		return value

	return _coro


def auth_headers() -> dict:
	"""签发本管理器登录令牌（走真实中间件校验路径，不是绕过鉴权）。"""
	from backend.services import auth as auth_service

	token = auth_service.issue_token(bs.active_tokens)
	return {'Authorization': f'Bearer {token}'}


HTTP_STEP_TIMEOUT = 30.0
HTTP_SCENARIO_TIMEOUT = 120.0


async def _req(http, method: str, url: str, *, headers: dict, step: str, **kwargs):
	"""发一次真实 HTTP 请求，有界等待；超时给出步骤名而不是静默挂起。"""
	call = getattr(http, method)(url, headers=headers, **kwargs)
	try:
		return await asyncio.wait_for(call, timeout=HTTP_STEP_TIMEOUT)
	except asyncio.TimeoutError:  # pragma: no cover - 只在真实回归时触发
		raise AssertionError(f'{step} 超时 {HTTP_STEP_TIMEOUT}s：真实 HTTP 入口没有在时限内返回') from None


def run_http(scenario):
	"""在同一个事件循环里用真实 ASGI 传输驱动入口 app（不进入 lifespan）。"""

	async def _runner():
		transport = httpx.ASGITransport(app=bs.app)
		async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as http:
			return await scenario(http)

	return asyncio.run(asyncio.wait_for(_runner(), timeout=HTTP_SCENARIO_TIMEOUT))


async def _wait_until(predicate, *, timeout: float = 10.0, step: float = 0.01) -> None:
	"""有界轮询：条件在时限内不成立就是一次清晰的失败，不是挂起。"""
	loop = asyncio.get_running_loop()
	deadline = loop.time() + timeout
	while loop.time() < deadline:
		if predicate():
			return
		await asyncio.sleep(step)
	raise AssertionError(f'等待条件超时 {timeout}s')


def apply_py07_env(tmp_path, monkeypatch):
	"""PY-07 统一隔离：数据文件、静态资源根、认证与共享缓存全部指向 tmp_path。

	刻意保留真实的状态对象（`monitor_state` 等就地复位），并把默认上游替身设为「什么都不做」，
	漏配时由 conftest 的 curl_cffi 守卫以明确异常失败，而不是打真实站点。

	抽成普通函数是为了让其它 PY-07 测试模块各自定义同名夹具（避免跨模块导入夹具引来的 lint/`F811` 噪声）。
	"""
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'CONFIG_FILE', tmp_path / 'saved_config.json')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'new_accounts_config.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', tmp_path / 'agentrouter_accounts.json')
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'keys_cache.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', tmp_path / 'agentrouter_sessions.json')
	# R04-b：站点路径的数据根由组合层显式绑定（`bs.DATA_DIR`），模型不再有隐式全局根。
	# 把绑定根指到 tmp_path 就隔离了真实读写的账号/状态文件，且走的是生产解析链。
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	monkeypatch.setattr(health_service, 'NEWAPI_HEALTH_FILE', tmp_path / 'newapi_health.json')
	# 静态资源根指向临时目录：不碰仓库里主服务正在使用的 frontend/dist
	monkeypatch.setattr(bs, 'FRONTEND_DIST', tmp_path / 'dist')
	monkeypatch.setattr(bs, 'LEGACY_INDEX', tmp_path / 'templates' / 'index.html')
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'py07-fake-user')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'py07-fake-pass')
	usage_service.reset_cache()
	health_service.reset_cache()
	bs.active_tokens.clear()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	# 签到设置用一份新 dict：既有用例会就地改模块级 `checkin_settings`，本批用例要看到默认值
	monkeypatch.setattr(bs._checkin_service(), 'settings', {
		'agentrouter_auto': True, 'agentrouter_gap_min': 30, 'agentrouter_gap_max': 60, 'anyrouter_auto': True,
	})
	monkeypatch.setattr(bs._checkin_service(), 'checkin_state', {**bs._checkin_service().checkin_state, 'running': False, 'task': None, 'date': None,
		'total': 0, 'accounts': {}, 'order': [], 'current': None, 'next_at': None, 'logs': []})
	monkeypatch.setattr(bs._checkin_service(), 'anyrouter_state', {**bs._checkin_service().anyrouter_state, 'running': False, 'task': None,
		'date': None, 'total': 0, 'accounts': {}, 'logs': []})
	# 默认上游替身：WAF cookies 为空（所有 anyrouter 分支因此跳过）；其余出网调用由守卫兜底。
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])


@pytest.fixture
def py07_env(tmp_path, monkeypatch):
	"""PY-07 本模块夹具：隔离内容见 `apply_py07_env`。"""
	apply_py07_env(tmp_path, monkeypatch)
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()


def write_site(path: Path, site: bs.NewapiSite) -> None:
	path.write_text(json.dumps([site.model_dump()], ensure_ascii=False), encoding='utf-8')


def site(id='p7', label='P7', domain='https://p7.example', **kw) -> bs.NewapiSite:
	return bs.NewapiSite(id=id, label=label, domain=domain, **kw)


# ═══════════════════════════════════════════════════════════════════════════
# PY07-A：52 条基线路由（注册集合 / 方法 / handler / 分发）
# ═══════════════════════════════════════════════════════════════════════════

# PY-00 的静态清单（docs/reports/PY-00-2026-09-24/routes-baseline.json），按注册顺序：
# (method, 路径, handler 名, PY 批次)。总数必须 52（API 50 + 页面 2）。
BASELINE_ROUTES = [
	('POST', '/api/login', 'login', 'PY-01'),
	('POST', '/api/logout', 'logout', 'PY-01'),
	('GET', '/api/check-auth', 'check_auth', 'PY-01'),
	('GET', '/api/waf/warmup', 'waf_warmup', 'PY-03'),
	('GET', '/', 'index', 'PY-07'),
	('GET', '/api/config', 'get_config', 'PY-02'),
	('POST', '/api/config', 'save_config', 'PY-02'),
	('POST', '/api/query', 'query', 'PY-06'),
	('POST', '/api/checkin', 'checkin', 'PY-05'),
	('GET', '/api/token/accounts', 'get_token_accounts', 'PY-02'),
	('POST', '/api/token/accounts', 'save_token_accounts', 'PY-02'),
	('POST', '/api/token/query', 'query_with_token', 'PY-06'),
	('POST', '/api/token/checkin', 'checkin_with_token', 'PY-05'),
	('GET', '/api/login-accounts/accounts', 'get_login_accounts', 'PY-02'),
	('POST', '/api/login-accounts/accounts', 'save_login_accounts', 'PY-02'),
	('POST', '/api/login-accounts/query', 'query_login_accounts', 'PY-06'),
	('POST', '/api/login-accounts/checkin/fast', 'login_checkin_fast', 'PY-05'),
	('POST', '/api/login-accounts/checkin/start', 'login_checkin_start', 'PY-05'),
	('POST', '/api/login-accounts/checkin/stop', 'login_checkin_stop', 'PY-05'),
	('GET', '/api/login-accounts/checkin/status', 'login_checkin_status', 'PY-05'),
	('GET', '/api/checkin/settings', 'get_checkin_settings', 'PY-05'),
	('POST', '/api/checkin/settings', 'update_checkin_settings', 'PY-05'),
	('GET', '/api/login-accounts/balances', 'login_accounts_balances', 'PY-06'),
	('POST', '/api/anyrouter/checkin/start', 'anyrouter_checkin_start', 'PY-05'),
	('GET', '/api/anyrouter/checkin/status', 'anyrouter_checkin_status', 'PY-05'),
	('GET', '/api/anyrouter/cookie-status', 'anyrouter_cookie_status', 'PY-05'),
	('POST', '/api/anyrouter/renew', 'anyrouter_renew', 'PY-05'),
	('GET', '/api/sites', 'get_sites', 'PY-02'),
	('POST', '/api/sites', 'save_sites', 'PY-02'),
	('POST', '/api/sites/probe', 'probe_site', 'PY-02'),
	('GET', '/api/site/{site_id}/accounts', 'get_site_accounts', 'PY-02'),
	('POST', '/api/site/{site_id}/accounts', 'post_site_accounts', 'PY-02'),
	('POST', '/api/site/{site_id}/query', 'query_site', 'PY-06'),
	('POST', '/api/site/{site_id}/checkin/start', 'site_checkin_start', 'PY-05'),
	('GET', '/api/site/{site_id}/turnstile', 'site_turnstile', 'PY-05'),
	('GET', '/api/sites/health', 'sites_health', 'PY-06'),
	('GET', '/api/site/{site_id}/checkin/status', 'site_checkin_status', 'PY-05'),
	('POST', '/api/site/{site_id}/checkin/confirm', 'site_checkin_confirm', 'PY-05'),
	('POST', '/api/site/{site_id}/checkin/cookie', 'site_cookie_checkin', 'PY-05'),
	('POST', '/api/site/{site_id}/checkin/sync', 'site_checkin_sync', 'PY-05'),
	('GET', '/api/site/{site_id}/checkin/info', 'site_checkin_info_all', 'PY-05'),
	('POST', '/api/keys/list', 'keys_list', 'PY-04'),
	('POST', '/api/keys/create', 'keys_create', 'PY-04'),
	('POST', '/api/keys/delete', 'keys_delete', 'PY-04'),
	('POST', '/api/monitor/start', 'monitor_start', 'PY-06'),
	('POST', '/api/monitor/stop', 'monitor_stop', 'PY-06'),
	('GET', '/api/monitor/status', 'monitor_status', 'PY-06'),
	('GET', '/api/usage/today', 'get_today_usage', 'PY-06'),
	('GET', '/api/usage/history', 'get_usage_history', 'PY-06'),
	('POST', '/api/usage/snapshot', 'manual_snapshot', 'PY-06'),
	('GET', '/api/system/proxy-info', 'get_proxy_info', 'PY-07'),
	('GET', '/{full_path:path}', 'frontend_catch_all', 'PY-07'),
]

PY07_ROUTES = [r for r in BASELINE_ROUTES if r[3] == 'PY-07']
FRAMEWORK_PATHS = {'/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc'}
SITE_ID = 'p7'


def _canonical_path(path: str) -> str:
	"""把探针用的具体路径还原成基线里的模板路径。"""
	if path == '/probe-spa-route':
		return '/{full_path:path}'
	return path.replace(f'/api/site/{SITE_ID}/', '/api/site/{site_id}/')


def explicit_api_routes():
	from fastapi.routing import APIRoute

	return [r for r in bs.app.routes if isinstance(r, APIRoute) and r.path not in FRAMEWORK_PATHS]


def test_PY07A_五十二条基线路由的注册集合方法与handler():
	"""52 条显式路由逐条对上 PY-00 基线：数量、方法、路径、handler 名、相对顺序、无重复。"""
	routes = explicit_api_routes()
	assert len(routes) == 52, f'显式路由必须仍是 52 条（50 API + 2 页面），实际 {len(routes)}'
	assert len(BASELINE_ROUTES) == 52

	got = [(sorted(r.methods)[0], r.path, r.endpoint.__name__) for r in routes]
	want = [(m, p, h) for m, p, h, _batch in BASELINE_ROUTES]
	assert got == want, f'路由集合/顺序/handler 与基线不一致：\n期望 {want}\n实际 {got}'

	# 批次计数与规格 §2 一致：PY-01:3 / PY-02:11 / PY-03:1 / PY-04:3 / PY-05:19 / PY-06:12 / PY-07:3
	counts: dict[str, int] = {}
	for _m, _p, _h, batch in BASELINE_ROUTES:
		counts[batch] = counts.get(batch, 0) + 1
	assert counts == {'PY-01': 3, 'PY-02': 11, 'PY-03': 1, 'PY-04': 3, 'PY-05': 19, 'PY-06': 12, 'PY-07': 3}
	assert sum(counts.values()) == 52

	# catch-all 必须最后注册：FastAPI 按注册顺序匹配，提前注册会吃掉全部 /api/*
	assert routes[-1].path == '/{full_path:path}', f'catch-all 不是最后一条：{routes[-1].path}'

	# 无重复鉴权路由：三条鉴权路径各注册一次，且实现都来自 backend.api.auth
	from backend.api import auth as auth_api

	auth_paths = ['/api/login', '/api/logout', '/api/check-auth']
	for path in auth_paths:
		hits = [r for r in routes if r.path == path]
		assert len(hits) == 1, f'鉴权路由重复注册：{path} × {len(hits)}'
		assert hits[0].endpoint is getattr(auth_api, hits[0].endpoint.__name__), '鉴权 handler 不是 backend.api.auth 的实现'
	auth_endpoints = {id(r.endpoint) for r in routes if r.endpoint.__module__ == 'backend.api.auth'}
	assert len(auth_endpoints) == 3, f'backend.api.auth 只应提供这三条路由，实际 {len(auth_endpoints)}'

	# 方法语义：GET 打到只注册 POST 的 /api 路径 → catch-all 的 JSON 404（基线行为）；
	# 非 GET 方法打到只注册 GET 的路径 → 405 Method Not Allowed。
	h = auth_headers()

	async def scenario(http):
		post_only = await _req(http, 'get', '/api/sites/probe', headers=h, step='GET /api/sites/probe')
		get_only = await _req(http, 'post', '/api/sites/health', headers=h, step='POST /api/sites/health')
		return post_only, get_only

	post_only, get_only = run_http(scenario)
	assert post_only.status_code == 404 and post_only.json() == {'success': False, 'error': '未知接口: /api/sites/probe'}
	assert get_only.status_code == 405


def test_PY07A_五十二条路由的真实HTTP分发到已迁移实现(py07_env, monkeypatch):
	"""各域实现换成探针后逐条经真实 HTTP 打一次：响应必须来自已迁移的实现。

	入口 handler 全是薄转发，因此替换目标实现后响应体变成探针值；若某条路由还挂着旧内联
	实现或另一份拷贝，这里会失败 —— 「字符串里没有 import balance_server」不会让本用例变绿。
	"""
	from backend import checkin as checkin_domain
	from backend import monitor as monitor_domain
	from backend import query as query_domain
	from backend import static_site as static_site_domain
	from backend import system as system_domain
	from backend import usage_schedule as usage_domain
	from backend.repositories import settings as settings_repo
	from backend.services import accounts as accounts_service
	from backend.services import auth as auth_service

	calls: list = []

	# 先签发真实令牌（真实 issue_token 写进 active_tokens），之后才开始打桩：
	# 否则替换 issue_token 以后签发的「令牌」并不在 active_tokens 里，会被中间件判为过期。
	h = auth_headers()

	def make_probe(name):
		async def probe(*args, **kwargs):
			calls.append(name)
			return {'probe': name}

		return probe

	def make_sync_probe(name):
		"""同步实现的探针：入口薄包装直接 `return <实现>(...)`，不 await（与生产同形）。"""
		def probe(*args, **kwargs):
			calls.append(name)
			return {'probe': name}

		return probe

	# ── PY-01：三条鉴权路由打 backend.services.auth 的探针 ──
	def probe_issue_token(_tokens):
		calls.append('issue_token')
		return 'probe-token'

	def probe_revoke_token(_tokens, _auth):
		calls.append('revoke_token')

	def probe_is_authenticated(_tokens, _auth):
		calls.append('is_authenticated')
		return 'PROBE-AUTH'

	monkeypatch.setattr(auth_service, 'issue_token', probe_issue_token)
	monkeypatch.setattr(auth_service, 'revoke_token', probe_revoke_token)
	monkeypatch.setattr(auth_service, 'is_authenticated', probe_is_authenticated)

	# ── PY-02：11 条打仓储/账号服务探针 ──
	monkeypatch.setattr(settings_repo, 'read_config', make_sync_probe('read_config'))
	monkeypatch.setattr(settings_repo, 'write_config', make_sync_probe('write_config'))
	for name in ('token_accounts_payload', 'save_token_accounts', 'login_accounts_payload',
	             'save_login_accounts', 'sites_payload', 'save_sites',
	             'site_accounts_payload', 'save_site_accounts'):
		monkeypatch.setattr(accounts_service, name, make_sync_probe(name))
	monkeypatch.setattr(accounts_service, 'probe_site', make_probe('probe_site'))

	# ── PY-03 / PY-07：各自的实现模块 ──
	monkeypatch.setattr(upstream, 'waf_warmup', make_probe('waf_warmup'))
	monkeypatch.setattr(system_domain, 'proxy_info', make_probe('proxy_info'))

	async def probe_index(dist, legacy):
		calls.append('index_response')
		return '<probe>index_response</probe>'

	async def probe_catch_all(full_path, dist, legacy):
		calls.append('catch_all_response')
		return {'probe': 'catch_all_response'}

	monkeypatch.setattr(static_site_domain, 'index_response', probe_index)
	monkeypatch.setattr(static_site_domain, 'catch_all_response', probe_catch_all)

	# ── PY-04：三条密钥路由调用的**服务实例方法**（R04-d：`_SERVICE_*` 槽位已删除，
	#     路由取 `app.state.keys_service`；替换实例方法等于替换「路由实际调用的实现」）──
	keys_svc = bs._keys_service()
	for probe_name in ('keys_list', 'keys_create', 'keys_delete'):
		monkeypatch.setattr(keys_svc, probe_name, make_probe(probe_name))

	# ── PY-05：19 条签到路由（17 条转发 + 2 条旧桶编排走入口的依赖探针）──
	for name in ('login_checkin_fast', 'login_checkin_start', 'login_checkin_stop', 'login_checkin_status',
	             'get_checkin_settings', 'update_checkin_settings', 'anyrouter_checkin_start',
	             'anyrouter_checkin_status', 'anyrouter_cookie_status', 'anyrouter_renew',
	             'site_checkin_start', 'site_turnstile', 'site_checkin_status', 'site_checkin_confirm',
	             'site_cookie_checkin', 'site_checkin_sync', 'site_checkin_info_all'):
		monkeypatch.setattr(checkin_domain, name, make_probe(name))

	async def probe_batch(accounts, work, semaphore_size):
		calls.append('run_batch_checkin')
		return [await work(a) for a in accounts]

	monkeypatch.setattr(checkin_domain, 'run_batch_checkin', probe_batch)
	# 旧桶两条签到在 WAF cookies 为空时会提前返回业务失败、走不到批量编排；这里给一份替身 cookie。
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'probe-waf'}))

	async def probe_sign_in(acc, waf):
		return {'name': acc.name, 'success': True, 'message': '探针', 'already_signed': False}

	async def probe_sign_in_with_token(acc, waf):
		return {'name': acc.name, 'success': True, 'message': '探针', 'already_signed': True}

	monkeypatch.setattr(bs, 'sign_in', probe_sign_in)
	monkeypatch.setattr(bs, 'sign_in_with_token', probe_sign_in_with_token)

	# ── PY-06：5 条查询 + 1 条健康 + 3 条监控 + 3 条用量 ──
	for name in ('query', 'query_with_token', 'query_login_accounts', 'login_accounts_balances',
	             'query_site', 'sites_health'):
		monkeypatch.setattr(query_domain, name, make_probe(name))
	for name in ('monitor_start', 'monitor_stop', 'monitor_status'):
		monkeypatch.setattr(monitor_domain, name, make_probe(name))
	for name in ('get_today_usage', 'get_usage_history', 'manual_snapshot'):
		monkeypatch.setattr(usage_domain, name, make_probe(name))

	s = site()
	write_site(bs.NEWAPI_SITES_FILE, s)

	# (method, 路径, 请求体, 期望来源)：forwarder 一律断言响应体 == 探针返回值
	plan = [
		('post', '/api/login', {'username': 'py07-fake-user', 'password': 'py07-fake-pass'}, 'auth:issue_token'),
		('post', '/api/logout', None, 'auth:revoke_token'),
		('get', '/api/check-auth', None, 'auth:is_authenticated'),
		('get', '/api/waf/warmup', None, 'waf_warmup'),
		('get', '/', None, 'index_response'),
		('get', '/api/config', None, 'read_config'),
		('post', '/api/config', {'accounts': []}, 'write_config'),
		('post', '/api/query', {'accounts': []}, 'query'),
		('post', '/api/checkin', {'accounts': []}, 'run_batch_checkin'),
		('get', '/api/token/accounts', None, 'token_accounts_payload'),
		('post', '/api/token/accounts', {'accounts': []}, 'save_token_accounts'),
		('post', '/api/token/query', {'accounts': []}, 'query_with_token'),
		('post', '/api/token/checkin', {'accounts': [{'name': 't1', 'access_token': 'a', 'user_id': '1'}]}, 'run_batch_checkin'),
		('get', '/api/login-accounts/accounts', None, 'login_accounts_payload'),
		('post', '/api/login-accounts/accounts', {'accounts': []}, 'save_login_accounts'),
		('post', '/api/login-accounts/query', None, 'query_login_accounts'),
		('post', '/api/login-accounts/checkin/fast', None, 'login_checkin_fast'),
		('post', '/api/login-accounts/checkin/start', None, 'login_checkin_start'),
		('post', '/api/login-accounts/checkin/stop', None, 'login_checkin_stop'),
		('get', '/api/login-accounts/checkin/status', None, 'login_checkin_status'),
		('get', '/api/checkin/settings', None, 'get_checkin_settings'),
		('post', '/api/checkin/settings', {}, 'update_checkin_settings'),
		('get', '/api/login-accounts/balances', None, 'login_accounts_balances'),
		('post', '/api/anyrouter/checkin/start', None, 'anyrouter_checkin_start'),
		('get', '/api/anyrouter/checkin/status', None, 'anyrouter_checkin_status'),
		('get', '/api/anyrouter/cookie-status', None, 'anyrouter_cookie_status'),
		('post', '/api/anyrouter/renew', {}, 'anyrouter_renew'),
		('get', '/api/sites', None, 'sites_payload'),
		('post', '/api/sites', {'sites': []}, 'save_sites'),
		('post', '/api/sites/probe', {'domain': 'https://probe.example'}, 'probe_site'),
		('get', '/api/site/p7/accounts', None, 'site_accounts_payload'),
		('post', '/api/site/p7/accounts', {'accounts': []}, 'save_site_accounts'),
		('post', '/api/site/p7/query', None, 'query_site'),
		('post', '/api/site/p7/checkin/start', None, 'site_checkin_start'),
		('get', '/api/site/p7/turnstile', None, 'site_turnstile'),
		('get', '/api/sites/health', None, 'sites_health'),
		('get', '/api/site/p7/checkin/status', None, 'site_checkin_status'),
		('post', '/api/site/p7/checkin/confirm', {'confirmed': []}, 'site_checkin_confirm'),
		('post', '/api/site/p7/checkin/cookie', {'name': 'ck', 'turnstile': 'T'}, 'site_cookie_checkin'),
		('post', '/api/site/p7/checkin/sync', {}, 'site_checkin_sync'),
		('get', '/api/site/p7/checkin/info', None, 'site_checkin_info_all'),
		('post', '/api/keys/list', {}, 'keys_list'),
		('post', '/api/keys/create', {}, 'keys_create'),
		('post', '/api/keys/delete', {}, 'keys_delete'),
		('post', '/api/monitor/start', {'accounts': [], 'email': {
			'smtp_server': 's', 'email_user': 'u', 'email_pass': 'p', 'email_to': 'e'}}, 'monitor_start'),
		('post', '/api/monitor/stop', None, 'monitor_stop'),
		('get', '/api/monitor/status', None, 'monitor_status'),
		('get', '/api/usage/today', None, 'get_today_usage'),
		('get', '/api/usage/history', None, 'get_usage_history'),
		('post', '/api/usage/snapshot', None, 'manual_snapshot'),
		('get', '/api/system/proxy-info', None, 'proxy_info'),
		('get', '/probe-spa-route', None, 'catch_all_response'),
	]
	assert len(plan) == 52, f'探针计划必须覆盖全部 52 条路由，实际 {len(plan)}'
	assert [_canonical_path(p) for _m, p, _b, _w in plan] == [p for _m, p, _h, _b in BASELINE_ROUTES], (
		'探针计划的路径与顺序必须与 52 条基线逐条对应'
	)

	async def scenario(http):
		out = []
		for method, url, body, want in plan:
			kwargs = {'json': body} if body is not None else {}
			before = len(calls)
			resp = await _req(http, method, url, headers=h, step=f'{method.upper()} {url}', **kwargs)
			assert resp.status_code == 200, f'{method.upper()} {url} 状态码 {resp.status_code}: {resp.text}'
			# 记下这一步触发的调用（在请求结束的瞬间取，避免事后 calls[-1] 已被后续步骤覆盖）
			out.append((method, url, want, resp, calls[before:]))
		return out

	results = run_http(scenario)
	for method, url, want, resp, step_calls in results:
		step = f'{method.upper()} {url}'
		if want.startswith('auth:'):
			# 鉴权三条：断言响应体现探针输出 / 探针被调用
			probe_name = want.split(':', 1)[1]
			assert probe_name in step_calls, f'{step} 没有走到 backend.services.auth.{probe_name}：{step_calls}'
			if probe_name == 'issue_token':
				assert resp.json() == {'success': True, 'token': 'probe-token'}, step
			elif probe_name == 'is_authenticated':
				assert resp.json() == {'authenticated': 'PROBE-AUTH'}, step
			else:
				assert resp.json() == {'success': True}, step
		elif want == 'run_batch_checkin':
			assert step_calls == ['run_batch_checkin'], f'{step} 没走 backend.checkin 的批量编排：{step_calls}'
			payload = resp.json()
			assert payload['success'] is True, step
			assert payload['summary']['total'] == len(payload['results']), step
		elif want == 'index_response':
			assert resp.text == '<probe>index_response</probe>', f'{step} 未分发到 backend.static_site：{resp.text[:80]}'
			assert 'index_response' in step_calls, f'{step} 调用记录里没有 index_response：{step_calls}'
		else:
			assert resp.json() == {'probe': want}, f'{step} 未分发到已迁移实现 {want}：{resp.json()}'
			assert step_calls == [want], f'{step} 调用记录 {step_calls} 与期望 {want} 不一致'


# ═══════════════════════════════════════════════════════════════════════════
# PY07-B：静态资源、SPA 回退、越界路径与 404/503 基线
# ═══════════════════════════════════════════════════════════════════════════


def _make_dist(root: Path) -> Path:
	"""造一个最小构建产物：index.html + assets/app.js。"""
	dist = root / 'dist'
	(dist / 'assets').mkdir(parents=True, exist_ok=True)
	(dist / 'index.html').write_text('<html>DIST-INDEX</html>', encoding='utf-8')
	(dist / 'assets' / 'app.js').write_text('console.log("dist")', encoding='utf-8')
	return dist


def test_PY07B_有构建产物时静态文件SPA回退与边界(py07_env):
	"""有 dist：真实文件直接返回，深链接回退 index.html，未知 API 是 JSON 404，越界不返回文件。"""
	dist = _make_dist(py07_env)
	secret = py07_env / 'secret.txt'
	secret.write_text('TOP-SECRET', encoding='utf-8')
	# 相对 dist 的越界目标：../secret.txt
	h = auth_headers()

	async def scenario(http):
		async def get(path):
			return await _req(http, 'get', path, headers=h, step=f'GET {path}')

		return {
			'index': await get('/'),
			'asset': await get('/assets/app.js'),
			'spa': await get('/dashboard/settings/1'),
			'spa_nested': await get('/accounts/agentrouter/0'),
			'unknown_api': await get('/api/nope/nope'),
			'api_root': await get('/api'),
			'asset_missing': await get('/assets/missing.js'),
		}

	out = run_http(scenario)
	assert out['index'].status_code == 200 and out['index'].text == '<html>DIST-INDEX</html>'
	assert out['asset'].status_code == 200 and out['asset'].text == 'console.log("dist")'
	assert out['spa'].status_code == 200 and out['spa'].text == '<html>DIST-INDEX</html>', '深链接必须回退 index.html'
	assert out['spa_nested'].text == '<html>DIST-INDEX</html>'
	assert out['unknown_api'].status_code == 404
	assert out['unknown_api'].json() == {'success': False, 'error': '未知接口: /api/nope/nope'}, '未知 API 保留 JSON 404'
	assert out['api_root'].json() == {'success': False, 'error': '未知接口: /api'}
	assert out['asset_missing'].text == '<html>DIST-INDEX</html>', 'dist 里没有的文件走 SPA 回退，不是 404'

	# 越界路径：解析后不在 dist 内 → 绝不返回文件（访问边界不放宽）
	direct = asyncio.run(bs.frontend_catch_all('../secret.txt'))
	assert not hasattr(direct, 'path'), '越界路径不得返回 FileResponse'
	assert direct.body.decode('utf-8') == '<html>DIST-INDEX</html>'
	deep = asyncio.run(bs.frontend_catch_all('../../secret.txt'))
	assert not hasattr(deep, 'path')
	assert 'TOP-SECRET' not in deep.body.decode('utf-8')

	# 经真实 HTTP 的编码形式越界（%2e%2e = ..）：不能读到 dist 之外的文件
	async def traversal(http):
		return await _req(http, 'get', '/%2e%2e/secret.txt', headers=h, step='GET /%2e%2e/secret.txt')

	traversal_resp = run_http(traversal)
	assert 'TOP-SECRET' not in traversal_resp.text, f'越界路径泄露了 dist 之外的文件：{traversal_resp.text[:120]}'
	assert traversal_resp.text == '<html>DIST-INDEX</html>'


def test_PY07B_旧模板回退与资源全缺失的503基线(py07_env):
	"""无 dist 有旧模板 → 回退旧模板；两者都缺 → `/` 503 提示页、其它路径 503 JSON；API 仍 JSON 404。"""
	h = auth_headers()
	legacy = py07_env / 'templates' / 'index.html'
	legacy.parent.mkdir(parents=True, exist_ok=True)
	legacy.write_text('<html>LEGACY-INDEX</html>', encoding='utf-8')

	async def legacy_scenario(http):
		async def get(path, hdrs):
			return await _req(http, 'get', path, headers=hdrs, step=f'GET {path}')

		return {
			'index': await get('/', {}),
			'spa': await get('/dashboard', {}),
			'asset': await get('/assets/app.js', {}),
			'unknown_api': await get('/api/nope', h),
		}

	out = run_http(legacy_scenario)
	assert out['index'].status_code == 200 and out['index'].text == '<html>LEGACY-INDEX</html>'
	assert out['spa'].text == '<html>LEGACY-INDEX</html>', '旧模板回退对深链接同样生效'
	assert out['asset'].text == '<html>LEGACY-INDEX</html>'
	assert out['unknown_api'].json() == {'success': False, 'error': '未知接口: /api/nope'}

	# 资源全缺失：dist 与旧模板都不存在
	legacy.unlink()

	async def missing_scenario(http):
		async def get(path, hdrs):
			return await _req(http, 'get', path, headers=hdrs, step=f'GET {path}')

		return {
			'index': await get('/', {}),
			'spa': await get('/dashboard', {}),
			'unknown_api': await get('/api/nope', h),
		}

	missing = run_http(missing_scenario)
	assert missing['index'].status_code == 503, '资源缺失时 `/` 按基线返回 503'
	assert '前端资源缺失' in missing['index'].text
	assert missing['spa'].status_code == 503
	assert missing['spa'].json() == {'success': False, 'error': '前端资源缺失'}
	assert missing['unknown_api'].status_code == 404, '资源缺失不影响未知 API 的 JSON 404'
	assert missing['unknown_api'].json() == {'success': False, 'error': '未知接口: /api/nope'}

	# 静态文件访问边界按「注册顺序最后」保证：已注册的 /api 路由不会被 catch-all 吃掉
	async def real_api(http):
		return await _req(http, 'get', '/api/sites', headers=h, step='GET /api/sites')

	real = run_http(real_api)
	assert real.status_code == 200 and 'sites' in real.json()


def test_PY07B_catch_all注册在最后且静态根来自注入路径(py07_env, monkeypatch):
	"""catch-all 是最后一条显式路由；静态根按入口模块名现读（可注入、不写死仓库路径）。"""
	from backend import static_site as static_site_domain

	routes = explicit_api_routes()
	assert routes[-1].path == '/{full_path:path}'
	assert routes[-1].endpoint.__name__ == 'frontend_catch_all'

	# 把入口的静态根换到另一个目录：frontend_index 必须跟着换（入口不缓存、不写死路径）
	other = py07_env / 'other-dist'
	monkeypatch.setattr(bs, 'FRONTEND_DIST', other)
	monkeypatch.setattr(bs, 'LEGACY_INDEX', py07_env / 'nope.html')
	assert bs.frontend_index() is None, '注入的静态根决定结果'

	other.mkdir(parents=True, exist_ok=True)
	(other / 'index.html').write_text('<html>OTHER-DIST</html>', encoding='utf-8')
	assert bs.frontend_index() == other / 'index.html'
	assert 'OTHER-DIST' in asyncio.run(bs.index())
	assert static_site_domain.frontend_index(other, py07_env / 'nope.html') == other / 'index.html'
