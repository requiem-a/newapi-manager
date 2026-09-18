"""阶段3：AgentRouter provider 的离线用例。

agentrouter.org 只能账号密码登录，且登录响应里的 quota 恒为 0（实测 4 个账号），
余额必须再读一次 /api/user/self。这条如果退回去，90 天历史会全变成 0。
"""

import asyncio
import json

import pytest

from backend.providers import agentrouter


class FakeResponse:
	def __init__(self, status_code=200, payload=None, body=None, cookies=None):
		self.status_code = status_code
		self.text = body if body is not None else json.dumps(payload or {})
		self.headers = {'content-type': 'application/json'}
		self.cookies = cookies or {}

	def json(self):
		return json.loads(self.text)


LOGIN_OK = FakeResponse(
	payload={
		'success': True,
		'message': '',
		# 登录响应里 quota/used_quota 存在但恒为 0 —— 实测如此，不能拿来记账
		'data': {'id': 105950, 'username': 'linuxdo_105950', 'quota': 0, 'used_quota': 0, 'checked_in': False},
	}
)
SELF_OK = FakeResponse(
	payload={'success': True, 'data': {'id': 105950, 'username': 'linuxdo_105950', 'quota': 1012500000, 'used_quota': 5000000}}
)


class FakeSession:
	def __init__(self, routes, cookies=None):
		self.routes = routes
		self.cookies = dict(cookies or {})
		self.calls = []

	def _pick(self, method, url):
		self.calls.append((method, url))
		for frag, resp in self.routes.items():
			if frag in url:
				return resp
		raise AssertionError(f'未预设的请求: {method} {url}')

	def post(self, url, **kw):
		return self._pick('POST', url)

	def get(self, url, **kw):
		return self._pick('GET', url)


@pytest.fixture
def patch_session(monkeypatch):
	def install(session):
		monkeypatch.setattr(agentrouter, 'get_session', lambda key, proxies=None: session)
		return session

	return install


def run(coro):
	return asyncio.run(coro)


# ===== 拦截识别 =====


def test_429识别为限流():
	why = agentrouter.block_reason(FakeResponse(429, body=''))
	assert '429' in why and '等几分钟' in why


def test_阿里云滑块识别为拦截():
	why = agentrouter.block_reason(FakeResponse(200, body='<div>aliyun_waf</div>'))
	assert '滑块' in why and '一段时间' in why


def test_正常响应返回None():
	assert agentrouter.block_reason(FakeResponse(200, payload={'success': True})) is None


# ===== 读取真实余额 =====


def test_余额取自user_self而非登录响应(patch_session):
	sess = patch_session(FakeSession({'/api/user/self': SELF_OK}, cookies={'session': 'S'}))
	quota, why = run(agentrouter.real_balance({'session': 'S'}, '105950'))

	assert quota['quota'] == 2025.0, '登录响应里是 0，取它就会把余额记成 0'
	assert quota['used'] == 10.0
	assert 'user/self' in sess.calls[0][1]


def test_没有userid直接返回原因():
	quota, why = run(agentrouter.real_balance({}, ''))
	assert quota is None and 'user id' in why


def test_读取余额失败返回原因而不是抛异常(patch_session):
	patch_session(FakeSession({'/api/user/self': FakeResponse(500)}))
	quota, why = run(agentrouter.real_balance({'session': 'S'}, '105950'))
	assert quota is None and '500' in why


def test_被拦截时报告拦截原因(patch_session):
	patch_session(FakeSession({'/api/user/self': FakeResponse(200, body='aliyun_waf')}))
	quota, why = run(agentrouter.real_balance({'session': 'S'}, '105950'))
	assert quota is None and '滑块' in why


def test_余额按站点单位换算(patch_session):
	patch_session(FakeSession({'/api/user/self': SELF_OK}))
	quota, _ = run(agentrouter.real_balance({'session': 'S'}, '105950'))
	assert quota['quota'] == 1012500000 / 500000


# ===== 登录查询余额 =====


def test_查询余额走登录加self(patch_session):
	sess = patch_session(FakeSession({'/api/user/login': LOGIN_OK, '/api/user/self': SELF_OK}, cookies={'session': 'S'}))
	r = run(agentrouter.query_balance(_account()))

	assert r['success'] is True
	assert r['quota'] == 2025.0
	assert any('/api/user/self' in c[1] for c in sess.calls), '必须额外打一次 /api/user/self'


def test_登录限流报成人话(patch_session):
	patch_session(FakeSession({'/api/user/login': FakeResponse(429, body='')}))
	r = run(agentrouter.query_balance(_account()))
	assert r['success'] is False
	assert '限流' in r['error'] and '429' in r['error']


def test_读余额失败时说明是哪一步(patch_session):
	patch_session(FakeSession({'/api/user/login': LOGIN_OK, '/api/user/self': FakeResponse(500)}))
	r = run(agentrouter.query_balance(_account()))
	assert r['success'] is False
	assert '余额' in r['error'] and 'HTTP 500' in r['error']


def test_登录失败带出站点原因(patch_session):
	patch_session(FakeSession({'/api/user/login': FakeResponse(200, payload={'success': False, 'message': '密码错误'})}))
	r = run(agentrouter.query_balance(_account()))
	assert r['success'] is False and '密码错误' in r['error']


# ===== 登录签到 =====


def test_签到成功时带上真实余额(patch_session):
	patch_session(FakeSession({'/api/user/login': LOGIN_OK, '/api/user/self': SELF_OK}, cookies={'session': 'S'}))
	r = run(agentrouter.sign_in(_account()))
	assert r['already_signed'] is False and r['message'] == '签到成功'
	assert r['quota'] == 2025.0 and r['used'] == 10.0


def test_签到取余额失败时quota留空以跳过记账(patch_session):
	patch_session(FakeSession({'/api/user/login': LOGIN_OK, '/api/user/self': FakeResponse(500)}))
	r = run(agentrouter.sign_in(_account()))
	assert r['success'] is True, '签到本身成功了，不该因为读余额失败就判为签到失败'
	assert r['quota'] is None, 'quota 为 None 时调用方会跳过记账，避免 0 污染当天基线'


def _account():
	from backend.models import LoginAccountItem

	return LoginAccountItem(name='6', username='u', password='p')
