"""PY-06 场景证据：查询、监控、健康与用量调度（12 条路由）。

对应 `docs/acceptance/python-refactor.md` §11 的 PY06-A—PY06-F。设计要点：

- **走真实入口**：12 条路由都用入口 app 的真实 HTTP 路径（`bs.app` + `httpx.ASGITransport`
  跑在同一个事件循环里），不另建平行实现；
- **磁盘可见**：用量、健康、站点账号都落 tmp_path 后**重读文件**核对，不只断言内存；
- **离线**：conftest 的 curl_cffi/socket/DNS 守卫全程生效；所有上游调用、代理切换与
  SMTP 都是替身（`ExitRotator` 替身绝不碰本机 mihomo，`send_alert_email` 替身绝不发信）；
- **不睡生产级间隔**：轮换轮间等待归零、监控间隔取最小可推进值（1 秒），其余等待用受控事件；
- **不挂死**：所有等待都有界（`asyncio.wait_for` + 有界轮询），放行事件放在 `finally`；
  后台任务的等待一律等**任务句柄**，不等状态字段。
"""

import asyncio
import json
import threading
from datetime import datetime, timedelta

import httpx
import pytest

import backend.services.health as health_service
import backend.services.usage as usage_service
import backend.storage.json_store as json_store
import balance_server as bs


def _async_return(value):
	async def _coro(*args, **kwargs):
		return value

	return _coro


def _now() -> datetime:
	"""真实当前时间（与 `backend.services.usage` 的时钟一致）。"""
	return datetime.now()


def today() -> str:
	return _now().strftime('%Y-%m-%d')


def frozen_now() -> datetime:
	"""冻结到「今天早上 8 点」：日期与真实今天一致，时刻固定。

	`backend.services.usage` 直接 `from datetime import datetime`，它的「今天」永远是真实日期；
	入口侧的假时钟只影响 PY-06 自己的 `datetime.now()` 读取点。把假时钟的**日期**对齐真实今天，
	两条路径才会看到同一天（这也是迁移前的既有事实，不是本批引入）。
	"""
	return _now().replace(hour=8, minute=0, second=0, microsecond=0)


def read_usage_from_disk() -> dict:
	"""模拟重启：清掉用量内存缓存，从磁盘重读。"""
	usage_service.reset_cache()
	return usage_service.load_usage_data()


def read_health_from_disk() -> dict:
	"""模拟重启：清掉健康内存缓存，从磁盘重读。"""
	health_service.reset_cache()
	return health_service.load_newapi_health()


class Clock(datetime):
	"""可推进的假时钟（patch 到 `bs.datetime`；PY-06 的实现按入口名现读）。"""

	current = frozen_now()

	@classmethod
	def now(cls):
		return cls.current


class _NoRotator:
	"""不换出口的 ExitRotator 替身：不读 mihomo、不切节点、不探测。"""

	ip_count = 0
	current = 0

	async def start(self) -> bool:
		return False

	async def next_ip(self) -> None:
		return None

	async def restore(self) -> None:
		return None


def _raise_unpatched(name):
	def _fail(*args, **kwargs):
		raise AssertionError(f'用例未替身 {name}：PY-06 用例不得触碰真实上游/本机 mihomo')

	return _fail


@pytest.fixture
def py06_env(tmp_path, monkeypatch):
	"""PY-06 统一隔离：站点/账号/设置/用量/健康全部指到 tmp_path。

	刻意保留真实的状态对象（`monitor_state` 就地复位、轮换锁换成新 Lock 只为隔离独占），
	监控去重语义与「按名现读」必须打在真实字典/真实调用链上。
	"""
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'CONFIG_FILE', tmp_path / 'saved_config.json')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'new_accounts_config.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', tmp_path / 'agentrouter_accounts.json')
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	# R04-b：站点路径的数据根由组合层显式绑定（`bs.DATA_DIR`），模型不再有隐式全局根。
	# 把绑定根指到 tmp_path 就隔离了真实读写的账号/状态文件，且走的是生产解析链。
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	monkeypatch.setattr(health_service, 'NEWAPI_HEALTH_FILE', tmp_path / 'newapi_health.json')
	usage_service.reset_cache()
	health_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	bs._monitor_service().monitor_state.clear()
	bs._monitor_service().monitor_state.update({
		'running': False, 'task': None, 'config': None, 'last_check': None,
		'next_check': None, 'alerted_accounts': set(), 'logs': [],
	})
	monkeypatch.setattr(bs._query_service(), 'balances_query_lock', asyncio.Lock())
	monkeypatch.setattr(bs, 'datetime', Clock)
	Clock.current = frozen_now()
	# 默认替身：漏配时以明确断言失败，而不是去打真实上游 / 切真实节点。
	monkeypatch.setattr(bs, 'ExitRotator', _NoRotator)
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_COOLDOWN', 0)
	monkeypatch.setattr(bs, '_mihomo_call', _raise_unpatched('_mihomo_call'))
	monkeypatch.setattr(bs, '_mihomo_controller', _raise_unpatched('_mihomo_controller'))
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'py06-waf'}))
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	task = bs._monitor_service().monitor_state.get('task')
	bs._monitor_service().monitor_state['running'] = False
	bs._monitor_service().monitor_state['task'] = None
	if task is not None and not task.done():
		task.cancel()


def write_sites(path, sites):
	(path).write_text(json.dumps(sites, ensure_ascii=False), encoding='utf-8')


def site(id='s1', label='S1', domain='https://s1.example', **kw):
	return bs.NewapiSite(id=id, label=label, domain=domain, **kw)


def auth_headers() -> dict:
	"""签发本管理器登录令牌（走真实中间件校验路径，不是绕过鉴权）。"""
	from backend.services import auth as auth_service

	token = auth_service.issue_token(bs.active_tokens)
	return {'Authorization': f'Bearer {token}'}


HTTP_STEP_TIMEOUT = 20.0
HTTP_SCENARIO_TIMEOUT = 90.0


async def _req(http, method: str, url: str, *, headers: dict, step: str, **kwargs):
	"""发一次真实 HTTP 请求，有界等待；超时给出步骤名而不是静默挂起。"""
	call = getattr(http, method)(url, headers=headers, **kwargs)
	try:
		return await asyncio.wait_for(call, timeout=HTTP_STEP_TIMEOUT)
	except asyncio.TimeoutError:  # pragma: no cover - 只在真实回归时触发
		raise AssertionError(f'{step} 超时 {HTTP_STEP_TIMEOUT}s：真实 HTTP 入口没有在时限内返回') from None


def run_http(scenario):
	"""在**同一个事件循环**里用真实 ASGI 传输驱动入口 app。

	不用无 `with` 的 `TestClient`：那样每次请求都会新建事件循环，后台任务无法活过响应
	（PY-05 已记录该夹具缺陷与死锁复现）。这里只发 `http` scope、不进入 lifespan
	（因此不会启动每日调度器/补签任务），所有请求跑在同一个 `asyncio.run` 的循环里。
	"""

	async def _runner():
		deps = bs.app.state.app_deps
		startup, shutdown = deps.startup, deps.shutdown
		deps.startup = deps.shutdown = None  # no schedulers; retain the real resource lifecycle
		try:
			async with bs.app.router.lifespan_context(bs.app):
				transport = httpx.ASGITransport(app=bs.app)
				async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as http:
					return await scenario(http)
		finally:
			deps.startup, deps.shutdown = startup, shutdown

	return asyncio.run(asyncio.wait_for(_runner(), timeout=HTTP_SCENARIO_TIMEOUT))


async def _wait_until(predicate, *, timeout: float = 10.0, step: float = 0.01) -> None:
	"""有界轮询：条件在时限内不成立就是一次清晰的失败，不是挂起。"""
	loop = asyncio.get_running_loop()
	deadline = loop.time() + timeout
	while loop.time() < deadline:
		if predicate():
			return
		await asyncio.sleep(step)
	pytest.fail(f'{timeout}s 内条件未成立')


def _counting_writes(monkeypatch, path):
	writes: list[int] = []
	real = json_store.atomic_write_json

	def wrapper(written, data, *a, **kw):
		if str(written) == str(path):
			writes.append(1)
		return real(written, data, *a, **kw)

	monkeypatch.setattr(json_store, 'atomic_write_json', wrapper)
	return writes


