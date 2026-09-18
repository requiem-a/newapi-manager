"""阶段3：通用 new-api provider 的离线用例。

这类站点（gorouter / tabitoken …）接口同构，靠站点配置驱动。要点：
- 请求头必须同时带 Bearer token 与 New-Api-User，缺一即 401；
- 代理模式变化必须换 Session（Session 创建时就把 proxies 固定了）；
- Turnstile 探测失败要保守假定开启，宁可提示手动签，也别让自动签到静默失败。
"""

import asyncio
import json

import pytest

from backend.models import NewapiAccountItem, NewapiSite
from backend.providers import newapi


class FakeResponse:
	def __init__(self, status_code=200, payload=None, body=None):
		self.status_code = status_code
		self.text = body if body is not None else json.dumps(payload or {})
		self.headers = {'content-type': 'application/json'}

	def json(self):
		return json.loads(self.text)


class FakeSession:
	def __init__(self, routes):
		self.routes = routes
		self.calls = []

	def request(self, method, url, headers=None, json=None, proxies=None):
		self.calls.append({'method': method, 'url': url, 'headers': headers, 'proxies': proxies, 'json': json})
		for frag, resp in self.routes.items():
			if frag in url:
				return resp
		raise AssertionError(f'未预设的请求: {method} {url}')


@pytest.fixture
def patch_session(monkeypatch):
	holder = {}

	def install(routes):
		fake = FakeSession(routes)
		holder['fake'] = fake
		monkeypatch.setattr(newapi, 'get_session', lambda key, proxies=None: fake)
		return fake

	newapi.reset_status_cache()
	yield install
	newapi.reset_status_cache()


def site(**kw):
	kw.setdefault('id', 'tabitoken')
	kw.setdefault('label', 'T')
	kw.setdefault('domain', 'https://tabitoken.com')
	return NewapiSite(**kw)


def account():
	return NewapiAccountItem(name='号1', access_token='tok', user_id='42')


def run(coro):
	return asyncio.run(coro)


# ===== 请求头 =====


def test_请求头同时带token与user(patch_session):
	"""new-api 要求 Bearer token + New-Api-User 同时存在，缺一即 401。"""
	fake = patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})
	run(newapi.query_balance(site(), account()))
	h = fake.calls[0]['headers']
	assert h['Authorization'] == 'Bearer tok'
	assert h['new-api-user'] == '42'


def test_userkey可由站点配置覆盖(patch_session):
	fake = patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})
	run(newapi.query_balance(site(api_user_key='X-User'), account()))
	assert fake.calls[0]['headers']['X-User'] == '42'


# ===== 代理与 Session key =====


def test_走代理时使用本地出口(patch_session):
	fake = patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})
	run(newapi.query_balance(site(use_proxy=True), account()))
	assert fake.calls[0]['proxies']['https'] == newapi.PROXY


def test_直连站点不带代理(patch_session):
	"""站点在 Cloudflare 后直连 403 时应保持 use_proxy=True；显式关掉才直连。"""
	fake = patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})
	run(newapi.query_balance(site(use_proxy=False), account()))
	assert fake.calls[0]['proxies'] is None


def test_代理模式进入session_key(monkeypatch):
	"""Session 创建时固定 proxies，切换开关后必须换新 Session 才生效。"""
	keys = []

	def fake_get_session(key, proxies=None):
		keys.append(key)
		return FakeSession({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})

	monkeypatch.setattr(newapi, 'get_session', fake_get_session)
	run(newapi.query_balance(site(use_proxy=True), account()))
	run(newapi.query_balance(site(use_proxy=False), account()))
	assert keys[0] != keys[1]
	assert 'tabitoken' in keys[0]


# ===== 余额 =====


def test_余额按站点单位换算(patch_session):
	patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {'quota': 500000, 'used_quota': 250000, 'username': 'u'}})})
	r = run(newapi.query_balance(site(), account()))
	assert r['quota'] == 1.0 and r['used'] == 0.5
	assert r['success'] is True


def test_站点自定义单位生效(patch_session):
	patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {'quota': 1000, 'used_quota': 0}})})
	r = run(newapi.query_balance(site(quota_per_unit=100), account()))
	assert r['quota'] == 10.0


