"""R11-b：显式 app 的 KeysService 依赖接线（F02）回归。

独立复验 §2 F02：`build_runtime` 建出的显式 app `KeysService` 没有 deps，
`_wire_runtime_services` 又只为默认实例注入密钥依赖，于是真实 HTTP 的
`POST /api/keys/list` 回退读默认根（`get_deps` 的空默认配置），并在传输字段为
None 时报 `TypeError: 'NoneType' object is not callable`。

本文件按修复方案的必验矩阵组织（全部经**真实入口**：`create_app` + lifespan +
真实登录 + `httpx.ASGITransport` 真实 HTTP；上游只有替身）：

| 用例 | 覆盖 |
| --- | --- |
| A | F02 原反例：显式 app 的 `/api/keys/list` 必须用自己的账号、无 TypeError、deps 非 None |
| B | 显式 app 的 `token:` 桶经 `/api/keys/list|create|delete` 全链路 + 上游凭据 + 缓存落盘位置 |
| C | `GET /api/site/{id}/accounts` 与 `site:` 密钥列表都解析到本 app（无「站点不存在」） |
| D | 两 app 同 site.id/账号名/key ID、不同凭据：请求凭据、缓存/会话文件互不越界 |
| E | 同一 app 连续两轮 lifespan：服务现取**当前轮**租约与 session scope |
| F | 显式 app 的 AgentRouter 会话加载/保存都写它自己的 `agentrouter_sessions.json` |

全程离线：上游请求走本文件内的替身；conftest 的 curl_cffi/socket/DNS 守卫全程生效；
不读真实 `.env`、不碰真实业务文件（默认根即 conftest 重定向后的 `tmp_path` 根）。
"""

import asyncio
import json

import httpx
import pytest

import backend.services.keys as keys_service
import balance_server as bs
from backend import app as app_factory
from backend import config as cfg
from backend.infra import lease as lease_infra

# 虚构标记：任何出现在另一个根/默认根都说明归属失效
MARK_A = 'FICT-R11B-ROOT-A-ONLY'
MARK_B = 'FICT-R11B-ROOT-B-ONLY'
SAME_SITE_ID = 'shared-site'
SAME_SITE_LABEL = 'SharedSite'
SAME_ACCOUNT = 'shared-account'
SAME_KEY_ID = 5


# ═══════════════════════════════════════════════════════════════════════════
# 夹具与工具
# ═══════════════════════════════════════════════════════════════════════════


@pytest.fixture(autouse=True)
def _clean_lease_state():
	"""清空进程级租约登记，使「最后租约」判定不受其它用例影响（测试隔离用）。"""
	def _reset():
		with lease_infra._lease_lock:
			for item in lease_infra._leases.values():
				item.released = True
			lease_infra._leases.clear()
			lease_infra._operations.clear()
			lease_infra._cleanup_futures.clear()
			lease_infra._default_lease = None

	_reset()
	yield
	_reset()


@pytest.fixture
def roots(tmp_path):
	"""两个显式数据根 + conftest 重定向后的**默认根**（就是 `tmp_path` 本身）。

	conftest 把 `balance_server` / `backend.*` 的模块级数据路径都改指 `tmp_path`，
	所以「默认根」写出的文件会直接落在 `tmp_path` 根下，与两个子目录互不干扰。
	"""
	root_a = tmp_path / 'root-a'
	root_b = tmp_path / 'root-b'
	root_a.mkdir()
	root_b.mkdir()
	return root_a, root_b, tmp_path


def _make_app(root, username, password, *, app_id='app'):
	"""按显式 AppDeps 组装真实 app（组合层同一份 wiring + 同一份路由表）。"""
	deps = app_factory.AppDeps(
		data_dir=root,
		app_id=app_id,
		auth_username=username,
		auth_password=password,
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		service_wiring=bs._wire_runtime_services,
	)
	return app_factory.create_app(deps, register_routes=bs._register_routes)


def _client(app):
	return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver')


