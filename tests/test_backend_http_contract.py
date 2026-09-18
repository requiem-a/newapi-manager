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

import pytest
from fastapi.testclient import TestClient

import balance_server as bs


@pytest.fixture
def client(monkeypatch):
	"""带鉴权的 TestClient。认证用固定密码，不读真实 .env。"""
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'admin')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'test-pass')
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
