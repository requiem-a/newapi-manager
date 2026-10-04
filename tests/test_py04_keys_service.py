"""PY-04 密钥服务与三条路由的行为验收（本批新增）。

覆盖验收规格 §9 的 PY04-A — PY04-E。核心约束（规格原文）：

- **PY04-A**：通过三条 `/api/keys/*` **HTTP 入口**调用四类账号替身，实际进入新服务，
  账号引用、provider 标签、字段与失败形状与基线一致；
- **PY04-B**：上游返回旧数组 / 新分页、明文 / 脱敏 key、超过当前页容量时，
  `keys`/`total`/`truncated` 与额度换算保留；**本阶段不悄悄拉全量或改变分页**；
- **PY04-C**：首次列出、命中缓存、显式 refresh、模拟进程重启；原列表与明文缓存行为保持，
  命中/刷新标识正确，**不改变补取等待策略**；
- **PY04-D**：批量明文接口不可用 / 限流 / 部分失败时，原批量与逐条回退及 warning 边界保留，
  **不导出脱敏值**，上游写操作无新增重试；
- **PY04-E**：新建/删除成功与失败、两账号同一上游 key ID；成功只更新正确账号的缓存，
  失败不误删另一个账号的缓存，输入/出参兼容。

另含规格 §3 要求的**缓存身份修复**证据：`_keys_list_cache` 与 `_key_value_cache` 的
对象一致性要在**加载后 / 重置后**两个时点检查（不只在初始化时比较）。

测试全程离线（conftest 的网络守卫全局生效），只用虚构账号与虚构响应，不发真实上游请求。
"""

import asyncio
import json
import time

import pytest

import balance_server as bs
from backend.repositories import ref as ref_repo
from backend.services import keys

SITE_ID = 'demo'
SITE_LABEL = 'Demo'

# 虚构 sk-key 明文：形状像上游返回的 48 位串，但完全是编造的，不对应任何真实密钥。
FULL_KEY = 'FICT0001thisisafabricatedskkeyvalue0000000000001'
MASKED_KEY = 'FICT****'

# 列表缓存条目时间戳：必须贴近“现在”，否则落盘时的 30 天清理会先把预置条目删掉
# （`KeyCacheStore.save()` 按 `ts` 清过期条目，这是迁移前就有的行为）。
NOW_TS = time.time()

FAKE_USER = 'py04-admin'
FAKE_PASS = 'py04-test-pass'


class FakeResponse:
	def __init__(self, status_code=200, payload=None, body=None):
		self.status_code = status_code
		self.text = body if body is not None else json.dumps(payload or {})
		self.headers = {'content-type': 'application/json'}
		self.cookies = {}

	def json(self):
		return json.loads(self.text)


def ok(data):
	return FakeResponse(payload={'success': True, 'message': '', 'data': data})


def fail(message):
	return FakeResponse(payload={'success': False, 'message': message})


def token(id=1, name='k', key=MASKED_KEY, **kw):
	"""一条上游 `/api/token/` 记录（虚构）。"""
	base = {
		'id': id,
		'user_id': 1,
		'key': key,
		'status': 1,
		'name': name,
		'created_time': 1786000000,
		'accessed_time': 1786100000,
		'expired_time': -1,
		'remain_quota': 500000,
		'unlimited_quota': False,
		'model_limits_enabled': False,
		'model_limits': '',
		'allow_ips': '',
		'used_quota': 250000,
		'group': 'default',
	}
	base.update(kw)
	return base


class FakeUpstream:
	"""上游替身：按 (method, path-without-query) 给预设响应，并记录请求序列。"""

	def __init__(self, routes):
		self.routes = dict(routes)
		self.calls = []

	async def request(self, method, path, json_body=None):
		key = (method, path.split('?')[0])
		self.calls.append((method, path, json_body))
		resp = self.routes.get(key)
		if resp is None:
			raise AssertionError(f'未预设的请求: {method} {path}')
		return resp(json_body) if callable(resp) else resp

	def count(self, method, path):
		return len([c for c in self.calls if c[0] == method and c[1].split('?')[0] == path])


@pytest.fixture(autouse=True)
def isolated_caches(monkeypatch, tmp_path):
	"""缓存隔离：独立临时文件 + 就地清空（保持对象同一性）。"""
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'keys_cache.json')
	keys.keys_cache.reset()
	keys._key_value_cache.clear()
	keys._agentrouter_key_sessions.clear()
	keys._keys_reveal_until.clear()
	keys.reset_owner_registry()
	yield
	keys.keys_cache.reset()
	keys._key_value_cache.clear()
	keys._agentrouter_key_sessions.clear()
	keys._keys_reveal_until.clear()
	keys.reset_owner_registry()


@pytest.fixture
def client(monkeypatch):
	"""带鉴权的 TestClient。

	startup 会 `_spawn` 各调度器/快照任务；本文件只验证密钥 HTTP 形状，
	把 `_spawn` 换成直接关闭协程，不启动后台作业（与契约测试同一做法），
	避免线程池里撞网络守卫的竞态噪音。
	"""
	from fastapi.testclient import TestClient

	monkeypatch.setattr(bs, 'AUTH_USERNAME', FAKE_USER)
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', FAKE_PASS)

	def _no_spawn(coro):
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', _no_spawn)
	bs.active_tokens.clear()
	with TestClient(bs.app) as c:
		r = c.post('/api/login', json={'username': FAKE_USER, 'password': FAKE_PASS})
		assert r.status_code == 200 and r.json()['success'] is True, r.text
		c.headers.update({'Authorization': f'Bearer {r.json()["token"]}'})
		yield c
	bs.active_tokens.clear()


def _install_four_accounts(monkeypatch):
	"""四类账号替身（虚构）：token:0 / cookie:0 / login:0 / site:demo:0。"""
	site = bs.NewapiSite(id=SITE_ID, label=SITE_LABEL, domain='https://demo.invalid', quota_per_unit=1000000)
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='pat0', access_token='PAT-FAKE', user_id='11')])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [bs.AccountItem(name='ck0', cookies={'session': 'S-FAKE'}, api_user='22')])
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='ar0', username='u', password='p')])
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site if sid == SITE_ID else None)
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda s: [bs.NewapiAccountItem(name='st0', access_token='SITE-FAKE', user_id='33')])

	async def _no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _no_waf)

	async def _agentrouter_login(account):
		return {'session': 'AR-FAKE'}, '44'

	monkeypatch.setattr(bs, '_agentrouter_session', _agentrouter_login)
	return site


def _wire_site_upstream(monkeypatch, up):
	"""把通用站点请求指向替身。"""
	monkeypatch.setattr(
		bs, 'newapi_request',
		lambda site, method, path, headers, json_body=None: up.request(method, path, json_body),
	)


def _wire_site_proxied_upstream(monkeypatch, up):
	"""把通用站点的**一次性代理**请求（撞限流换出口后的通道）指向替身。"""
	monkeypatch.setattr(
		bs, '_proxied_newapi_request',
		lambda site, method, path, headers, json_body=None: up.request(method, path, json_body),
	)