async def _login(client, username, password):
	r = await client.post('/api/login', json={'username': username, 'password': password})
	body = r.json()
	assert body.get('success'), f'登录失败：{body}'
	client.headers['Authorization'] = 'Bearer ' + body['token']
	return body['token']


def _write_json(path, data):
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def _write_token_accounts(root, name, token, user_id='1'):
	_write_json(root / 'new_accounts_config.json', [{'name': name, 'access_token': token, 'user_id': user_id}])


def _write_site(root, *, domain, label=SAME_SITE_LABEL):
	_write_json(root / 'newapi_sites.json', [{
		'id': SAME_SITE_ID, 'label': label, 'domain': domain, 'auto_checkin': False,
		'use_proxy': False, 'quota_per_unit': 500000,
	}])


def _write_site_accounts(root, *, token, user_id='33'):
	_write_json(root / f'{SAME_SITE_ID}_accounts.json', [
		{'name': SAME_ACCOUNT, 'access_token': token, 'user_id': user_id},
	])


def _write_login_accounts(root, entries):
	_write_json(root / 'agentrouter_accounts.json', entries)


def _install_offline_startup(monkeypatch):
	"""把会出网/调度的启动副作用替换成空替身（不 mock 被测编排本身）。"""
	def _no_spawn(coro):
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', _no_spawn)
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])

	async def _no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _no_waf)
	monkeypatch.setattr(bs, 'anyrouter_block_reason', lambda resp: None)


class _Response:
	"""上游替身响应：只需 `status_code` / `.json()` / `.text`（block_reason 已替换）。"""

	def __init__(self, status_code=200, payload=None):
		self.status_code = status_code
		self._payload = payload if payload is not None else {}
		self.text = json.dumps(self._payload, ensure_ascii=False)
		self.cookies = {}

	def json(self):
		return self._payload


def _token_item(item_id, key, name='fictional-key'):
	return {
		'id': item_id, 'name': name, 'key': key, 'status': 1, 'unlimited_quota': False,
		'remain_quota': 500000, 'used_quota': 0, 'expired_time': -1, 'created_time': 0,
		'accessed_time': 0, 'group': 'default', 'model_limits_enabled': False,
		'model_limits': '', 'allow_ips': '',
	}


def _token_list(items):
	return _Response(200, {'success': True, 'data': {'items': items, 'total': len(items)}})


class _Transport:
	"""统一的上游替身：记录每次请求（含凭据头），由 handler 决定响应。"""

	def __init__(self, handler):
		self.handler = handler
		self.calls = []

	async def anyrouter(self, method, url, headers, cookies=None, json_body=None):
		path = '/' + url.split('/', 3)[-1]
		entry = {
			'kind': 'anyrouter', 'method': method.upper(), 'path': path.split('?')[0],
			'query': path.partition('?')[2], 'headers': dict(headers or {}),
			'json': json_body, 'cookies': dict(cookies or {}),
		}
		self.calls.append(entry)
		return self.handler(entry)

	async def newapi(self, site, method, path, headers, json_body=None):
		entry = {
			'kind': 'newapi', 'site_id': site.id, 'domain': site.domain, 'method': method.upper(),
			'path': path.split('?')[0], 'headers': dict(headers or {}), 'json': json_body,
		}
		self.calls.append(entry)
		return self.handler(entry)


def _wire_transports(monkeypatch, transport):
	"""把入口的传输兼容名（显式 app 的 KeyDeps 仍按名现读）接到替身。"""
	async def anyrouter_request(method, url, headers, cookies=None, json_body=None):
		return await transport.anyrouter(method, url, headers, cookies, json_body)

	async def newapi_request(site, method, path, headers, json_body=None):
		return await transport.newapi(site, method, path, headers, json_body)

	monkeypatch.setattr(bs, 'anyrouter_request', anyrouter_request)
	monkeypatch.setattr(bs, 'newapi_request', newapi_request)
	monkeypatch.setattr(bs, '_proxied_newapi_request', newapi_request)