def count_usage_writes(monkeypatch):
	"""统计用量文件的原子写次数；返回可变列表。"""
	return _counting_writes(monkeypatch, usage_service.USAGE_FILE)


def count_health_writes(monkeypatch):
	"""统计健康文件的原子写次数；返回可变列表。"""
	return _counting_writes(monkeypatch, health_service.NEWAPI_HEALTH_FILE)


# ═══════════════════════════════════════════════════════════════════════════
# PY06-A：5 类查询入口的成功 / 失败 / 慢账号；站点查询另含禁用与健康记录
# ═══════════════════════════════════════════════════════════════════════════


def test_PY06A_旧桶cookie查询入口成功失败慢账号(py06_env, monkeypatch):
	"""`POST /api/query`：一次请求内成功 / 失败 / 慢账号，响应与过滤与基线一致。"""
	h = auth_headers()
	waf = {'acw_tc': 'py06-waf'}
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return(waf))
	seen_cookies = []
	gate = {}

	async def fake_query(acc, cookies):
		seen_cookies.append((acc.name, cookies))
		if acc.name == 'slow':
			gate['started'].set()
			await gate['release'].wait()
			return {'name': acc.name, 'success': True, 'quota': 3.0, 'used': 1.0}
		if acc.name == 'bad':
			return {'name': acc.name, 'success': False, 'error': 'API 返回失败: token 无效'}
		return {'name': acc.name, 'success': True, 'quota': 10.0, 'used': 2.0}

	monkeypatch.setattr(bs, 'query_balance', fake_query)

	async def scenario(http):
		gate['started'], gate['release'] = asyncio.Event(), asyncio.Event()
		body = {'accounts': [
			{'name': 'ok', 'cookies': {'session': 's'}, 'api_user': '1'},
			{'name': 'bad', 'cookies': {'session': 's'}, 'api_user': '2'},
			{'name': 'slow', 'cookies': {'session': 's'}, 'api_user': '3'},
		]}
		task = asyncio.create_task(http.post('/api/query', json=body, headers=h))
		await _wait_until(lambda: gate['started'].is_set(), timeout=5)
		assert not task.done(), '慢账号还没返回，入口不该提前结束这次请求'
		gate['release'].set()
		r = await asyncio.wait_for(task, timeout=HTTP_STEP_TIMEOUT)
		assert r.status_code == 200, r.text
		return r.json()

	out = run_http(scenario)
	assert out['success'] is True
	assert [x['name'] for x in out['results']] == ['ok', 'bad', 'slow'], '结果保序'
	assert [x['success'] for x in out['results']] == [True, False, True]
	assert out['results'][1]['error'] == 'API 返回失败: token 无效', '失败原因按基线原样透传'
	assert out['summary'] == {
		'total_quota': 13.0, 'total_used': 3.0, 'account_count': 3, 'success_count': 2,
	}
	assert all(c is waf for _, c in seen_cookies), '入口取得的那份 WAF cookies 必须原样交给真实查询实现'


def test_PY06A_旧桶PAT查询入口显式与默认账号及空桶分支(py06_env, monkeypatch):
	"""`POST /api/token/query`：显式账号、缺省读文件、文件为空三种分支。"""
	h = auth_headers()
	calls = []

	async def fake_token_query(acc, cookies):
		calls.append(acc.name)
		if acc.name == 'tb':
			return {'name': acc.name, 'success': False, 'error': 'API 返回失败: 已过期'}
		return {'name': acc.name, 'success': True, 'quota': 5.0, 'used': 0.5}

	monkeypatch.setattr(bs, 'query_balance_with_token', fake_token_query)
	monkeypatch.setattr(bs, 'query_balance', _raise_unpatched('query_balance（PAT 入口不得走 cookie 实现）'))

	async def scenario(http):
		explicit = await _req(http, 'post', '/api/token/query', headers=h, step='PAT 显式账号', json={
			'accounts': [
				{'name': 'ta', 'access_token': 'x', 'user_id': '1'},
				{'name': 'tb', 'access_token': 'x', 'user_id': '2'},
			],
		})
		assert explicit.status_code == 200, explicit.text
		# 缺省：不带请求体（`req=None`）时从 new_accounts_config.json 读
		monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='tc', access_token='x', user_id='3')])
		default = await _req(http, 'post', '/api/token/query', headers=h, step='PAT 缺省账号')
		# 桶为空：同样不带请求体，账号文件为空
		monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])
		empty = await _req(http, 'post', '/api/token/query', headers=h, step='PAT 空桶')
		return explicit.json(), default.json(), empty.json()

	explicit, default, empty = run_http(scenario)
	assert [x['name'] for x in explicit['results']] == ['ta', 'tb']
	assert explicit['summary'] == {'total_quota': 5.0, 'total_used': 0.5, 'account_count': 2, 'success_count': 1}
	assert [x['name'] for x in default['results']] == ['tc'], '缺省分支读账号文件'
	assert empty == {'success': False, 'error': 'new_accounts_config.json 不存在或为空'}, '空桶分支与基线一致'
	assert calls == ['ta', 'tb', 'tc']


def test_PY06A_账密查询入口顺序执行成功失败慢账号(py06_env, monkeypatch):
	"""`POST /api/login-accounts/query`：顺序执行（不并发）、成功 / 失败 / 慢账号、空桶分支。"""
	h = auth_headers()
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [
		bs.LoginAccountItem(name='l_ok', username='u', password='p'),
		bs.LoginAccountItem(name='l_bad', username='u', password='p'),
		bs.LoginAccountItem(name='l_slow', username='u', password='p'),
	])
	state = {'in_flight': [], 'order': [], 'gate': {}}

	async def fake_login_query(acc):
		in_flight = state['in_flight']
		assert not in_flight, f'{acc.name} 与 {in_flight} 同时在跑：账密查询必须顺序执行（登录接口按 IP 限流）'
		in_flight.append(acc.name)
		try:
			if acc.name == 'l_slow':
				state['gate']['started'].set()
				await state['gate']['release'].wait()
				return {'name': acc.name, 'success': True, 'quota': 7.0, 'used': 1.0}
			if acc.name == 'l_bad':
				return {'name': acc.name, 'success': False, 'error': '登录失败: 用户已被封禁'}
			return {'name': acc.name, 'success': True, 'quota': 20.0, 'used': 5.0}
		finally:
			state['order'].append(acc.name)
			in_flight.remove(acc.name)

	monkeypatch.setattr(bs, 'query_balance_login', fake_login_query)

	async def scenario(http):
		state['gate'] = {'started': asyncio.Event(), 'release': asyncio.Event()}
		task = asyncio.create_task(http.post('/api/login-accounts/query', headers=h))
		await _wait_until(lambda: state['order'] == ['l_ok', 'l_bad'] and state['gate']['started'].is_set(), timeout=15)
		assert not task.done(), '慢账号未返回时入口不该提前结束'
		state['gate']['release'].set()
		r = await asyncio.wait_for(task, timeout=HTTP_STEP_TIMEOUT)
		assert r.status_code == 200, r.text
		return r.json()

	out = run_http(scenario)
	assert out['success'] is True
	assert [x['name'] for x in out['results']] == ['l_ok', 'l_bad', 'l_slow']
	assert out['summary'] == {'total_quota': 27.0, 'total_used': 6.0, 'account_count': 3, 'success_count': 2}

	# 空桶分支
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])

	async def scenario2(http):
		r = await _req(http, 'post', '/api/login-accounts/query', headers=h, step='账密空桶')
		return r.json()

	assert run_http(scenario2) == {'success': False, 'error': 'agentrouter_accounts.json 不存在或为空'}