def _digest(ref, **kw):
	"""当前配置下该 ref 的缓存归属摘要（与产品同一套派生，不联网）。"""
	owner = keys.owner_for_ref(ref, **kw)
	assert owner is not None, f'归属快照必须能算出：{ref}'
	return owner.digest()


class _FakeSession:
	"""curl_cffi Session 替身：把 `request` 转到 FakeUpstream（不碰网络）。"""

	def __init__(self, up):
		self.up = up
		self.cookies = {}

	def request(self, method, url, headers=None, cookies=None, json=None, **kw):
		path = url.split('/', 3)[-1]
		resp = asyncio.run(self.up.request(method.upper(), '/' + path, json))
		return resp


def _patch_agentrouter_session(monkeypatch, up):
	"""agentrouter 账号的请求闭包经 `bs._get_cffi_session` 取 Session；换成替身。"""
	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: _FakeSession(up))


# ===== PY04-A：三条 HTTP 入口 × 四类账号 =====


def test_PY04A_四类账号都能经HTTP列出密钥且引用与provider标签一致(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok({'page': 1, 'total': 1, 'items': [token(id=1, key=FULL_KEY)]})})
	monkeypatch.setattr(
		bs, 'anyrouter_request',
		lambda method, url, headers, cookies=None, json_body=None: up.request(method, '/api/token/', json_body),
	)
	monkeypatch.setattr(bs, 'anyrouter_block_reason', lambda resp: None)
	_wire_site_upstream(monkeypatch, up)
	# agentrouter 账号的请求闭包走 `_get_cffi_session`（测试替换点），换成返回预设响应的替身会话
	_patch_agentrouter_session(monkeypatch, up)

	r = client.post('/api/keys/list', json={'refs': ['token:0', 'cookie:0', 'login:0', 'site:demo:0']})
	assert r.status_code == 200, r.text
	body = r.json()
	assert body['success'] is True
	accounts = body['accounts']
	assert [a['ref'] for a in accounts] == ['token:0', 'cookie:0', 'login:0', 'site:demo:0'], '必须保持传入顺序'
	assert [a['name'] for a in accounts] == ['pat0', 'ck0', 'ar0', 'st0']
	assert [a['provider'] for a in accounts] == ['AnyRouter', 'AnyRouter', 'AgentRouter', 'Demo'], 'provider 标签与基线一致'
	for a in accounts:
		assert a['success'] is True, a
		assert a['keys'][0]['key'] == FULL_KEY and a['keys'][0]['masked'] is False
		assert set(a['keys'][0]) >= {'id', 'name', 'key', 'masked', 'status', 'remain_quota', 'used_quota'}


def test_PY04A_失败的账号引用返回错误占位而不影响其它账号(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok({'items': [token(key=FULL_KEY)], 'total': 1})})
	_wire_site_upstream(monkeypatch, up)

	r = client.post('/api/keys/list', json={'refs': ['nope', 'site:demo:0']})
	body = r.json()
	assert r.status_code == 200 and body['success'] is True
	assert body['accounts'][0] == {
		'ref': 'nope', 'name': 'nope', 'provider': '', 'success': False, 'error': '未知的账号类型：nope',
	}, '失败形状与基线逐字一致'
	assert body['accounts'][1]['success'] is True


def test_PY04A_未指定账号与create名称为空的失败形状与基线一致(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	empty = client.post('/api/keys/list', json={'refs': []})
	noname = client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': '  '})
	noid = client.post('/api/keys/delete', json={'ref': 'site:demo:0'})
	assert empty.json() == {'success': False, 'error': '没有指定账号'}
	assert noname.json() == {'success': False, 'error': '密钥名称不能为空'}
	assert noid.json() == {'success': False, 'error': '没有指定密钥 id'}


# ===== PY04-B：列表形态、脱敏、分页 =====


def test_PY04B_旧数组形态与新分页形态都保留total与truncated(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok([token(id=1, key=FULL_KEY, name='old')])})
	_wire_site_upstream(monkeypatch, up)
	old = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert old['total'] == 1 and old['truncated'] is False and old['keys'][0]['name'] == 'old'

	up2 = FakeUpstream({('GET', '/api/token/'): ok({'page': 1, 'total': 300, 'items': [token(id=2, key=FULL_KEY)]})})
	_wire_site_upstream(monkeypatch, up2)
	new = client.post('/api/keys/list', json={'refs': ['site:demo:0'], 'refresh': True}).json()['accounts'][0]
	assert new['total'] == 300 and new['truncated'] is True


def test_PY04B_只取第一页不扩分页也不悄悄拉全量(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok({'page': 1, 'total': 300, 'items': [token(id=1, key=FULL_KEY)]})})
	_wire_site_upstream(monkeypatch, up)
	client.post('/api/keys/list', json={'refs': ['site:demo:0']})
	gets = [c for c in up.calls if c[0] == 'GET']
	assert len(gets) == 1, '本阶段不改变分页：只请求第一页一次'
	assert 'p=1' in gets[0][1] and f'page_size={bs.TOKEN_PAGE_SIZE}' in gets[0][1], gets[0][1]
	assert up.count('GET', '/api/token/') == 1, '不因为 total 大就翻页拉全量'


def test_PY04B_额度按站点单位换算且脱敏标记保留(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok({'items': [
		token(id=1, key=MASKED_KEY, remain_quota=1500000, used_quota=250000),
	], 'total': 1})})
	up.routes[('POST', '/api/token/batch/keys')] = FakeResponse(status_code=404)
	up.routes[('POST', '/api/token/1/key')] = ok({'key': FULL_KEY})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	row = acc['keys'][0]
	assert row['remain_quota'] == 1.5 and row['used_quota'] == 0.25, 'quota_per_unit=1000000 必须换算成美元'
	assert row['key'] == FULL_KEY and row['masked'] is False, '逐条取到全量后应替换脱敏值'


# ===== PY04-C：缓存命中 / refresh / 重启 / 对象一致性 =====