class _FakeCffiSession:
	"""curl_cffi Session 替身：登录即用 `username` 造 cookie，后续请求按 cookie 造 key。

	所有账号/凭据都是虚构值，只用于证明「请求用了哪个 app 的凭据」。
	"""

	def __init__(self, logins):
		self.logins = logins
		self.cookies = {}

	def post(self, url, json=None, timeout=None):
		payload = json or {}
		username = payload.get('username', '')
		self.logins.append({'url': url, 'username': username, 'password': payload.get('password', '')})
		self.cookies = {'session': f'FICT-SESSION-{username}'}
		return _Response(200, {'success': True, 'data': {'id': f'100-{username}'}})

	def request(self, method, url, headers=None, cookies=None, json=None, timeout=None):  # noqa: A002
		session = (cookies or {}).get('session', 'none')
		return _token_list([_token_item(9, f'FICT-LOGIN-KEY-{session}')])


def _wire_login_session(monkeypatch, logins):
	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: _FakeCffiSession(logins))


# ═══════════════════════════════════════════════════════════════════════════
# A：F02 原反例 —— 显式 app 的密钥列表必须用本 app 账号且不再 TypeError
# ═══════════════════════════════════════════════════════════════════════════


def test_R11B_A_显式app密钥列表用自己的账号且不再TypeError(roots, monkeypatch):
	"""默认根与显式根各放一个同名桶账号；显式 app 的 HTTP 密钥列表只认自己的。"""
	root_a, _root_b, default_root = roots
	_install_offline_startup(monkeypatch)
	# 默认根（conftest 重定向后的 tmp_path）与显式根各一份虚构账号
	_write_token_accounts(default_root, 'default-root-account', 'DEFAULT-ROOT-PAT')
	_write_token_accounts(root_a, 'app-a-account', 'APP-A-PAT')

	app_a = _make_app(root_a, 'r11b-a', 'r11b-a-pass', app_id='A')
	transport = _Transport(lambda entry: _token_list([_token_item(7, 'FICT-A-FULL-KEY')]))
	_wire_transports(monkeypatch, transport)

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			async with _client(app_a) as ca:
				await _login(ca, 'r11b-a', 'r11b-a-pass')
				accounts = (await ca.get('/api/token/accounts')).json()
				body = (await ca.post('/api/keys/list', json={'refs': ['token:0'], 'refresh': True})).json()
				return accounts, body

	accounts, body = asyncio.run(scenario())

	# 对照项：GET /api/token/accounts 一直读的是显式 app 自己的桶
	assert accounts['success'] is True and accounts['accounts'][0]['access_token'] == 'APP-A-PAT', accounts
	entry = body['accounts'][0]
	# F02 反例：当前代码这里 name 是默认根账号且 error 是 TypeError: 'NoneType' object is not callable
	assert entry['success'] is True, entry
	assert entry['name'] == 'app-a-account', entry
	assert entry['keys'][0]['key'] == 'FICT-A-FULL-KEY', entry
	assert transport.calls, '密钥列表必须真的走到上游替身'
	assert all(c['headers'].get('Authorization') == 'Bearer APP-A-PAT' for c in transport.calls), transport.calls
	# F02 的核心断言：显式 app 的服务必须装配本 app 的依赖
	assert app_a.state.runtime.keys.deps is not None, 'F02：显式 app 的 KeysService 仍未装配依赖'
	assert not (default_root / 'keys_cache.json').exists(), '显式 app 的密钥缓存不得落到默认根'
	assert (root_a / 'keys_cache.json').exists(), '密钥缓存必须落在本 app 的数据根'
	# 默认根的同名桶文件未被读写改动
	default_disk = json.loads((default_root / 'new_accounts_config.json').read_text(encoding='utf-8'))
	assert default_disk[0]['access_token'] == 'DEFAULT-ROOT-PAT'