def test_PY06A_账密余额入口成功失败慢账号与基线落盘(py06_env, monkeypatch):
	"""`GET /api/login-accounts/balances`：真实轮换调度 + 失败重登 + 慢账号 + 记账提交点。"""
	h = auth_headers()
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [
		bs.LoginAccountItem(name='b_ok', username='u', password='p'),
		bs.LoginAccountItem(name='b_bad', username='u', password='p'),
		bs.LoginAccountItem(name='b_slow', username='u', password='p'),
	])
	sessions = []
	gate = {}

	async def fake_session(acc, force=False):
		sessions.append(acc.name)
		return {'session': 'S-' + acc.name}, acc.name

	async def fake_balance(cookies, uid):
		if uid == 'b_bad':
			return None, 'HTTP 401'
		if uid == 'b_slow':
			if not gate['started'].is_set():
				gate['started'].set()
				await gate['release'].wait()
			return {'quota': 4.0, 'used': 1.5, 'username': 'x'}, None
		return {'quota': 2.0, 'used': 0.5, 'username': 'x'}, None

	monkeypatch.setattr(bs, '_agentrouter_session', fake_session)
	monkeypatch.setattr(bs, 'agentrouter_real_balance', fake_balance)

	async def scenario(http):
		gate['started'], gate['release'] = asyncio.Event(), asyncio.Event()
		task = asyncio.create_task(http.get('/api/login-accounts/balances', headers=h))
		await _wait_until(lambda: gate['started'].is_set(), timeout=10)
		assert not task.done(), '慢账号未返回时余额入口不该提前结束'
		gate['release'].set()
		r = await asyncio.wait_for(task, timeout=HTTP_STEP_TIMEOUT)
		assert r.status_code == 200, r.text
		# names 过滤：只查指定账号
		filtered = await _req(http, 'get', '/api/login-accounts/balances?names=b_ok', headers=h, step='余额 names 过滤')
		return r.json(), filtered.json()

	out, filtered = run_http(scenario)
	by = {x['name']: x for x in out['results']}
	assert by['b_ok']['success'] is True and by['b_ok']['quota'] == 2.0
	assert by['b_bad']['success'] is False and '401' in by['b_bad']['error']
	assert by['b_slow']['success'] is True and by['b_slow']['used'] == 1.5
	assert out['summary'] == {'total_quota': 6.0, 'total_used': 2.0, 'account_count': 3, 'success_count': 2}
	assert all('as_of' not in x for x in out['results']), '实时值不带 as_of'
	assert sessions.count('b_bad') == 2, 'session 失效（401）要重登一次再读'
	assert filtered['summary'] == {'total_quota': 2.0, 'total_used': 0.5, 'account_count': 1, 'success_count': 1}
	# 记账提交点：整批结束后一次 flush，磁盘可见（模拟重启后重读）
	day = read_usage_from_disk()[today()]
	assert set(day) == {'agentrouter:b_ok', 'agentrouter:b_slow'}, '失败账号不写基线'
	assert day['agentrouter:b_ok']['used0'] == 0.5 and day['agentrouter:b_slow']['quota'] == 4.0


def test_PY06A_站点查询入口成功失败慢账号与健康增量记录(py06_env, monkeypatch):
	"""`POST /api/site/{id}/query`：成功 / 失败 / 慢账号 + 禁用过滤 + 健康记录四个时点。"""
	h = auth_headers()
	s = site(id='qa', label='QA', domain='https://qa.example', concurrency=1)
	write_sites(py06_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='slow', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='off', access_token='t', user_id='2', disabled=True),
		bs.NewapiAccountItem(name='bad', access_token='t', user_id='3'),
		bs.NewapiAccountItem(name='ok', access_token='t', user_id='4'),
	])
	seen_progress = []
	gate = {}

	async def fake_balance(s_, acc):
		# 观察点在每个账号返回前：记录健康记录里的进度（禁用账号连一次都不该打）
		rec = bs.load_newapi_health()[s_.id]
		seen_progress.append((acc.name, rec['running'], rec['total'], len(rec['results'])))
		if acc.name == 'slow':
			gate['started'].set()
			await gate['release'].wait()
		if acc.name == 'bad':
			return {'name': acc.name, 'success': False, 'error': 'HTTP 401', 'reason': 'auth_rejected'}
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.25}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	async def scenario(http):
		gate['started'], gate['release'] = asyncio.Event(), asyncio.Event()
		task = asyncio.create_task(http.post(f'/api/site/{s.id}/query', headers=h))
		await _wait_until(lambda: gate['started'].is_set(), timeout=10)
		assert not task.done(), '慢账号未返回时站点查询不该提前结束'
		rec = bs.load_newapi_health()[s.id]
		assert rec['running'] is True and rec['total'] == 3 and rec['results'] == [], '慢账号期间健康记录是 running 且进度为 0'
		gate['release'].set()
		r = await asyncio.wait_for(task, timeout=HTTP_STEP_TIMEOUT)
		assert r.status_code == 200, r.text
		return r.json()

	out = run_http(scenario)
	assert [x['name'] for x in out['results']] == ['slow', 'bad', 'ok'], '禁用账号不出现在结果里'
	assert out['summary'] == {'total_quota': 2.0, 'total_used': 0.5, 'account_count': 3, 'success_count': 2}
	assert [n for n, *_ in seen_progress] == ['slow', 'bad', 'ok'], '禁用账号连一次上游请求都不该打'
	assert [p[3] for p in seen_progress] == [0, 1, 2], '每个账号查完就增量写一次健康记录'
	assert all(p[1] is True and p[2] == 3 for p in seen_progress), '查询期间 running=True、total 固定'
	# 健康记录落盘并可读回（清健康缓存后从磁盘重读）
	rec = read_health_from_disk()[s.id]
	assert rec['running'] is False and rec['total'] == 3
	assert [r['name'] for r in rec['results']] == ['slow', 'bad', 'ok']
	assert {r['name']: r['success'] for r in rec['results']} == {'slow': True, 'bad': False, 'ok': True}
	assert 'access_token' not in json.dumps(rec) and "'t'" not in json.dumps(rec), '凭据不落盘'


def test_PY06A_站点查询的禁用站点无账号与同名分支(py06_env, monkeypatch):
	"""`POST /api/site/{id}/query` 的四个拒绝分支：未知站点、站点禁用、无账号、账号同名。"""
	h = auth_headers()
	disabled = site(id='qd', label='QD', domain='https://qd.example', disabled=True)
	empty = site(id='qe', label='QE', domain='https://qe.example')
	dup = site(id='qu', label='QU', domain='https://qu.example')
	write_sites(py06_env / 'newapi_sites.json', [disabled.model_dump(), empty.model_dump(), dup.model_dump()])
	bs.save_newapi_accounts(disabled, [bs.NewapiAccountItem(name='x', access_token='t', user_id='1')])
	# 同名账号：`save_newapi_accounts` 会拒绝，只有遗留/外部改坏的账号文件才可能出现，
	# 因此这里直接写文件（与 `test_遗留同名账号配置不能启动签到` 同法）。
	(dup.accounts_path(data_dir=py06_env)).write_text(json.dumps([
		{'name': 'same', 'access_token': 't1', 'user_id': '1'},
		{'name': 'same', 'access_token': 't2', 'user_id': '2'},
	]), encoding='utf-8')
	calls = []
	monkeypatch.setattr(bs, 'query_balance_newapi', lambda s_, a: calls.append((s_.id, a.name)) and None)

	async def scenario(http):
		missing = await _req(http, 'post', '/api/site/nope/query', headers=h, step='未知站点')
		d = await _req(http, 'post', f'/api/site/{disabled.id}/query', headers=h, step='禁用站点')
		e = await _req(http, 'post', f'/api/site/{empty.id}/query', headers=h, step='无账号')
		u = await _req(http, 'post', f'/api/site/{dup.id}/query', headers=h, step='同名账号')
		return missing.json(), d.json(), e.json(), u.json()

	missing, d, e, u = run_http(scenario)
	assert missing == {'success': False, 'error': '站点 nope 不存在'}
	assert d == {'success': False, 'error': 'QD 已禁用'}
	assert e == {'success': False, 'error': '没有 QE 账号'}
	assert u['success'] is False and 'name 不能重复' in u['error']
	assert calls == [], '四个拒绝分支都不该打上游'
	health = read_health_from_disk()
	assert health[disabled.id]['error'] == 'QD 已禁用' and health[disabled.id]['running'] is False
	assert health[empty.id]['error'] == '没有 QE 账号'
	assert 'name 不能重复' in health[dup.id]['error']
	assert 'nope' not in health, '未知站点没有可记录的站点对象'
	assert 'success' not in health[disabled.id], '健康记录只存事实，不带入口响应字段'


