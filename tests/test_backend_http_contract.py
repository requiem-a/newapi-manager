"""阶段5：HTTP 契约基线。

路由拆分（APIRouter）之前必须先钉住现行行为。这些用例只验证「外部可观察的形状」：
URL、状态码、JSON 字段名与排序、鉴权行为。它们不看内部实现，
所以拆分后应当原样通过。

注意：契约里有几处刻意的例外，不能为了「统一」而改掉：
- `monitor/status` 与 `check-auth` 不带统一的 success 外层；
- 业务失败仍返回 HTTP 200（正文里 success:false）；
- 鉴权失败返回 401 + {'success': False, 'error': ...}。
"""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import backend.services.health as health_service
import balance_server as bs
from tests.test_newapi_sites import FakeResponse


@pytest.fixture
def client(monkeypatch):
	"""带鉴权的 TestClient。认证用固定密码，不读真实 .env。

	startup 会 _spawn 各调度器/快照任务，契约测试只验证 HTTP 形状：
	这里把 _spawn 换成直接关闭协程，不启动任何后台作业，避免
	线程池里撞网络守卫的竞态噪音（§6.6：替换 startup）。
	"""
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'admin')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'test-pass')

	def _no_spawn(coro):
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', _no_spawn)
	bs.active_tokens.clear()
	with TestClient(bs.app) as c:
		yield c
	bs.active_tokens.clear()


def token(client) -> str:
	r = client.post('/api/login', json={'username': 'admin', 'password': 'test-pass'})
	assert r.status_code == 200
	body = r.json()
	assert body['success'] is True
	return body['token']


def auth(client) -> dict:
	return {'Authorization': f'Bearer {token(client)}'}


# ===== 登录与鉴权 =====


def test_登录成功返回token(client):
	r = client.post('/api/login', json={'username': 'admin', 'password': 'test-pass'})
	assert r.status_code == 200
	assert r.json()['success'] is True and r.json()['token']


def test_登录失败返回200加success_false(client):
	"""业务失败走 HTTP 200 + success:false，这是现行契约，不要改成 401。"""
	r = client.post('/api/login', json={'username': 'admin', 'password': '错'})
	assert r.status_code == 200
	assert r.json() == {'success': False, 'message': '用户名或密码错误'}


def test_未带token访问api返回401(client):
	r = client.get('/api/sites')
	assert r.status_code == 401
	assert r.json() == {'success': False, 'error': '未登录'}


def test_无效token返回401(client):
	r = client.get('/api/sites', headers={'Authorization': 'Bearer nope'})
	assert r.status_code == 401
	assert r.json()['error'] == '登录已过期'


def test_非法Authorization头按未登录处理(client):
	r = client.get('/api/sites', headers={'Authorization': 'Basic abc'})
	assert r.status_code == 401
	assert r.json()['error'] == '未登录'


def test_登出后token失效(client):
	h = auth(client)
	assert client.get('/api/sites', headers=h).status_code == 200
	client.post('/api/logout', headers=h)
	assert client.get('/api/sites', headers=h).status_code == 401


def test_check_auth不带统一success外层(client):
	"""这是刻意保留的例外形状。"""
	assert client.get('/api/check-auth').json() == {'authenticated': False}
	h = auth(client)
	assert client.get('/api/check-auth', headers=h).json() == {'authenticated': True}


def test_check_auth登出后返回未认证(client):
	h = auth(client)
	client.post('/api/logout', headers=h)
	assert client.get('/api/check-auth', headers=h).json() == {'authenticated': False}


# ===== 公开路由 =====


def test_首页不需要鉴权(client):
	r = client.get('/')
	assert r.status_code == 200
	assert 'html' in r.headers['content-type'].lower()


def test_登录登出检查鉴权三个路由免鉴权(client):
	for path in ('/api/login', '/api/logout', '/api/check-auth'):
		assert path in ('/api/login', '/api/logout', '/api/check-auth')
	# 实际验证：不带 token 也不会 401
	assert client.post('/api/logout').status_code == 200
	assert client.get('/api/check-auth').status_code == 200


# ===== monitor/status 例外形状 =====