# ═══════════════════════════════════════════════════════════════════════════
# B：token 桶经 HTTP list/create/delete 全链路 + 上游凭据 + 落盘位置
# ═══════════════════════════════════════════════════════════════════════════


def test_R11B_B_显式app的token桶经HTTP建删与缓存落盘(roots, monkeypatch):
	"""`/api/keys/list|create|delete` 走真实 HTTP，上游替身记录凭据，缓存写本 app 根。"""
	root_a, _root_b, default_root = roots
	_install_offline_startup(monkeypatch)
	_write_token_accounts(root_a, 'pat-0', 'FICT-B-PAT', user_id='11')
	app_a = _make_app(root_a, 'r11b-b', 'r11b-b-pass', app_id='B')

	state = {'items': [_token_item(SAME_KEY_ID, 'FICT-B-FULL-KEY')]}

	def handler(entry):
		if entry['method'] == 'GET':
			return _token_list(list(state['items']))
		if entry['method'] == 'POST':
			state['items'] = list(state['items']) + [_token_item(6, 'FICT-B-NEW-KEY')]
			return _Response(200, {'success': True, 'message': '', 'data': None})
		if entry['method'] == 'DELETE':
			state['items'] = [t for t in state['items'] if t['id'] != SAME_KEY_ID]
			return _Response(200, {'success': True, 'message': '', 'data': None})
		raise AssertionError(f'未预设的请求：{entry}')

	transport = _Transport(handler)
	_wire_transports(monkeypatch, transport)

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			async with _client(app_a) as ca:
				await _login(ca, 'r11b-b', 'r11b-b-pass')
				listed = (await ca.post('/api/keys/list', json={'refs': ['token:0'], 'refresh': True})).json()
				created = (await ca.post('/api/keys/create', json={
					'ref': 'token:0', 'name': 'new-key', 'unlimited_quota': True,
				})).json()
				deleted = (await ca.post('/api/keys/delete', json={'ref': 'token:0', 'id': SAME_KEY_ID})).json()
				return listed, created, deleted

	listed, created, deleted = asyncio.run(scenario())

	# 响应形状（不新增字段）：list 顶层 success + accounts；create/delete success + account
	assert listed['success'] is True and listed['accounts'][0]['success'] is True, listed
	assert listed['accounts'][0]['keys'][0]['key'] == 'FICT-B-FULL-KEY', listed
	assert created['success'] is True and created['account']['success'] is True, created
	assert [k['id'] for k in created['account']['keys']] == [SAME_KEY_ID, 6], created
	assert deleted['success'] is True and deleted['account']['success'] is True, deleted
	assert [k['id'] for k in deleted['account']['keys']] == [6], deleted

	# 上游捕获到的凭据：全部带本 app 的 PAT
	methods = [c['method'] for c in transport.calls]
	assert methods.count('GET') == 3 and methods.count('POST') == 1 and methods.count('DELETE') == 1, methods
	for call in transport.calls:
		assert call['headers'].get('Authorization') == 'Bearer FICT-B-PAT', call
		assert call['headers'].get('new-api-user') == '11', call
	post_call = next(c for c in transport.calls if c['method'] == 'POST')
	assert post_call['json']['name'] == 'new-key', post_call
	assert any(c['path'] == f'/api/token/{SAME_KEY_ID}' for c in transport.calls if c['method'] == 'DELETE')

	# 磁盘归属：缓存写在显式根，默认根完全没有密钥缓存
	cache_a = json.loads((root_a / 'keys_cache.json').read_text(encoding='utf-8'))
	assert cache_a['version'] == keys_service.KEYS_CACHE_FORMAT_VERSION
	assert cache_a['entries'], 'create/delete 后的列表结果必须落盘'
	assert 'FICT-B-NEW-KEY' in json.dumps(cache_a, ensure_ascii=False)
	assert not (default_root / 'keys_cache.json').exists(), '默认根不得出现显式 app 的密钥缓存'
	assert not (default_root / 'new_accounts_config.json').exists()