def test_PY06A_站点健康读取与查询同源且可从磁盘恢复(py06_env, monkeypatch):
	"""`GET /api/sites/health`：事实来自同一个健康服务，且进程重启后可读盘恢复。"""
	h = auth_headers()
	s = site(id='qh', label='QH', domain='https://qh.example')
	write_sites(py06_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 2.0, 'used': 0.5}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	async def scenario(http):
		before = await _req(http, 'get', '/api/sites/health', headers=h, step='健康读取（查询前）')
		assert (await _req(http, 'post', f'/api/site/{s.id}/query', headers=h, step='触发一次查询')).status_code == 200
		after = await _req(http, 'get', '/api/sites/health', headers=h, step='健康读取（查询后）')
		return before.json(), after.json()

	before, after = run_http(scenario)
	assert before == {'success': True, 'health': {}}, '还没有任何结论时是空事实'
	assert after['success'] is True and after['health'][s.id]['running'] is False
	# 同一个事实来源：入口别名与服务缓存是同一个 dict，接口给的就是它
	assert bs._newapi_health is health_service._newapi_health
	in_memory = bs.load_newapi_health()
	assert after['health'] == in_memory, '接口返回的就是服务里那份事实'
	# 模拟重启：清内存缓存后从 newapi_health.json 读回同样的结论
	rec = read_health_from_disk()[s.id]
	assert rec['results'][0]['name'] == 'n' and rec['results'][0]['quota'] == 2.0
	assert read_health_from_disk() is health_service._newapi_health


def test_PY06A_旧专用账号不因本批新增disabled或健康持久化能力(py06_env, monkeypatch):
	"""不扩展旧专用账号（cookie/PAT/账密）的 disabled 与健康持久化能力。"""
	assert 'disabled' not in bs.AccountItem.model_fields, '旧桶 cookie 账号仍无统一停用字段'
	assert 'disabled' not in bs.TokenAccountItem.model_fields, '旧桶 PAT 账号仍无统一停用字段'
	assert 'disabled' not in bs.LoginAccountItem.model_fields, '账密账号仍无统一停用字段'
	assert 'disabled' in bs.NewapiAccountItem.model_fields, '通用站点账号本来就有（本批不改）'

	health_calls = []
	monkeypatch.setattr(bs, 'record_site_health', lambda *a, **k: health_calls.append(a))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [bs.AccountItem(name='c', cookies={'s': '1'}, api_user='1')])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='t', access_token='x', user_id='1')])
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='l', username='u', password='p')])

	async def ok_two(acc, cookies):
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	async def ok_one(acc):
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	monkeypatch.setattr(bs, 'query_balance', ok_two)
	monkeypatch.setattr(bs, 'query_balance_with_token', ok_two)
	monkeypatch.setattr(bs, 'query_balance_login', ok_one)

	h = auth_headers()

	async def scenario(http):
		a = await _req(http, 'post', '/api/query', headers=h, step='cookie 查询', json={
			'accounts': [{'name': 'c', 'cookies': {'s': '1'}, 'api_user': '1'}],
		})
		b = await _req(http, 'post', '/api/token/query', headers=h, step='PAT 查询', json={
			'accounts': [{'name': 't', 'access_token': 'x', 'user_id': '1'}],
		})
		c = await _req(http, 'post', '/api/login-accounts/query', headers=h, step='账密查询')
		return a.json(), b.json(), c.json()

	run_http(scenario)
	assert health_calls == [], '旧专用账号的查询不写站点健康记录（健康只属于通用站点）'
	assert not (py06_env / 'newapi_health.json').exists(), '没有站点参与就不该出现健康文件'


# ═══════════════════════════════════════════════════════════════════════════
# PY06-B：同站多账号、跨站同名、两次不同 used 观测
# ═══════════════════════════════════════════════════════════════════════════


def test_PY06B_跨站同名与两次观测的used0基线(py06_env, monkeypatch):
	"""同站多账号 + 跨站同名 + 两次不同 used 观测：used/quota 更新、used0 不变、归属不串。"""
	sa = site(id='a', label='A', domain='https://a.example')
	sb = site(id='b', label='B', domain='https://b.example')
	write_sites(py06_env / 'newapi_sites.json', [sa.model_dump(), sb.model_dump()])
	bs.save_newapi_accounts(sa, [
		bs.NewapiAccountItem(name='same', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='second', access_token='t', user_id='2'),
		bs.NewapiAccountItem(name='off', access_token='t', user_id='3', disabled=True),
	])
	bs.save_newapi_accounts(sb, [bs.NewapiAccountItem(name='same', access_token='t', user_id='9')])
	observations = {
		('a', 'same'): (1.0, 10.0),
		('a', 'second'): (5.0, 50.0),
		('b', 'same'): (100.0, 200.0),
	}

	async def fake_balance(s_, acc):
		used, quota = observations[(s_.id, acc.name)]
		return {'name': acc.name, 'success': True, 'quota': quota, 'used': used}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	asyncio.run(bs.take_daily_snapshot())
	day = read_usage_from_disk()[today()]
	assert set(day) == {'a:same', 'a:second', 'b:same'}, '禁用账号不入快照；跨站同名各记各的'
	assert day['a:same'] == {'used': 1.0, 'quota': 10.0, 'used0': 1.0, 'tier': 'public'}
	assert day['b:same'] == {'used': 100.0, 'quota': 200.0, 'used0': 100.0, 'tier': 'public'}, '跨站同名没有被 a 站覆盖'

	# 第二次观测：a 站余额变化（quota 变小、used 变大），b 站不动
	observations[('a', 'same')] = (2.5, 8.0)
	observations[('a', 'second')] = (5.5, 49.0)
	asyncio.run(bs.take_daily_snapshot())
	day = read_usage_from_disk()[today()]
	assert day['a:same']['used'] == 2.5 and day['a:same']['quota'] == 8.0, 'used/quota 跟最新观测更新'
	assert day['a:same']['used0'] == 1.0, 'used0 是当天基线，第二次观测不能覆盖'
	assert day['a:second']['used0'] == 5.0 and day['a:second']['used'] == 5.5
	assert day['b:same'] == {'used': 100.0, 'quota': 200.0, 'used0': 100.0, 'tier': 'public'}, 'b 站归属未被 a 站观测带动'
	# 出参按同一份 key 口径
	baseline = asyncio.run(bs.get_today_usage())['baseline']
	assert baseline['a:same'] == 1.0 and baseline['b:same'] == 100.0


def test_PY06B_禁用对象按既有口径过滤查询与用量出参(py06_env, monkeypatch):
	"""禁用账号/禁用站点：查询跳过、快照不写、用量出参再过滤一次。"""
	enabled = site(id='e', label='E', domain='https://e.example')
	disabled = site(id='d', label='D', domain='https://d.example', disabled=True)
	write_sites(py06_env / 'newapi_sites.json', [enabled.model_dump(), disabled.model_dump()])
	bs.save_newapi_accounts(enabled, [
		bs.NewapiAccountItem(name='ok', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='banned', access_token='t', user_id='2', disabled=True),
	])
	bs.save_newapi_accounts(disabled, [bs.NewapiAccountItem(name='x', access_token='t', user_id='9')])
	hits = []

	async def fake_balance(s_, acc):
		hits.append((s_.id, acc.name))
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	h = auth_headers()

	async def scenario(http):
		r = await _req(http, 'post', f'/api/site/{enabled.id}/query', headers=h, step='禁用过滤')
		return r.json()

	out = run_http(scenario)
	assert [x['name'] for x in out['results']] == ['ok']
	assert hits == [('e', 'ok')], '禁用账号与禁用站点都不打上游'

	# 历史快照里还留着禁用前的数据：出参必须再过滤一遍（/api/usage/today + history）
	day = today()
	bs.save_usage_data({day: {
		'e:ok': {'used': 1.0, 'quota': 2.0, 'used0': 1.0},
		'e:banned': {'used': 9.0, 'quota': 9.0, 'used0': 9.0},
		'd:x': {'used': 8.0, 'quota': 8.0, 'used0': 8.0},
	}})

	async def scenario2(http):
		t = await _req(http, 'get', '/api/usage/today', headers=h, step='今日基线')
		hi = await _req(http, 'get', '/api/usage/history', headers=h, step='历史')
		return t.json(), hi.json()

	baseline, history = run_http(scenario2)
	assert set(baseline['baseline']) == {'e:ok'}, '禁用账号与整站禁用都不进今日基线'
	assert set(history['history'][day]) == {'e:ok'}, '历史曲线同样过滤'