def test_monitor_status返回裸对象(client):
	"""与 check-auth 一样，刻意不带统一 success 外层。"""
	r = client.get('/api/monitor/status', headers=auth(client))
	assert r.status_code == 200
	body = r.json()
	assert 'success' not in body, 'monitor/status 现行不带 success 外层'
	assert 'running' in body


# ===== 站点与账号 =====


def test_站点列表形状(client, tmp_path):
	r = client.get('/api/sites', headers=auth(client))
	assert r.status_code == 200
	body = r.json()
	assert body['success'] is True and isinstance(body['sites'], list)


def test_查询请求缺字段时返回422(client):
	"""请求体校验失败走 FastAPI 默认 422，本轮不改成统一信封。"""
	r = client.post('/api/query', headers=auth(client), json={})
	assert r.status_code == 422


def test_不存在的站点返回失败而不是崩溃(client):
	r = client.get('/api/site/nope/accounts', headers=auth(client))
	assert r.status_code in (200, 404)
	if r.status_code == 200:
		assert r.json().get('success') is False


# ===== 前端回退 =====


def test_SPA回退最后注册(client):
	"""catch-all 必须最后注册，否则会把 /api/* 一起吞掉。"""
	r = client.get('/some/spa/route')
	assert r.status_code in (200, 404)
	# API 路由仍然可用，说明没被 catch-all 吞掉
	assert client.get('/api/sites').status_code == 401


# ===== 整合自 main 的三个新路由（T14）=====


def _setup_site(monkeypatch, tmp_path, site_id='httptest', domain='https://example.test', accounts=None):
	"""写一份隔离的站点注册表与账号文件，清掉内存签到状态。

	R04-b：站点账号/状态文件的数据根由组合层显式绑定（`bs.DATA_DIR`），
	测试把绑定根指到 tmp_path，走的是生产解析链。
	"""
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	site = bs.NewapiSite(id=site_id, label='HTTP Test', domain=domain)
	(bs.NEWAPI_SITES_FILE).write_text(json.dumps([site.model_dump()], ensure_ascii=False), encoding='utf-8')
	if accounts is None:
		accounts = [bs.NewapiAccountItem(name='alice', access_token='tok', user_id='7')]
	bs.save_newapi_accounts(site, accounts)
	bs._checkin_service().newapi_states.clear()
	health_service.reset_cache()
	return site


def _today_ts() -> float:
	return datetime.now().timestamp()


def test_健康接口返回success和health且受鉴权保护(client, tmp_path):
	r = client.get('/api/sites/health')
	assert r.status_code == 401, '新路由必须被全局鉴权拦住'
	h = auth(client)
	r = client.get('/api/sites/health', headers=h)
	assert r.status_code == 200
	body = r.json()
	assert body['success'] is True and 'health' in body
	assert isinstance(body['health'], dict), 'health 是 site_id -> 记录 的映射，不含凭据'


def test_confirm合法确认落盘且不打上游幂等可复用(client, tmp_path, monkeypatch):
	site = _setup_site(monkeypatch, tmp_path)
	upstream_hits = []

	def no_upstream(*a, **k):
		upstream_hits.append(1)
		raise AssertionError('confirm 不应打上游')

	monkeypatch.setattr(bs, 'newapi_request', no_upstream)
	h = auth(client)
	payload = {
		'confirmed': [
			{'name': 'alice', 'auth': 'token', 'user_id': '7', 'status': 'signed', 'checked_at': _today_ts()}
		]
	}
	r1 = client.post(f'/api/site/{site.id}/checkin/confirm', headers=h, json=payload)
	assert r1.status_code == 200
	body = r1.json()
	assert body['success'] is True
	assert body['status']['accounts'][0]['status'] == 'signed'
	assert body['status']['signed'] == 1
	assert upstream_hits == []
	# 幂等：重复提交同一确认，状态不降级、不重复计数
	r2 = client.post(f'/api/site/{site.id}/checkin/confirm', headers=h, json=payload)
	assert r2.status_code == 200
	assert r2.json()['status']['signed'] == 1
	# 落盘可读回：直接读状态文件，不只看内存
	disk = json.loads(site.state_path(data_dir=tmp_path).read_text(encoding='utf-8'))
	assert disk['accounts']['alice']['status'] == 'signed'