# ═══════════════════════════════════════════════════════════════════════════
# C：站点账号路径 —— GET accounts 与 site: 密钥列表都解析
# ═══════════════════════════════════════════════════════════════════════════


def test_R11B_C_站点账号与站点密钥列表都解析到本app(roots, monkeypatch):
	"""`GET /api/site/{id}/accounts` 与 `site:{id}:0` 密钥列表同源解析，无「站点不存在」。"""
	root_a, _root_b, default_root = roots
	_install_offline_startup(monkeypatch)
	app_a = _make_app(root_a, 'r11b-c', 'r11b-c-pass', app_id='C')
	transport = _Transport(lambda entry: _token_list([_token_item(7, 'FICT-C-SITE-KEY')]))
	_wire_transports(monkeypatch, transport)

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			async with _client(app_a) as ca:
				await _login(ca, 'r11b-c', 'r11b-c-pass')
				created = (await ca.post('/api/sites', json={'sites': [{
					'id': SAME_SITE_ID, 'label': SAME_SITE_LABEL, 'domain': 'https://shared.invalid',
					'auto_checkin': False, 'use_proxy': False,
				}]})).json()
				saved = (await ca.post(f'/api/site/{SAME_SITE_ID}/accounts', json={'accounts': [
					{'name': SAME_ACCOUNT, 'access_token': 'FICT-C-PAT', 'user_id': '33'},
				]})).json()
				accounts = (await ca.get(f'/api/site/{SAME_SITE_ID}/accounts')).json()
				listed = (await ca.post('/api/keys/list', json={
					'refs': [f'site:{SAME_SITE_ID}:0'], 'refresh': True,
				})).json()
				return created, saved, accounts, listed

	created, saved, accounts, listed = asyncio.run(scenario())

	assert created['success'] is True, created
	assert saved['success'] is True, saved
	assert accounts['success'] is True and accounts['accounts'][0]['access_token'] == 'FICT-C-PAT', accounts
	entry = listed['accounts'][0]
	assert '不存在' not in json.dumps(entry, ensure_ascii=False), entry
	assert entry['success'] is True, entry
	assert entry['name'] == SAME_ACCOUNT and entry['provider'] == SAME_SITE_LABEL, entry
	assert entry['keys'][0]['key'] == 'FICT-C-SITE-KEY', entry
	assert transport.calls and all(
		c['headers'].get('Authorization') == 'Bearer FICT-C-PAT' for c in transport.calls
	), transport.calls
	# 站点注册表与站点账号文件都写显式根；默认根没有这些文件
	assert (root_a / 'newapi_sites.json').exists() and (root_a / f'{SAME_SITE_ID}_accounts.json').exists()
	assert not (default_root / 'newapi_sites.json').exists()
	assert not (default_root / f'{SAME_SITE_ID}_accounts.json').exists()
	assert not (default_root / 'keys_cache.json').exists()


# ═══════════════════════════════════════════════════════════════════════════
# D：两 app 同 id/账号名/key ID、不同凭据 —— 请求凭据与文件都不越界
# ═══════════════════════════════════════════════════════════════════════════


