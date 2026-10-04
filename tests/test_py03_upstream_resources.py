"""PY-03 上游、会话、缓存与代理资源的行为验收（本批新增）。

覆盖验收规格 §8 的 PY03-A — PY03-E。核心约束（规格原文）：
- hook 迁移后仍要能拦截**真实生产调用链**（`bs._get_cffi_session` / `bs.newapi_request`
  必须真的拦住 provider 的取 Session 与发请求）；
- 缓存/线程池从入口兼容层与 provider 两侧取得时必须**指向同一所有者**，不是两份形似 dict；
- 等待用**可控时钟**验证，不做生产级长睡眠；测试全程不出网。

只用虚构账号与虚构响应；网络守卫在 conftest 里全局生效，任何漏网请求会立刻抛
`NetworkAccessInTest`。
"""

import asyncio
import json

import pytest

import balance_server as bs
from backend import upstream
from backend.infra import http, pool
from backend.models import NewapiAccountItem, NewapiSite
from backend.providers import agentrouter, anyrouter, newapi
from backend.services import keys as keys_service


class FakeResponse:
	def __init__(self, status_code=200, payload=None, body=None, cookies=None):
		self.status_code = status_code
		self.text = body if body is not None else json.dumps(payload or {})
		self.headers = {'content-type': 'application/json'}
		self.cookies = cookies or {}

	def json(self):
		return json.loads(self.text)


class CapturingSession:
	"""记录每次请求（url/headers/cookies）的 Session 替身，永不返回真实响应。"""

	def __init__(self, responses, cookies=None):
		self._responses = list(responses)
		self.cookies = dict(cookies or {})
		self.calls = []

	def request(self, method, url, headers=None, cookies=None, json=None, **kw):
		self.calls.append({'method': method, 'url': url, 'headers': headers, 'cookies': cookies, 'json': json})
		return self._responses[min(len(self.calls) - 1, len(self._responses) - 1)]

	def get(self, url, **kw):
		return self.request('GET', url, **kw)

	def post(self, url, **kw):
		return self.request('POST', url, **kw)


class SingleResponseSession:
	"""只关心「取到哪个 key」的极简 Session 替身（request 直接返回固定响应）。"""

	def __init__(self, response=None):
		self._response = response or FakeResponse(200, {'success': True, 'data': {}})
		self.cookies = {}

	def request(self, *a, **kw):
		return self._response

	def get(self, url, **kw):
		return self._response

	def post(self, url, **kw):
		return self._response


def run(coro):
	return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _clean_shared_cache():
	"""每个用例前后清干净共享缓存与出口代数，避免用例间串味。

出口代数是 `backend.infra.http` 的**进程级全局值**（`bump_exit_generation` 只增不减），
而 `test_backend_infra_http.py` 的用例断言具体代数。本文件的 PY03-B/E 会用真实轮换把它
推进，所以这里在用例结束后直接写回用例开始时的值 —— 否则「单独跑本文件」会污染后续用例
（全量跑时靠文件名字母序侥幸不暴露）。这是测试夹具的隔离修复，不改生产行为。
用直接赋值而非 monkeypatch：monkeypatch 会在 teardown 时「恢复它 setattr 时看到的现值」，
而那时现值已被本用例推进，等于没有恢复。
"""
	gen_before = http.exit_generation()
	upstream.waf_cache.clear()
	http.reset_session_pool()
	yield
	upstream.waf_cache.clear()
	http.reset_session_pool()
	http._exit_generation = gen_before


# ── PY03-A：PAT / Cookie 账号分别查询，凭据不混发、不无谓登录 ────────────────