def test_PY04C_首次列出落缓存_第二次零上游且带命中标识(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	first = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert not first.get('cached'), '首次列出不是缓存命中'
	before = len(up.calls)
	second = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert second.get('cached') is True and second.get('cached_at')
	assert second['keys'] == first['keys'] and second['success'] is True
	assert len(up.calls) == before, '命中缓存后零上游请求'


def test_PY04C_refresh绕过列表缓存重查列表(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	client.post('/api/keys/list', json={'refs': ['site:demo:0']})
	n = len(up.calls)
	refreshed = client.post('/api/keys/list', json={'refs': ['site:demo:0'], 'refresh': True}).json()['accounts'][0]
	assert not refreshed.get('cached'), 'refresh 必须绕过缓存'
	assert len(up.calls) > n and up.count('GET', '/api/token/') == 2, '必须重查列表'


def test_PY04C_模拟重启后缓存从磁盘恢复且明文值可见(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	client.post('/api/keys/list', json={'refs': ['site:demo:0']})
	assert bs.KEYS_CACHE_FILE.exists(), '列表缓存必须落盘'
	# 模拟进程重启：清内存缓存对象（就地），再从磁盘恢复
	keys.keys_cache.reset()
	bs.load_keys_list_cache()
	before = len(up.calls)
	after = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert after['cached'] is True and after['keys'][0]['key'] == FULL_KEY, '落盘的是全量成品，重启后直接可见'
	assert len(up.calls) == before, '重启后命中缓存仍零上游'


def test_PY04C_列表缓存身份在加载后与重置后都不变(monkeypatch, tmp_path):
	"""规格 §3 强制项：一致性必须在**加载后 / 重置后**都检查，不只看初始化。

	迁移前 `load_keys_list_cache()` 会 `global _keys_list_cache` 并把模块名重绑成新 dict，
	任何启动前拿到的引用都会静默变成陈旧副本。修复后一律就地改，对象恒为同一个。
	"""
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'keys_cache.json')
	_install_four_accounts(monkeypatch)
	live = keys.keys_cache.items
	assert bs._keys_list_cache is live, '入口别名必须指向服务持有的同一对象'

	# 加载后：先准备一个磁盘缓存文件（v2 envelope + 当前归属），再 load，对象仍不变
	digest = _digest('site:demo:0')
	owner_json = keys.owner_for_ref('site:demo:0').as_json()
	bs.KEYS_CACHE_FILE.write_text(json.dumps({
		'version': keys.KEYS_CACHE_FORMAT_VERSION,
		'entries': {digest: {'ts': time.time(), 'owner': owner_json, 'result': {'success': True, 'keys': []}}},
	}), encoding='utf-8')
	bs.load_keys_list_cache()
	assert keys.keys_cache.items is live, '加载后对象必须同一（禁止重绑）'
	assert bs._keys_list_cache is live
	assert digest in live

	# 重置后：对象仍不变且内容清空
	keys.keys_cache.reset()
	assert keys.keys_cache.items is live, '重置后对象必须同一'
	assert live == {} and bs._keys_list_cache is live

	# 服务实际读写的缓存就是同一对象（R04-b：状态在服务实例上，模块名是同一对象的别名）
	assert keys.keys_cache.items is live
	assert bs._keys_list_cache is live


def test_PY04C_明文缓存与熔断状态都只有一份对象():
	assert bs._key_value_cache is keys.key_value_cache is keys._key_value_cache
	assert bs._keys_reveal_until is keys._keys_reveal_until
	assert bs._agentrouter_key_sessions is keys._agentrouter_key_sessions
	assert bs._keys_reveal_lock is keys._keys_reveal_lock
	assert bs._agentrouter_login_lock is keys._agentrouter_login_lock


# ===== PY04-D：批量不可用 / 限流 / 部分失败 =====


def test_PY04D_批量端点不可用且密钥不多时逐个回退(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=3, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=404),
		('POST', '/api/token/3/key'): ok({'key': FULL_KEY}),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['keys'][0]['key'] == FULL_KEY and acc['warning'] is None
	assert up.count('POST', '/api/token/3/key') == 1, '逐条回退只取一次，无新增重试'


def test_PY04D_批量端点不可用且密钥过多时拒绝逐个取(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	items = [token(id=i, key=MASKED_KEY) for i in range(1, 8)]
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': items, 'total': len(items)}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=404),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert '逐个查看' in acc['warning'], acc['warning']
	assert not any(c[1].startswith('/api/token/') and c[1].endswith('/key') for c in up.calls), \
		'7 个逐个取会吃掉三分之一配额，必须拒绝'
	assert all(k['masked'] is True for k in acc['keys']), '拒绝取全量时必须保持脱敏，不导出半截值'


def test_PY04D_限流时保持脱敏只给warning且不新增重试(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=1, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=429),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert '限流' in acc['warning']
	assert acc['keys'][0]['masked'] is True and acc['keys'][0]['key'] == MASKED_KEY, '拿不到就保持脱敏，不能显示成半截值'
	assert up.count('POST', '/api/token/batch/keys') == 1, '限流后不得新增重试'


def test_PY04D_批量部分失败只标注未取到的数量(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=1, key=MASKED_KEY), token(id=2, key=MASKED_KEY)], 'total': 2}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'1': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['warning'] == '1 个密钥未取到完整值', acc['warning']
	assert acc['keys'][0]['key'] == FULL_KEY and acc['keys'][0]['masked'] is False
	assert acc['keys'][1]['key'] == MASKED_KEY and acc['keys'][1]['masked'] is True, '未取到的必须保持脱敏原值'


def test_PY04D_认证失败不落入逐个兜底(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=1, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=401, payload={'message': '身份验证失败'}),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert '身份验证失败' in acc['warning'] and 'access_token' in acc['warning']
	assert up.count('POST', '/api/token/1/key') == 0, '认证问题重试无用，不该掉进逐个兜底'


# ===== PY04-E：创建 / 删除与跨账号缓存隔离 =====


def _two_sites_sharing_token_id(monkeypatch):
	"""两个账号（同站不同下标）共用同一个上游 key id=5 的场景。"""
	site = bs.NewapiSite(id=SITE_ID, label=SITE_LABEL, domain='https://demo.invalid', quota_per_unit=500000)
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site if sid == SITE_ID else None)
	accounts = [
		bs.NewapiAccountItem(name='st0', access_token='T0', user_id='1'),
		bs.NewapiAccountItem(name='st1', access_token='T1', user_id='2'),
	]
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda s: accounts)
	return site, accounts