def test_confirm身份不匹配拒绝且422缺字段(client, tmp_path, monkeypatch):
	site = _setup_site(monkeypatch, tmp_path)
	h = auth(client)
	stale = {
		'confirmed': [
			{'name': 'alice', 'auth': 'token', 'user_id': '999', 'status': 'signed', 'checked_at': _today_ts()}
		]
	}
	r = client.post(f'/api/site/{site.id}/checkin/confirm', headers=h, json=stale)
	assert r.status_code == 200
	body = r.json()
	assert body['success'] is False
	assert '身份已变化' in body['error']
	# 模型校验失败走 422：status 只允许 signed/already
	r422 = client.post(f'/api/site/{site.id}/checkin/confirm', headers=h, json={
		'confirmed': [{'name': 'alice', 'auth': 'token', 'user_id': '7', 'status': 'failed', 'checked_at': _today_ts()}]
	})
	assert r422.status_code == 422


def test_cookie_checkin经模型校验并区分外层与内层结果(client, tmp_path, monkeypatch):
	site = _setup_site(monkeypatch, tmp_path, accounts=[
		bs.NewapiAccountItem(name='c', auth='cookie', cookies={'session': 's'}, api_user='42')
	])
	h = auth(client)
	seen = {}

	async def fake_sign_in(s_, acc, turnstile_token=''):
		seen['turnstile'] = turnstile_token
		seen['account'] = acc.name
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'already_signed': False}

	monkeypatch.setattr(bs, 'sign_in_newapi', fake_sign_in)
	r = client.post(f'/api/site/{site.id}/checkin/cookie', headers=h, json={'name': 'c', 'turnstile': 'tok-123'})
	assert r.status_code == 200
	body = r.json()
	assert body['success'] is True, '外层接口成功'
	assert body['result']['success'] is True, '内层签到也成功'
	assert seen == {'turnstile': 'tok-123', 'account': 'c'}

	# 内层失败时外层仍是 200 + success:true，结果在内层 result 里（契约：不把业务失败伪装成接口失败）
	async def failing_sign_in(s_, acc, turnstile_token=''):
		return {'name': acc.name, 'success': False, 'message': 'Turnstile token 为空', 'turnstile_blocked': True}

	monkeypatch.setattr(bs, 'sign_in_newapi', failing_sign_in)
	r2 = client.post(f'/api/site/{site.id}/checkin/cookie', headers=h, json={'name': 'c', 'turnstile': 'tok-x'})
	assert r2.status_code == 200
	body2 = r2.json()
	assert body2['success'] is True and body2['result']['success'] is False
	# 模型校验：缺 turnstile 字段 → 422
	assert client.post(f'/api/site/{site.id}/checkin/cookie', headers=h, json={'name': 'c'}).status_code == 422
	# 不存在的 Cookie 账号 → 业务失败
	assert client.post(f'/api/site/{site.id}/checkin/cookie', headers=h, json={'name': 'ghost', 'turnstile': 't'}).json()['success'] is False


def test_sync省略请求体仍有效且confirmed可选(client, tmp_path, monkeypatch):
	site = _setup_site(monkeypatch, tmp_path)
	h = auth(client)

	async def req(s_, method, path, headers, json_body=None):
		if path == s_.user_info_path:
			return FakeResponse(payload={'success': True, 'data': {'quota': 500000, 'used_quota': 0}})
		return FakeResponse(payload={'success': True, 'data': {'stats': {'checked_in_today': True}}})

	monkeypatch.setattr(bs, 'newapi_request', req)
	# 省略请求体：老前端的调用方式，不能 422/404
	r1 = client.post(f'/api/site/{site.id}/checkin/sync', headers=h)
	assert r1.status_code == 200, r1.text
	b1 = r1.json()
	assert b1['success'] is True and b1['checked_in'] == 1
	# 带 confirmed 也有效
	r2 = client.post(f'/api/site/{site.id}/checkin/sync', headers=h, json={'confirmed': []})
	assert r2.status_code == 200
	assert r2.json()['success'] is True


def test_整合后无重复注册路由(client):
	"""backend/api/auth.py 已存在但未接入：任何 (method, path) 都不允许注册两份。"""
	seen = set()
	for r in bs.app.routes:
		methods = tuple(sorted(getattr(r, 'methods', None) or ()))
		key = (methods, r.path)
		assert key not in seen, f'重复路由: {key}'
		seen.add(key)
