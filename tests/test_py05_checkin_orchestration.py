"""PY-05 场景证据：签到编排、确认与续期（19 条路由）。

对应 `docs/acceptance/python-refactor.md` §10 的 PY05-A—PY05-H。设计要点：

- **走真实入口**：尽量用入口 app 的 HTTP 路径（`bs.app` + 真实 ASGI 传输）或入口/
  `backend.checkin` 的真实编排函数，不另建一套平行实现。
- **磁盘可见**：状态与用量都落 tmp_path 后**重读文件**核对，不只断言内存。
- **离线**：conftest 的 curl_cffi/socket/DNS 守卫全程生效；所有上游调用都用替身。
- **不睡生产级间隔**：慢速签到的 30~60 分钟间隔用受控事件/替身把等待折叠成 0。
- **不挂死**：所有等待都有界（`asyncio.wait_for` + 有界轮询），放行事件放在 `finally`；
  超时是一条清晰的失败，不是一次挂起。
"""

import asyncio
import json
import random
import threading
from datetime import datetime, timedelta

import httpx
import pytest
from conftest import NetworkAccessInTest

import backend.services.usage as usage_service
import balance_server as bs
from tests.test_newapi_sites import FakeResponse


def _unexpected_network(*args, **kwargs):
	raise AssertionError('PY-05 用例不得触碰真实网络/会话；请 monkeypatch 掉上游调用')


def today() -> str:
	return datetime.now().strftime('%Y-%m-%d')


@pytest.mark.parametrize('previous_day,waf_available', [(False, True), (True, True), (False, False)])
def test_checkin_center_cookie_retry_keeps_confirmed_results(py05_env, monkeypatch, previous_day, waf_available):
	"""页面批量续签不会重签当天成功，预热失败也保留成功；跨日仍重新执行。"""
	accounts = [bs.AccountItem(name=name, cookies={'session': 'fake'}, api_user=str(index)) for index, name in enumerate(['done', 'todo'])]
	st = bs._checkin_service().anyrouter_state
	st['date'] = (datetime.now() - timedelta(days=int(previous_day))).strftime('%Y-%m-%d')
	st['accounts'] = {
		'done': {'status': 'signed', 'message': 'confirmed', 'time': '09:00:00'},
		'todo': {'status': 'failed', 'message': 'retry', 'time': None},
		'removed': {'status': 'signed', 'message': 'old account', 'time': None},
	}
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: accounts)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'fake'} if waf_available else None))
	called = []

	async def sign(account, _waf):
		called.append(account.name)
		return {'success': True, 'message': 'new success', 'already_signed': False}

	monkeypatch.setattr(bs, 'sign_in', sign)
	asyncio.run(bs.run_anyrouter_checkin())
	assert called == (['done', 'todo'] if previous_day else ['todo']) if waf_available else called == []
	assert set(st['accounts']) == {'done', 'todo'}
	assert st['accounts']['done']['status'] == 'signed'
	assert st['accounts']['todo']['status'] == ('signed' if waf_available else 'failed')
	disk = json.loads(bs.ANYROUTER_CHECKIN_STATE_FILE.read_text(encoding='utf-8'))
	assert disk['accounts'] == st['accounts']
	assert disk['running'] is False


def read_after_restart(path) -> dict:
	"""模拟重启：把用量文件指到 path、清缓存、从磁盘重读。"""
	usage_service.reset_cache()
	return usage_service.load_usage_data()


@pytest.fixture
def py05_env(tmp_path, monkeypatch):
	"""PY-05 统一隔离：站点/状态/设置/用量/健康全部指到 tmp_path。

	刻意不替换 `bs._checkin_service().checkin_state` / `bs._checkin_service().anyrouter_state`（用真实对象，就地 clear），
	因为 PY-05 要证明「通过已注册任务更新正确状态」——替换成假 dict 就测不到真实依赖了。
	需要整体重绑的用例（验证按名现读）自己在用例里 patch。
	"""
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	# R04-b：站点路径的数据根由组合层显式绑定（`bs.DATA_DIR`），模型不再有隐式全局根。
	# 把绑定根指到 tmp_path 就隔离了真实读写的账号/状态文件，且走的是生产解析链。
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	usage_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	# checkin 三套状态：就地复位，不换对象
	bs._checkin_service().checkin_state.clear()
	bs._checkin_service().checkin_state.update({
		'running': False, 'task': None, 'date': None, 'started_at': None, 'finished_at': None,
		'trigger': None, 'mode': None, 'total': 0, 'done': 0, 'order': [], 'current': None,
		'next_at': None, 'accounts': {}, 'logs': [],
	})
	bs._checkin_service().anyrouter_state.clear()
	bs._checkin_service().anyrouter_state.update({
		'running': False, 'task': None, 'date': None, 'started_at': None, 'finished_at': None,
		'trigger': None, 'total': 0, 'signed': 0, 'already': 0, 'failed': 0, 'manual': 0,
		'accounts': {}, 'logs': [],
	})
	# 默认无 rotator、无余额锁争用；个别用例自己覆盖
	monkeypatch.setattr(bs._query_service(), 'balances_query_lock', asyncio.Lock())
	# 默认替身：任何用例漏配时以明确断言失败，而不是打真实上游。
	# 需要区分行为的用例在用例内覆盖这几个名字。
	monkeypatch.setattr(bs, 'ExitRotator', _NoRotator)
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_COOLDOWN', 0)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'py05-waf'}))
	monkeypatch.setattr(bs, '_get_cffi_session', _unexpected_network)
	yield tmp_path
	usage_service.reset_cache()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	bs._checkin_service().checkin_state['running'] = False
	bs._checkin_service().checkin_state['task'] = None
	bs._checkin_service().anyrouter_state['running'] = False
	bs._checkin_service().anyrouter_state['task'] = None


def write_sites(path, sites):
	(path).write_text(json.dumps(sites, ensure_ascii=False), encoding='utf-8')


def site(id='s1', label='S1', domain='https://s1.example', **kw):
	return bs.NewapiSite(id=id, label=label, domain=domain, **kw)


# 一次 HTTP 步骤的有界等待上限；超时即失败，绝不把用例挂死。
HTTP_STEP_TIMEOUT = 15.0
# 整个 HTTP 场景（含后台任务收敛）的有界上限。
HTTP_SCENARIO_TIMEOUT = 30.0


async def _req(http, method: str, url: str, *, headers: dict, step: str, **kwargs):
	"""发一次真实 HTTP 请求，有界等待；超时给出具体步骤名而不是静默挂起。"""
	call = getattr(http, method)(url, headers=headers, **kwargs)
	try:
		return await asyncio.wait_for(call, timeout=HTTP_STEP_TIMEOUT)
	except asyncio.TimeoutError:  # pragma: no cover - 只在真实回归时触发
		raise AssertionError(f'{step} 超时 {HTTP_STEP_TIMEOUT}s：真实 HTTP 入口没有在时限内返回') from None


async def _await_task(task, step: str, *, timeout: float = 10.0):
	"""有界等待一个**已登记的受管任务**收尾；超时给出具体步骤名而不是静默挂起。

	注意不能用「状态里的 running 变回 False」当完成条件：停止入口本身就会把 running
	置 False，那只证明指令到了，不证明任务收尾落盘。这里等的是任务句柄本身。
	"""
	assert task is not None, f'{step} 没有登记受管任务：_spawn 没有接到这次启动'
	try:
		await asyncio.wait_for(task, timeout=timeout)
	except asyncio.TimeoutError:  # pragma: no cover - 只在真实回归时触发
		raise AssertionError(f'{step} 的后台任务未在 {timeout}s 内收尾') from None


