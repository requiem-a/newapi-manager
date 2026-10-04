"""R02 缓存归属回归（S01：跨账号明文 key 泄漏）。

对应用户手册 `docs/reviews/deepseek-python-refactor-remediation-plan.md` §R02.7 的
K01—K12。全部离线：虚构的 Alice/Bob、同一个上游 key ID=7、按账号分开的传输计数器，
断言**完整响应 / 内存缓存 / 磁盘**，不只看缓存键。

复用的失败含义：`key_identity_leak` —— 新账号在零上游请求下拿到旧账号的完整明文
sk-key，或读盘恢复后仍然如此。这里不弱化成「字段存在」。
"""

import asyncio
import json
import time

import pytest

import balance_server as bs
from backend import config as cfg
from backend.services import keys as keys_service

SITE_ID = 'demo'
SITE_LABEL = 'Demo'
FAKE_USER = 'r02-admin'
FAKE_PASS = 'r02-test-pass'

# 虚构 sk-key 明文（形状像上游返回的 48 位串，完全编造）。
KEY_ID = 7
ALICE_SECRET = 'FICT-ALICE-0000000000000000000000000000000001'
BOB_SECRET = 'FICT-BOB-0000000000000000000000000000000000002'
MASKED = 'FICT****'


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


def token_row(id=KEY_ID, name='k', key=MASKED, **kw):
	base = {
		'id': id, 'user_id': 1, 'key': key, 'status': 1, 'name': name,
		'created_time': 1786000000, 'accessed_time': 1786100000, 'expired_time': -1,
		'remain_quota': 500000, 'unlimited_quota': False, 'model_limits_enabled': False,
		'model_limits': '', 'allow_ips': '', 'used_quota': 250000, 'group': 'default',
	}
	base.update(kw)
	return base


def _maybe_await(fn, *a, **kw):
	"""把同步替身适配成协程（注入点 `newapi_request` 是 await 调用）。"""
	result = fn(*a, **kw)

	async def _coro():
		return result

	return _coro()


class TransferCounter:
	"""按账号分开的上游传输计数（K01/K02/K03 的「请求属谁」证据）。"""

	def __init__(self, secrets):
		# secrets: {'alice': (user_id, secret), 'bob': (...)}
		self.secrets = secrets
		self.calls = []  # [{'uid':..., 'method':..., 'path':..., 'kind':...}]

	def count(self, uid=None, kind='direct'):
		return len([
			c for c in self.calls
			if c['kind'] == kind and (uid is None or c['uid'] == uid)
		])

	def user_key(self, site):
		"""用户标识头名：站点账号用 `site.api_user_key`，一次性 Session 场景用默认头名。"""
		return getattr(site, 'api_user_key', None) or 'new-api-user'

	def upstream(self, site, method, path, headers, json_body=None):
		uid = str(headers.get(self.user_key(site)) or '')
		self.calls.append({'uid': uid, 'method': method, 'path': path.split('?')[0], 'kind': 'direct'})
		who = next((n for n, (u, _) in self.secrets.items() if u == uid), None)
		if who is None:
			return ok({'items': [], 'total': 0})
		_, secret = self.secrets[who]
		if method == 'GET':
			return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID, name=f'key-of-{who}')]})
		if method == 'POST' and path.split('?')[0] == '/api/token/batch/keys':
			return ok({'keys': {str(KEY_ID): secret}})
		if method == 'DELETE':
			return ok(None)
		if method == 'POST':
			return ok(None)
		return ok(None)

	def proxied(self, site, method, path, headers, json_body=None):
		uid = str(headers.get(self.user_key(site)) or '')
		self.calls.append({'uid': uid, 'method': method, 'path': path.split('?')[0], 'kind': 'proxied'})
		who = next((n for n, (u, _) in self.secrets.items() if u == uid), None)
		if who is None:
			return ok({})
		_, secret = self.secrets[who]
		return ok({'keys': {str(KEY_ID): secret}})


def site_fixture(*, domain='https://demo.invalid', unit=1000000, user_key='new-api-user'):
	return bs.NewapiSite(id=SITE_ID, label=SITE_LABEL, domain=domain, quota_per_unit=unit, api_user_key=user_key)


def install_site(monkeypatch, accounts, site=None):
	"""把站点注册表与账号桶指向替身（accounts 为 NewapiAccountItem 列表）。"""
	site = site or site_fixture()
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site if sid == SITE_ID else None)
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda s: list(accounts))
	return site


def wire(monkeypatch, counter):
	monkeypatch.setattr(
		bs, 'newapi_request',
		lambda site, method, path, headers, json_body=None: _maybe_await(
			counter.upstream, site, method, path, headers, json_body
		),
	)
	monkeypatch.setattr(
		bs, '_proxied_newapi_request',
		lambda site, method, path, headers, json_body=None: _maybe_await(
			counter.proxied, site, method, path, headers, json_body
		),
	)
	return counter


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'keys_cache.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', tmp_path / 'agentrouter_sessions.json')
	keys_service.keys_cache.reset()
	keys_service._key_value_cache.clear()
	keys_service._agentrouter_key_sessions.clear()
	keys_service._keys_reveal_until.clear()
	keys_service.reset_owner_registry()
	yield
	keys_service.keys_cache.reset()
	keys_service._key_value_cache.clear()
	keys_service._agentrouter_key_sessions.clear()
	keys_service._keys_reveal_until.clear()
	keys_service.reset_owner_registry()