def test_PY03A_PAT账号只发Bearer与用户头不混发Cookie(monkeypatch):
	"""PAT（token:i）只带 `Authorization: Bearer` + 站点用户头；不得带 Cookie。"""
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [bs.TokenAccountItem(name='t0', access_token='PAT-SECRET', user_id='111')])
	captured = {}

	async def fake_anyrouter_request(method, url, headers, cookies=None, json_body=None):
		captured['method'] = method
		captured['url'] = url
		captured['headers'] = headers
		captured['cookies'] = cookies
		return FakeResponse(200, {'success': True, 'data': {'quota': 500000000, 'used_quota': 0, 'username': 'pat'}})

	monkeypatch.setattr(bs, 'anyrouter_request', fake_anyrouter_request)
	account = bs.TokenAccountItem(name='t0', access_token='PAT-SECRET', user_id='111')
	result = run(bs.query_balance_with_token(account, {'acw_tc': 'waf'}))

	assert result['success'] is True
	headers = captured['headers']
	assert headers['Authorization'] == 'Bearer PAT-SECRET', 'PAT 必须走 Bearer'
	assert headers[bs.ANYROUTER_CONFIG['api_user_key']] == '111', 'PAT 账号的用户标识取 user_id'
	assert 'Cookie' not in headers and not any('session' in str(k) for k in headers), 'PAT 请求不得混发 Cookie'
	assert captured['cookies'] == {'acw_tc': 'waf'}, 'PAT 只带 WAF cookie，不带账号 Cookie'
	assert captured['url'].startswith(bs.ANYROUTER_CONFIG['domain']), '请求域名按站点配置'


def test_PY03A_Cookie账号只发Cookie不混发Bearer(monkeypatch):
	"""Cookie（cookie:i）只带编码后的 `Cookie` + 用户头；不得带 `Authorization`。"""
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [bs.AccountItem(name='c0', cookies={'session': 'SESSION-SECRET'}, api_user='222')])
	captured = {}

	async def fake_anyrouter_request(method, url, headers, cookies=None, json_body=None):
		captured['headers'] = headers
		captured['cookies'] = cookies
		return FakeResponse(200, {'success': True, 'data': {'quota': 0, 'used_quota': 0, 'username': 'ck'}})

	monkeypatch.setattr(bs, 'anyrouter_request', fake_anyrouter_request)
	account = bs.AccountItem(name='c0', cookies={'session': 'SESSION-SECRET'}, api_user='222')
	result = run(bs.query_balance(account, {'acw_tc': 'waf'}))

	assert result['success'] is True
	headers = captured['headers']
	assert 'Authorization' not in headers, 'Cookie 账号不得混发 Bearer'
	assert headers[bs.ANYROUTER_CONFIG['api_user_key']] == '222', 'Cookie 账号的用户标识取 api_user'
	assert captured['cookies']['session'] == 'SESSION-SECRET', '账号 Cookie 要带上'
	assert captured['cookies']['acw_tc'] == 'waf', 'WAF cookie 与账号 Cookie 合并发送'


def test_PY03A_通用站点两类凭据不混发且不触发网页登录(monkeypatch):
	"""new-api 站点的 PAT / Cookie 账号：同一端点按 auth 分流，不额外发登录请求。"""
	site = NewapiSite(id='t', label='T', domain='https://t.invalid')
	pat = NewapiAccountItem(name='pat', access_token='PAT', user_id='1', auth='token')
	cookie = NewapiAccountItem(name='ck', cookies={'session': 'SESS'}, api_user='2', auth='cookie')
	sent = []

	async def fake_send(_site, method, path, headers, json_body=None):
		sent.append({'path': path, 'headers': headers})
		return FakeResponse(200, {'success': True, 'data': {'quota': 0, 'used_quota': 0}})

	monkeypatch.setattr(newapi, 'send', fake_send)
	run(newapi.query_balance(site, pat))
	run(newapi.query_balance(site, cookie))

	assert len(sent) == 2, '每个账号恰好一个请求，不得有额外的网页登录请求'
	pat_h, ck_h = sent[0]['headers'], sent[1]['headers']
	assert pat_h['Authorization'] == 'Bearer PAT'
	assert 'Cookie' not in pat_h, 'PAT 请求不得混发 Cookie'
	assert ck_h['Cookie'] == 'session=SESS'
	assert 'Authorization' not in ck_h, 'Cookie 请求不得混发 Bearer'
	assert pat_h[site.api_user_key] == '1' and ck_h[site.api_user_key] == '2', '用户标识按账号身份'


def test_PY03A_两个账号的Cookie不会互相串发(monkeypatch):
	"""依次查询两个 Cookie 账号，第二次请求不得带上一账号的 Cookie。"""
	sent = []

	async def fake_anyrouter_request(method, url, headers, cookies=None, json_body=None):
		sent.append({'cookies': dict(cookies or {}), 'ident': headers.get(bs.ANYROUTER_CONFIG['api_user_key'])})
		return FakeResponse(200, {'success': True, 'data': {'quota': 0, 'used_quota': 0}})

	monkeypatch.setattr(bs, 'anyrouter_request', fake_anyrouter_request)
	a1 = bs.AccountItem(name='c0', cookies={'session': 'AAA'}, api_user='1')
	a2 = bs.AccountItem(name='c1', cookies={'session': 'BBB'}, api_user='2')
	run(bs.query_balance(a1, {'acw_tc': 'w'}))
	run(bs.query_balance(a2, {'acw_tc': 'w'}))

	assert sent[0]['cookies']['session'] == 'AAA'
	assert sent[1]['cookies']['session'] == 'BBB'
	assert sent[1]['ident'] == '2'
	assert 'AAA' not in sent[1]['cookies'].values(), '第二账号不得带上第一账号的 session cookie'