def run_http(scenario):
	"""在**同一个事件循环**里用真实 ASGI 传输驱动入口 app，返回 `scenario(http)` 的结果。

	为什么不直接用 `TestClient(bs.app)`（无 `with`）：Starlette 在没有进入上下文时
	每次请求都新建一个 blocking portal，响应返回即关闭该事件循环。slow 路径
	（`POST /api/login-accounts/checkin/start`）登记的后台任务是**那个循环里的 task**，
	循环一关就没有机会再收敛；而测试线程此时还阻塞在 `c.post(...)` 里，永远走不到
	放行/停止那一步。后台任务若正卡在 `run_in_executor`（在途请求），portal 关闭时的
	`shutdown_default_executor()` 会等线程池收尾 —— 直接死锁。这是测试夹具的设计缺陷，
	不是产品缺陷（uvicorn 下循环常驻，stop/放行都正常）。

	这里改用 httpx 的 `ASGITransport`，同时满足两点：

	1. 只发 `http` scope、**不触发生命周期**，因此同样不会启动每日调度器/补签任务；
	2. 所有请求都跑在 `asyncio.run` 拥有的同一个循环里，所以 `start` 登记的后台任务
	   能活过响应，被同一循环里的 stop 收尾 —— 这正是 PY05-H 要观察的真实 HTTP 行为。

	整个场景再套一层 `asyncio.wait_for` 兜底：任何一步卡住都是 TimeoutError 失败，
	不会变成一次挂起。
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


def auth_headers() -> dict:
	"""签发一个本管理器登录令牌，供 HTTP 用例访问受保护接口。

	用真实的 `active_tokens` 与 `auth_service.issue_token`，因此走的是中间件的真实校验路径
	（不是绕过鉴权）。登录接口本身的契约由 PY-01 覆盖。
	"""
	from backend.services import auth as auth_service

	token = auth_service.issue_token(bs.active_tokens)
	return {'Authorization': f'Bearer {token}'}


# ═══════════════════════════════════════════════════════════════════════════
# PY05-A：三类账号经真实启动/状态入口执行 成功 / 已签 / 失败
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05A_三类账号经真实HTTP入口执行成功已签失败(py05_env, monkeypatch):
	"""三类账号分别走真实 start/status 入口，状态、计数、排序、日志、日期一致。

	AgentRouter 用 `/api/login-accounts/checkin/fast`（请求内 await 的真实 HTTP 路径）；
	AnyRouter 用 `/api/anyrouter/checkin/start`；通用站点用 `/api/site/{id}/checkin/start`。
	"""
	s = site(id='ga', label='Ga', domain='https://ga.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='ok', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='dup', access_token='t', user_id='2'),
		bs.NewapiAccountItem(name='bad', access_token='t', user_id='3'),
	])

	# 1) AgentRouter：fast 路径（真实 HTTP）+ 真实 _run_with_rotation（无 rotator，退化为直跑）
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [
		bs.LoginAccountItem(name='A', username='u', password='p'),
		bs.LoginAccountItem(name='B', username='u', password='p'),
		bs.LoginAccountItem(name='C', username='u', password='p'),
	])

	async def fake_login_sign_in(acc):
		if acc.name == 'A':
			return {'name': 'A', 'success': True, 'message': '签到成功 +$25', 'quota': 10.0, 'used': 1.0}
		if acc.name == 'B':
			return {'name': 'B', 'success': True, 'message': '今日已签到', 'already_signed': True, 'quota': 5.0, 'used': 0.5}
		return {'name': 'C', 'success': False, 'message': '登录失败: 用户名或密码错误，或用户已被封禁'}

	monkeypatch.setattr(bs, 'sign_in_login', fake_login_sign_in)

	# 2) AnyRouter 替身
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [
		bs.AccountItem(name='c1', cookies={'session': 'x'}, api_user='1'),
		bs.AccountItem(name='c2', cookies={'session': 'x'}, api_user='2'),
	])
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))

	async def fake_sign_in(acc, waf):
		if acc.name == 'c1':
			return {'name': 'c1', 'success': True, 'message': '签到成功 +$25'}
		return {'name': 'c2', 'success': False, 'message': '签到失败'}

	monkeypatch.setattr(bs, 'sign_in', fake_sign_in)

	# 3) 通用站点替身
	async def turnstile_no(_):
		return {'enabled': False}

	async def fake_newapi_sign_in(s, acc, turnstile_token=''):
		if acc.name == 'ok':
			return {'name': 'ok', 'success': True, 'message': '签到成功', 'quota': 7.0, 'used': 2.0}
		if acc.name == 'dup':
			return {'name': 'dup', 'success': True, 'message': '今日已签到', 'already_signed': True}
		return {'name': 'bad', 'success': False, 'message': '签到失败：token 无效'}

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_no)
	monkeypatch.setattr(bs, 'sign_in_newapi', fake_newapi_sign_in)
	monkeypatch.setattr(bs, 'query_balance_newapi', _async_return({'success': True, 'quota': 1.0, 'used': 0.0}))

	h = auth_headers()

	async def scenario(http):
		# 1) AgentRouter：fast 路径（真实 HTTP）+ 真实 _run_with_rotation（无 rotator，退化为直跑）
		r = await _req(http, 'post', '/api/login-accounts/checkin/fast', headers=h, step='fast 全签')
		assert r.status_code == 200, r.text
		body = r.json()
		assert body['success'] is True
		st = body['status']
		assert st['mode'] == 'fast' and st['running'] is False and st['date'] == today()
		by = {a['name']: a for a in st['accounts']}
		assert by['A']['status'] == 'signed'
		assert by['B']['status'] == 'already'
		assert by['C']['status'] == 'failed'
		assert st['signed'] == 2 and st['failed'] == 1, st
		assert [a['name'] for a in st['accounts']] == ['A', 'B', 'C'], '账号顺序按本轮 order 保序'
		assert any('A' in (entry.get('message') or '') for entry in st['logs']), '日志含逐账号结果'
		assert body['summary']['new_signed'] == 1 and body['summary']['already'] == 1

		# 2) AnyRouter：真实 HTTP start + status（start 登记的后台任务在同一循环里收敛）
		assert (await _req(http, 'post', '/api/anyrouter/checkin/start', headers=h, step='anyrouter start')).json()['success'] is True
		await _await_task(bs._checkin_service().anyrouter_state['task'], 'anyrouter start')
		st2 = (await _req(http, 'get', '/api/anyrouter/checkin/status', headers=h, step='anyrouter status')).json()['status']
		by2 = {a['name']: a for a in st2['accounts']}
		assert by2['c1']['status'] == 'signed' and by2['c2']['status'] == 'failed'
		assert st2['signed'] == 1 and st2['failed'] == 1 and st2['done'] == 2
		assert [a['name'] for a in st2['accounts']] == ['c1', 'c2'], '账号顺序与配置文件一致'

		# 3) 通用站点：真实 HTTP start + status
		assert (await _req(http, 'post', f'/api/site/{s.id}/checkin/start', headers=h, step='站点 start')).json()['success'] is True
		await _await_task(bs.newapi_state(s)['task'], '站点 start')
		st3 = (await _req(http, 'get', f'/api/site/{s.id}/checkin/status', headers=h, step='站点 status')).json()['status']
		by3 = {a['name']: a for a in st3['accounts']}
		assert by3['ok']['status'] == 'signed'
		assert by3['dup']['status'] == 'already'
		assert by3['bad']['status'] == 'failed'
		assert st3['signed'] == 2 and st3['failed'] == 1 and st3['done'] == 3
		assert [a['name'] for a in st3['accounts']] == ['ok', 'dup', 'bad'], '账号顺序与站点账号表一致'

	run_http(scenario)

	# AnyRouter 状态文件：任务句柄不落盘
	assert 'task' not in json.loads((py05_env / 'anyrouter_checkin_state.json').read_text(encoding='utf-8'))
	# 磁盘可见：站点状态文件里 task 被剔除、running 已复位
	disk = json.loads((py05_env / 'ga_checkin_state.json').read_text(encoding='utf-8'))
	assert disk['running'] is False and 'task' not in disk
	assert disk['signed'] == 1 and disk['already'] == 1 and disk['failed'] == 1


class _NoRotator:
	"""无出口轮换的 ExitRotator 替身（不切节点、不探测、不等待）。"""

	ip_count = 0
	current = 0

	async def start(self) -> bool:
		return False

	async def next_ip(self) -> None:
		return None

	async def restore(self) -> None:
		return None


def _async_return(value):
	async def _f(*args, **kwargs):
		return value

	return _f


def test_PY05A_通过已注册任务更新状态且按名现读(py05_env, monkeypatch):
	"""「通过已注册任务更新正确状态」：start_* 登记的任务体按入口名现读。

	把 `bs.run_login_checkin` / `bs.run_anyrouter_checkin` / `bs.run_newapi_checkin`
	换成探针：`start_*` 必须真的登记**新**函数，而不是旧快照。
	"""
	monkeypatch.setattr(bs._task_registry, 'tasks', set())
	calls = []

	async def probe_login(trigger):
		calls.append(('login', trigger))

	async def probe_any(t):
		calls.append(('any', t))

	async def probe_site(s_, t):
		calls.append(('site', s_.id, t))

	monkeypatch.setattr(bs, 'run_login_checkin', probe_login)
	monkeypatch.setattr(bs, 'run_anyrouter_checkin', probe_any)
	monkeypatch.setattr(bs, 'run_newapi_checkin', probe_site)

	async def scenario():
		assert bs.start_login_checkin('manual') is True
		assert bs._checkin_service().checkin_state['task'] is not None
		assert bs.start_anyrouter_checkin('manual') is True
		assert bs._checkin_service().anyrouter_state['task'] is not None
		s = site(id='probe', label='Probe', domain='https://p.example')
		assert bs.start_newapi_checkin(s, 'manual') is True
		assert bs.newapi_state(s)['task'] is not None
		await asyncio.gather(bs._checkin_service().checkin_state['task'], bs._checkin_service().anyrouter_state['task'], bs.newapi_state(s)['task'])

	asyncio.run(scenario())
	assert calls == [('login', 'manual'), ('any', 'manual'), ('site', 'probe', 'manual')], calls


# ═══════════════════════════════════════════════════════════════════════════
# PY05-B：Turnstile 站点由后台路径触发 → manual，不按普通失败计数，不打无谓请求
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05B_Turnstile站点后台触发标manual且不打无验证请求(py05_env, monkeypatch):
	s = site(id='ts', label='TS', domain='https://ts.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='a', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='b', access_token='t', user_id='2'),
	])

	async def turnstile_on(_):
		return {'enabled': True}

	posts = []

	async def forbidden_sign_in(s_, acc, turnstile_token=''):
		posts.append((acc.name, turnstile_token))
		raise AssertionError('Turnstile 开启时不得提交任何签到请求')

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_on)
	monkeypatch.setattr(bs, 'sign_in_newapi', forbidden_sign_in)

	# 后台路径：真实 start（_spawn）+ 真编排
	asyncio.run(bs.run_newapi_checkin(s, trigger='auto'))
	st = bs.newapi_state(s)
	assert st['trigger'] == 'auto', '本轮触发方式必须是后台 auto，不能记成人工'
	assert st['manual'] == 2, 'Turnstile 开启时全部标 manual'
	assert st['failed'] == 0, 'manual 不是普通失败，failed 计数必须为 0'
	assert st['signed'] == 0 and st['already'] == 0
	assert posts == [], '不得无谓提交无验证请求'
	assert st['running'] is False
	disk = json.loads((py05_env / 'ts_checkin_state.json').read_text(encoding='utf-8'))
	assert disk['manual'] == 2 and disk['failed'] == 0
	assert disk['trigger'] == 'auto'
	assert all(a['status'] == 'manual' for a in disk['accounts'].values()), '落盘的账号结果也是 manual'

	# 状态体里 manual 计入 done，且不是 failed
	payload = asyncio.run(bs.site_checkin_status(s.id))['status']
	assert payload['manual'] == 2 and payload['failed'] == 0 and payload['done'] == 2


def test_PY05B_已成功账号不被Turnstile标记降级(py05_env, monkeypatch):
	"""Turnstile 分支只覆盖非终态账号：今天已确认成功的保持 signed。"""
	s = site(id='ts2', label='TS2', domain='https://ts2.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='done', access_token='t', user_id='1'),
		bs.NewapiAccountItem(name='todo', access_token='t', user_id='2'),
	])
	st = bs.newapi_state(s)
	st['date'] = today()
	st['accounts'] = {'done': {'status': 'signed', 'auth': 'token', 'user_id': '1', 'message': 'ok', 'time': 'x'}}

	async def turnstile_on(_):
		return {'enabled': True}

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_on)
	asyncio.run(bs.run_newapi_checkin(s))
	accounts = bs.newapi_state(s)['accounts']
	assert accounts['done']['status'] == 'signed', '已成功不被降级为 manual'
	assert accounts['todo']['status'] == 'manual'
	assert bs.newapi_state(s)['signed'] + bs.newapi_state(s)['manual'] == 2


# ═══════════════════════════════════════════════════════════════════════════
# PY05-C：Cookie 签到端点一次性验证结果只提交一次；失败不重放
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05C_一次性验证结果只提交一次(py05_env, monkeypatch):
	"""走**真实 HTTP** 端点 `POST /api/site/{id}/checkin/cookie`，不是直调 handler。"""
	s = site(id='cs', label='CS', domain='https://cs.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='ck', auth='cookie', cookies={'session': 's'}, api_user='9'),
	])
	seen = []

	async def request(s_, method, path, headers, json_body=None):
		seen.append(path)
		assert path == s.sign_in_path + '?turnstile=ONE-TIME%2BTOKEN'
		return FakeResponse(payload={'success': True})

	monkeypatch.setattr(bs, 'newapi_request', request)
	h = auth_headers()

	async def scenario(http):
		r = await _req(http, 'post', f'/api/site/{s.id}/checkin/cookie', headers=h,
			step='cookie 签到', json={'name': 'ck', 'turnstile': 'ONE-TIME+TOKEN'})
		assert r.status_code == 200, r.text
		return r.json()

	out = run_http(scenario)
	assert out['result']['success'] is True
	assert len(seen) == 1, f'单次凭据只提交一次，实际 {seen}'
	# 请求归属正确：账号身份写回该记录
	rec = bs.newapi_state(s)['accounts']['ck']
	assert rec['user_id'] == '9' and rec['auth'] == 'cookie' and rec['status'] == 'signed'


def test_PY05C_上游拒绝或超时后不复用同一验证结果(py05_env, monkeypatch):
	"""失败/超时后不得用同一个 turnstile token 再打一次（同样走真实 HTTP 端点）。"""
	s = site(id='cs2', label='CS2', domain='https://cs2.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='ck', auth='cookie', cookies={'session': 's'}, api_user='9'),
	])
	attempts = []

	async def rejected(s_, method, path, headers, json_body=None):
		attempts.append(path)
		return FakeResponse(payload={'success': False, 'message': 'turnstile invalid'})

	monkeypatch.setattr(bs, 'newapi_request', rejected)
	h = auth_headers()

	async def scenario(http):
		r = await _req(http, 'post', f'/api/site/{s.id}/checkin/cookie', headers=h,
			step='cookie 签到（拒绝）', json={'name': 'ck', 'turnstile': 'T1'})
		assert r.json()['result']['success'] is False
		assert len(attempts) == 1, f'拒绝后不得重放同一验证结果，实际 {len(attempts)} 次'

		# 超时（异常）同样只打一次
		attempts.clear()

		async def timeout(s_, method, path, headers, json_body=None):
			attempts.append(path)
			raise ConnectionError('timeout')

		monkeypatch.setattr(bs, 'newapi_request', timeout)
		r2 = await _req(http, 'post', f'/api/site/{s.id}/checkin/cookie', headers=h,
			step='cookie 签到（超时）', json={'name': 'ck', 'turnstile': 'T2'})
		assert r2.json()['result']['success'] is False
		assert len(attempts) == 1, f'超时后不得重放同一验证结果，实际 {len(attempts)} 次'
		# 失败不得伪造成功：状态体里该账号不是 signed（新状态无记录时为 pending）
		payload = (await _req(http, 'get', f'/api/site/{s.id}/checkin/status', headers=h,
			step='cookie 签到后状态')).json()['status']
		rec = next((a for a in payload['accounts'] if a['name'] == 'ck'), {'status': 'pending'})
		assert rec['status'] != 'signed', '失败不得伪造成功'

	run_http(scenario)


# ═══════════════════════════════════════════════════════════════════════════
# PY05-D：同日同身份已成功不被迟到 GET/服务器失败降级；重复确认幂等
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05D_明确成功不被迟到服务器失败降级_含并发确认(py05_env, monkeypatch):
	"""实际 await 之间插入并发确认，迟到失败不得降级。"""
	s = site(id='d1', label='D1', domain='https://d1.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	acc = bs.NewapiAccountItem(name='n', access_token='t', user_id='1')
	bs.save_newapi_accounts(s, [acc])

	async def turnstile_no(_):
		return {'enabled': False}

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_no)
	monkeypatch.setattr(bs, 'query_balance_newapi', _async_return({'success': False}))

	async def scenario():
		entered, release = asyncio.Event(), asyncio.Event()

		async def late_failure(*args):
			entered.set()
			await release.wait()
			return {'success': False, 'message': 'expired challenge'}

		monkeypatch.setattr(bs, 'sign_in_newapi', late_failure)
		task = asyncio.create_task(bs.run_newapi_checkin(s))
		await asyncio.wait_for(entered.wait(), timeout=2)
		# 实际 await 之间插入并发确认（真实 HTTP 之外的直接入口，同一条落盘路径）
		conf = bs.SiteCheckinSyncRequest(confirmed=[bs.SiteCheckinConfirmation(
			name='n', auth='token', user_id='1', status='signed', checked_at=datetime.now().timestamp(),
		)])
		assert (await bs.site_checkin_confirm(s.id, conf))['success'] is True
		release.set()
		await asyncio.wait_for(task, timeout=5)

	asyncio.run(scenario())
	st = bs.newapi_state(s)
	assert st['signed'] == 1 and st['failed'] == 0, '迟到失败不得把明确成功降级'

	# 重复确认幂等：signed 不被后来的 already 改变口径
	conf2 = bs.SiteCheckinSyncRequest(confirmed=[bs.SiteCheckinConfirmation(
		name='n', auth='token', user_id='1', status='already', checked_at=datetime.now().timestamp(),
	)])
	assert asyncio.run(bs.site_checkin_confirm(s.id, conf2))['success'] is True
	assert bs.newapi_state(s)['signed'] == 1 and bs.newapi_state(s)['already'] == 0
	disk = json.loads((py05_env / 'd1_checkin_state.json').read_text(encoding='utf-8'))
	assert disk['signed'] == 1 and disk['failed'] == 0


def test_PY05D_迟到GET返回false不改写已确认成功(py05_env, monkeypatch):
	s = site(id='d2', label='D2', domain='https://d2.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	acc = bs.NewapiAccountItem(name='n', access_token='t', user_id='1')
	bs.save_newapi_accounts(s, [acc])

	async def scenario():
		started, release = asyncio.Event(), asyncio.Event()

		async def stale_info(*args):
			started.set()
			await release.wait()
			return {'success': True, 'checked_in_today': False}

		async def balance(*args):
			return {'success': True, 'used': 1, 'quota': 2}

		monkeypatch.setattr(bs, 'newapi_checkin_info', stale_info)
		monkeypatch.setattr(bs, 'query_balance_newapi', balance)
		task = asyncio.create_task(bs.site_checkin_sync(s.id))
		await asyncio.wait_for(started.wait(), timeout=2)
		conf = bs.SiteCheckinSyncRequest(confirmed=[bs.SiteCheckinConfirmation(
			name='n', auth='token', user_id='1', status='signed', checked_at=datetime.now().timestamp(),
		)])
		assert (await bs.site_checkin_confirm(s.id, conf))['success'] is True
		release.set()
		return await asyncio.wait_for(task, timeout=5)

	out = asyncio.run(scenario())
	assert out['results'][0]['success'] is True and out['results'][0]['status'] == 'signed'
	assert out['checked_in'] == 1


# ═══════════════════════════════════════════════════════════════════════════
# PY05-E：同名换身份 / 停用删除 / 跨午夜 → 旧成功不附新身份或新日期
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05E_同名换身份不继承旧成功(py05_env, monkeypatch):
	s = site(id='e1', label='E1', domain='https://e1.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	old = bs.NewapiAccountItem(name='same', access_token='t', user_id='old-id')
	bs.save_newapi_accounts(s, [old])
	st = bs.newapi_state(s)
	st['date'] = today()
	st['accounts'] = {'same': {'status': 'signed', 'auth': 'token', 'user_id': 'old-id', 'message': 'ok', 'time': 'x'}}

	# 身份换成 new-id：旧成功不得附着
	bs.save_newapi_accounts(s, [old.model_copy(update={'user_id': 'new-id'})])
	payload = asyncio.run(bs.site_checkin_status(s.id))['status']
	assert payload['accounts'] == [], '同名换身份后旧成功不得展示'
	assert payload['signed'] == 0

	async def turnstile_no(_):
		return {'enabled': False}

	async def fake_sign_in(s_, acc, turnstile_token=''):
		return {'name': acc.name, 'success': True, 'message': '签到成功'}

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_no)
	monkeypatch.setattr(bs, 'sign_in_newapi', fake_sign_in)
	monkeypatch.setattr(bs, 'query_balance_newapi', _async_return({'success': True, 'used': 0, 'quota': 0}))
	asyncio.run(bs.run_newapi_checkin(s))
	rec = bs.newapi_state(s)['accounts']['same']
	assert rec['user_id'] == 'new-id', '结果必须写回当前身份'
	assert rec['status'] == 'signed'


def test_PY05E_停用与删除账号不参与也不继承成功(py05_env, monkeypatch):
	s = site(id='e2', label='E2', domain='https://e2.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	accounts = [bs.NewapiAccountItem(name=n, access_token='t', user_id=str(i)) for i, n in enumerate(['keep', 'off', 'gone'])]
	bs.save_newapi_accounts(s, accounts)
	for a in accounts:
		assert asyncio.run(bs.site_checkin_confirm(s.id, bs.SiteCheckinSyncRequest(confirmed=[
			bs.SiteCheckinConfirmation(name=a.name, auth='token', user_id=a.identity, status='signed', checked_at=datetime.now().timestamp())
		])))['success'] is True
	assert bs.newapi_state(s)['signed'] == 3

	# 停用 off；删除 gone（只留 keep + off）
	bs.save_newapi_accounts(s, [accounts[0], accounts[1].model_copy(update={'disabled': True})])
	payload = asyncio.run(bs.site_checkin_status(s.id))['status']
	assert [a['name'] for a in payload['accounts']] == ['keep'], '停用/删除账号不展示旧成功'
	assert payload['total'] == 1 and payload['signed'] == 1
	# 底层字典仍存着 3 条历史记录，但对外口径（只复用当前启用且身份匹配者）必须为 1
	assert bs.newapi_state(s)['signed'] == 3, '历史记录保留在磁盘/内存里，不做破坏性清理'


def test_PY05E_跨午夜旧成功不附新日期(py05_env, monkeypatch):
	s = site(id='e3', label='E3', domain='https://e3.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	acc = bs.NewapiAccountItem(name='n', access_token='t', user_id='1')
	bs.save_newapi_accounts(s, [acc])

	class Clock(datetime):
		current = datetime(2026, 9, 19, 23, 59, 0)

		@classmethod
		def now(cls):
			return cls.current

	monkeypatch.setattr(bs, 'datetime', Clock)
	monkeypatch.setattr(bs, 'query_balance_newapi', _async_return({'success': False}))

	async def scenario():
		started, release = asyncio.Event(), asyncio.Event()

		async def stale_info(*args):
			started.set()
			await release.wait()
			return {'success': True, 'checked_in_today': False}

		monkeypatch.setattr(bs, 'newapi_checkin_info', stale_info)
		task = asyncio.create_task(bs.site_checkin_sync(s.id))
		await asyncio.wait_for(started.wait(), timeout=2)
		# 跨午夜后再确认：用新日期的时间戳
		Clock.current = datetime(2026, 9, 20, 0, 0, 5)
		conf = bs.SiteCheckinSyncRequest(confirmed=[bs.SiteCheckinConfirmation(
			name='n', auth='token', user_id='1', status='signed', checked_at=Clock.current.timestamp(),
		)])
		assert (await bs.site_checkin_confirm(s.id, conf))['success'] is True
		release.set()
		return await asyncio.wait_for(task, timeout=5)

	out = asyncio.run(scenario())
	assert not out['success'] and '日期' in out['error'], '跨午夜同步必须明确失败'
	st = bs.newapi_state(s)
	assert st['date'] == '2026-09-20' and st['signed'] == 1, '新日期确认保留'


def test_PY05E_旧专用账号不因本批新增统一停用字段(py05_env):
	"""规格明令：不据此给旧专用账号新增统一停用字段。"""
	assert 'disabled' not in bs.AccountItem.model_fields, 'AnyRouter cookie 账号不得新增 disabled'
	assert 'disabled' not in bs.TokenAccountItem.model_fields, 'AnyRouter PAT 账号不得新增 disabled'
	assert 'disabled' not in bs.LoginAccountItem.model_fields, 'AgentRouter 账密账号不得新增 disabled'
	assert 'disabled' in bs.NewapiAccountItem.model_fields, '通用站点账号本来就有 disabled'


# ═══════════════════════════════════════════════════════════════════════════
# PY05-F：前 N 个成功后取消/抛错；模拟重启；running/task/current/next_at 收尾
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05F_成功后被取消_已成功记录与用量读盘可见(py05_env, monkeypatch):
	s = site(id='f1', label='F1', domain='https://f1.example')
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	bs.save_newapi_accounts(s, [
		bs.NewapiAccountItem(name='n0', access_token='t', user_id='0'),
		bs.NewapiAccountItem(name='n1', access_token='t', user_id='1'),
	])

	async def turnstile_no(_):
		return {'enabled': False}

	async def fake_sign_in(s_, acc, turnstile_token=''):
		if acc.name == 'n0':
			return {'name': 'n0', 'success': True, 'message': '签到成功'}
		await asyncio.Event().wait()  # 挂起，等外层取消

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_no)
	monkeypatch.setattr(bs, 'sign_in_newapi', fake_sign_in)
	monkeypatch.setattr(bs, 'query_balance_newapi', _async_return({'success': True, 'quota': 10.0, 'used': 2.0}))

	async def scenario():
		task = asyncio.create_task(bs.run_newapi_checkin(s))
		for _ in range(300):
			data = usage_service.load_usage_data()
			if today() in data and 'f1:n0' in data[today()]:
				break
			await asyncio.sleep(0.02)
		task.cancel()
		cancelled = False
		try:
			# 有界：若实现吞掉 CancelledError 继续挂起，这里是一次超时失败，不是挂死
			await asyncio.wait_for(task, timeout=10)
		except asyncio.CancelledError:
			cancelled = True
		return cancelled

	assert asyncio.run(scenario()) is True, '取消必须继续传播'
	# 模拟重启：从磁盘重读用量与状态
	reloaded = read_after_restart(usage_service.USAGE_FILE)
	assert reloaded[today()]['f1:n0']['used'] == 2.0, '被取消时已成功账号的用量必须落盘'
	disk = json.loads((py05_env / 'f1_checkin_state.json').read_text(encoding='utf-8'))
	assert disk['running'] is False, '收尾必须复位 running'
	assert 'task' not in disk, '任务句柄不持久化'
	assert bs.newapi_state(s)['running'] is False


def test_PY05F_网络守卫异常继续传播且运行态收尾(py05_env, monkeypatch):
	s = site(id='f2', label='F2', domain='https://f2.example')
	bs.save_newapi_accounts(s, [bs.NewapiAccountItem(name='a', access_token='t', user_id='1')])
	monkeypatch.setattr(bs, '_site_or_error', lambda _: (s, None))
	_loaded = bs.load_newapi_accounts(s)
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda _: list(_loaded))

	async def turnstile_no(_):
		return {'enabled': False}

	async def forbidden(*args):
		raise NetworkAccessInTest('py05 guard sentinel')

	monkeypatch.setattr(bs, 'newapi_turnstile_status', turnstile_no)
	monkeypatch.setattr(bs, 'sign_in_newapi', forbidden)
	with pytest.raises(NetworkAccessInTest, match='py05 guard sentinel'):
		asyncio.run(bs.run_newapi_checkin(s))
	assert bs.newapi_state(s)['running'] is False


def test_PY05F_慢速签到运行标记与重启复位(py05_env, monkeypatch):
	"""慢速路径：current/next_at 在收尾清空；重启后 running/task/current/next_at 全部复位。"""
	accounts = [
		bs.LoginAccountItem(name='s1', username='u', password='p'),
		bs.LoginAccountItem(name='s2', username='u', password='p'),
	]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: accounts)

	async def fake_sign_in(acc):
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 3.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)
	# 第二个账号前会等待：把间隔折叠成 0，靠 running=False 退出
	monkeypatch.setattr(bs, 'checkin_gap_seconds', lambda: 0)

	asyncio.run(bs.run_login_checkin('manual'))
	st = bs._checkin_service().checkin_state
	assert st['running'] is False
	assert st['current'] is None and st['next_at'] is None
	assert st['finished_at'] is not None
	assert st['accounts']['s1']['status'] == 'signed' and st['accounts']['s2']['status'] == 'signed'

	# 模拟重启：先写一个「运行中」的状态文件，再 load
	(py05_env / 'checkin_state.json').write_text(json.dumps({
		'running': True, 'task': 'stale', 'current': 's1', 'next_at': '2026-01-01 00:00:00',
		'signed': 7, 'date': '2026-01-01', 'total': 2, 'accounts': {'s1': {'status': 'signed'}}, 'logs': [],
	}), encoding='utf-8')
	bs.load_checkin_state()
	assert bs._checkin_service().checkin_state['running'] is False
	assert bs._checkin_service().checkin_state['task'] is None
	assert bs._checkin_service().checkin_state['current'] is None and bs._checkin_service().checkin_state['next_at'] is None
	assert bs._checkin_service().checkin_state['total'] == 2, '历史结果保留'
	assert bs._checkin_service().checkin_state['accounts']['s1']['status'] == 'signed', '历史账号结果保留'


# ═══════════════════════════════════════════════════════════════════════════
# PY05-G：续期 / 设置保存与旧自动签到配置迁移
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05G_续期更新saved_config桶且其它配置不丢(py05_env, monkeypatch):
	cfg_file = py05_env / 'saved_config.json'
	monkeypatch.setattr(bs, 'CONFIG_FILE', cfg_file)
	cfg_file.write_text(json.dumps({
		'accounts': [
			{'name': 'a', 'cookies': {'session': 'old'}, 'api_user': '1'},
			{'name': 'b', 'cookies': {'session': 'keep'}, 'api_user': '2'},
		],
		'email': {'smtp_server': 's', 'email_user': 'u', 'email_pass': 'p', 'email_to': 't'},
		'monitor': {'threshold': 9},
	}, ensure_ascii=False), encoding='utf-8')

	async def fake_renew_one(account, waf):
		return {'name': account.name, 'success': True, 'message': 'ok', 'new_session': f'new-{account.name}'}

	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [
		bs.AccountItem(name='a', cookies={'session': 'old'}, api_user='1'),
		bs.AccountItem(name='b', cookies={'session': 'keep'}, api_user='2'),
	])
	monkeypatch.setattr(bs, 'renew_one_cookie', fake_renew_one)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))
	monkeypatch.setattr(bs, 'ANYROUTER_CONCURRENCY', 1)

	out = asyncio.run(bs.anyrouter_renew({}))
	assert out['summary'] == {'total': 2, 'renewed': 2, 'failed': 0, 'skipped': 0}
	disk = json.loads(cfg_file.read_text(encoding='utf-8'))
	assert disk['accounts'][0]['cookies']['session'] == 'new-a'
	assert disk['accounts'][1]['cookies']['session'] == 'new-b'
	assert disk['email']['smtp_server'] == 's' and disk['monitor']['threshold'] == 9, '其它配置不得丢'
	assert all('new_session' not in r for r in out['results']), 'new_session 不回传'


def test_PY05G_设置保存更新正确桶且站点开关进站点文件(py05_env, monkeypatch):
	s = site(id='sw', label='SW', domain='https://sw.example', auto_checkin=True)
	write_sites(py05_env / 'newapi_sites.json', [s.model_dump()])
	assert asyncio.run(bs.update_checkin_settings({'agentrouter_auto': False, 'anyrouter_auto': False, 'sw_auto': False}))['success']

	settings_disk = json.loads((py05_env / 'checkin_settings.json').read_text(encoding='utf-8'))
	assert settings_disk['agentrouter_auto'] is False and settings_disk['anyrouter_auto'] is False
	assert 'sw_auto' not in settings_disk, '站点开关不进 checkin_settings.json'
	sites_disk = json.loads((py05_env / 'newapi_sites.json').read_text(encoding='utf-8'))
	assert sites_disk[0]['auto_checkin'] is False, '站点开关落在 newapi_sites.json'
	assert sites_disk[0]['domain'] == s.domain, '站点其它字段不丢'


def test_PY05G_旧自动签到配置迁移到站点且原定时与人工入口都有效(py05_env, monkeypatch):
	# 旧键 gorouter_auto 写在 checkin_settings.json 里
	(py05_env / 'checkin_settings.json').write_text(json.dumps({'gorouter_auto': False}), encoding='utf-8')
	write_sites(py05_env / 'newapi_sites.json', [site(id='gorouter', label='GR', domain='https://gr.example', auto_checkin=True).model_dump()])

	bs.load_checkin_settings()
	sites_disk = json.loads((py05_env / 'newapi_sites.json').read_text(encoding='utf-8'))
	assert sites_disk[0]['auto_checkin'] is False, '旧键迁移到站点'
	settings_disk = json.loads((py05_env / 'checkin_settings.json').read_text(encoding='utf-8'))
	assert 'gorouter_auto' not in settings_disk, '迁移后旧键去掉'
	assert bs._all_checkin_settings()['gorouter_auto'] is False, '扁平设置仍可见'

	# 原定时设置有效：auto_checkin=False 时每日调度器跳过该站点
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	started = []
	monkeypatch.setattr(bs, 'start_login_checkin', lambda t: started.append('login') or True)
	monkeypatch.setattr(bs, 'start_anyrouter_checkin', lambda t: started.append('any') or True)
	monkeypatch.setattr(bs, 'start_newapi_checkin', lambda s_, t: started.append(s_.id) or True)
	monkeypatch.setattr(bs, 'seconds_until_midnight', lambda: 0)

	async def one_round():
		task = asyncio.create_task(bs.daily_checkin_scheduler())
		for _ in range(200):
			await asyncio.sleep(0.01)
			if started:
				break
		task.cancel()
		try:
			# 有界：调度器若吞掉取消继续跑，这里是一次超时失败，不是挂死
			await asyncio.wait_for(task, timeout=10)
		except asyncio.CancelledError:
			pass

	bs._checkin_service().settings['agentrouter_auto'] = True
	bs._checkin_service().settings['anyrouter_auto'] = True
	asyncio.run(one_round())
	assert 'gorouter' not in started, '关闭的站点不被 0 点自动触发（人工入口另行验证）'

	# 人工启动入口始终可用
	asyncio.run(bs.update_checkin_settings({'agentrouter_auto': False}))
	assert bs._checkin_service().settings['agentrouter_auto'] is False
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='m', username='u', password='p')])
	monkeypatch.setattr(bs, '_spawn', lambda coro: coro.close())
	out = asyncio.run(bs.login_checkin_start())
	assert out['success'] is True, '人工启动不受自动开关影响'


# ═══════════════════════════════════════════════════════════════════════════
# PY05-H：fast 请求内 await 路径 与 slow 等待路径 都收尾（不能只测 _spawn 入口）
# ═══════════════════════════════════════════════════════════════════════════


def test_PY05H_fast请求内await路径取消后收尾保存与恢复代理(py05_env, monkeypatch):
	"""fast 是**请求内 await**：不走 _spawn，靠停止按钮置 running=False 让调度器收尾。

	必须证明：请求返回后 running 结束、已确认结果落盘、代理（轮换节点）已恢复。
	"""
	accounts = [bs.LoginAccountItem(name=f'fa{i}', username='u', password='p') for i in range(4)]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(accounts))
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)

	restored = []

	class Rotator:
		ip_count = 1
		current = 0

		async def start(self) -> bool:
			return True

		async def next_ip(self) -> None:
			return None

		async def restore(self) -> None:
			restored.append(True)

	monkeypatch.setattr(bs, 'ExitRotator', Rotator)
	monkeypatch.setattr(bs, 'WAF_IP_BUDGET', 100)  # 不触发换 IP 冷却
	# 单账号一批：停止信号在**每一轮开始前**被 should_stop 检查（recon §5.4）。
	# 在途请求本身不可打断，所以这里让在途账号在收到停止后立刻返回，模拟真实
	# 「请求已发完、轮次边界被停止按钮截住」的时刻。
	monkeypatch.setattr(bs, 'WAF_BATCH_SIZE', 1)

	async def fake_sign_in(acc):
		if acc.name == 'fa0':
			return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 4.0, 'used': 1.0}
		# 其余账号：等到停止按钮置 running=False 再返回失败（在途请求结束）
		for _ in range(500):
			if not bs._checkin_service().checkin_state['running']:
				return {'name': acc.name, 'success': False, 'message': '已手动停止'}
			await asyncio.sleep(0.01)
		return {'name': acc.name, 'success': False, 'message': 'timeout'}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)

	async def scenario():
		# 直接驱动真实 handler（请求内 await 的同一个协程）
		task = asyncio.create_task(bs.login_checkin_fast())
		for _ in range(300):
			if 'fa0' in (bs._checkin_service().checkin_state.get('accounts') or {}) and bs._checkin_service().checkin_state['accounts']['fa0'].get('status') == 'signed':
				break
			await asyncio.sleep(0.02)
		# 模拟停止按钮（真实 handler：login_checkin_stop）
		bs._checkin_service().checkin_state['running'] = False
		out = await asyncio.wait_for(task, timeout=10)
		return out

	out = asyncio.run(scenario())
	assert out['success'] is True
	assert bs._checkin_service().checkin_state['running'] is False, 'fast 请求内 await 路径必须结束运行态'
	assert restored, 'fast 路径必须恢复代理（轮换节点）'
	# 模拟重启读盘
	disk = json.loads((py05_env / 'checkin_state.json').read_text(encoding='utf-8'))
	assert disk['accounts']['fa0']['status'] == 'signed', '已确认结果落盘'
	reloaded = read_after_restart(usage_service.USAGE_FILE)
	assert reloaded[today()]['agentrouter:fa0']['quota'] == 4.0, 'fast 已成功记账落盘'


def test_PY05H_slow等待路径取消后收尾保存与恢复代理(py05_env, monkeypatch):
	"""slow 是后台 `_spawn` 任务：长等待中收到停止 → 收尾、落盘已成功、恢复代理。"""
	accounts = [
		bs.LoginAccountItem(name='sl0', username='u', password='p'),
		bs.LoginAccountItem(name='sl1', username='u', password='p'),
	]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(accounts))

	async def fake_sign_in(acc):
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 6.0, 'used': 2.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)
	# 长等待用可控事件：第二个账号前会进 _wait_between（delay 秒分段 sleep）
	monkeypatch.setattr(bs, 'checkin_gap_seconds', lambda: 3600)
	monkeypatch.setattr(bs._task_registry, 'tasks', set())
	# 固定签到顺序：`run_login_checkin` 会 random.shuffle，不固定的话「谁先签、谁进长等待」
	# 每轮随机 —— 断言 sl0 已落盘就成了 50% 的运气，不是行为证据。
	monkeypatch.setattr(random, 'shuffle', lambda seq: None)

	async def scenario():
		assert bs.start_login_checkin('manual') is True
		task = bs._checkin_service().checkin_state['task']
		# 等第一个账号落盘（磁盘可见），此时已进入长等待
		for _ in range(300):
			if (py05_env / 'checkin_state.json').exists():
				try:
					d = json.loads((py05_env / 'checkin_state.json').read_text(encoding='utf-8'))
				except ValueError:
					d = {}
				if (d.get('accounts', {}).get('sl0', {}) or {}).get('status') == 'signed':
					break
			await asyncio.sleep(0.02)
		assert bs._checkin_service().checkin_state['next_at'] is not None, '应处于慢速等待中（next_at 已设）'
		# 停止按钮：置 running=False，分段 sleep 会及时退出
		bs._checkin_service().checkin_state['running'] = False
		await asyncio.wait_for(task, timeout=10)
		await asyncio.sleep(0)  # 让 done_callback 清理

	asyncio.run(scenario())
	assert bs._checkin_service().checkin_state['running'] is False
	assert bs._checkin_service().checkin_state['current'] is None and bs._checkin_service().checkin_state['next_at'] is None
	assert bs._checkin_service().checkin_state['finished_at'] is not None
	disk = json.loads((py05_env / 'checkin_state.json').read_text(encoding='utf-8'))
	assert disk['accounts']['sl0']['status'] == 'signed', '已确认结果落盘'
	assert disk['running'] is False and 'task' not in disk
	reloaded = read_after_restart(usage_service.USAGE_FILE)
	assert reloaded[today()]['agentrouter:sl0']['quota'] == 6.0


def test_PY05H_四条spawn入口之外的真实HTTP入口也被覆盖(py05_env, monkeypatch):
	"""规格明令：只测四类 `_spawn` 入口不算覆盖 PY05-H。

	这里用**真实 HTTP** 分别打 fast 与 slow start/stop，证明请求内 await 路径
	（fast）与后台路径（slow）都能通过外部入口触发并收尾。
	"""
	accounts = [bs.LoginAccountItem(name='h0', username='u', password='p')]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(accounts))
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)

	class Rotator:
		ip_count = 0
		current = 0

		async def start(self) -> bool:
			return False

		async def next_ip(self) -> None:
			return None

		async def restore(self) -> None:
			return None

	monkeypatch.setattr(bs, 'ExitRotator', Rotator)

	async def fake_sign_in(acc):
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 2.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)

	h = auth_headers()
	# slow 的账号间隔默认 30~60 分钟；这里用**受控事件替身**把它折叠成 0，
	# 绝不睡生产级间隔。让第一个账号阻塞在签到里，从而 stop 必然打在运行窗口内。
	monkeypatch.setattr(bs, 'checkin_gap_seconds', lambda: 0)
	# 在途请求用线程池里的阻塞等待模拟：它在**同一个循环**里活过 start 的响应，
	# 只有 stop + 放行之后才结束 —— 旧夹具正是在这里死锁的。
	release = threading.Event()

	async def blocking_sign_in(acc):
		await asyncio.get_running_loop().run_in_executor(None, release.wait)
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 1.0, 'used': 0.5}

	async def scenario(http):
		# 放行事件放在 finally：**无论哪个断言先失败**，在途任务都能结束，
		# 不会把事件循环的默认线程池一起锁死（失败必须是一条清晰的断言，不是挂起）。
		try:
			# fast：真实 HTTP，请求内 await 完成（此时 sign_in_login 还是立即返回的替身）
			r = await _req(http, 'post', '/api/login-accounts/checkin/fast', headers=h, step='fast 全签')
			assert r.status_code == 200 and r.json()['success'] is True
			assert r.json()['status']['running'] is False

			# slow：真实 HTTP start → stop。换成「在途请求」替身，让 stop 必然
			# 落在运行窗口内（请求本身不可打断，只会在放行后返回）。
			monkeypatch.setattr(bs, 'sign_in_login', blocking_sign_in)
			bs._checkin_service().checkin_state['running'] = False
			r2 = await _req(http, 'post', '/api/login-accounts/checkin/start', headers=h, step='slow start')
			assert r2.json()['success'] is True
			assert r2.json()['status']['running'] is True, 'slow start 后应处于运行态'
			r3 = await _req(http, 'post', '/api/login-accounts/checkin/stop', headers=h, step='slow stop')
			assert r3.json()['success'] is True, 'stop 打在运行窗口内必须成功'
			assert r3.json()['message'] == '已发送停止指令'
			status = (await _req(http, 'get', '/api/login-accounts/checkin/status', headers=h, step='slow status')).json()['status']
			# `mode` 是「上一轮模式」的持久字段：slow 编排（run_login_checkin）不像 fast
			# 那样重写它，因此 fast 跑完后 slow 启动仍报 fast —— 与迁移前 HEAD 的行为一致
			# （原实现同样只在 fast 分支写 mode）。这里断言真实契约；「slow 启动后应显示 slow」
			# 属于显示口径问题，已记入报告「已发现但本批不处理」，不在重构阶段改行为。
			assert status['mode'] == 'fast', 'mode 保留上一轮值（slow 编排不重写它）'
			assert status['trigger'] == 'manual', 'trigger 已切换到本轮（人工启动）'
		finally:
			release.set()
		# 停止 + 放行在途请求后，后台任务必须在同一循环里收尾（有界 await，不挂死）
		await _await_task(bs._checkin_service().checkin_state['task'], 'slow start')
		await asyncio.sleep(0)  # 让 task 的 done_callback 清理登记表

	run_http(scenario)
	assert bs._checkin_service().checkin_state['running'] is False
	disk = json.loads((py05_env / 'checkin_state.json').read_text(encoding='utf-8'))
	assert disk['running'] is False and 'task' not in disk
	assert disk['accounts']['h0']['status'] == 'signed', 'slow 路径已确认结果落盘'


# ═══════════════════════════════════════════════════════════════════════════
# 19 条签到路由对账：注册集合 + 顺序 + 真实 HTTP 分发到已迁移的实现
# ═══════════════════════════════════════════════════════════════════════════

# 规格 §2 的 PY-05 路由清单： (method, 路径, handler 名, 探针方式, 请求体)
#   · 探针方式 'forwarder'：handler 实现已迁到 `backend.checkin`，入口只留转发；
#     打 `checkin_domain.<name>` 探针，从**真实 HTTP 响应**看它是否被分发到。
#   · 探针方式 'legacy'：编排仍写在入口（依赖按调用方显式传入），打它用到的
#     `backend.checkin` 原语探针（`run_batch_checkin` / `checkin_summary`）。
CHECKIN_ROUTES = [
	('POST', '/api/checkin', 'checkin', 'legacy',
		{'accounts': [{'name': 'c1', 'cookies': {'session': 'x'}, 'api_user': '1'}]}),
	('POST', '/api/token/checkin', 'checkin_with_token', 'legacy',
		{'accounts': [{'name': 't1', 'access_token': 'a', 'user_id': '1'}]}),
	('POST', '/api/login-accounts/checkin/fast', 'login_checkin_fast', 'forwarder', None),
	('POST', '/api/login-accounts/checkin/start', 'login_checkin_start', 'forwarder', None),
	('POST', '/api/login-accounts/checkin/stop', 'login_checkin_stop', 'forwarder', None),
	('GET', '/api/login-accounts/checkin/status', 'login_checkin_status', 'forwarder', None),
	('GET', '/api/checkin/settings', 'get_checkin_settings', 'forwarder', None),
	('POST', '/api/checkin/settings', 'update_checkin_settings', 'forwarder', {}),
	('POST', '/api/anyrouter/checkin/start', 'anyrouter_checkin_start', 'forwarder', None),
	('GET', '/api/anyrouter/checkin/status', 'anyrouter_checkin_status', 'forwarder', None),
	('GET', '/api/anyrouter/cookie-status', 'anyrouter_cookie_status', 'forwarder', None),
	('POST', '/api/anyrouter/renew', 'anyrouter_renew', 'forwarder', {}),
	('POST', '/api/site/{site_id}/checkin/start', 'site_checkin_start', 'forwarder', None),
	('GET', '/api/site/{site_id}/turnstile', 'site_turnstile', 'forwarder', None),
	('GET', '/api/site/{site_id}/checkin/status', 'site_checkin_status', 'forwarder', None),
	('POST', '/api/site/{site_id}/checkin/confirm', 'site_checkin_confirm', 'forwarder', {'confirmed': []}),
	('POST', '/api/site/{site_id}/checkin/cookie', 'site_cookie_checkin', 'forwarder',
		{'name': 'ck', 'turnstile': 'T'}),
	('POST', '/api/site/{site_id}/checkin/sync', 'site_checkin_sync', 'forwarder', {}),
	('GET', '/api/site/{site_id}/checkin/info', 'site_checkin_info_all', 'forwarder', None),
]

# 这 19 条必须**恰好**覆盖下面前缀下的全部已注册路由：少一条是漏注册，多一条是清单外新增。
CHECKIN_ROUTE_PREFIXES = (
	'/api/checkin', '/api/token/checkin', '/api/login-accounts/checkin',
	'/api/anyrouter/', '/api/site/{site_id}/checkin', '/api/site/{site_id}/turnstile',
)


def _registered_api_routes() -> list:
	from fastapi.routing import APIRoute

	return [r for r in bs.app.routes if isinstance(r, APIRoute)]


def test_PY05_十九条签到路由的实际注册与顺序():
	"""注册集合与顺序对账：多一条、少一条、次序错都判失败。

	顺序不是形式要求：FastAPI 按注册顺序匹配，`/{full_path:path}` 这类 catch-all
	一旦被提前注册就会吃掉全部 `/api/*`。这里锁定这 19 条在 app 上的**相对顺序**。
	"""
	registered = {(r.path, m) for r in _registered_api_routes() for m in r.methods}
	for method, path, name, _mode, _body in CHECKIN_ROUTES:
		assert (path, method) in registered, f'漏注册：{method} {path}'

	# 前缀下的路由 ⊆ 清单：不允许多注册清单外的签到路由
	prefix_hits = {r.path for r in _registered_api_routes()}
	expected_paths = {p for _m, p, _n, _mode, _b in CHECKIN_ROUTES}
	for path in sorted(prefix_hits):
		if path.startswith(CHECKIN_ROUTE_PREFIXES):
			assert path in expected_paths, f'清单外的签到路由被注册：{path}'

	# 相对顺序：与规格 §2 的注册次序一致
	order = [r.path + ' ' + '/'.join(sorted(r.methods)) for r in _registered_api_routes()]
	expected_order = [f'{p} {m}' for m, p, _n, _mode, _b in CHECKIN_ROUTES]
	got = [key for key in order if key in set(expected_order)]
	assert got == expected_order, f'签到路由注册顺序变化：\n期望 {expected_order}\n实际 {got}'


def test_PY05_十九条签到路由的真实HTTP分发到已迁移实现(py05_env, monkeypatch):
	"""每条路由都经**真实 HTTP** 打一次，证明请求被分发到 `backend.checkin` 的实现。

	这里刻意不重跑各条业务行为（PY05-A—H 已覆盖深度行为），只证明「这条路由的 handler
	就是那个已迁移的实现」：替换 `backend.checkin` 里的实现后，真实 HTTP 响应必须变成
	探针的返回值。若某条路由还挂着旧内联实现或另一份拷贝，响应不会是探针值 —— 空转绿
	在这里不成立。
	"""
	import backend.checkin as checkin_domain

	calls: list = []

	def make_probe(name):
		async def probe(*args, **kwargs):
			calls.append((name, args, kwargs))
			return {'probe': name}

		return probe

	# 入口编排（两条 legacy）用到的原语也换成探针：证明入口确实走 backend.checkin
	async def probe_batch(accounts, work, semaphore_size):
		calls.append(('run_batch_checkin', len(accounts), semaphore_size))
		return [await work(a) for a in accounts]

	monkeypatch.setattr(checkin_domain, 'run_batch_checkin', probe_batch)

	async def fake_sign_in(acc, waf):
		return {'name': acc.name, 'success': True, 'message': '探针', 'already_signed': False}

	async def fake_sign_in_with_token(acc, waf):
		return {'name': acc.name, 'success': True, 'message': '探针', 'already_signed': True}

	monkeypatch.setattr(bs, 'sign_in', fake_sign_in)
	monkeypatch.setattr(bs, 'sign_in_with_token', fake_sign_in_with_token)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))

	h = auth_headers()
	s = site(id='r19', label='R19', domain='https://r19.example')

	async def scenario(http):
		for method, path, name, mode, body in CHECKIN_ROUTES:
			url = path.replace('{site_id}', s.id)
			if mode == 'forwarder':
				monkeypatch.setattr(checkin_domain, name, make_probe(name))
			args = {}
			if body is not None:
				args['json'] = body
			step = f'{method} {path}'
			resp = await _req(http, method.lower(), url, headers=h, step=step, **args)
			assert resp.status_code == 200, f'{step} 状态码 {resp.status_code}: {resp.text}'
			got = resp.json()
			if mode == 'forwarder':
				assert got == {'probe': name}, f'{step} 未分发到 backend.checkin.{name}：{got}'
				assert calls[-1][0] == name, f'{step} 探针未被调用：{calls[-1:]}'
			else:
				# legacy 两条：入口编排必须经 backend.checkin 的原语
				assert calls[-1][0] == 'run_batch_checkin', f'{step} 未走 backend.checkin 编排：{calls[-1:]}'
				assert got['success'] is True and got['results'][0]['message'] == '探针'
				assert got['summary']['total'] == 1

	run_http(scenario)
	# 两条 legacy 各自调用一次原语（其余 17 条走 forwarder，不经过它）
	assert [c[0] for c in calls].count('run_batch_checkin') == 2, calls