@pytest.fixture
def client(monkeypatch):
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


def account(name='same', *, uid='101', token='PAT-A'):
	return bs.NewapiAccountItem(name=name, access_token=token, user_id=uid)


def list_keys(client, refs, **body):
	return client.post('/api/keys/list', json={'refs': refs, **body}).json()


def restart_process():
	"""模拟进程重启：清空内存缓存对象（就地），再从磁盘恢复。"""
	keys_service.keys_cache.reset()
	keys_service._key_value_cache.clear()
	keys_service.reset_owner_registry()
	bs.load_keys_list_cache()


# ===== K01 正常复用 =====


def test_K01_正常复用_首次GET与batch_二次增量0_refresh只重列(monkeypatch, client):
	install_site(monkeypatch, [account(uid='101', token='PAT-A')])
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	first = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert first['success'] is True and first['keys'][0]['key'] == ALICE_SECRET
	assert counter.count('101') == 2, '首次：GET 列表 + POST batch'
	assert [c['method'] for c in counter.calls] == ['GET', 'POST'], counter.calls

	before = counter.count()
	second = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert second['cached'] is True and second['keys'][0]['key'] == ALICE_SECRET
	assert counter.count() == before, '第二次命中缓存，增量必须为 0'

	third = list_keys(client, ['site:demo:0'], refresh=True)['accounts'][0]
	assert third.get('cached') is None and third['keys'][0]['key'] == ALICE_SECRET
	assert counter.count('101') == 3, 'refresh 只重列一次列表，明文仍复用已知值'
	assert [c['method'] for c in counter.calls[before:]] == ['GET'], counter.calls[before:]


# ===== K02 位置变化 =====


def test_K02_删除Alice后Bob占同ref_响应不含Alice密钥且请求属Bob(monkeypatch, client):
	accounts = [account(name='alice', uid='101', token='PAT-A'), account(name='bob', uid='202', token='PAT-B')]
	install_site(monkeypatch, accounts)
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET)}))

	alice = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert alice['keys'][0]['key'] == ALICE_SECRET

	# 删除 Alice：Bob 占据同一个 ref（下标 0）
	accounts[:] = [account(name='bob', uid='202', token='PAT-B')]
	keys_service.invalidate_scope(f'newapi:{SITE_ID}')

	bob = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert bob['name'] == 'bob' and bob['success'] is True
	assert bob['keys'][0]['key'] == BOB_SECRET, 'Bob 绝不能拿到 Alice 的明文'
	assert ALICE_SECRET not in json.dumps(bob), '整个响应里不得出现 Alice 的密钥'
	assert counter.count('202') >= 2, '必须真的向 Bob 发请求（不能靠缓存蒙混）'
	assert bob.get('cached') is None, '旧 owner 的缓存不得命中'


def test_K02_重排账号后同ref不串(monkeypatch, client):
	accounts = [account(name='alice', uid='101', token='PAT-A'), account(name='bob', uid='202', token='PAT-B')]
	install_site(monkeypatch, accounts)
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET)}))
	assert list_keys(client, ['site:demo:1'])['accounts'][0]['keys'][0]['key'] == BOB_SECRET

	# 重排：Bob 现在在下标 0（原来 Alice 的位置）
	accounts[:] = [account(name='bob', uid='202', token='PAT-B'), account(name='alice', uid='101', token='PAT-A')]
	keys_service.invalidate_scope(f'newapi:{SITE_ID}')

	moved = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert moved['name'] == 'bob' and moved['keys'][0]['key'] == BOB_SECRET
	assert ALICE_SECRET not in json.dumps(moved)
	assert moved['keys'][0]['name'] == 'key-of-bob', '请求确实属于 Bob'


# ===== K03 同名换身份 =====


@pytest.mark.parametrize('change', ['user_id', 'access_token', 'auth'])
def test_K03_同ref同name换身份_列表明文refresh都不串(monkeypatch, client, change):
	install_site(monkeypatch, [account(name='same', uid='101', token='PAT-A')])
	counter = wire(monkeypatch, TransferCounter({
		'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET),
	}))
	first = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert first['keys'][0]['key'] == ALICE_SECRET
	assert keys_service._key_value_cache, '第一次必须真的缓存了明文'

	# 换身份：同 ref、同 name
	if change == 'user_id':
		install_site(monkeypatch, [account(name='same', uid='202', token='PAT-A')])
	elif change == 'access_token':
		install_site(monkeypatch, [account(name='same', uid='101', token='PAT-B')])
		# 同一个 user_id 换了凭据：把该 uid 对应的上游明文改成 Bob 的
		# 同一个 user_id 换了凭据：该 uid 现在对应的上游明文是 Bob 的
		counter.secrets.pop('alice', None)
		counter.secrets['bob'] = ('101', BOB_SECRET)
	else:
		site = site_fixture()
		install_site(monkeypatch, [bs.NewapiAccountItem(name='same', auth='cookie', cookies={'session': 'S'}, api_user='202')], site)
	# 保存成功的正常路径会推进 revision 并定向失效；这里直接模拟该效果
	keys_service.bump_config_revision(f'newapi:{SITE_ID}')
	keys_service.invalidate_scope(f'newapi:{SITE_ID}')

	second = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert second['success'] is True, second
	assert second.get('cached') is None, '换身份后旧缓存不得命中'
	assert second['keys'][0]['key'] == BOB_SECRET, '不得回传旧身份的明文'

	refreshed = list_keys(client, ['site:demo:0'], refresh=True)['accounts'][0]
	assert refreshed['keys'][0]['key'] == BOB_SECRET, 'refresh 也不得串回旧身份'