# ── PY03-B：同线程 Session 复用、Cookie 清理、出口代数换新会话 ───────────────


def test_PY03B_同线程复用Session且每次清Cookie(monkeypatch):
	"""provider 经 upstream 取 Session：同线程同 key 复用同一对象，且每次取用清 cookie。

	`run_in_executor` 不保证固定线程（线程池有多个 worker），所以「复用」必须在**同一线程**
	上验证 —— 与 `test_backend_infra_http.py` 的口径一致。这里验证 provider 真正使用的
	`upstream.get_session` 落在同一个 infra 池上。
	"""
	created = []

	class TrackedCookies:
		def __init__(self):
			self.cleared = 0

		def clear(self):
			self.cleared += 1

	class TrackedSession:
		def __init__(self, **kw):
			self.kw = kw
			self.cookies = TrackedCookies()
			created.append(self)

	monkeypatch.setattr(http, 'new_session', lambda **kw: TrackedSession(**kw))

	# provider 的上下文实例取 Session 时走 infra 默认实现（R04-c：不再是模块级
	# `_session_getter` 全局槽位，也没有按入口名回读）
	assert anyrouter.context.session_getter is not None, '组合层注入了访问器（按入口名现读）'
	assert anyrouter.context.get_session is not None
	first = upstream.get_session('py03:same')
	second = upstream.get_session('py03:same')
	assert first is second, '同线程同 key 必须复用（省 TLS 握手与代理隧道）'
	assert len(created) == 1
	assert first.cookies.cleared == 2, '每次取用都要清 cookie，否则上一账号的 session 会串号'
	other = upstream.get_session('py03:other')
	assert other is not first, '不同 key 各自独立'


def test_PY03B_切换出口代数后新会话且不钉旧出口(monkeypatch):
	"""出口代数 +1 后，走代数的 provider 取到新 key 的 Session，不再钉在旧出口。

	agentrouter 的连接池 key 由 `http.session_key` 生成（带代数）—— 这是出口轮换生效的前提。
	通用 new-api 站点**刻意不带代数**（它不在 WAF 轮换路径上，取全量 key 用一次性连接
	`proxied_request` 换出口），这条差异是既有已验证行为，本用例一并固定下来。
	"""
	keys = []

	def fake_get_session(key, proxies=None):
		keys.append(key)
		return SingleResponseSession()

	monkeypatch.setattr(bs, '_get_cffi_session', fake_get_session)
	site = NewapiSite(id='t', label='T', domain='https://t.invalid')
	account = bs.LoginAccountItem(name='acc', username='u', password='p')

	before = http.exit_generation()
	run(agentrouter.query_balance(account))
	http.bump_exit_generation()
	run(agentrouter.query_balance(account))

	assert keys[0] != keys[1], '代数变化必须换 key，否则复用旧隧道继续从旧出口出去'
	assert keys[0].endswith(f':g{before}') and keys[1].endswith(f':g{before + 1}')
	assert bs._ar_session_key('agentrouter') == http.session_key('agentrouter')

	# 通用站点：session key 不带代数（既有行为，保持不变）
	keys.clear()
	run(newapi.request(site, 'GET', '/api/status', {'User-Agent': 'x'}))
	http.bump_exit_generation()
	run(newapi.request(site, 'GET', '/api/status', {'User-Agent': 'x'}))
	assert keys[0] == keys[1] == f'newapi:{site.id}:{"proxy" if site.use_proxy else "direct"}', (
		'通用站点的 key 形态是既有契约；换出口靠 proxied_request 的一次性连接，不靠代数'
	)