# ═══════════════════════════════════════════════════════════════════════════
# PY06-C：固定时钟、91 天历史、记账/裁剪/模拟重启
# ═══════════════════════════════════════════════════════════════════════════


def _history_of(days: int, frozen: datetime) -> dict:
	return {
		(frozen - timedelta(days=i)).strftime('%Y-%m-%d'): {
			'x:acct': {'used': float(i), 'quota': 10.0, 'used0': float(i), 'tier': 'public'},
		}
		for i in range(days)
	}


def test_PY06C_91天历史按保留规则裁剪并可模拟重启读回(py06_env, monkeypatch):
	"""固定时钟 + 91 天历史：记账路径裁剪到 90 天，不残留应删日期，重启后仍可读。"""
	frozen = frozen_now()
	Clock.current = frozen
	keep_dates = [(frozen - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(90)]
	drop_date = (frozen - timedelta(days=90)).strftime('%Y-%m-%d')
	stamp = frozen.strftime('%Y-%m-%d')
	assert stamp == today(), '假时钟日期必须与用量服务的真实“今天”一致，否则核对的不是同一天'

	usage_service.reset_cache()
	bs.save_usage_data(_history_of(91, frozen))
	assert len(json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8'))) == 91

	# 记账一次：内存合并 + 就地裁剪（保留最近 90 天）
	bs.record_account_usage('x', 'acct', 99.0, 5.0)
	bs._final_usage_flush()
	disk = json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8'))
	assert drop_date not in disk, '第 91 天（最旧）必须被裁掉，不能只靠接口截断'
	assert set(disk) == set(keep_dates), '保留项恰为最近 90 天，没有残留的应删日期'
	assert disk[stamp]['x:acct'] == {'used': 99.0, 'quota': 5.0, 'used0': 0.0, 'tier': 'public'}, (
		'当天 used 更新、used0 仍是当天第一次的观测'
	)

	# 模拟重启：清内存缓存后从磁盘重读，确认数据与基线都在
	reloaded = read_usage_from_disk()
	assert set(reloaded) == set(keep_dates)
	assert reloaded[stamp]['x:acct']['used0'] == 0.0

	# 接口侧：历史 90 天、今日基线按 used0
	base = asyncio.run(bs.get_today_usage())
	assert base['date'] == stamp and base['baseline'] == {'x:acct': 0.0}
	history = asyncio.run(bs.get_usage_history())
	assert len(history['history']) == 90 and drop_date not in history['history']


def test_PY06C_快照路径同样按90天裁剪且不覆盖当天已有基线(py06_env, monkeypatch):
	"""快照路径的裁剪规则与记账一致（都是 90 天），且合并而非覆盖当天条目。"""
	frozen = frozen_now()
	Clock.current = frozen
	stamp = frozen.strftime('%Y-%m-%d')
	keep_dates = [(frozen - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(90)]
	drop_date = (frozen - timedelta(days=90)).strftime('%Y-%m-%d')
	usage_service.reset_cache()
	bs.save_usage_data(_history_of(91, frozen))
	# 当天已有一条签到过程写下的基线（Login 账号），快照不能把它覆盖掉
	loaded = bs.load_usage_data()
	loaded[stamp]['agentrouter:login'] = {'used': 7.0, 'quota': 70.0, 'used0': 7.0, 'tier': 'public'}
	bs.save_usage_data(loaded)

	s = site(id='c', label='C', domain='https://c.example')
	write_sites(py06_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.5}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)

	h = auth_headers()

	async def scenario(http):
		r = await _req(http, 'post', '/api/usage/snapshot', headers=h, step='手动快照')
		return r.json()

	assert run_http(scenario) == {'success': True, 'message': '快照已执行'}
	disk = json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8'))
	assert drop_date not in disk and len(disk) == 90, '快照路径同样裁到 90 天'
	assert set(disk[stamp]) == {'x:acct', 'agentrouter:login', 'c:n'}
	assert disk[stamp]['agentrouter:login']['used0'] == 7.0, '当天已有基线不被快照覆盖'
	assert disk[stamp]['c:n']['used0'] == 0.5
	assert disk[stamp]['x:acct']['used'] == 0.0, '历史条目原样保留'


# ═══════════════════════════════════════════════════════════════════════════
# PY06-D：一批 100 条用量记录、计数原子写与各异常边界
# ═══════════════════════════════════════════════════════════════════════════


def test_PY06D_账密余额100账号批次用量只写一次(py06_env, monkeypatch):
	"""100 个账号的余额批次：记账合并成一次原子写，不退回逐账号重写。"""
	h = auth_headers()
	accounts = [bs.LoginAccountItem(name=f'n{i:03d}', username='u', password='p') for i in range(100)]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: accounts)

	async def fake_session(acc, force=False):
		return {'session': 'S'}, acc.name

	async def fake_balance(cookies, uid):
		return {'quota': 1.0, 'used': 0.5, 'username': 'x'}, None

	monkeypatch.setattr(bs, '_agentrouter_session', fake_session)
	monkeypatch.setattr(bs, 'agentrouter_real_balance', fake_balance)
	writes = count_usage_writes(monkeypatch)

	async def scenario(http):
		r = await _req(http, 'get', '/api/login-accounts/balances', headers=h, step='100 账号余额批次')
		assert r.status_code == 200, r.text
		return r.json()

	out = run_http(scenario)
	assert out['summary'] == {'total_quota': 100.0, 'total_used': 50.0, 'account_count': 100, 'success_count': 100}
	assert len(writes) == 1, f'100 个账号的记账应合并成 1 次原子写，实际 {len(writes)} 次'
	disk = read_usage_from_disk()[today()]
	assert len(disk) == 100 and all(v['used0'] == 0.5 for v in disk.values())
	assert not list(py06_env.glob('*.tmp')), '原子写的临时文件不能留在数据目录里'
	assert json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8')), '落盘内容是完整 JSON'


def test_PY06D_站点快照100账号用量只写一次而健康按站点写(py06_env, monkeypatch):
	"""快照 100 个站点账号：用量域一次写、健康域按调用写 —— 两个域不是一个事务。"""
	frozen = frozen_now()
	Clock.current = frozen
	stamp = frozen.strftime('%Y-%m-%d')
	s = site(id='big', label='Big', domain='https://big.example')
	write_sites(py06_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name=f'n{i:03d}', access_token='t', user_id=str(i)) for i in range(100)
	])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])

	async def fake_balance(s_, acc):
		return {'name': acc.name, 'success': True, 'quota': 2.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance)
	usage_writes = count_usage_writes(monkeypatch)
	health_writes = count_health_writes(monkeypatch)

	h = auth_headers()

	async def scenario(http):
		r = await _req(http, 'post', '/api/usage/snapshot', headers=h, step='100 账号快照')
		assert r.status_code == 200, r.text
		return r.json()

	assert run_http(scenario)['success'] is True
	assert len(usage_writes) == 1, f'100 个账号的快照用量只写一次，实际 {len(usage_writes)} 次'
	assert len(health_writes) == 1, f'健康记录在该站点查询结束时写一次，实际 {len(health_writes)} 次'
	disk = json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8'))
	assert len(disk[stamp]) == 100
	rec = json.loads(health_service.NEWAPI_HEALTH_FILE.read_text(encoding='utf-8'))[s.id]
	assert rec['running'] is False and len(rec['results']) == 100, '健康结论是整批一次写'