# ===== K04 站点变化 =====


def test_K04_跨站同名同ID_改domain后归属与换算正确(monkeypatch, client):
	# 站 A：同 name、同上游 key ID
	site_a = site_fixture(domain='https://a.invalid', unit=1000000)
	accounts = [account(name='same', uid='101', token='PAT-A')]
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site_a if sid == SITE_ID else None)
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda s: list(accounts))
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET)}))
	first = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert first['keys'][0]['key'] == ALICE_SECRET
	assert first['keys'][0]['remain_quota'] == 0.5, 'quota_per_unit=1000000 → 500000/1000000'

	# 站点域名与额度单位都变了（同 id、同 name、同 key ID）
	site_b = site_fixture(domain='https://b.invalid', unit=500000)
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site_b if sid == SITE_ID else None)
	keys_service.bump_config_revision(f'newapi:{SITE_ID}')
	keys_service.invalidate_scope(f'newapi:{SITE_ID}')

	second = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert second.get('cached') is None, '站点端点变化后旧缓存不得命中'
	assert second['keys'][0]['key'] != ALICE_SECRET or second['keys'][0]['remain_quota'] == 1.0
	assert second['keys'][0]['remain_quota'] == 1.0, '按新单位换算，不回传旧单位额度'


def test_K04_用户头变化算上下文变化(monkeypatch, client):
	install_site(monkeypatch, [account(name='same', uid='101', token='PAT-A')])
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	assert list_keys(client, ['site:demo:0'])['accounts'][0]['keys'][0]['key'] == ALICE_SECRET
	install_site(monkeypatch, [account(name='same', uid='101', token='PAT-A')], site_fixture(user_key='x-user-id'))
	keys_service.bump_config_revision(f'newapi:{SITE_ID}')
	keys_service.invalidate_scope(f'newapi:{SITE_ID}')
	second = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert second.get('cached') is None, '用户标识头变化即上下文变化'


def test_K04_同域名不同站点id不共享归属(monkeypatch, client):
	site_a = bs.NewapiSite(id='demo', label='A', domain='https://shared.invalid', quota_per_unit=1000000)
	site_b = bs.NewapiSite(id='other', label='B', domain='https://shared.invalid', quota_per_unit=1000000)
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: {'demo': site_a, 'other': site_b}.get(sid))
	monkeypatch.setattr(bs, 'load_newapi_accounts', lambda s: [account(name='same', uid='101', token='PAT-A')])
	wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	first = list_keys(client, ['site:demo:0'])['accounts'][0]
	second = list_keys(client, ['site:other:0'])['accounts'][0]
	assert first.get('cached') is None and second.get('cached') is None, '不同站点桶不共享缓存'
	assert second['provider'] == 'B'


# ===== K05 会话来源 =====


def _agentrouter_env(monkeypatch):
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(_AR_ACCOUNTS['accounts']))
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', _AR_ACCOUNTS['file'])


_AR_ACCOUNTS = {'accounts': [], 'file': None}


def _login_session_fake(monkeypatch, logins, *, user_id='105944', counter=None):
	"""替换 `_get_cffi_session`：登录会话返回假登录响应，密钥请求会话转到上游替身。

	两条路径共用同一个入口（`backend.infra.http.get_session`），所以用一个分派器，
	不互相覆盖 —— 否则「登录打不出请求」或「密钥请求没有 request 方法」都会假失败。
	"""
	class _S:
		cookies = {'session': 'S'}

		def post(self, url, json=None, timeout=None):  # noqa: A002 - curl_cffi 签名
			logins.append({'url': url, 'json': json})

			class _R:
				status_code = 200

				def json(self):
					return {'success': True, 'data': {'id': user_id}}

			return _R()

	def _get(key, proxies=None):
		if 'agentrouter-keys-req' in str(key):
			assert counter is not None, '密钥请求会话需要上游替身'
			return _Sess(counter)
		return _S()

	monkeypatch.setattr(bs, '_get_cffi_session', _get)

	async def _no_sleep(_s):
		return None

	monkeypatch.setattr(keys_service.asyncio, 'sleep', _no_sleep)