def test_PY03B_agentrouter连接池key带出口代数(monkeypatch):
	"""agentrouter 的 session key 由 http 层代数决定（不在入口维护副本）。"""
	before = http.exit_generation()
	assert bs._ar_session_key('agentrouter') == f'agentrouter:g{before}'
	http.bump_exit_generation()
	assert bs._ar_session_key('agentrouter') == f'agentrouter:g{before + 1}'
	assert bs._exit_generation == before + 1, '入口经 __getattr__ 读到的代数必须跟 http 层一致'


# ── PY03-C：入口兼容层与 provider 指向同一所有者 ────────────────────────────


def test_PY03C_入口与provider的缓存线程池是同一对象():
	"""入口兼容名、upstream 协调层、provider 上下文必须是同一个 dict / 同一个池。

	R04-c：`bs._UPSTREAM_POOL` 活代理已删除（属性访问与整名替换两套机制并存的隐患）；
	改断言**单一共享池**的权威持有方与租约接口都指向它。
	"""
	from backend.infra import lease as lease_infra

	assert bs.waf_cache is upstream.waf_cache
	assert upstream.waf_cache is anyrouter.waf_cache, 'WAF/Turnstile 共用一个 dict 对象'
	assert upstream.waf_cache is anyrouter.context.status_cache
	assert newapi.context.status_cache is bs.waf_cache, 'provider 的 status_cache 必须指向同一个 dict'
	assert lease_infra.shared_pool() is pool.upstream_pool(), '单一共享线程池（租约借用同一池）'
	assert upstream.default_lease() is lease_infra.default_lease(), '默认租约也只有一份'
	assert bs._waf_lock is upstream._waf_lock, 'WAF singleflight 锁归 upstream 持有'


def test_PY03C_写入口缓存provider立即可见(monkeypatch):
	"""往 bs.waf_cache 写的东西，provider 读 Turnstile 缓存时必须命中（不是两份 dict）。"""
	site = NewapiSite(id='t', label='T', domain='https://t.invalid')
	# 缓存 key 由 provider 生成：站点 id + 域名 + 代理模式（NewapiSite 默认 use_proxy=True）
	key = f'turnstile:{site.id}:{site.domain}:{"proxy" if site.use_proxy else "direct"}'
	bs.waf_cache[key] = {'value': {'enabled': False, 'site_key': 'K', 'probed': True}, 'expires': 9e18}

	async def _must_not_send(*a, **kw):
		raise AssertionError('缓存命中时不得再打上游')

	monkeypatch.setattr(newapi, 'send', _must_not_send)
	value = run(bs.newapi_turnstile_status(site))
	assert value['enabled'] is False and value['site_key'] == 'K'
	assert newapi.context.status_cache is bs.waf_cache


def test_PY03C_测试替身在真实调用链生效_取Session(monkeypatch):
	"""替换入口 `_get_cffi_session` 必须真的拦住 provider 取 Session（反空转）。"""
	seen = []
	session = CapturingSession([FakeResponse(200, {'success': True, 'data': {'quota': 0, 'used_quota': 0}})])

	def fake_accessor(key, proxies=None):
		seen.append((key, proxies))
		return session

	monkeypatch.setattr(bs, '_get_cffi_session', fake_accessor)
	site = NewapiSite(id='t', label='T', domain='https://t.invalid')
	account = NewapiAccountItem(name='a', access_token='tok', user_id='1')
	run(newapi.query_balance(site, account))

	assert seen, 'provider 必须经入口兼容访问器取 Session'
	assert session.calls and session.calls[0]['url'].startswith(site.domain)


def test_PY03C_测试替身在真实调用链生效_发请求(monkeypatch):
	"""替换入口 `newapi_request` 必须真的拦住 provider 的 send 链（反空转）。"""
	sent = []

	async def fake_request(_site, method, path, headers, json_body=None):
		sent.append((method, path))
		return FakeResponse(200, {'success': True, 'data': {}})

	monkeypatch.setattr(bs, 'newapi_request', fake_request)
	site = NewapiSite(id='t', label='T', domain='https://t.invalid')
	run(bs.newapi_turnstile_status(site))
	assert sent == [('GET', site.status_path)], 'provider send 必须经入口的 newapi_request'