def test_PY04E_创建成功只更新正确账号的缓存(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	captured = {}
	up = FakeUpstream({
		('POST', '/api/token/'): lambda b: (captured.update(b), ok(None))[1],
		('GET', '/api/token/'): ok({'items': [token(id=9, key=MASKED_KEY, name='made')], 'total': 1}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'9': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/create', json={
		'ref': 'site:demo:0', 'name': 'made', 'unlimited_quota': False, 'remain_quota': 5, 'group': 'vip',
	}).json()
	assert body['success'] is True and body['account']['keys'][0]['key'] == FULL_KEY
	assert captured['remain_quota'] == 5 * 1000000, '前端传美元、上游要原始额度（该站点 quota_per_unit=1000000）'
	assert captured['unlimited_quota'] is False and captured['expired_time'] == -1
	assert captured['name'] == 'made' and captured['group'] == 'vip'
	assert _digest('site:demo:0') in keys.keys_cache.items, '创建成功后该账号缓存更新'
	assert list(keys.keys_cache.items) == [_digest('site:demo:0')], '不应写别的账号的缓存'


def test_PY04E_创建失败不改任何缓存且不新增重试(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	owner = keys.owner_for_ref('site:demo:0')
	keys.keys_cache.items[owner.digest()] = {'ts': time.time(), 'owner': owner.as_json(), 'result': {'success': True, 'keys': []}}
	keys.put_value(owner, 9, 'KEEP')
	up = FakeUpstream({('POST', '/api/token/'): fail('额度不足')})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': 'x'}).json()
	assert body == {'success': False, 'error': '额度不足'}
	assert up.count('POST', '/api/token/') == 1, '上游写操作无新增重试'
	assert keys.get_value(owner, 9) == 'KEEP', '创建失败不得清缓存'


def test_PY04E_删除成功只清正确账号的两个缓存(monkeypatch, client):
	_two_sites_sharing_token_id(monkeypatch)
	a, b = keys.owner_for_ref('site:demo:0'), keys.owner_for_ref('site:demo:1')
	keys.put_value(a, 5, 'FULL-A')
	keys.put_value(b, 5, 'FULL-B')
	keys.put_list(a, {'success': True, 'keys': []})
	keys.put_list(b, {'success': True, 'keys': []})
	up = FakeUpstream({
		('DELETE', '/api/token/5'): ok(None),
		('GET', '/api/token/'): ok({'items': [], 'total': 0}),
	})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': 5}).json()
	assert body['success'] is True and body['account']['keys'] == []
	assert keys.get_value(a, 5) is None, '被删账号的明文缓存必须清掉'
	assert keys.get_value(b, 5) == 'FULL-B', '另一个账号的同上游 key id 不能被误清'
	assert up.count('DELETE', '/api/token/5') == 1, '上游写操作无新增重试'


def test_PY04E_删除失败不误删另一个账号的缓存(monkeypatch, client):
	_two_sites_sharing_token_id(monkeypatch)
	a, b = keys.owner_for_ref('site:demo:0'), keys.owner_for_ref('site:demo:1')
	keys.put_value(a, 5, 'KEEP-A')
	keys.put_value(b, 5, 'KEEP-B')
	keys.put_list(a, {'success': True, 'keys': []})
	keys.put_list(b, {'success': True, 'keys': []})
	up = FakeUpstream({('DELETE', '/api/token/5'): fail('无权操作')})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': 5}).json()
	assert body == {'success': False, 'error': '无权操作'}
	assert keys.get_value(a, 5) == 'KEEP-A' and keys.get_value(b, 5) == 'KEEP-B'
	assert keys.get_list(a) is not None and keys.get_list(b) is not None


# ===== PY04 归属：三条路由确实进入新服务 =====


def test_PY04_三条路由的endpoint实际是入口包装且落到服务实现():
	"""R04-d：三条路由的 handler 是入口薄转发，业务在**服务实例方法**上。

	不再断言 `_SERVICE_*` 槽位（已删除）：改为断言路由 handler → 入口薄转发 →
	`app.state.keys_service` 的实例方法这条真实链。
	"""
	table = {(r.method, r.registered_path): r.endpoint for r in bs._ROUTE_TABLE}
	assert table[('POST', '/api/keys/list')] is bs.keys_list
	assert table[('POST', '/api/keys/create')] is bs.keys_create
	assert table[('POST', '/api/keys/delete')] is bs.keys_delete
	# 服务实例方法就是业务实现（入口薄转发调它），且实例挂在 app.state 上
	service = bs._keys_service()
	assert service is bs.app.state.keys_service, '路由取的就是 app.state 上的服务实例'
	for name in ('keys_list', 'keys_create', 'keys_delete'):
		assert callable(getattr(service, name)), f'服务实例缺少实例方法 {name}'
	assert service.keys_list.__func__ is keys.KeysService.keys_list
	assert bs.KeyCtx is keys.KeyCtx
	assert ref_repo.PROVIDER_ANYROUTER == 'AnyRouter' and ref_repo.PROVIDER_AGENTROUTER == 'AgentRouter'


def test_PY04_四类账号经真实HTTP解析且依赖按模块名字现读(monkeypatch, client):
	"""R04-d：四类账号经**真实 HTTP** 解析；替换入口的 `load_*` 名字仍决定真实账号桶。

	替换了「入口 resolve_key_ctx 仍按模块名字现读四类桶」这条旧用例（它证明的是
	入口包装链，而包装链已删除）：这里既验证实例注入（路由→服务实例），
	也保留反空转断言（入口名字替换真的改变账号来源）。
	"""
	# 只留 token 桶，且是替换后的名字：服务必须读到它而不是导入期快照
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='t9', access_token='T9', user_id='9')])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: None)

	async def _no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _no_waf)

	async def fake_request(method, url, headers, cookies=None, json_body=None):
		return ok({'items': [], 'total': 0})

	monkeypatch.setattr(bs, 'anyrouter_request', fake_request)
	monkeypatch.setattr(bs, 'anyrouter_block_reason', lambda resp: None)

	body = client.post('/api/keys/list', json={'refs': ['token:0']}).json()
	assert body['success'] is True
	acc = body['accounts'][0]
	assert acc['ref'] == 'token:0' and acc['name'] == 't9' and acc['provider'] == 'AnyRouter', acc
	assert acc['success'] is True and acc['keys'] == [], acc

	# 账号桶名替换后，同一 ref 立刻解析到新账号（反空转：不是导入期快照）
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='t10', access_token='T10', user_id='10')])
	again = client.post('/api/keys/list', json={'refs': ['token:0'], 'refresh': True}).json()
	assert again['accounts'][0]['name'] == 't10', '服务必须走入口现读的账号桶'


# ===== PY04-A 补强：HTTP 确实进入新服务（不是入口自留实现）=====


def test_PY04A_HTTP入口实际调用服务实现(monkeypatch, client):
	"""反空转：HTTP 打到 `/api/keys/list` 时，**服务模块**的 list_account_keys 必须被调用。

	只断言 endpoint 是入口包装不足以证明业务在服务里：这里在服务模块的名字上装记录器
	（入口包装不会重设这个名字），证明请求真的穿过了 `backend.services.keys.keys_list`。
	"""
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok({'items': [token(id=1, key=FULL_KEY)], 'total': 1})})
	_wire_site_upstream(monkeypatch, up)
	seen = []
	real_list = keys.list_account_keys
	real_reveal = keys._reveal_accounts

	async def spy_list(ctx, refresh=False, reveal=True):
		seen.append(('list_account_keys', ctx.ref, refresh, reveal))
		return await real_list(ctx, refresh=refresh, reveal=reveal)

	async def spy_reveal(pairs, service=None):
		seen.append(('_reveal_accounts', len(pairs)))
		return await real_reveal(pairs, service)

	monkeypatch.setattr(keys, 'list_account_keys', spy_list)
	monkeypatch.setattr(keys, '_reveal_accounts', spy_reveal)
	body = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()
	assert body['accounts'][0]['success'] is True
	assert seen == [
		('list_account_keys', 'site:demo:0', False, False),  # 端点层传 reveal=False，取全量交 _reveal_accounts
		('_reveal_accounts', 1),
	], seen