def test_R11B_D_两app同id同账号凭据与缓存会话文件不互串(roots, monkeypatch):
	"""A/B 同 site.id、账号名、key ID，只有域名/凭据不同；两个 lifespan 同时在跑。"""
	root_a, root_b, default_root = roots
	_install_offline_startup(monkeypatch)
	_write_site(root_a, domain='https://a.invalid')
	_write_site(root_b, domain='https://b.invalid')
	_write_site_accounts(root_a, token='SITE-PAT-A')
	_write_site_accounts(root_b, token='SITE-PAT-B')
	_write_login_accounts(root_a, [{'name': 'ar-shared', 'username': 'user-a', 'password': 'p-a'}])
	_write_login_accounts(root_b, [{'name': 'ar-shared', 'username': 'user-b', 'password': 'p-b'}])

	app_a = _make_app(root_a, 'r11b-da', 'r11b-da-pass', app_id='A')
	app_b = _make_app(root_b, 'r11b-db', 'r11b-db-pass', app_id='B')

	def handler(entry):
		token = entry['headers'].get('Authorization', '')
		suffix = 'A' if token.endswith('SITE-PAT-A') else 'B'
		return _token_list([_token_item(SAME_KEY_ID, f'FICT-SITE-KEY-{suffix}')])

	transport = _Transport(handler)
	_wire_transports(monkeypatch, transport)
	logins = []
	_wire_login_session(monkeypatch, logins)

	async def exercise(app, username, password):
		async with _client(app) as client:
			await _login(client, username, password)
			site_listed = (await client.post('/api/keys/list', json={
				'refs': [f'site:{SAME_SITE_ID}:0'], 'refresh': True,
			})).json()
			login_listed = (await client.post('/api/keys/list', json={'refs': ['login:0'], 'refresh': True})).json()
			return site_listed, login_listed

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			async with app_b.router.lifespan_context(app_b):
				site_a, login_a = await exercise(app_a, 'r11b-da', 'r11b-da-pass')
				site_b, login_b = await exercise(app_b, 'r11b-db', 'r11b-db-pass')
				return site_a, login_a, site_b, login_b

	site_a, login_a, site_b, login_b = asyncio.run(scenario())

	# 响应：A 只拿到 A 的 key（handler 按请求凭据派生），B 同理
	assert site_a['accounts'][0]['success'] is True, site_a
	assert site_a['accounts'][0]['keys'][0]['key'] == 'FICT-SITE-KEY-A', site_a
	assert site_b['accounts'][0]['success'] is True, site_b
	assert site_b['accounts'][0]['keys'][0]['key'] == 'FICT-SITE-KEY-B', site_b
	assert login_a['accounts'][0]['success'] is True, login_a
	assert login_a['accounts'][0]['keys'][0]['key'] == 'FICT-LOGIN-KEY-FICT-SESSION-user-a', login_a
	assert login_b['accounts'][0]['success'] is True, login_b
	assert login_b['accounts'][0]['keys'][0]['key'] == 'FICT-LOGIN-KEY-FICT-SESSION-user-b', login_b

	# 上游捕获的凭据：site 请求分别带各自 PAT，各恰一次
	tokens = [c['headers'].get('Authorization') for c in transport.calls]
	assert tokens.count('Bearer SITE-PAT-A') == 1 and tokens.count('Bearer SITE-PAT-B') == 1, transport.calls
	# 登录请求带各自的账密（不串）
	assert sorted(item['username'] for item in logins) == ['user-a', 'user-b'], logins

	# 缓存文件：各自根下只含自己的 key
	cache_a = (root_a / 'keys_cache.json').read_text(encoding='utf-8')
	cache_b = (root_b / 'keys_cache.json').read_text(encoding='utf-8')
	assert 'FICT-SITE-KEY-A' in cache_a and 'FICT-SITE-KEY-B' not in cache_a, cache_a
	assert 'FICT-LOGIN-KEY-FICT-SESSION-user-a' in cache_a, cache_a
	assert 'FICT-SITE-KEY-B' in cache_b and 'FICT-SITE-KEY-A' not in cache_b, cache_b
	assert 'FICT-LOGIN-KEY-FICT-SESSION-user-b' in cache_b, cache_b

	# 会话文件：各自根下只含自己的 session cookie
	sessions_a = (root_a / 'agentrouter_sessions.json').read_text(encoding='utf-8')
	sessions_b = (root_b / 'agentrouter_sessions.json').read_text(encoding='utf-8')
	assert 'FICT-SESSION-user-a' in sessions_a and 'FICT-SESSION-user-b' not in sessions_a, sessions_a
	assert 'FICT-SESSION-user-b' in sessions_b and 'FICT-SESSION-user-a' not in sessions_b, sessions_b

	# 默认根完全没有这些 app 的数据；各自的站点注册表只含自己的域名（不互相覆盖）
	for name in ('keys_cache.json', 'agentrouter_sessions.json', 'newapi_sites.json',
	             f'{SAME_SITE_ID}_accounts.json'):
		assert not (default_root / name).exists(), f'默认根出现了 {name}'
	sites_a = (root_a / 'newapi_sites.json').read_text(encoding='utf-8')
	sites_b = (root_b / 'newapi_sites.json').read_text(encoding='utf-8')
	assert 'a.invalid' in sites_a and 'b.invalid' not in sites_a, sites_a
	assert 'b.invalid' in sites_b and 'a.invalid' not in sites_b, sites_b