def test_K05_同name改密码不复用旧会话_未改时同进程与重启都命中(monkeypatch, tmp_path):
	logins = []
	_install_login = bs.LoginAccountItem(name='ar', username='u', password='p1')
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [_install_login])
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', tmp_path / 'agentrouter_sessions.json')
	_login_session_fake(monkeypatch, logins)

	async def _no_waf():
		return {}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _no_waf)
	counter = TransferCounter({'ar': ('105944', ALICE_SECRET)})
	monkeypatch.setattr(
		bs, 'newapi_request',
		lambda site, method, path, headers, json_body=None: _maybe_await(
			counter.upstream, site, method, path, headers, json_body
		),
	)
	# 密钥请求闭包经 `_get_cffi_session` 取一次性 Session → 转到同一个上游替身
	_login_session_fake(monkeypatch, logins, counter=counter)

	site = site_fixture()
	monkeypatch.setattr(bs, 'get_newapi_site', lambda sid: site if sid == SITE_ID else None)

	# 第一次：登录 + 列表
	ctx1, err1 = asyncio.run(bs.resolve_key_ctx('login:0'))
	assert err1 is None, err1
	first = asyncio.run(bs.list_account_keys(ctx1))
	assert first['success'] is True and first['keys'][0]['key'] == ALICE_SECRET
	assert len(logins) == 1, '首次解析必须登录一次'
	epoch1 = keys_service.current_session_epoch('ar')
	assert epoch1

	# 未改配置：同进程复用（登录数不增、epoch 不变）
	ctx2, err2 = asyncio.run(bs.resolve_key_ctx('login:0'))
	assert err2 is None
	second = asyncio.run(bs.list_account_keys(ctx2))
	assert second.get('cached') is True and second['keys'][0]['key'] == ALICE_SECRET
	assert len(logins) == 1, '未改配置时不得重复登录'
	assert keys_service.current_session_epoch('ar') == epoch1, 'epoch 必须不变'

	# 重启：从磁盘恢复会话（binding 一致 → 命中，不再登录）
	keys_service._agentrouter_key_sessions.clear()
	bs.load_agentrouter_sessions()
	ctx3, err3 = asyncio.run(bs.resolve_key_ctx('login:0'))
	assert err3 is None
	after_restart = asyncio.run(bs.list_account_keys(ctx3))
	assert after_restart.get('cached') is True and after_restart['keys'][0]['key'] == ALICE_SECRET
	assert len(logins) == 1, '重启后 binding 一致仍复用同一会话/epoch'
	assert keys_service.current_session_epoch('ar') == epoch1

	# 改密码（同 name）：旧会话必须失效，走一次真实重登
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='ar', username='u', password='p2')])
	ctx4, err4 = asyncio.run(bs.resolve_key_ctx('login:0'))
	assert err4 is None
	after_change = asyncio.run(bs.list_account_keys(ctx4))
	assert len(logins) == 2, '密码变了必须重新登录'
	assert keys_service.current_session_epoch('ar') != epoch1, '新会话换新 epoch'
	assert after_change.get('cached') is None, '旧 epoch 的列表缓存不得命中'
	assert after_change['keys'][0]['key'] == ALICE_SECRET, '重登后仍能取到当前账号的明文'


class _Sess:
	"""密钥请求用的一次性 Session 替身（把请求转到计数器）。"""

	def __init__(self, counter):
		self.counter = counter
		self.cookies = {}

	def request(self, method, url, headers=None, cookies=None, json=None, **kw):  # noqa: A002
		# 同步调用上游替身（`upstream` 本身就是同步函数；不能在运行中的事件循环里 asyncio.run）
		path = '/' + url.split('/', 3)[-1]
		return self.counter.upstream(None, method.upper(), path, headers or {}, json)


def test_K05_login_path变化也算绑定变化(monkeypatch, tmp_path):
	"""login_path 变化 → login_binding 不匹配 → 不拿旧 cookies/user_id 造 owner。"""
	binding_a = keys_service.agentrouter_login_binding('https://ar.invalid', '/api/user/login?turnstile=', 'u', 'p')
	binding_b = keys_service.agentrouter_login_binding('https://ar.invalid', '/api/user/login', 'u', 'p')
	assert binding_a != binding_b
	entry = {
		'version': keys_service.AGENTROUTER_SESSION_FORMAT_VERSION,
		'cookies': {'session': 'OLD'}, 'user_id': '9', 'expires': time.time() + 3600,
		'login_binding': binding_a, 'session_epoch': 'epoch-old',
	}
	keys_service._agentrouter_key_sessions['ar'] = entry
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', tmp_path / 's.json')
	logins = []
	_login_session_fake(monkeypatch, logins, user_id='42')
	account_item = bs.LoginAccountItem(name='ar', username='u', password='p')
	# 直接按**另一个** login_path 的端点视图调用真实实现
	endpoint = keys_service.locations_repo.prepare_agentrouter_account(account_item, None)
	assert endpoint.login_path == cfg.AGENTROUTER_ORG_CONFIG['login_path']
	cookies, user_id = asyncio.run(bs._agentrouter_session(endpoint))
	assert user_id == '42' and len(logins) == 1, 'binding 不匹配必须重登'
	assert keys_service.current_session_epoch('ar') != 'epoch-old'


# ===== K06 在途 =====