def test_PY04A_create与delete也实际调用服务实现(monkeypatch, client):
	"""create/delete 的业务同样在服务里：服务实现末尾都会调服务模块的 `list_account_keys`。

	R04-d：入口薄转发调 `app.state.keys_service` 的实例方法（`_SERVICE_*` 槽位已删除），
	这里替换服务在调用时才按模块名查找的 `list_account_keys`，能真正证明请求穿过了
	服务的 create/delete 实现。
	"""
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('POST', '/api/token/'): ok(None),
		('DELETE', '/api/token/4'): ok(None),
		('GET', '/api/token/'): ok({'items': [], 'total': 0}),
	})
	_wire_site_upstream(monkeypatch, up)
	service = bs._keys_service()
	assert service.keys_create.__func__ is keys.KeysService.keys_create, '路由调到的是服务实例方法'
	assert service.keys_delete.__func__ is keys.KeysService.keys_delete
	seen = []
	real_list = keys.list_account_keys

	async def spy_list(ctx, refresh=False, reveal=True):
		seen.append((ctx.ref, refresh, reveal))
		return await real_list(ctx, refresh=refresh, reveal=reveal)

	monkeypatch.setattr(keys, 'list_account_keys', spy_list)
	assert client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': 'n'}).json()['success'] is True
	assert client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': 4}).json()['success'] is True
	assert seen == [('site:demo:0', True, True), ('site:demo:0', True, True)], \
		'建/删后都带 refresh 重列，且保持基线默认 reveal=True'


def test_PY04A_create与delete的坏引用失败形状与基线一致(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	assert client.post('/api/keys/create', json={'ref': 'nope', 'name': 'x'}).json() == {
		'success': False, 'error': '未知的账号类型：nope',
	}
	assert client.post('/api/keys/delete', json={'ref': 'nope', 'id': 1}).json() == {
		'success': False, 'error': '未知的账号类型：nope',
	}
	assert client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': 'x' * 51}).json() == {
		'success': False, 'error': '密钥名称不能超过 50 个字符',
	}


def test_PY04A_建删两条入口在anyrouter两类账号上都可用且凭据不互串(monkeypatch, client):
	"""PAT 账号 → `Authorization: Bearer <PAT>`；cookie 账号 → 不带 Authorization、用 api_user。

	`CONTEXT.md` §2：PAT 与 cookie 是两类上游凭据，不能因为字段名相同就当成同一凭据。
	这里经 create/delete 两条 HTTP 入口实际观察服务发给上游的头。
	"""
	_install_four_accounts(monkeypatch)
	seen = []

	async def _anyrouter(method, url, headers, cookies=None, json_body=None):
		seen.append((method, url, dict(headers), dict(cookies or {}), json_body))
		if method == 'GET':
			return ok({'items': [], 'total': 0})
		return ok(None)

	monkeypatch.setattr(bs, 'anyrouter_request', _anyrouter)
	monkeypatch.setattr(bs, 'anyrouter_block_reason', lambda resp: None)

	assert client.post('/api/keys/create', json={'ref': 'token:0', 'name': 'n'}).json()['success'] is True
	assert client.post('/api/keys/delete', json={'ref': 'cookie:0', 'id': 5}).json()['success'] is True
	pat = [c for c in seen if c[0] == 'POST'][0]
	ck = [c for c in seen if c[0] == 'DELETE'][0]
	assert pat[2].get('Authorization') == 'Bearer PAT-FAKE', pat[2]
	assert 'Authorization' not in ck[2], 'cookie 账号不得带 Bearer'
	assert pat[3].get('session') is None, 'PAT 账号不得带上 cookie 账号的会话'
	assert ck[3].get('session') == 'S-FAKE', ck[3]
	assert ck[1].endswith('/api/token/5')


def test_PY04A_agentrouter登录的连接池key带出口代数(monkeypatch):
	"""`_ar_session_key` 语义必须在迁移后保留（迁移前此处是 `_ar_session_key('agentrouter-keys')`）。

	mihomo 换节点不会断掉已建好的 keep-alive 隧道；登录接口按出口 IP 限流，
	key 不带代数就会一直从旧出口登录，出口轮换形同虚设。代数唯一持有方是
	`backend.infra.http`，本用例直接比对 `http.session_key`。
	"""
	from backend.infra import http as http_infra

	captured = []

	class _LoginSession:
		cookies = {}

		def post(self, url, json=None, timeout=None):  # noqa: A002 - 与 curl_cffi 签名一致
			class _R:
				status_code = 200

				def json(self):
					return {'success': True, 'data': {'id': 42}}

			return _R()

	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: (captured.append(key), _LoginSession())[1])

	async def _no_sleep(_seconds):
		return None

	monkeypatch.setattr(keys.asyncio, 'sleep', _no_sleep)
	keys._agentrouter_key_sessions.clear()
	account = bs.LoginAccountItem(name='ar9', username='u', password='p')

	before = http_infra.exit_generation()
	asyncio.run(bs._agentrouter_session(account))
	http_infra.bump_exit_generation()
	keys._agentrouter_key_sessions.clear()
	asyncio.run(bs._agentrouter_session(account))
	# R06.3：key 还带租约/账号上下文前缀（防残留 cookie 串 app/账号），后缀仍是出口代数
	assert len(captured) == 2 and captured[0] != captured[1], captured
	assert captured[0].endswith(f'agentrouter-keys:g{before}'), captured
	assert captured[1].endswith(f'agentrouter-keys:g{before + 1}'), captured
	assert 'app:' in captured[0] and '|u|' in captured[0], f'必须带租约与账号上下文：{captured[0]}'


# ===== PY04-B 补强：页容量、失败形态 =====


def test_PY04B_超过单页容量时只回一页并标记截断(monkeypatch, client):
	"""page_size=100：上游有 300 条，本阶段只取第一页，不翻页、不悄悄拉全量。"""
	_install_four_accounts(monkeypatch)
	items = [token(id=i, key=FULL_KEY) for i in range(1, 101)]
	up = FakeUpstream({('GET', '/api/token/'): ok({'page': 1, 'page_size': 100, 'total': 300, 'items': items})})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert len(acc['keys']) == 100 and acc['total'] == 300 and acc['truncated'] is True
	assert up.count('GET', '/api/token/') == 1, '不因为 total 大就翻页'
	assert acc['keys'][0]['id'] == 1 and acc['keys'][-1]['id'] == 100, '返回的是上游给的这一页，未重排'


def test_PY04B_列表失败形态与基线一致(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): FakeResponse(status_code=500)})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc == {
		'ref': 'site:demo:0', 'name': 'st0', 'provider': SITE_LABEL, 'success': False, 'error': 'HTTP 500',
	}, acc

	up2 = FakeUpstream({('GET', '/api/token/'): FakeResponse(status_code=200, body='<html>WAF</html>')})
	_wire_site_upstream(monkeypatch, up2)
	acc2 = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc2['success'] is False and acc2['error'] == '响应不是 JSON（可能被拦截）', acc2

	up3 = FakeUpstream({('GET', '/api/token/'): fail('额度校验失败')})
	_wire_site_upstream(monkeypatch, up3)
	acc3 = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc3['success'] is False and acc3['error'] == '额度校验失败', acc3
	assert keys.keys_cache.items == {}, '失败结果不进缓存'