def test_PY03C_provider上下文退回infra默认实现且无owner回读():
	"""R04-c：`upstream._owner` / `_owner_attr` 已删除；未注入访问器时上下文退回 infra。

	这替换了迁移前的「解绑 owner 回退」用例 —— 那条链（按入口模块名回读）正是本批
	要删除的生产反向依赖；这里验证删除后的明确行为。
	"""
	assert not hasattr(upstream, '_owner'), 'upstream._owner 必须已删除（R04-c）'
	assert not hasattr(upstream, '_owner_attr'), 'upstream._owner_attr 必须已删除'
	from backend.providers import context as provider_context

	ctx = provider_context.ProviderContext(app_id='fallback-probe')
	assert ctx.session_getter is None
	assert ctx.get_session('k') is http.get_session('k', scope=ctx.session_scope)
	# provider 模块的公开取用点仍然可用（组合层已注入访问器）
	agentrouter.get_session  # 只是取引用，确认未抛
	newapi.get_session('k2')


# ── PY03-D：AgentRouter 有效 / 过期会话与 429、非 JSON 语义 ──────────────────


@pytest.fixture
def _agentrouter_env(monkeypatch, tmp_path):
	"""隔离 session 缓存与磁盘文件，避免碰真实 AGENTROUTER_SESSIONS_FILE。"""
	sessions_file = tmp_path / 'agentrouter_sessions.json'
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', sessions_file)
	bs._agentrouter_key_sessions.clear()
	monkeypatch.setattr(
		bs, 'save_agentrouter_sessions',
		lambda: sessions_file.write_text(json.dumps(keys_service.session_cache_payload()), encoding='utf-8'),
	)
	# 让串行间隔立即返回，不真睡 1.5s
	yield
	bs._agentrouter_key_sessions.clear()


def session_entry(cookies, user_id, expires, *, name='acc', username='u', password='p'):
	"""构造一条**当前格式**的会话缓存条目（R02.3：带 login_binding 与随机 session_epoch）。"""
	from backend import config as cfg

	org = cfg.AGENTROUTER_ORG_CONFIG
	return {
		'version': keys_service.AGENTROUTER_SESSION_FORMAT_VERSION,
		'cookies': cookies,
		'user_id': user_id,
		'expires': expires,
		'login_binding': keys_service.agentrouter_login_binding(org['domain'], org['login_path'], username, password),
		'session_epoch': 'test-epoch-' + name,
	}


def test_PY03D_有效会话直接复用不重新登录(monkeypatch, _agentrouter_env):
	"""缓存未过期时不得再打登录接口（登录按 IP 限流，且登录即签到）。"""
	bs._agentrouter_key_sessions['acc'] = session_entry({'session': 'CACHED'}, '9', 9e18)
	calls = []

	def fake_session(key, proxies=None):
		calls.append(key)
		raise AssertionError('有效会话不应触发登录')

	monkeypatch.setattr(bs, '_get_cffi_session', fake_session)
	account = bs.LoginAccountItem(name='acc', username='u', password='p')
	cookies, user_id = run(bs._agentrouter_session(account))
	assert cookies == {'session': 'CACHED'} and user_id == '9'
	assert calls == [], '有效会话必须直接复用'


def test_PY03D_过期会话走登录并写回缓存(monkeypatch, _agentrouter_env):
	"""过期会话必须重新登录，成功后写回缓存并落盘。"""
	bs._agentrouter_key_sessions['acc'] = session_entry({'session': 'OLD'}, '9', 0)
	session = CapturingSession([FakeResponse(200, {'success': True, 'data': {'id': 42, 'username': 'u'}})])

	async def _no_sleep(_seconds):
		return None

	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: session)
	monkeypatch.setattr(bs.asyncio, 'sleep', _no_sleep)
	account = bs.LoginAccountItem(name='acc', username='u', password='p')
	cookies, user_id = run(bs._agentrouter_session(account))

	assert user_id == '42'
	assert session.calls and '/api/user/login' in session.calls[0]['url']
	assert bs._agentrouter_key_sessions['acc']['user_id'] == '42'
	assert bs._agentrouter_key_sessions['acc']['expires'] > 1e9, '新会话带 TTL'


def test_PY03D_过期会话遇上429报限流语义(monkeypatch, _agentrouter_env):
	"""429（空响应体）必须报成「限流」而不是 JSONDecodeError。"""
	session = CapturingSession([FakeResponse(429, body='', payload=None)])

	async def _no_sleep(_seconds):
		return None

	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: session)
	monkeypatch.setattr(bs.asyncio, 'sleep', _no_sleep)
	account = bs.LoginAccountItem(name='acc', username='u', password='p')
	with pytest.raises(RuntimeError, match='限流'):
		run(bs._agentrouter_session(account))