def test_K06_在途列表期间换身份_响应缓存磁盘都不贴给新账号(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	site = install_site(monkeypatch, accounts)
	entered = {'done': False}
	release = {'go': False}

	def upstream(site_, method, path, headers, json_body=None):
		uid = headers.get(site_.api_user_key)
		if method == 'GET':
			entered['done'] = True
			# 同步替身在事件循环里被 run_in_executor 调用，这里用忙等模拟「卡住」
			deadline = time.time() + 5
			while not release['go'] and time.time() < deadline:
				time.sleep(0.01)
			return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID, name=f'key-of-{uid}')]})
		return ok({'keys': {str(KEY_ID): ALICE_SECRET if uid == '101' else BOB_SECRET}})

	monkeypatch.setattr(
		bs, 'newapi_request',
		lambda s, method, path, headers, json_body=None: asyncio.get_running_loop().run_in_executor(
			None, upstream, s, method, path, headers, json_body
		),
	)

	async def scenario():
		task = asyncio.create_task(bs.keys_list({'refs': ['site:demo:0']}))
		for _ in range(500):
			if entered['done']:
				break
			await asyncio.sleep(0.01)
		assert entered['done'], '请求必须已经进入上游替身'
		# 在途期间换身份（保存成功 → revision + 定向失效）
		accounts[:] = [account(name='same', uid='202', token='PAT-B')]
		keys_service.bump_config_revision(f'newapi:{SITE_ID}')
		keys_service.invalidate_scope(f'newapi:{SITE_ID}')
		release['go'] = True
		return await asyncio.wait_for(task, 5)

	result = asyncio.run(scenario())
	acc = result['accounts'][0]
	assert acc['success'] is False and acc['error'] == keys_service.IDENTITY_CHANGED_MESSAGE, acc
	assert ALICE_SECRET not in json.dumps(result), '在途旧结果不得输出'
	assert not keys_service._key_value_cache, '旧身份的明文不得写回'
	assert keys_service.keys_cache.items == {}, '旧身份的列表不得写回'
	if bs.KEYS_CACHE_FILE.exists():
		assert ALICE_SECRET not in bs.KEYS_CACHE_FILE.read_text(encoding='utf-8'), '磁盘也不得留旧身份数据'


# ===== K07 读盘 =====


def test_K07_旧完整与旧脱敏列表都不命中(monkeypatch, client):
	install_site(monkeypatch, [account(name='same', uid='101', token='PAT-A')])
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	# 旧格式（ref|name）+ 老式「完整列表」条目
	bs.KEYS_CACHE_FILE.write_text(json.dumps({
		'site:demo:0|same': {'ts': time.time(), 'result': {
			'ref': 'site:demo:0', 'name': 'same', 'success': True,
			'keys': [{'id': KEY_ID, 'key': ALICE_SECRET, 'masked': False}], 'total': 1, 'truncated': False,
		}},
	}), encoding='utf-8')
	bs.load_keys_list_cache()
	assert keys_service.keys_cache.items == {}, '旧条目整条忽略'
	acc = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert acc.get('cached') is None and acc['keys'][0]['key'] == ALICE_SECRET
	assert counter.count('101') >= 2, '必须真的重列重取，不能凭旧条目命中'


def test_K07_可信新格式重启后可命中(monkeypatch, client):
	install_site(monkeypatch, [account(name='same', uid='101', token='PAT-A')])
	counter = wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	assert list_keys(client, ['site:demo:0'])['accounts'][0]['keys'][0]['key'] == ALICE_SECRET
	before = counter.count()
	restart_process()
	acc = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert acc['cached'] is True and acc['keys'][0]['key'] == ALICE_SECRET
	assert counter.count() == before, '重启后可信新格式仍零上游'


def test_K07_账密会话旧格式重建一次不反复重登(monkeypatch, tmp_path):
	logins = []
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='ar', username='u', password='p')])
	sessions_file = tmp_path / 'agentrouter_sessions.json'
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', sessions_file)
	# 旧格式：无 login_binding / session_epoch
	sessions_file.write_text(json.dumps({'ar': {'cookies': {'session': 'OLD'}, 'user_id': '9', 'expires': time.time() + 3600}}), encoding='utf-8')
	keys_service._agentrouter_key_sessions.clear()
	bs.load_agentrouter_sessions()
	assert keys_service._agentrouter_key_sessions == {}, '旧会话条目一次性整体失效'

	_login_session_fake(monkeypatch, logins, user_id='42')
	endpoint = keys_service.locations_repo.prepare_agentrouter_account(
		bs.LoginAccountItem(name='ar', username='u', password='p'), None
	)
	asyncio.run(bs._agentrouter_session(endpoint))
	asyncio.run(bs._agentrouter_session(endpoint))
	asyncio.run(bs._agentrouter_session(endpoint))
	assert len(logins) == 1, '旧会话重建一次后不得反复重登'
	# 落盘的就是新格式（含 binding 与 epoch）
	disk = json.loads(sessions_file.read_text(encoding='utf-8'))
	assert disk['version'] == keys_service.AGENTROUTER_SESSION_FORMAT_VERSION
	assert disk['entries']['ar']['login_binding'] and disk['entries']['ar']['session_epoch']
	# 再模拟一次重启：新格式跨进程可命中
	keys_service._agentrouter_key_sessions.clear()
	bs.load_agentrouter_sessions()
	asyncio.run(bs._agentrouter_session(endpoint))
	assert len(logins) == 1, '新格式重启后仍复用同一会话'


# ===== K08 变更（写成功 + refresh 失败 + 重启） =====