def test_PY04B_旧数组形态的total按返回条数且不标截断(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({('GET', '/api/token/'): ok([token(id=1, key=FULL_KEY), token(id=2, key=FULL_KEY)])})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['total'] == 2 and acc['truncated'] is False and [k['id'] for k in acc['keys']] == [1, 2]


# ===== PY04-C 补强：写穿、落盘一致、补取等待策略 =====


def test_PY04C_缓存写入与落盘都指向同一对象(monkeypatch, client):
	"""规格 §3：读、变更、失效必须来自同一服务，不能暴露成多份拷贝。

	这里覆盖**写入路径**（`_store_cache`）与**落盘内容**：三条路径（入口别名 /
	服务读路径 / 磁盘）必须逐键一致，否则就有新旧两份状态。
	"""
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=FULL_KEY)], 'total': 1}),
	})
	_wire_site_upstream(monkeypatch, up)
	live = keys.keys_cache.items
	client.post('/api/keys/list', json={'refs': ['site:demo:0']})
	assert bs._keys_list_cache is live and keys.keys_cache.items is live, '三条路径必须同一对象'
	digest = _digest('site:demo:0')
	assert list(live) == [digest]
	disk = json.loads(bs.KEYS_CACHE_FILE.read_text(encoding='utf-8'))
	assert disk['version'] == keys.KEYS_CACHE_FORMAT_VERSION
	assert disk['entries'] == bs._keys_list_cache, '落盘内容与内存缓存必须逐键相等，不能各写一份'
	# 反向写穿：直接写入口别名，服务命中缓存时要能读到（同一对象，不是导入期拷贝）
	bs._keys_list_cache[digest]['result']['keys'][0]['name'] = '别名改写'
	second = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert second.get('cached') is True and second['keys'][0]['name'] == '别名改写'


def test_PY04C_旧缓存里的脱敏条目读取时补全并回写(monkeypatch, client):
	"""旧版 keys_cache.json 只存脱敏列表：命中后自动补取一次全量并回写（无痛升级，行为保持）。"""
	_install_four_accounts(monkeypatch)
	# 按服务真实写出的行形状预置（只有 `_token_row` 产出的行才带 masked 标记，
	# 原生上游字段没有这个键；用原生字段会让补取判定失配，测的不是真实缓存文件）
	owner = keys.owner_for_ref('site:demo:0')
	keys.keys_cache.items[owner.digest()] = {'ts': NOW_TS, 'owner': owner.as_json(), 'result': {
		'ref': 'site:demo:0', 'name': 'st0', 'provider': SITE_LABEL, 'success': True,
		'keys': [keys._token_row(token(id=7, key=MASKED_KEY), 1000000)], 'total': 1, 'truncated': False,
	}}
	up = FakeUpstream({('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}})})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['cached'] is True and acc['keys'][0]['key'] == FULL_KEY and acc['keys'][0]['masked'] is False
	assert up.count('GET', '/api/token/') == 0, '命中缓存就不该再重列'
	assert FULL_KEY in json.dumps(keys.get_list(owner)['result']), '补全后必须回写'
	assert 'warning' not in keys.get_list(owner)['result'], 'warning 是瞬态，不落缓存'
	assert 'cached' not in keys.get_list(owner)['result'], 'cached 也是瞬态，不落缓存'


def test_PY04C_刷新时明文缓存命中不再花限流配额(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	client.post('/api/keys/list', json={'refs': ['site:demo:0']})
	assert up.count('POST', '/api/token/batch/keys') == 1
	refreshed = client.post('/api/keys/list', json={'refs': ['site:demo:0'], 'refresh': True}).json()['accounts'][0]
	assert refreshed['keys'][0]['key'] == FULL_KEY and refreshed['keys'][0]['masked'] is False
	assert up.count('GET', '/api/token/') == 2, 'refresh 必须重列'
	assert up.count('POST', '/api/token/batch/keys') == 1, '同一 id 的明文不变，refresh 不再取一次（限流资源）'


def test_PY04C_补取等待策略常量与基线一致():
	"""规格 §9：不能借拆分阶段改变补取等待策略（批大小 / 换出口上限 / 熔断窗口）。"""
	assert bs.KEYS_REVEAL_CONCURRENCY == 4 == keys.KEYS_REVEAL_CONCURRENCY
	assert bs.KEYS_REVEAL_MAX_SWITCHES == 6 == keys.KEYS_REVEAL_MAX_SWITCHES
	assert bs.KEYS_REVEAL_LIMIT_WINDOW == 20 * 60 == keys.KEYS_REVEAL_LIMIT_WINDOW
	assert bs._keys_reveal_lock is keys._keys_reveal_lock, '取全量的串行锁只有一份'


class _FakeRotator:
	"""出口轮换替身：记录 prepare / next_exit / restore，可配置可用出口数。"""

	def __init__(self, exits=1):
		self.exits = exits
		self.prepared = 0
		self.switched = 0
		self.restored = 0

	async def prepare(self):
		self.prepared += 1
		return True

	async def next_exit(self):
		self.switched += 1
		return self.switched <= self.exits

	async def restore(self):
		self.restored += 1


def test_PY04C_撞限流换出口重试并回写缓存(monkeypatch, client):
	"""直连撞 429 → 切一个出口重试成功 → 全量成品回写缓存；轮换结束必须 restore。"""
	_install_four_accounts(monkeypatch)
	direct = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=429),
	})
	proxied = FakeUpstream({('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}})})
	_wire_site_upstream(monkeypatch, direct)
	_wire_site_proxied_upstream(monkeypatch, proxied)
	rotator = _FakeRotator(exits=1)
	monkeypatch.setattr(keys._default, 'exit_rotator_factory', lambda: rotator)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['keys'][0]['key'] == FULL_KEY and acc['keys'][0]['masked'] is False
	assert acc['warning'] is None, acc['warning']
	assert rotator.prepared == 1 and rotator.switched == 1 and rotator.restored == 1, vars(rotator)
	assert proxied.count('POST', '/api/token/batch/keys') == 1, '换出口后只重试一次'
	assert FULL_KEY in json.dumps(keys.get_list(keys.owner_for_ref('site:demo:0'))['result']), '成功后回写列表缓存'
	assert keys._keys_reveal_until == {}, '成功一轮不应留下熔断'


def test_PY04C_出口用尽则熔断且窗口内零上游(monkeypatch, client):
	"""换出口次数用尽 → 记熔断时间戳并警告；窗口内再打开必须零上游请求。"""
	_install_four_accounts(monkeypatch)
	direct = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=429),
	})
	proxied = FakeUpstream({('POST', '/api/token/batch/keys'): FakeResponse(status_code=429)})
	_wire_site_upstream(monkeypatch, direct)
	_wire_site_proxied_upstream(monkeypatch, proxied)
	rotator = _FakeRotator(exits=0)
	monkeypatch.setattr(keys._default, 'exit_rotator_factory', lambda: rotator)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert '出口已用尽' in acc['warning'] and acc['keys'][0]['masked'] is True, acc
	assert 'site:demo' in keys._keys_reveal_until, '必须记熔断时间戳'
	assert rotator.restored == 1, '熔断退出也要 restore 原节点'

	proxied.calls.clear()
	# 熔断窗口内第二次打开：列表重列（refresh）也不该再打上游取明文
	again = client.post('/api/keys/list', json={'refs': ['site:demo:0'], 'refresh': True}).json()['accounts'][0]
	assert '站点限流中' in again['warning'] and '分钟后自动恢复' in again['warning'], again
	assert proxied.count('POST', '/api/token/batch/keys') == 0, '熔断窗口内零上游取明文'


def test_PY04C_另一个轮换在跑时不切节点(monkeypatch, client):
	"""agentrouter 的出口轮换正在跑时退化为直连硬扛，绝不切 mihomo 节点（既有耦合保持）。"""
	_install_four_accounts(monkeypatch)
	direct = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=429),
	})
	proxied = FakeUpstream({('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}})})
	_wire_site_upstream(monkeypatch, direct)
	_wire_site_proxied_upstream(monkeypatch, proxied)

	class _Locked:
		def locked(self):
			return True

	monkeypatch.setattr(bs._query_service(), 'balances_query_lock', _Locked())
	built = []
	monkeypatch.setattr(keys._default, 'exit_rotator_factory', lambda: built.append(1) or _FakeRotator())
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert built == [], '另一个轮换在跑时不得构造取密钥的轮换器'
	assert proxied.count('POST', '/api/token/batch/keys') == 0, '不得走一次性代理出口'
	assert '出口已用尽' in acc['warning'], acc['warning']



# ===== PY04-D 补强：逐条兜底的部分失败 / 500 / 明文缓存命中 =====


def test_PY04D_逐条兜底部分失败只标注数量(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=i, key=MASKED_KEY) for i in (1, 2, 3)], 'total': 3}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=404),
		('POST', '/api/token/1/key'): ok({'key': FULL_KEY}),
		('POST', '/api/token/2/key'): ok({'key': FULL_KEY}),
		('POST', '/api/token/3/key'): FakeResponse(status_code=500),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['warning'] == '1 个密钥未取到完整值', acc['warning']
	assert [k['masked'] for k in acc['keys']] == [False, False, True]
	assert acc['keys'][2]['key'] == MASKED_KEY, '没取到的必须原样保留脱敏值'
	assert up.count('POST', '/api/token/3/key') == 1, '上游操作均无新增重试'
	assert keys.get_value(keys.owner_for_ref('site:demo:0'), 3) is None, '失败的值绝不进明文缓存'