# ═══════════════════════════════════════════════════════════════════════════
# E：连续两轮 lifespan —— 服务现取当前轮租约与 session scope
# ═══════════════════════════════════════════════════════════════════════════


def test_R11B_E_连续两轮lifespan现取当前轮租约与scope(roots, monkeypatch):
	"""第二轮必须换新 lease/lifecycle_id/session_scope；服务不得留在上一轮。"""
	root_a, _root_b, _default_root = roots
	_install_offline_startup(monkeypatch)
	_write_token_accounts(root_a, 'pat-0', 'FICT-E-PAT')
	app_a = _make_app(root_a, 'r11b-e', 'r11b-e-pass', app_id='E')
	transport = _Transport(lambda entry: _token_list([_token_item(7, 'FICT-E-KEY')]))
	_wire_transports(monkeypatch, transport)

	rounds = []

	async def scenario():
		for _ in range(2):
			async with app_a.router.lifespan_context(app_a):
				runtime = app_a.state.runtime
				lease = runtime.lease
				io = runtime.keys.deps.agentrouter_session_io
				assert runtime.keys.current_lease() is lease, '服务必须取当前轮租约'
				assert io.session_scope == lease.session_scope, 'session scope 必须现取当前轮'
				probe = await runtime.keys.deps.run('r11b-probe', lambda: 42)
				assert probe == 42, '经当前轮租约提交的同步工作必须完成'
				rounds.append({
					'lease': lease, 'lease_id': lease.lease_id, 'lifecycle_id': runtime.lifecycle_id,
					'scope': io.session_scope, 'service_lease': runtime.keys.lease,
				})
			rounds[-1]['released'] = lease.released

	asyncio.run(scenario())

	first, second = rounds
	assert first['released'] is True, '第一轮退出必须释放本轮租约'
	assert second['lease'] is not first['lease'], '第二轮必须取新租约'
	assert second['lease_id'] != first['lease_id']
	assert second['lifecycle_id'] != first['lifecycle_id'], '每轮 lifecycle_id 必须不同'
	assert second['scope'] != first['scope'], '两轮的 session scope 必须不同'
	assert second['service_lease'] is second['lease'], '第二轮服务必须指向本轮租约'
	assert second['lease'].released is True and second['lease'].accepting is False, '退出后租约不再接受新业务'
	# 退出后显式服务保留的是**已关闭的本轮句柄**（不是静默落回默认租约）：再提交被拒绝
	runtime = app_a.state.runtime
	assert runtime.keys.lease is second['lease'], '退出后不得清成 None 而落回默认租约'
	assert runtime.keys.current_lease() is second['lease'], '服务不得静默换成默认租约'
	with pytest.raises(lease_infra.ResourceLeaseClosed):
		asyncio.run(runtime.keys.deps.run('r11b-after-exit', lambda: 1))


# ═══════════════════════════════════════════════════════════════════════════
# F：显式 app 的 AgentRouter 会话加载/保存都写本 app 文件
# ═══════════════════════════════════════════════════════════════════════════


def _session_entry(*, username, password, user_id, cookie):
	org = cfg.AGENTROUTER_ORG_CONFIG
	return {
		'version': keys_service.AGENTROUTER_SESSION_FORMAT_VERSION,
		'cookies': {'session': cookie},
		'user_id': user_id,
		'expires': 9e18,
		'login_binding': keys_service.agentrouter_login_binding(
			org['domain'], org['login_path'], username, password,
		),
		'session_epoch': f'epoch-{username}',
	}