def test_K08_删除成功但refresh500_重启后不复活(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	install_site(monkeypatch, accounts)
	state = {'fail_get': False}

	def upstream(site_, method, path, headers, json_body=None):
		uid = headers.get(site_.api_user_key)
		if method == 'GET':
			if state['fail_get']:
				return FakeResponse(status_code=500)
			return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID)]})
		if method == 'POST' and path.split('?')[0] == '/api/token/batch/keys':
			return ok({'keys': {str(KEY_ID): ALICE_SECRET}})
		return ok(None)

	monkeypatch.setattr(bs, 'newapi_request', lambda s, m, p, h, json_body=None: _maybe_await(upstream, s, m, p, h, json_body))
	first = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert first['keys'][0]['key'] == ALICE_SECRET
	assert keys_service.get_value(keys_service.owner_for_ref('site:demo:0'), KEY_ID) == ALICE_SECRET

	state['fail_get'] = True
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': KEY_ID}).json()
	assert body['success'] is True, '上游删除已成功，顶层必须保持 success'
	assert body['account']['success'] is False and 'HTTP 500' in body['account']['error']
	assert ALICE_SECRET not in json.dumps(body), 'refresh 失败时不得回传旧列表'
	restart_process()
	after = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert after['success'] is False, '删除后 refresh 失败，重启仍不得复活旧列表'
	assert ALICE_SECRET not in json.dumps(after)


def test_K08_创建成功但refresh失败_旧列表不命中(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	install_site(monkeypatch, accounts)
	state = {'fail_get': False}

	def upstream(site_, method, path, headers, json_body=None):
		if method == 'GET':
			if state['fail_get']:
				return FakeResponse(status_code=500)
			return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID)]})
		if method == 'POST' and path.split('?')[0] == '/api/token/batch/keys':
			return ok({'keys': {str(KEY_ID): ALICE_SECRET}})
		return ok(None)

	monkeypatch.setattr(bs, 'newapi_request', lambda s, m, p, h, json_body=None: _maybe_await(upstream, s, m, p, h, json_body))
	first = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert first['keys'][0]['key'] == ALICE_SECRET

	state['fail_get'] = True
	body = client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': 'new'}).json()
	assert body['success'] is True and body['account']['success'] is False
	assert ALICE_SECRET not in json.dumps(body), '旧列表不得作为「新建后的列表」返回'
	assert keys_service.get_list(keys_service.owner_for_ref('site:demo:0')) is None, '旧列表缓存已被失效'


# ===== K09 失败隔离 =====


def test_K09_写操作明确失败时A与B有效缓存不变(monkeypatch, client):
	accounts = [account(name='a', uid='101', token='PAT-A'), account(name='b', uid='202', token='PAT-B')]
	install_site(monkeypatch, accounts)
	wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET)}))
	assert list_keys(client, ['site:demo:0'])['accounts'][0]['keys'][0]['key'] == ALICE_SECRET
	assert list_keys(client, ['site:demo:1'])['accounts'][0]['keys'][0]['key'] == BOB_SECRET
	owner_a = keys_service.owner_for_ref('site:demo:0')
	owner_b = keys_service.owner_for_ref('site:demo:1')
	assert keys_service.get_value(owner_a, KEY_ID) == ALICE_SECRET
	assert keys_service.get_value(owner_b, KEY_ID) == BOB_SECRET

	async def _boom(site_, method, path, headers, json_body=None):
		return FakeResponse(status_code=500)

	monkeypatch.setattr(bs, 'newapi_request', _boom)
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': KEY_ID}).json()
	assert body == {'success': False, 'error': 'HTTP 500'}
	assert keys_service.get_value(owner_a, KEY_ID) == ALICE_SECRET, 'A 的有效缓存不变'
	assert keys_service.get_value(owner_b, KEY_ID) == BOB_SECRET, 'B 的有效缓存不变'
	assert keys_service.get_list(owner_a) is not None and keys_service.get_list(owner_b) is not None


def test_K09_删除A的同ID不删B的(monkeypatch, client):
	accounts = [account(name='a', uid='101', token='PAT-A'), account(name='b', uid='202', token='PAT-B')]
	install_site(monkeypatch, accounts)
	wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET)}))
	list_keys(client, ['site:demo:0'])
	list_keys(client, ['site:demo:1'])
	owner_a = keys_service.owner_for_ref('site:demo:0')
	owner_b = keys_service.owner_for_ref('site:demo:1')
	assert keys_service.get_value(owner_b, KEY_ID) == BOB_SECRET

	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': KEY_ID}).json()
	assert body['success'] is True
	# A 的明文先被精确清掉，随后 refresh 按当前上游重新取回（基线行为）；
	# 关键是 B 的明文与列表条目从未被动过。
	assert keys_service.get_value(owner_b, KEY_ID) == BOB_SECRET, 'B 的同 ID 明文绝不能连带清掉'