def test_PY04D_批量端点500也走既有回退(monkeypatch, client):
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=1, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=500),
		('POST', '/api/token/1/key'): ok({'key': FULL_KEY}),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['keys'][0]['key'] == FULL_KEY and acc['warning'] is None, acc
	assert up.count('POST', '/api/token/batch/keys') == 1 and up.count('POST', '/api/token/1/key') == 1


def test_PY04D_部分失败时缓存不冒充全量(monkeypatch, client):
	"""只要还有脱敏行，列表缓存就不得被当成「全量成品」写回。

	基线语义：「限流/部分失败时保持脱敏并带 warning」，缓存里存的就是这份**脱敏快照**
	（下次命中会自动补取一次再回写）。要证明的是它**没有**被当成全量成品
	（`_keys_cache_store_if_complete` 不写），且命中的脱敏条目会触发补取。
	"""
	_install_four_accounts(monkeypatch)
	up = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=1, key=MASKED_KEY), token(id=2, key=MASKED_KEY)], 'total': 2}),
		('POST', '/api/token/batch/keys'): ok({'keys': {'1': FULL_KEY}}),
	})
	_wire_site_upstream(monkeypatch, up)
	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert acc['warning'] == '1 个密钥未取到完整值'
	cached = keys.get_list(keys.owner_for_ref('site:demo:0'))['result']
	assert [k['masked'] for k in cached['keys']] == [True, True], '缓存里是列表阶段写下的脱敏快照，未冒充全量成品'
	assert 'warning' not in cached, 'warning 是瞬态，不落缓存'
	# 命中的脱敏条目会再补取一次（基线的无痛升级路径），但依然不冒充全量
	again = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert again['cached'] is True and again['warning'] == '1 个密钥未取到完整值'
	assert again['keys'][0]['key'] == FULL_KEY and again['keys'][1]['masked'] is True
	assert up.count('GET', '/api/token/') == 1, '命中缓存不重列'
	assert up.count('POST', '/api/token/batch/keys') == 2, '命中脱敏条目会补取一次'


# ===== PY04-E 补强：跨账号隔离与同名账号 =====


def test_PY04E_删除成功只失效被删账号的列表缓存键(monkeypatch, client):
	_two_sites_sharing_token_id(monkeypatch)
	a, b = keys.owner_for_ref('site:demo:0'), keys.owner_for_ref('site:demo:1')
	keys.put_value(a, 5, 'FULL-A')
	keys.put_value(b, 5, 'FULL-B')
	keys.keys_cache.items[a.digest()] = {'ts': NOW_TS, 'owner': a.as_json(), 'result': {'success': True, 'keys': [{'id': 5, 'masked': False}]}}
	keys.keys_cache.items[b.digest()] = {'ts': NOW_TS + 1, 'owner': b.as_json(), 'result': {'success': True, 'keys': [{'id': 5, 'masked': False}]}}
	up = FakeUpstream({
		('DELETE', '/api/token/5'): ok(None),
		('GET', '/api/token/'): ok({'items': [], 'total': 0}),
	})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': 5}).json()
	assert body['success'] is True and body['account']['keys'] == []
	assert keys.get_list(b) is not None and keys.get_value(b, 5) == 'FULL-B', \
		'另一个账号的列表缓存条目与明文缓存都不得被动'
	assert keys.keys_cache.items[b.digest()]['ts'] == NOW_TS + 1, '另一账号的缓存条目未被重写'


def test_PY04E_两个账号同名时缓存仍按下标隔离(monkeypatch, client):
	"""两个账号同名：缓存键的 `ref|名字` 仍因 ref（下标）不同而隔离，删除只命中自己的键。"""
	site = bs.NewapiSite(id=SITE_ID, label=SITE_LABEL, domain='https://demo.invalid', quota_per_unit=1000000)
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site if sid == SITE_ID else None)
	accounts = [
		bs.NewapiAccountItem(name='same', access_token='T0', user_id='1'),
		bs.NewapiAccountItem(name='same', access_token='T1', user_id='2'),
	]
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda s: accounts)
	a, b = keys.owner_for_ref('site:demo:0'), keys.owner_for_ref('site:demo:1')
	keys.put_value(a, 5, 'A')
	keys.put_value(b, 5, 'B')
	keys.keys_cache.items[a.digest()] = {'ts': NOW_TS, 'owner': a.as_json(), 'result': {'success': True, 'keys': []}}
	keys.keys_cache.items[b.digest()] = {'ts': NOW_TS + 1, 'owner': b.as_json(), 'result': {'success': True, 'keys': []}}
	up = FakeUpstream({
		('DELETE', '/api/token/5'): ok(None),
		('GET', '/api/token/'): ok({'items': [], 'total': 0}),
	})
	_wire_site_upstream(monkeypatch, up)
	assert client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': 5}).json()['success'] is True
	assert keys.get_value(a, 5) is None and keys.get_value(b, 5) == 'B'
	assert keys.keys_cache.items[b.digest()]['ts'] == NOW_TS + 1, '同名另一账号的缓存条目未被触碰'