def test_R11B_F_显式app会话加载保存写本app文件(roots, monkeypatch):
	"""启动加载读本 app 的 sessions 文件；真实登录保存也写本 app 文件，默认根不动。"""
	root_a, _root_b, default_root = roots
	_install_offline_startup(monkeypatch)
	_write_login_accounts(root_a, [
		{'name': 'ar-loaded', 'username': 'loaded-user', 'password': 'p-loaded'},
		{'name': 'ar-fresh', 'username': 'fresh-user', 'password': 'p-fresh'},
	])
	# 本 app 的 sessions 文件：一条可用的 loaded 会话
	_write_json(root_a / 'agentrouter_sessions.json', {
		'version': keys_service.AGENTROUTER_SESSION_FORMAT_VERSION,
		'entries': {'ar-loaded': _session_entry(
			username='loaded-user', password='p-loaded', user_id='105950', cookie='FICT-LOADED-SESSION',
		)},
	})
	# 默认根（conftest 重定向后的 tmp_path）也放一份**同 key** 的会话：显式 app 不得读它
	_write_json(default_root / 'agentrouter_sessions.json', {
		'version': keys_service.AGENTROUTER_SESSION_FORMAT_VERSION,
		'entries': {'ar-loaded': _session_entry(
			username='default-user', password='p-default', user_id='DEFAULT-ROOT-99', cookie='FICT-DEFAULT-SESSION',
		)},
	})
	default_before = (default_root / 'agentrouter_sessions.json').read_text(encoding='utf-8')
	keys_service._agentrouter_key_sessions.clear()

	app_a = _make_app(root_a, 'r11b-f', 'r11b-f-pass', app_id='F')
	logins = []
	_wire_login_session(monkeypatch, logins)

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			runtime = app_a.state.runtime
			# 启动加载路径（startup 调用的同一个入口函数）
			bs.load_agentrouter_sessions()
			loaded = dict(runtime.keys.agentrouter_sessions)
			async with _client(app_a) as ca:
				await _login(ca, 'r11b-f', 'r11b-f-pass')
				# 未缓存账号走真实登录 → 保存路径
				fresh = (await ca.post('/api/keys/list', json={'refs': ['login:1'], 'refresh': True})).json()
			return loaded, fresh, dict(runtime.keys.agentrouter_sessions)

	loaded, fresh, after = asyncio.run(scenario())

	assert loaded['ar-loaded']['user_id'] == '105950', '显式 app 必须加载自己的 sessions 文件'
	assert 'DEFAULT-ROOT-99' not in json.dumps(loaded, ensure_ascii=False), '不得读默认根的同名会话'
	assert 'DEFAULT-ROOT-99' not in json.dumps(after, ensure_ascii=False)
	assert fresh['accounts'][0]['success'] is True, fresh
	assert fresh['accounts'][0]['keys'][0]['key'] == 'FICT-LOGIN-KEY-FICT-SESSION-fresh-user', fresh
	assert logins and logins[0]['username'] == 'fresh-user', logins
	assert after['ar-fresh']['user_id'] == '100-fresh-user', after

	# 保存落盘：本 app 文件含 loaded + fresh 两条；默认根文件逐字未变
	saved = json.loads((root_a / 'agentrouter_sessions.json').read_text(encoding='utf-8'))
	assert set(saved['entries']) == {'ar-loaded', 'ar-fresh'}, saved
	assert saved['entries']['ar-loaded']['user_id'] == '105950'
	assert saved['entries']['ar-fresh']['user_id'] == '100-fresh-user'
	assert (default_root / 'agentrouter_sessions.json').read_text(encoding='utf-8') == default_before, (
		'显式 app 的会话保存不得触碰默认根文件'
	)