def test_K09_写盘失败明确报告未完成且本进程拒绝命中(monkeypatch, client, tmp_path):
	install_site(monkeypatch, [account(name='same', uid='101', token='PAT-A')])
	wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	assert list_keys(client, ['site:demo:0'])['accounts'][0]['keys'][0]['key'] == ALICE_SECRET
	owner = keys_service.owner_for_ref('site:demo:0')

	# 把缓存文件路径指到一个不可能写入的目录（父目录不存在）
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'missing-dir' / 'keys_cache.json')
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': KEY_ID}).json()
	assert body['success'] is True
	assert keys_service.INVALIDATION_PERSIST_FAILED_MESSAGE in (body['account'].get('warning') or ''), body['account']
	assert keys_service.keys_cache.persist_failed is True, '必须留诊断并拒绝本进程命中'
	assert keys_service.get_list(owner) is None
	# 本进程内后续读取不得命中缓存
	acc = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert acc.get('cached') is None, '写盘失败后本进程拒绝缓存命中'


# ===== K10 其他边界 =====


def test_K10_改名与重排返回当前定位(monkeypatch, client):
	accounts = [account(name='alice', uid='101', token='PAT-A'), account(name='bob', uid='202', token='PAT-B')]
	install_site(monkeypatch, accounts)
	wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET), 'bob': ('202', BOB_SECRET)}))
	list_keys(client, ['site:demo:0'])
	# 只改名（身份不变）：owner 摘要不含 name，缓存仍应命中，展示名按当前上下文重建
	accounts[0] = account(name='alice-renamed', uid='101', token='PAT-A')
	acc = list_keys(client, ['site:demo:0'])['accounts'][0]
	assert acc['name'] == 'alice-renamed', '展示名必须按当前上下文重建'
	assert acc['cached'] is True, '仅改名不算身份变化'
	assert acc['keys'][0]['key'] == ALICE_SECRET


def test_K10_disabled过滤与列表无关_且load_reset单owner(monkeypatch, client):
	from backend.repositories import sites as sites_repo

	accounts = [account(name='a', uid='101', token='PAT-A')]
	site = install_site(monkeypatch, accounts)
	wire(monkeypatch, TransferCounter({'alice': ('101', ALICE_SECRET)}))
	assert sites_repo.active_accounts(site, load=lambda s: list(accounts))[0].name == 'a'
	disabled = [account(name='a', uid='101', token='PAT-A')]
	disabled[0].disabled = True
	assert sites_repo.active_accounts(site, load=lambda s: disabled) == [], 'disabled 过滤口径不变'

	# load / reset 就地更新同一个容器，不新增第二份模块缓存
	live = keys_service.keys_cache.items
	assert bs._keys_list_cache is live
	bs.load_keys_list_cache()
	assert keys_service.keys_cache.items is live
	keys_service.keys_cache.reset()
	assert keys_service.keys_cache.items is live and bs._keys_list_cache is live


# ===== K11 迟到重列 =====


def test_K11_迟到旧GET不复活已删key(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	install_site(monkeypatch, accounts)
	entered, release = {'go': False}, {'go': False}

	def upstream(site_, method, path, headers, json_body=None):
		if method == 'GET':
			entered['go'] = True
			deadline = time.time() + 5
			while not release['go'] and time.time() < deadline:
				time.sleep(0.01)
			return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID)]})
		if method == 'POST' and path.split('?')[0] == '/api/token/batch/keys':
			return ok({'keys': {str(KEY_ID): ALICE_SECRET}})
		return ok(None)

	async def _req(site_, method, path, headers, json_body=None):
		return await asyncio.get_running_loop().run_in_executor(None, upstream, site_, method, path, headers, json_body)

	monkeypatch.setattr(bs, 'newapi_request', _req)

	async def scenario():
		task = asyncio.create_task(bs.keys_list({'refs': ['site:demo:0']}))
		for _ in range(500):
			if entered['go']:
				break
			await asyncio.sleep(0.01)
		assert entered['go']
		# 删除确认成功（上游 DELETE 直接成功），随后 refresh 500
		state = {'deleted': True}

		def late(site_, method, path, headers, json_body=None):
			if method == 'DELETE':
				return ok(None)
			return FakeResponse(status_code=500)

		monkeypatch.setattr(bs, 'newapi_request', lambda s, m, p, h, json_body=None: _maybe_await(late, s, m, p, h, json_body))
		deleted = await bs.keys_delete({'ref': 'site:demo:0', 'id': KEY_ID})
		assert deleted['success'] is True and deleted['account']['success'] is False
		release['go'] = True
		old = await asyncio.wait_for(task, 5)
		return deleted, old, state

	deleted, old, _ = asyncio.run(scenario())
	assert old['accounts'][0]['success'] is False, '迟到的旧响应不得作为成功结果输出'
	assert ALICE_SECRET not in json.dumps(old)
	assert keys_service._key_value_cache == {}, '迟到的补全不得写回明文'
	assert keys_service.keys_cache.items == {}, '迟到的列表不得写回'
	if bs.KEYS_CACHE_FILE.exists():
		assert ALICE_SECRET not in bs.KEYS_CACHE_FILE.read_text(encoding='utf-8')


# ===== K12 写成功后变化 =====


