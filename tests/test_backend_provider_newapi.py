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


def cookie_account(**kw):
	kw.setdefault('name', 'cookie号')
	kw.setdefault('cookies', {'session': 'abc=1; extra=2'})
	kw.setdefault('api_user', '42')
	return NewapiAccountItem(auth='cookie', **kw)


def test_cookie账号只发Cookie不发Authorization(patch_session):
	"""两种凭据不能混发：残留的 token 发出去站点就认错人或 401。"""
	fake = patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})
	run(newapi.query_balance(site(), cookie_account()))
	h = fake.calls[0]['headers']
	assert 'Authorization' not in h
	assert 'session=' in h['Cookie'] and 'abc=1' in h['Cookie']
	assert h['new-api-user'] == '42', 'Cookie 账号身份取 api_user'


def test_token账号不发残留Cookie(patch_session):
	"""旧数据里可能带着历史 Cookie 字段；auth=token 时绝不能把 Cookie 一起发出去。"""
	fake = patch_session({'/api/user/self': FakeResponse(200, {'success': True, 'data': {}})})
	acc = NewapiAccountItem(name='号1', access_token='tok', user_id='42')
	run(newapi.query_balance(site(), acc))
	assert 'Cookie' not in fake.calls[0]['headers']


# ===== 查询失败分类（main 整合：reason）=====


def test_reason分类覆盖全部来源(patch_session):
	"""401/403 → auth_rejected；429 → rate_limited；5xx → site_down；
	其他 HTTP（如 418）→ unknown；HTTP 200 但业务失败 → api_error；网络异常 → site_down。"""
	cases = {
		401: 'auth_rejected',
		403: 'auth_rejected',
		429: 'rate_limited',
		502: 'site_down',
		418: 'unknown',
	}
	for status, reason in cases.items():
		patch_session({'/api/user/self': FakeResponse(status, {})})
		r = run(newapi.query_balance(site(), account()))
		assert r['reason'] == reason, f'HTTP {status} 应分类为 {reason}'
	# 业务失败：HTTP 200 但 success=false
	patch_session({'/api/user/self': FakeResponse(200, {'success': False, 'message': '无权访问'})})
	r = run(newapi.query_balance(site(), account()))
	assert r['reason'] == 'api_error'
	# 网络异常
	patch_session({'/api/user/self': ConnectionError('offline')})
	r = run(newapi.query_balance(site(), account()))
	assert r['reason'] == 'site_down'


def test_classify函数本体(patch_session):
	assert newapi.classify_query_error(None, '网络异常') == 'site_down'
	assert newapi.classify_query_error(401, '') == 'auth_rejected'
	assert newapi.classify_query_error(429, '') == 'rate_limited'
	assert newapi.classify_query_error(500, '') == 'site_down'
	assert newapi.classify_query_error(200, '') == 'unknown'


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


@pytest.mark.parametrize('message', [
	'无法确认是否已签到',
	'尚未签到，请先检查已签到记录',
	'昨日已签到',
	'查询已签到状态失败',
])
def test_含已签字样的失败不冒充成功(patch_session, message):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': message})})
	result = run(newapi.sign_in(site(), account()))
	assert result['success'] is False
	assert not result.get('already_signed')
	assert result['message'] == message
	assert len(fake.calls) == 1


@pytest.mark.parametrize('success', ['false', 'true', 1, {'ok': True}, None])
def test_签到成功字段必须是布尔值(patch_session, success):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {'success': success, 'message': '今日已签到'})})
	result = run(newapi.sign_in(site(), account()))
	assert result['success'] is False
	assert len(fake.calls) == 1


@pytest.mark.parametrize('message', [None, 42, ['今日已签到'], {'message': '今日已签到'}])
def test_异常签到文案不引起再次提交(patch_session, message):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': message})})
	result = run(newapi.sign_in(site(), account()))
	assert result['success'] is False
	assert isinstance(result['message'], str)
	assert len(fake.calls) == 1


def test_非对象签到响应不引起再次提交(patch_session):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, ['今日已签到'])})
	result = run(newapi.sign_in(site(), account()))
	assert result['success'] is False
	assert len(fake.calls) == 1


def test_Turnstile失败文案提及已签仍需浏览器验证(patch_session):
	patch_session({'/api/user/checkin': FakeResponse(200, {
		'success': False, 'message': 'Turnstile 验证失败，无法确认是否已签到',
	})})
	result = run(newapi.sign_in(site(), account()))
	assert result['success'] is False
	assert result['turnstile_blocked'] is True


def test_Turnstile拦截单独标出(patch_session):
	"""这不是账号问题，调用方要据此提示走浏览器签到。"""
	patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': 'Turnstile token 为空'})})
	r = run(newapi.sign_in(site(), account()))
	assert r['success'] is False and r['turnstile_blocked'] is True


def test_其它失败不算turnstile(patch_session):
	patch_session({'/api/user/checkin': FakeResponse(200, {'success': False, 'message': '额度不足'})})
	r = run(newapi.sign_in(site(), account()))
	assert r['success'] is False and 'turnstile_blocked' not in r


# ===== 带 Turnstile token 的签到（main 整合：一次性兑换）=====


def test_带token签到拼进query且正确编码(patch_session):
	"""签到路径已有 query 用 & 追加，没有用 ?；特殊字符要 URL 编码。"""
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {'success': True})})
	run(newapi.sign_in(site(sign_in_path='/api/user/checkin?foo=1'), account(), 'tok+1/2'))
	assert fake.calls[0]['url'].endswith('/api/user/checkin?foo=1&turnstile=tok%2B1%2F2')
	run(newapi.sign_in(site(), account(), 'tok+1/2'))
	assert fake.calls[1]['url'].endswith('/api/user/checkin?turnstile=tok%2B1%2F2')


def test_带token网络失败只发一次(patch_session):
	"""一次性 token 只能兑换一次，网络失败也不能自动重放。"""
	fake = patch_session({'/api/user/checkin': ConnectionError('offline')})
	r = run(newapi.sign_in(site(), account(), 'one-shot-token'))
	assert r['success'] is False
	assert len(fake.calls) == 1, '带 token 的签到禁止重试'


def test_带tokenHTTP拒绝时正文成功不算数(patch_session):
	"""先看 HTTP 状态码：4xx/5xx 即使正文写 success 也不能当成签到成功。"""
	patch_session({'/api/user/checkin': FakeResponse(403, {'success': True, 'message': '签到成功'})})
	r = run(newapi.sign_in(site(), account(), 'one-shot-token'))
	assert r['success'] is False


def test_不带token保留三次重试(patch_session):
	"""普通代签没有一次性 token 的限制，网络抖动仍按原有策略重试。"""
	fake = patch_session({'/api/user/checkin': ConnectionError('offline')})
	run(newapi.sign_in(site(), account()))
	assert len(fake.calls) == 3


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


@pytest.mark.parametrize('success', ['false', 'true', 1, {'ok': True}, None])
def test_签到核对成功字段必须是布尔真值(patch_session, success):
	fake = patch_session({'/api/user/checkin': FakeResponse(200, {
		'success': success, 'data': {'stats': {'checked_in_today': True}},
	})})
	result = run(newapi.checkin_info(site(), account()))
	assert result['success'] is False
	assert 'checked_in_today' not in result
	assert len(fake.calls) == 1 and fake.calls[0]['method'] == 'GET'