def test_接口返回失败时带出站点原因(patch_session):
	patch_session({'/api/user/self': FakeResponse(200, {'success': False, 'message': 'token 无效'})})
	r = run(newapi.query_balance(site(), account()))
	assert r['success'] is False and 'token 无效' in r['error']


def test_非200报状态码(patch_session):
	patch_session({'/api/user/self': FakeResponse(403, {})})
	r = run(newapi.query_balance(site(), account()))
	assert r['success'] is False and '403' in r['error']


# ===== 签到 =====


def test_签到成功(patch_session):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {'success': True, 'message': '签到成功'})})
	r = run(newapi.sign_in(site(), account()))
	assert r['success'] is True and r['already_signed'] is False
	assert fake.calls[0]['method'] == 'POST'


def test_今日已签识别为already(patch_session):
	"""今日已签返回 200 + success=false + '今日已签到'，要据此区分已签与失败。"""
	patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': '今日已签到'})})
	r = run(newapi.sign_in(site(), account()))
	assert r['success'] is True and r['already_signed'] is True


def test_Turnstile拦截单独标出(patch_session):
	"""这不是账号问题，调用方要据此提示走浏览器签到。"""
	patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': 'Turnstile token 为空'})})
	r = run(newapi.sign_in(site(), account()))
	assert r['success'] is False and r['turnstile_blocked'] is True


def test_其它失败不算turnstile(patch_session):
	patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': '额度不足'})})
	r = run(newapi.sign_in(site(), account()))
	assert r['success'] is False and 'turnstile_blocked' not in r


# ===== Turnstile 状态探测 =====


def test_探测到开启时返回sitekey(patch_session):
	patch_session({'/api/status': FakeResponse(200, {'data': {'turnstile_check': True, 'turnstile_site_key': 'K'}})})
	st = run(newapi.turnstile_status(site()))
	assert st == {'enabled': True, 'site_key': 'K', 'probed': True}


def test_探测到关闭时enabled为假(patch_session):
	"""站长关掉 Turnstile 后服务器端签到应自动恢复可用，无需改代码。"""
	patch_session({'/api/status': FakeResponse(200, {'data': {'turnstile_check': False}})})
	st = run(newapi.turnstile_status(site()))
	assert st['enabled'] is False and st['probed'] is True


def test_探测失败时保守假定开启(patch_session):
	"""宁可提示用户手动签，也别让自动签到静默失败。"""
	patch_session({'/api/status': FakeResponse(500, {})})
	st = run(newapi.turnstile_status(site()))
	assert st['enabled'] is True and st['probed'] is False


def test_探测结果带缓存不重复请求(patch_session):
	fake = patch_session({'/api/status': FakeResponse(200, {'data': {'turnstile_check': True}})})
	run(newapi.turnstile_status(site()))
	run(newapi.turnstile_status(site()))
	assert len(fake.calls) == 1, '5 分钟内不该重复探测'


def test_缓存按站点与代理模式区分(patch_session, monkeypatch):
	"""不同站点/不同出口的探测结果不能互相顶掉。"""
	keys = []

	def fake_get_session(key, proxies=None):
		keys.append(key)
		return FakeSession({'/api/status': FakeResponse(200, {'data': {'turnstile_check': True}})})

	monkeypatch.setattr(newapi, 'get_session', fake_get_session)
	run(newapi.turnstile_status(site(id='a', domain='https://a.com')))
	run(newapi.turnstile_status(site(id='b', domain='https://b.com')))
	assert len(set(keys)) == 2


# ===== 签到信息 =====


def test_签到信息解析奖励区间与统计(patch_session):
	patch_session(
		{
			'/api/user/checkin': FakeResponse(
				200,
				{
					'success': True,
					'data': {
						'enabled': True,
						'min_quota': 500000,
						'max_quota': 1000000,
						'stats': {'checked_in_today': True, 'total_checkins': 7, 'total_quota': 2500000},
					},
				},
			)
		}
	)
	r = run(newapi.checkin_info(site(), account()))
	assert r['min_reward'] == 1.0 and r['max_reward'] == 2.0
	assert r['checked_in_today'] is True and r['total_checkins'] == 7
	assert r['total_reward'] == 5.0


def test_签到信息用GET不触发签到(patch_session):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {'success': True, 'data': {}})})
	run(newapi.checkin_info(site(), account()))
	assert fake.calls[0]['method'] == 'GET', 'POST 会真签到；读状态必须用 GET'