def test_PY06D_批次取消与抛错时释放锁且不写半份文件(py06_env, monkeypatch):
	"""取消/异常边界：取消继续传播、轮换锁释放、没有「已确认但半写」的用量文件。"""
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [
		bs.LoginAccountItem(name='c1', username='u', password='p'),
		bs.LoginAccountItem(name='c2', username='u', password='p'),
	])
	gate = {}

	async def blocking(accounts, live):
		gate['entered'].set()
		await gate['release'].wait()
		return []

	monkeypatch.setattr(bs, '_query_login_balances', blocking)

	async def scenario():
		gate['entered'], gate['release'] = asyncio.Event(), asyncio.Event()
		lock = bs._query_service().balances_query_lock
		first = asyncio.create_task(bs.login_accounts_balances())
		await asyncio.wait_for(gate['entered'].wait(), timeout=5)
		assert lock.locked(), '轮换期间必须独占'
		first.cancel()
		cancelled = False
		try:
			await asyncio.wait_for(first, timeout=5)
		except asyncio.CancelledError:
			cancelled = True
		assert cancelled, '取消必须继续向外传播'
		assert not lock.locked(), '取消路径也要释放轮换独占'

	asyncio.run(scenario())

	# 异常边界：查询抛错照样传播、锁照样释放、同样不写文件
	async def boom(accounts, live):
		raise RuntimeError('上游炸了')

	monkeypatch.setattr(bs, '_query_login_balances', boom)

	async def scenario2():
		with pytest.raises(RuntimeError, match='上游炸了'):
			await bs.login_accounts_balances()
		return bs._query_service().balances_query_lock.locked()

	assert asyncio.run(scenario2()) is False
	assert not usage_service.USAGE_FILE.exists(), '没有确认过的条目就不该写出半份用量文件'


def test_PY06D_批次提前中止时已成功项仍然保存(py06_env, monkeypatch):
	"""中止（WAF 惩罚期）也是一次「批次结束」：已成功的条目必须落盘，且只写一次。"""
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [
		bs.LoginAccountItem(name=f'a{i}', username='u', password='p') for i in range(5)
	])

	async def partial(accounts, live):
		results = []
		for i, a in enumerate(accounts):
			if i < 2:
				results.append({'name': a.name, 'success': True, 'quota': 3.0, 'used': 1.0, 'username': 'x'})
			else:
				results.append({
					'name': a.name, 'success': False,
					'error': 'WAF 惩罚期（出口 IP 连续被拦），本次提前中止', 'message': '同上',
				})
		return results

	monkeypatch.setattr(bs, '_query_login_balances', partial)
	writes = count_usage_writes(monkeypatch)
	out = asyncio.run(bs.login_accounts_balances())
	assert out['summary']['success_count'] == 2 and out['summary']['account_count'] == 5
	assert len(writes) == 1, '中止路径同样只落盘一次'
	day = read_usage_from_disk()[today()]
	assert set(day) == {'agentrouter:a0', 'agentrouter:a1'}, '只保存已确认成功的条目'


# ═══════════════════════════════════════════════════════════════════════════
# PY06-E：监控启动 / 去重与恢复 / 停止；SMTP 在途时的显式规则
# ═══════════════════════════════════════════════════════════════════════════


def _monitor_request(accounts, *, interval_hours=6, threshold=10.0):
	return {
		'accounts': [{'name': a.name, 'cookies': a.cookies, 'api_user': a.api_user} for a in accounts],
		'email': {
			'smtp_server': 'smtp.example.invalid', 'email_user': 'fake@example.invalid',
			'email_pass': 'fake', 'email_to': 'ops@example.invalid',
		},
		'interval_hours': interval_hours,
		'threshold': threshold,
	}


def test_PY06E_监控启动低额度去重恢复再降低与停止(py06_env, monkeypatch):
	"""启动 → 低额度 → 再次检测（去重）→ 恢复 → 再降低 → 停止；账号范围不变。"""
	h = auth_headers()
	accounts = [bs.AccountItem(name='m1', cookies={'session': 's'}, api_user='1')]
	# 监控间隔取最小可推进值（1 秒/轮）；生产默认 6 小时，测试不睡生产级间隔
	req = _monitor_request(accounts, interval_hours=1 / 3600)
	quotas = [5.0, 5.0, 50.0, 5.0]
	rounds = {'n': 0}
	emails = []
	loader_calls = []

	def loader(name):
		def _load(*args, **kwargs):
			loader_calls.append(name)
			return []

		return _load

	async def fake_query(acc, waf):
		rounds['n'] += 1
		quota = quotas[min(rounds['n'], len(quotas)) - 1]
		if rounds['n'] >= len(quotas):
			bs._monitor_service().monitor_state['running'] = False  # 第 4 轮后收尾，用例不睡满一整轮
		return {'name': acc.name, 'success': True, 'quota': quota, 'used': 1.0}

	monkeypatch.setattr(bs, 'query_balance', fake_query)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))
	monkeypatch.setattr(bs, 'send_alert_email', lambda cfg, subject, body: emails.append((subject, body)))
	for name in ('load_cookie_accounts', 'load_token_accounts', 'load_login_accounts', 'load_newapi_sites'):
		monkeypatch.setattr(bs, name, loader(name))

	async def scenario(http):
		start = await _req(http, 'post', '/api/monitor/start', headers=h, step='监控启动', json=req)
		assert start.json() == {'success': True, 'message': '监控已启动'}
		task = bs._monitor_service().monitor_state['task']
		assert task is not None, '启动必须登记受管任务'
		await _wait_until(lambda: rounds['n'] >= 1, timeout=10)
		again = await _req(http, 'post', '/api/monitor/start', headers=h, step='重复启动', json=req)
		assert again.json() == {'success': False, 'error': '监控已在运行中'}
		status = await _req(http, 'get', '/api/monitor/status', headers=h, step='监控状态')
		await asyncio.wait_for(task, timeout=40)  # 等任务句柄收尾，不等状态字段
		final = await _req(http, 'get', '/api/monitor/status', headers=h, step='停止后状态')
		return status.json(), final.json()

	mid, end = run_http(scenario)
	assert 'success' not in mid, 'monitor/status 契约例外：不带 success 外层'
	assert mid['running'] is True and mid['config']['account_count'] == 1 and mid['config']['threshold'] == 10.0
	assert mid['next_check'] is not None and mid['last_check'] is not None

	assert rounds['n'] == 4, f'必须走完四轮检测：低 → 低 → 恢复 → 低（实际 {rounds["n"]} 轮）'
	assert len(emails) == 2, '低额度告警去重后只发两封（恢复后再次降低才重发）'
	assert all('1 个账号余额不足' in subject for subject, _ in emails)
	assert 'm1' in emails[0][1] and '余额 $5.0' in emails[0][1]
	logs = [entry['message'] for entry in bs._monitor_service().monitor_state['logs']]
	assert sum('低于阈值' in m for m in logs) == 2, '第二次检测同一账号不重复告警'
	assert sum('告警邮件已发送：1 个账号' in m for m in logs) == 2
	# 第 2 轮仍低但已告警过 → 不产生告警条目，走的是「本轮没有新告警」这条既有分支，
	# 因此日志同样是「所有账号余额正常」（既有显示口径，本批不改行为）
	assert sum(m == '所有账号余额正常' for m in logs) == 2
	assert logs[-1] == '监控已停止' and end['running'] is False
	assert bs._monitor_service().monitor_state['alerted_accounts'] == {'m1'}
	assert loader_calls == [], '监控只查请求里给的旧桶账号，不扩展到其他账号类型'

	async def scenario2(http):
		r = await _req(http, 'post', '/api/monitor/stop', headers=h, step='非运行态停止')
		return r.json()

	assert run_http(scenario2) == {'success': False, 'error': '监控未在运行'}