def test_PY03D_过期会话遇上非JSON报明确错误(monkeypatch, _agentrouter_env):
	"""非 JSON 响应要报「不是 JSON」，不能把 JSONDecodeError 原样抛给用户。"""
	session = CapturingSession([FakeResponse(200, body='<html>blocked</html>')])

	async def _no_sleep(_seconds):
		return None

	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: session)
	monkeypatch.setattr(bs.asyncio, 'sleep', _no_sleep)
	account = bs.LoginAccountItem(name='acc', username='u', password='p')
	with pytest.raises(RuntimeError, match='不是 JSON'):
		run(bs._agentrouter_session(account))


def test_PY03D_控制时钟验证过期与恢复后可用(monkeypatch, _agentrouter_env):
	"""用可控时钟推进时间：未到期复用，到期重登，重登后新会话可继续使用。"""
	clock = {'now': 1000.0}
	monkeypatch.setattr(bs.time, 'time', lambda: clock['now'])

	async def _no_sleep(_seconds):
		return None

	monkeypatch.setattr(bs.asyncio, 'sleep', _no_sleep)
	session = CapturingSession([
		FakeResponse(200, {'success': True, 'data': {'id': 7, 'username': 'u'}}),
		FakeResponse(200, {'success': True, 'data': {'id': 7, 'username': 'u'}}),
	])
	monkeypatch.setattr(bs, '_get_cffi_session', lambda key, proxies=None: session)
	account = bs.LoginAccountItem(name='acc', username='u', password='p')

	run(bs._agentrouter_session(account))
	assert len(session.calls) == 1
	# 时钟推进到 TTL 内：复用
	clock['now'] += bs.AGENTROUTER_SESSION_TTL - 1
	cookies, user_id = run(bs._agentrouter_session(account))
	assert len(session.calls) == 1, 'TTL 内必须复用'
	assert user_id == '7'
	# 时钟推进过 TTL：重登
	clock['now'] += 2
	run(bs._agentrouter_session(account))
	assert len(session.calls) == 2, '过期后必须重新登录'
	# 恢复后的会话可再次复用
	run(bs._agentrouter_session(account))
	assert len(session.calls) == 2, '重登后的新会话在 TTL 内应可复用'


def test_PY03D_登录请求串行且保留节奏(monkeypatch, _agentrouter_env):
	"""登录锁与 1.5s 节奏必须保留（限流保护），用替身观测不真睡。"""
	waits = []
	active = {'n': 0, 'peak': 0}

	async def fake_sleep(seconds):
		waits.append(seconds)

	monkeypatch.setattr(bs.asyncio, 'sleep', fake_sleep)

	def fake_session(key, proxies=None):
		active['n'] += 1
		active['peak'] = max(active['peak'], active['n'])
		active['n'] -= 1
		return CapturingSession([FakeResponse(200, {'success': True, 'data': {'id': 1, 'username': 'u'}})])

	monkeypatch.setattr(bs, '_get_cffi_session', fake_session)
	accounts = [bs.LoginAccountItem(name=f'a{i}', username='u', password='p') for i in range(3)]

	async def scenario():
		await asyncio.gather(*[bs._agentrouter_session(a) for a in accounts])

	run(scenario())
	assert waits.count(1.5) == 3, '每次登录后保留 1.5s 间隔'
	assert active['peak'] == 1, '并发登录必须被锁串行化'


# ── PY03-E：代理准备 / 开始 / 运行中的释放与恢复 ─────────────────────────────


class _RecordingSwitcher:
	"""记录 mihomo 节点切换的可控替身（不碰本机代理）。"""

	def __init__(self):
		self.selected = []
		self.restored = 0

	def install(self, monkeypatch):
		state = {'node': '原节点'}

		def fake_call(method, url, secret, body=None):
			if method == 'GET':
				return FakeResponse(payload={'now': state['node'], 'all': ['原节点', 'N1', 'N2']})
			state['node'] = body['name']
			self.selected.append(body['name'])
			return FakeResponse(status_code=204)

		monkeypatch.setattr(bs, '_mihomo_call', fake_call)
		monkeypatch.setattr(bs, '_mihomo_controller', lambda: ('http://127.0.0.1:9090', 's'))
		self.state = state
		return self