def test_K12_create成功后账号变化_顶层成功嵌套失败且不新增写请求(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	install_site(monkeypatch, accounts)
	writes = []
	state = {'change': False}

	def upstream(site_, method, path, headers, json_body=None):
		if method == 'POST' and path.split('?')[0] == '/api/token/':
			writes.append(json_body)
			state['change'] = True
			return ok(None)
		if method == 'GET':
			if state['change']:
				# 账号已变（保存成功后 identity 不同）
				accounts[:] = [account(name='same', uid='202', token='PAT-B')]
				keys_service.bump_config_revision(f'newapi:{SITE_ID}')
				keys_service.invalidate_scope(f'newapi:{SITE_ID}')
			return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID)]})
		return ok({'keys': {str(KEY_ID): BOB_SECRET}})

	monkeypatch.setattr(bs, 'newapi_request', lambda s, m, p, h, json_body=None: _maybe_await(upstream, s, m, p, h, json_body))
	body = client.post('/api/keys/create', json={'ref': 'site:demo:0', 'name': 'n'}).json()
	assert body['success'] is True, '已完成的写操作不得改报顶层失败（否则诱导重复提交）'
	assert body['account']['success'] is False
	assert body['account']['error'] == keys_service.IDENTITY_CHANGED_MESSAGE
	assert 'keys' not in body['account'], '失败形状不得带旧 keys'
	assert len(writes) == 1, '不得自动重放写操作'


def test_K12_delete成功后重列失败_顶层成功且无旧keys(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	install_site(monkeypatch, accounts)
	writes = []

	def upstream(site_, method, path, headers, json_body=None):
		if method == 'DELETE':
			writes.append(path)
			return ok(None)
		return FakeResponse(status_code=500)

	monkeypatch.setattr(bs, 'newapi_request', lambda s, m, p, h, json_body=None: _maybe_await(upstream, s, m, p, h, json_body))
	body = client.post('/api/keys/delete', json={'ref': 'site:demo:0', 'id': KEY_ID}).json()
	assert body['success'] is True
	assert body['account']['success'] is False and 'keys' not in body['account']
	assert len(writes) == 1, '写操作只发一次，不自动重放'


def test_K12_keys_list过期结果按原单账号错误形状返回(monkeypatch, client):
	accounts = [account(name='same', uid='101', token='PAT-A')]
	install_site(monkeypatch, accounts)

	def upstream(site_, method, path, headers, json_body=None):
		accounts[:] = [account(name='same', uid='202', token='PAT-B')]
		keys_service.bump_config_revision(f'newapi:{SITE_ID}')
		keys_service.invalidate_scope(f'newapi:{SITE_ID}')
		return ok({'page': 1, 'total': 1, 'items': [token_row(id=KEY_ID)]})

	monkeypatch.setattr(bs, 'newapi_request', lambda s, m, p, h, json_body=None: _maybe_await(upstream, s, m, p, h, json_body))
	body = list_keys(client, ['site:demo:0'])
	assert body['success'] is True, '外层仍是批量成功形状'
	acc = body['accounts'][0]
	assert acc['success'] is False and acc['error'] == keys_service.IDENTITY_CHANGED_MESSAGE
	assert set(acc) == {'ref', 'name', 'provider', 'success', 'error'}, acc


# ===== 归属快照本身的规则 =====


def test_归属快照_不使用Python_hash且credential_tag用SHA256():
	owner_a = keys_service.CacheOwner(1, 'newapi', 'demo', 'https://d.invalid', 'pat', '1', 'new-api-user', 'x')
	owner_b = keys_service.CacheOwner(1, 'newapi', 'demo', 'https://d.invalid', 'pat', '1', 'new-api-user', 'x')
	assert owner_a.digest() == owner_b.digest() and len(owner_a.digest()) == 64
	assert keys_service._credential_tag('pat', 'T') == keys_service._credential_tag('pat', 'T')
	assert keys_service._credential_tag('pat', 'T') != keys_service._credential_tag('cookie', [['session', 'T']])
	# 键序固定 + 字段固定（固定 JSON 序列化）
	assert list(owner_a.as_json()) == list(keys_service._OWNER_FIELD_ORDER)
	assert keys_service.CacheOwner.from_json({**owner_a.as_json(), 'schema_version': 99}) is None, '未知版本不还原'


def test_账密owner只引用已校验的session_epoch():
	class _Located:
		kind = 'login'
		account = bs.LoginAccountItem(name='ar', username='u', password='secret-pass')
		site = None

	assert keys_service._build_owner_for_located(_Located(), session_epoch=None, principal='9') is None, '无 epoch 不造 owner'
	owner = keys_service._build_owner_for_located(_Located(), session_epoch='epoch-1', principal='9')
	assert owner is not None and owner.session_epoch == 'epoch-1' and owner.principal == '9'
	assert 'secret-pass' not in json.dumps(owner.as_json()), '密码匹配标记不得复制进 owner'
	assert owner.auth_kind == 'password'


def test_登录绑定值不trim不折叠大小写():
	a = keys_service.agentrouter_login_binding('https://ar.invalid', '/api/user/login', 'User', 'Pass')
	b = keys_service.agentrouter_login_binding('https://ar.invalid', '/api/user/login', 'user', 'pass')
	c = keys_service.agentrouter_login_binding('https://ar.invalid', '/api/user/login', ' User ', 'Pass')
	assert a != b and a != c, 'username/password 不擅自 trim / 转大小写'
	assert len(a) == 64