def test_PY06E_停止时SMTP已在途不撤销不等待且不再调度新发送(py06_env, monkeypatch):
	"""停止时 SMTP 已在途：`stop` 立即返回；在途同步发送不被撤销、也不被等待；不再调度新发送。"""
	h = auth_headers()
	accounts = [bs.AccountItem(name='m1', cookies={'session': 's'}, api_user='1')]
	req = _monitor_request(accounts, interval_hours=1)  # 一轮之后是长睡眠，便于观察「不再调度」
	started = threading.Event()
	release = threading.Event()
	finished = threading.Event()
	sent: list[int] = []

	def fake_send(cfg, subject, body):
		# 在**明确登记的独立同步设施**（R04-c：`backend.infra.pool.submit_independent`，
		# 原 asyncio 默认 executor）的同步线程里执行：这里就是「SMTP 已在途」的那个时点
		started.set()
		release.wait(timeout=30)
		sent.append(1)
		finished.set()

	async def fake_query(acc, waf):
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))
	monkeypatch.setattr(bs, 'query_balance', fake_query)
	monkeypatch.setattr(bs, 'send_alert_email', fake_send)

	async def scenario(http):
		assert (await _req(http, 'post', '/api/monitor/start', headers=h, step='监控启动', json=req)).json()['success']
		task = bs._monitor_service().monitor_state['task']
		assert task is not None
		# 等到发送真的进了线程（不是只看日志）
		await _wait_until(started.is_set, timeout=10)
		stop = await _req(http, 'post', '/api/monitor/stop', headers=h, step='停止监控')
		assert stop.json() == {'success': True, 'message': '监控已停止'}
		assert sent == [], 'stop 返回时在途发送还没结束（停止不等待它）'
		# 调度协程必须收尾（取消传播进协程）；SMTP 线程不受影响
		done, pending = await asyncio.wait({task}, timeout=5)
		assert not pending, '停止后调度协程必须在 5s 内结束（取消不等待在途线程）'
		assert task.cancelled(), '收尾方式就是取消：协程被取消，同步发送继续在别处跑'
		await asyncio.sleep(0.3)  # 给「本可能被重复调度」的轮次留出时间
		assert sent == [], '停止之后不得再调度任何新的发送'
		return len(sent)

	completed = run_http(scenario)
	assert completed == 0, '在途发送尚未结束时不产生完成记录'
	release.set()
	assert finished.wait(timeout=10), '在途同步发送应在放行后自行结束（有界等待）'
	assert sent == [1], '已开始的同步发送按「不撤销、自行结束」处理：取消协程不会撤销它'
	assert bs._monitor_service().monitor_state['running'] is False
	assert bs._monitor_service().monitor_state['task'] is None
	assert '监控已停止' not in [e['message'] for e in bs._monitor_service().monitor_state['logs']], (
		'被取消的调度协程不再走收尾日志（与迁移前一致，属已登记行为，不是本批新增）'
	)


# ═══════════════════════════════════════════════════════════════════════════
# PY06-F：启动生命周期的补快照与每日任务条件
# ═══════════════════════════════════════════════════════════════════════════


def _startup_env(monkeypatch, spawned):
	"""把启动期的账号来源与任务登记换成可控替身（只观察注册，不真跑调度器）。"""

	def fake_spawn(coro):
		spawned.append(coro.cr_code.co_name)
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', fake_spawn)
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))


def test_PY06F_启动补快照与每日任务只按原条件触发每轮只注册一次(py06_env, monkeypatch):
	"""无今日快照 → 补一次快照 + 登记每日调度器；已有今日快照 → 不补；推进假时钟后又该补。"""
	spawned: list[str] = []
	_startup_env(monkeypatch, spawned)
	Clock.current = datetime(2026, 9, 20, 8, 0, 0)

	# 1) 没有今日快照：补快照 + 每日任务各登记一次
	asyncio.run(bs.startup_event())
	assert spawned == ['take_daily_snapshot', 'daily_snapshot_scheduler', 'daily_checkin_scheduler'], spawned
	assert spawned.count('take_daily_snapshot') == 1 and spawned.count('daily_snapshot_scheduler') == 1, '每轮只注册一次'

	# 2) 已有今日快照：不再补快照（每日任务照旧登记一次）
	spawned.clear()
	bs.save_usage_data({'2026-09-20': {'a:x': {'used': 1.0, 'quota': 2.0, 'used0': 1.0}}})
	asyncio.run(bs.startup_event())
	assert spawned == ['daily_snapshot_scheduler', 'daily_checkin_scheduler'], spawned

	# 3) 推进假时钟到第二天（磁盘上仍只有昨天那条）：条件按日期判定，补快照重新触发
	spawned.clear()
	Clock.current = datetime(2026, 9, 21, 7, 30, 0)
	asyncio.run(bs.startup_event())
	assert spawned == ['take_daily_snapshot', 'daily_snapshot_scheduler', 'daily_checkin_scheduler'], spawned

	# 4) 同一天已有快照后再启动一次：仍然只登记一次，不重复补快照
	spawned.clear()
	loaded = bs.load_usage_data()
	loaded['2026-09-21'] = {'a:x': {'used': 3.0, 'quota': 2.0, 'used0': 3.0}}
	bs.save_usage_data(loaded)
	Clock.current = datetime(2026, 9, 21, 9, 0, 0)
	asyncio.run(bs.startup_event())
	assert spawned == ['daily_snapshot_scheduler', 'daily_checkin_scheduler'], spawned


def test_PY06F_未使用账号分支不执行实际请求(py06_env, monkeypatch):
	"""没有参与账号（空桶 / 整站禁用 / 只含禁用账号）时，快照与调度不执行任何上游请求。"""
	Clock.current = datetime(2026, 9, 20, 8, 0, 0)
	disabled = site(id='off', label='Off', domain='https://off.example', disabled=True)
	only_disabled = site(id='od', label='OD', domain='https://od.example')
	write_sites(py06_env / 'newapi_sites.json', [disabled.model_dump(), only_disabled.model_dump()])
	bs.save_newapi_accounts(disabled, [bs.NewapiAccountItem(name='x', access_token='t', user_id='1')])
	bs.save_newapi_accounts(only_disabled, [bs.NewapiAccountItem(name='y', access_token='t', user_id='2', disabled=True)])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))
	monkeypatch.setattr(bs, 'query_balance', _raise_unpatched('query_balance'))
	monkeypatch.setattr(bs, 'query_balance_with_token', _raise_unpatched('query_balance_with_token'))
	monkeypatch.setattr(bs, 'query_balance_newapi', _raise_unpatched('query_balance_newapi'))

	# 启动补快照：这里真的把它跑完（不是只看登记），证明没有实际请求、也没有写盘
	spawned: list[str] = []
	_startup_env(monkeypatch, spawned)
	asyncio.run(bs.startup_event())
	assert spawned == ['take_daily_snapshot', 'daily_snapshot_scheduler', 'daily_checkin_scheduler']
	asyncio.run(bs.take_daily_snapshot())
	assert not usage_service.USAGE_FILE.exists(), '没有参与账号就什么都不写'
	assert not health_service.NEWAPI_HEALTH_FILE.exists(), '禁用站点连健康记录都不该写'

	# 每日快照调度器一轮：假时钟把等待折叠掉，取到的仍是「无账号」分支
	rounds = {'n': 0}

	def fake_seconds_until_midnight():
		rounds['n'] += 1
		return -5  # 0 点已过，本轮立即执行；下一轮再等 5+(-5)=0 秒，因此必须由用例主动结束

	monkeypatch.setattr(bs, 'seconds_until_midnight', fake_seconds_until_midnight)

	async def scenario():
		task = asyncio.create_task(bs.daily_snapshot_scheduler())
		await _wait_until(lambda: rounds['n'] >= 2, timeout=10)
		task.cancel()
		try:
			await asyncio.wait_for(task, timeout=10)
		except asyncio.CancelledError:
			pass

	asyncio.run(scenario())
	assert rounds['n'] >= 2
	assert not usage_service.USAGE_FILE.exists(), '调度器跑到「无账号」分支同样不写盘'


# ═══════════════════════════════════════════════════════════════════════════
# 12 条路由对账：注册集合、顺序与 handler 归属
# ═══════════════════════════════════════════════════════════════════════════

# 与入口 `_ROUTE_TABLE` 的注册顺序一致（查询 5 → 健康读取 1 → 监控 3 → 用量 3）
PY06_ROUTES = [
	('POST', '/api/query'),
	('POST', '/api/token/query'),
	('POST', '/api/login-accounts/query'),
	('GET', '/api/login-accounts/balances'),
	('POST', '/api/site/{site_id}/query'),
	('GET', '/api/sites/health'),
	('POST', '/api/monitor/start'),
	('POST', '/api/monitor/stop'),
	('GET', '/api/monitor/status'),
	('GET', '/api/usage/today'),
	('GET', '/api/usage/history'),
	('POST', '/api/usage/snapshot'),
]