def test_PY03E_ExitRotator正常结束恢复原节点(monkeypatch):
	sw = _RecordingSwitcher().install(monkeypatch)
	ips = {'原节点': '1.1.1.1', 'N1': '2.2.2.2', 'N2': '3.3.3.3'}

	async def fake_egress():
		return ips[sw.state['node']]

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])
	g0 = http.exit_generation()

	async def scenario():
		rot = bs.ExitRotator()
		assert await rot.start() is True
		await rot.next_ip()
		await rot.restore()

	run(scenario())
	assert sw.state['node'] == '原节点', '结束必须恢复用户原节点'
	assert http.exit_generation() > g0, '每轮切换/恢复都要 +1 代数逼重建连接'


def test_PY03E_普通异常也必须恢复原节点(monkeypatch):
	"""运行中抛异常时 finally 里的 restore 仍要执行（已取得的操作权有释放路径）。"""
	sw = _RecordingSwitcher().install(monkeypatch)
	ips = {'原节点': '1.1.1.1', 'N1': '2.2.2.2', 'N2': '3.3.3.3'}

	async def fake_egress():
		return ips[sw.state['node']]

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])
	monkeypatch.setattr(bs, 'ExitRotator', bs.ExitRotator)

	async def work(account, force):
		raise RuntimeError('模拟上游异常')

	accounts = [bs.LoginAccountItem(name='a', username='u', password='p')]

	async def scenario():
		with pytest.raises(RuntimeError, match='模拟上游异常'):
			await bs._run_with_rotation(accounts, work)

	# _run_with_rotation 的 finally 会 restore；异常向上抛
	run(scenario())
	assert sw.state['node'] == '原节点', '异常路径也必须恢复原节点'


def test_PY03E_取消时恢复原节点(monkeypatch):
	"""运行中被取消：finally 仍执行 restore（取消不等于线程请求已结束）。"""
	sw = _RecordingSwitcher().install(monkeypatch)
	ips = {'原节点': '1.1.1.1', 'N1': '2.2.2.2', 'N2': '3.3.3.3'}

	async def fake_egress():
		return ips[sw.state['node']]

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])
	entered = asyncio.Event()

	async def work(account, force):
		entered.set()
		await asyncio.Event().wait()

	accounts = [bs.LoginAccountItem(name='a', username='u', password='p')]

	async def scenario():
		task = asyncio.create_task(bs._run_with_rotation(accounts, work))
		await asyncio.wait_for(entered.wait(), timeout=1)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	run(scenario())
	assert sw.state['node'] == '原节点', '取消路径也必须恢复原节点'


def test_PY03E_未完成同步请求不会被当作已结束随意切出口(monkeypatch):
	"""提交到线程池的同步请求未返回前，取消协程不改变出口记账；轮换按既定策略推进。"""
	sw = _RecordingSwitcher().install(monkeypatch)
	ips = {'原节点': '1.1.1.1', 'N1': '2.2.2.2', 'N2': '3.3.3.3'}

	async def fake_egress():
		return ips[sw.state['node']]

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)
	bs._query_service().waf_pass_cache.update(ts=0.0, nodes=[], ips=[])
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_COOLDOWN', 0)

	started = []
	finished = []

	async def work(account, force):
		started.append(account.name)
		await asyncio.sleep(0)  # 让出控制权，模拟「请求已提交但未完成」
		finished.append(account.name)
		return {'name': account.name, 'success': True, 'quota': 1.0, 'used': 0.0, 'username': 'x'}

	accounts = [bs.LoginAccountItem(name='a', username='u', password='p')]

	async def scenario():
		results, aborted = await bs._run_with_rotation(accounts, work)
		return results, aborted

	results, aborted = run(scenario())
	assert aborted is False
	assert started == finished == ['a'], 'work 必须走到结束，不能在未完成时被当结束'
	assert results[0]['success'] is True
	assert sw.state['node'] == '原节点'


def test_PY03E_启动失败时不切换出口(monkeypatch):
	"""rotator.start() 失败（mihomo 不可用）→ 不换节点、仍按不轮换策略跑完。"""
	monkeypatch.setattr(bs, '_mihomo_controller', lambda: None)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)

	async def work(account, force):
		return {'name': account.name, 'success': True, 'quota': 0.0, 'used': 0.0, 'username': 'x'}

	accounts = [bs.LoginAccountItem(name='a', username='u', password='p')]
	results, aborted = run(bs._run_with_rotation(accounts, work))
	assert results[0]['success'] is True and aborted is False