def test_PY04E_创建成功不触碰另一个账号的缓存(monkeypatch, client):
	_two_sites_sharing_token_id(monkeypatch)
	b = keys.owner_for_ref('site:demo:1')
	keys.put_value(b, 5, 'B-KEEP')
	keys.put_list(b, {'success': True, 'keys': []})
	up = FakeUpstream({
		('POST', '/api/token/'): ok(None),
		('GET', '/api/token/'): ok({'items': [token(id=9, key=FULL_KEY)], 'total': 1}),
	})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': 'n'}).json()
	assert body['success'] is True
	assert set(keys.keys_cache.items) == {b.digest(), _digest('site:demo:0')}
	assert keys.get_value(b, 5) == 'B-KEEP', '另一账号的明文缓存不受影响'
	assert list(keys._key_value_cache) == [f'{b.digest()}:5'], '没有多写别的明文键'


def test_PY04E_删除失败时上游只打一次且缓存全保(monkeypatch, client):
	_two_sites_sharing_token_id(monkeypatch)
	a, b = keys.owner_for_ref('site:demo:0'), keys.owner_for_ref('site:demo:1')
	keys.put_value(a, 5, 'A')
	keys.put_value(b, 5, 'B')
	up = FakeUpstream({('DELETE', '/api/token/5'): FakeResponse(status_code=500)})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': 5}).json()
	assert body == {'success': False, 'error': 'HTTP 500'}
	assert up.count('DELETE', '/api/token/5') == 1, '上游写操作无新增重试'
	assert keys.get_value(a, 5) == 'A' and keys.get_value(b, 5) == 'B'
	assert up.count('GET', '/api/token/') == 0, '失败后不重列'


# ===== R04-d 门槛：真实 HTTP 注入捕获（服务实例，不是入口函数覆盖）=====
# 门槛原文：「真实 HTTP 注入捕获，R02/R03 通过」。
# 迁移前入口 `_install_entry_hooks` 把 `keys_service.resolve_key_ctx` 与
# `keys_service._KeysExitRotator` **整体替换**成读入口模块名的代理（生产函数覆盖，
# 计划 §R04.2 禁止）；现在这两处是**服务实例字段**（`resolve_key_ctx_impl` /
# `exit_rotator_factory`），路由经 `app.state.keys_service` 直接调实例方法。
# 下面用真实 HTTP 证明：注入实例字段后请求真的走替身，且入口模块不再有覆盖机制。


def test_R04D_真实HTTP命中服务实例的解析器注入(monkeypatch, client):
	"""替换 `app.state.keys_service.resolve_key_ctx_impl` → 真实 HTTP 请求用它解析。

	不再经入口模块名（`monkeypatch.setattr(bs, 'resolve_key_ctx', ...)` 那条链已删除）；
	断言的是「路由 → 服务实例 → 实例字段」这条真实注入链。
	"""
	_install_four_accounts(monkeypatch)
	service = bs._keys_service()
	assert service is bs.app.state.keys_service, '路由取的就是 app.state 上的服务实例'

	seen = []

	async def fake_resolve(ref):
		seen.append(ref)
		ctx = keys.KeyCtx(
			ref, 'injected-account', 'InjectedSite',
			lambda method, path, json_body=None: _ok_items(),
			owner=keys.owner_for_ref('site:demo:0'),
		)
		return ctx, None

	async def _ok_items():
		return ok({'items': [], 'total': 0})

	monkeypatch.setattr(service, 'resolve_key_ctx_impl', fake_resolve)
	body = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()
	assert seen == ['site:demo:0'], f'HTTP 请求必须走实例字段注入的解析器：{seen}'
	assert body['success'] is True and body['accounts'][0]['name'] == 'injected-account', body


def test_R04D_真实HTTP命中服务实例的轮换器工厂注入(monkeypatch, client):
	"""替换 `app.state.keys_service.exit_rotator_factory` → 真实 HTTP 撞限流时用替身。"""
	_install_four_accounts(monkeypatch)
	service = bs._keys_service()
	direct = FakeUpstream({
		('GET', '/api/token/'): ok({'items': [token(id=7, key=MASKED_KEY)], 'total': 1}),
		('POST', '/api/token/batch/keys'): FakeResponse(status_code=429),
	})
	proxied = FakeUpstream({('POST', '/api/token/batch/keys'): ok({'keys': {'7': FULL_KEY}})})
	_wire_site_upstream(monkeypatch, direct)
	_wire_site_proxied_upstream(monkeypatch, proxied)
	rotator = _FakeRotator(exits=1)
	built = []
	monkeypatch.setattr(service, 'exit_rotator_factory', lambda: built.append(1) or rotator)

	acc = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()['accounts'][0]
	assert built == [1], 'HTTP 请求必须经实例字段的轮换器工厂构造'
	assert acc['keys'][0]['key'] == FULL_KEY and acc['keys'][0]['masked'] is False, acc
	assert rotator.prepared == 1 and rotator.switched == 1 and rotator.restored == 1, vars(rotator)


def test_R04D_入口不再有函数覆盖与槽位机制():
	"""生产函数覆盖与 `_SERVICE_*` 槽位、`_sync_key_deps` 必须已整体删除（不是改名）。"""
	for name in ('_install_entry_hooks', '_sync_key_deps', '_SERVICE_KEYS_LIST', '_SERVICE_KEYS_CREATE',
	             '_SERVICE_KEYS_DELETE', '_SERVICE_RESOLVE_KEY_CTX', '_SERVICE_ROTATOR'):
		assert not hasattr(bs, name), f'入口仍保留 {name}（R04-a §5.6 item 3 要求整体移除）'
	# 服务模块的公开名必须是**原始实现**，不是被换掉的代理
	assert keys.resolve_key_ctx.__module__ == 'backend.services.keys'
	assert keys._KeysExitRotator.__module__ == 'backend.services.keys'
	assert keys.resolve_key_ctx.__name__ == 'resolve_key_ctx'


def test_R04D_服务实例状态与默认实例隔离(monkeypatch, client):
	"""HTTP 路由读写的是 `app.state.keys_service` 的状态，不是模块默认实例的。"""
	_install_four_accounts(monkeypatch)
	service = bs._keys_service()
	# 路由经真实 HTTP 写缓存后，条目落在服务实例上
	up = FakeUpstream({('GET', '/api/token/'): ok({'items': [token(id=1, key=FULL_KEY)], 'total': 1})})
	_wire_site_upstream(monkeypatch, up)
	body = client.post('/api/keys/list', json={'refs': ['site:demo:0']}).json()
	assert body['accounts'][0]['success'] is True
	digest = _digest('site:demo:0')
	assert digest in service.keys_cache.items, '列表缓存必须写进服务实例'
	assert digest in keys.keys_cache.items, '当前组合层默认实例就是它（同一对象）'
	assert service.keys_cache is keys.keys_cache