def _registered_routes():
	from fastapi.routing import APIRoute

	return [(sorted(r.methods)[0], r.path) for r in bs.app.routes if isinstance(r, APIRoute)]


def test_PY06_十二条路由的实际注册与顺序():
	"""最终 app 里 12 条 PY-06 路由逐条命中、无重复，相对顺序与注册表一致。"""
	routes = _registered_routes()
	assert len(routes) == 52, f'显式路由总数保持 52 条（50 API + 2 页面），实际 {len(routes)}'
	assert len(set(routes)) == len(routes), '不能出现重复注册的 (method, path)'
	for entry in PY06_ROUTES:
		assert entry in routes, f'{entry} 没有注册到最终 app 上'
	actual = [r for r in routes if r in PY06_ROUTES]
	assert actual == PY06_ROUTES, f'12 条路由的相对顺序与 baseline 不一致：{actual}'
	usage_routes = [r for r in routes if r[1].startswith('/api/usage') or r[1].startswith('/api/monitor')]
	assert sorted(usage_routes) == sorted([e for e in PY06_ROUTES if e[1].startswith(('/api/usage', '/api/monitor'))]), (
		'用量/监控前缀下没有清单外的路由'
	)


def test_PY06_十二条路由的请求分发到已迁移实现(py06_env, monkeypatch):
	"""把 3 个域的 12 个实现换成探针，逐条经真实 HTTP 打一次，响应必须来自新实现。"""
	from backend import monitor as monitor_domain
	from backend import query as query_domain
	from backend import usage_schedule as usage_domain

	implementations = {
		(query_domain, 'sites_health'): 'sites_health',
		(query_domain, 'query'): 'query',
		(query_domain, 'query_with_token'): 'query_with_token',
		(query_domain, 'query_login_accounts'): 'query_login_accounts',
		(query_domain, 'login_accounts_balances'): 'login_accounts_balances',
		(query_domain, 'query_site'): 'query_site',
		(monitor_domain, 'monitor_start'): 'monitor_start',
		(monitor_domain, 'monitor_stop'): 'monitor_stop',
		(monitor_domain, 'monitor_status'): 'monitor_status',
		(usage_domain, 'get_today_usage'): 'get_today_usage',
		(usage_domain, 'get_usage_history'): 'get_usage_history',
		(usage_domain, 'manual_snapshot'): 'manual_snapshot',
	}
	for (module, attr), name in implementations.items():
		def probe(*args, _name=name, **kwargs):
			return {'probe': _name}

		async def _probe(*args, _probe=probe, **kwargs):
			return _probe(*args, **kwargs)

		monkeypatch.setattr(module, attr, _probe)

	h = auth_headers()
	requests = [
		('post', '/api/query', {'accounts': []}),
		('post', '/api/token/query', {'accounts': []}),
		('post', '/api/login-accounts/query', None),
		('get', '/api/login-accounts/balances', None),
		('post', '/api/site/probe-site/query', None),
		('get', '/api/sites/health', None),
		('post', '/api/monitor/start', {
			'accounts': [],
			'email': {'smtp_server': 's', 'email_user': 'u', 'email_pass': 'p', 'email_to': 'e'},
		}),
		('post', '/api/monitor/stop', None),
		('get', '/api/monitor/status', None),
		('get', '/api/usage/today', None),
		('get', '/api/usage/history', None),
		('post', '/api/usage/snapshot', None),
	]
	expected = {
		'/api/query': 'query',
		'/api/token/query': 'query_with_token',
		'/api/login-accounts/query': 'query_login_accounts',
		'/api/login-accounts/balances': 'login_accounts_balances',
		'/api/site/probe-site/query': 'query_site',
		'/api/sites/health': 'sites_health',
		'/api/monitor/start': 'monitor_start',
		'/api/monitor/stop': 'monitor_stop',
		'/api/monitor/status': 'monitor_status',
		'/api/usage/today': 'get_today_usage',
		'/api/usage/history': 'get_usage_history',
		'/api/usage/snapshot': 'manual_snapshot',
	}

	async def scenario(http):
		out = []
		for method, url, body in requests:
			kwargs = {'json': body} if body is not None else {}
			r = await _req(http, method, url, headers=h, step=f'{method.upper()} {url}', **kwargs)
			assert r.status_code == 200, (url, r.status_code, r.text)
			out.append((url, r.json()))
		return out

	results = run_http(scenario)
	assert len(results) == 12
	for url, payload in results:
		assert payload == {'probe': expected[url]}, f'{url} 的响应不是新实现的探针输出：{payload}'


def test_PY06_状态归属与依赖现读探针(py06_env):
	"""状态归属（R04-e）：三个域各自唯一的持有方在**服务实例**上，入口不再持有业务状态。

	迁移前这里断言的是「入口模块级 dict + 实现按入口名现读」；R04-e 把状态迁到
	`QueryService` / `MonitorService` 实例后，本用例改为证明同一件事的新形态：

	1. 状态对象只存在一份，且**只在服务实例字段上**（入口没有同名模块级对象）；
	2. 依赖是「调用时现读」而不是导入期快照：重绑入口名字后，实现取到新对象；
	3. 三个域的持久化边界可分（用量延迟 flush / 健康每次整写 / 监控不落盘）。
	"""
	from backend import monitor as monitor_domain
	from backend import query as query_domain
	from backend import usage_schedule as usage_domain
	from backend.services import keys as keys_service

	# 1) 单一权威所有者：状态在服务实例字段上，入口没有同名模块级对象
	assert bs._monitor_service() is monitor_domain.default_service()
	assert bs._query_service() is query_domain.default_service()
	assert not hasattr(bs, 'monitor_state'), '入口不得再有独立监控状态（S06）'
	assert not hasattr(bs, '_waf_pass_cache'), '入口不得再有出口探测缓存'
	assert not hasattr(bs, '_balances_query_lock'), '入口不得再有轮换独占锁'
	assert bs._query_service().balances_query_lock is query_domain.default_service().balances_query_lock
	assert bs._query_service().waf_pass_cache is query_domain.default_service().waf_pass_cache
	# 入口与 keys 服务看到的是同一把锁（`in_rotation` 判定）
	assert keys_service.get_deps().in_rotation() is False

	# 2) 反空转：依赖是**取用时现读**（不是导入期快照）
	original = bs._monitor_service().monitor_state
	try:
		replacement = dict(original)
		bs._monitor_service().monitor_state = replacement
		assert monitor_domain.monitor_state() is replacement, '服务实例状态被替换后实现必须跟着换'
		assert monitor_domain.monitor_status.__doc__ is not None
	finally:
		bs._monitor_service().monitor_state = original

	sentinel = {'probe': 'sentinel'}
	original_balance = bs.query_balance
	try:
		bs.query_balance = sentinel
		assert query_domain.deps_of().query_balance() is sentinel, '查询域依赖拿到了导入期快照'
	finally:
		bs.query_balance = original_balance

	# 3) 健康事实来源是服务模块的唯一缓存（不是入口自建 dict）
	assert bs._newapi_health is health_service._newapi_health

	# 4) 三个域的持久化边界：用量走内存缓存 + flush，健康每次调用整写，监控不落盘
	usage_service.reset_cache()
	bs.record_account_usage('probe', 'n', 1.0, 2.0)
	assert not usage_service.USAGE_FILE.exists(), 'record_account_usage 只标脏，不落盘'
	usage_service.flush()
	assert json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8')), 'flush 才是落盘点'
	health_service.record_site_health(
		bs.NewapiSite(id='probe-health', label='P', domain='https://p.example'), [], running=False,
	)
	assert health_service.NEWAPI_HEALTH_FILE.exists(), '健康记录每次调用就整写'
	assert not (py06_env / 'monitor_state.json').exists(), '监控运行态不落盘（没有这样的文件）'
	# 用量调度服务实例只承载依赖集合，没有第二份业务状态
	assert usage_domain.default_service().deps is usage_domain.deps_of()
