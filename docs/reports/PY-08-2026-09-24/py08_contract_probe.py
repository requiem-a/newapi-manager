"""PY08-A 独立探针：HTTP 业务响应契约对比（重构前 HEAD vs 最终修订）。

用法：

	python py08_contract_probe.py <repo_root> <data_dir> <out.json>

对每个源码副本执行**同一份**请求清单（虚构数据、同一组上游替身、同一固定时钟），
把「状态码 + 业务响应体」规范化后写入 <out.json>；再由外部 diff 两份 JSON：

- 路由集合（method, path, handler）逐条一致；
- 每条请求的状态码与业务字段逐字段一致；
- 只豁免**显式列出**的动态键（随机 token、时间戳），账号身份、日期、额度、
  排序、过滤与错误字段一律参与比较。

不联网：上游函数全部换成替身；同时安装网络守卫（回环放行）兜底，
漏配的替身会立刻抛 BaseException。
"""

import asyncio
import json
import os
import socket
import sys
import types
from datetime import datetime as real_datetime
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]).resolve()
DATA_DIR = Path(sys.argv[2]).resolve()
OUT_PATH = Path(sys.argv[3]).resolve()
FICTIONAL_USER = 'py08-fake-user'
FICTIONAL_PASSWORD = 'py08-fake-pass'
FIXED_NOW = real_datetime(2026, 9, 24, 12, 0, 0)

# ── 规范化豁免：只豁免与业务无关的随机值/时间戳（每个键名都显式列出）──
DYNAMIC_KEYS = {
	'token',
	'uptime',
	'elapsed',
	'duration',
	'started_at',
	'last_run',
	'next_at',
	'next_run',
	'updated_at',
	'checked_at_norm',
	'timestamp',
	'ts',
	'exit_ip',
	'last_check',
	# 「观测时刻」类字段：health/summary 里记录本次读取的墙上时间，与业务日期（date）不同，
	# 属于必须豁免的时间戳。
	'time',
}

SEED_SITE = {
	'id': 'py08site',
	'label': 'PY08 虚构站点',
	'domain': 'https://py08-fake.invalid',
	'accounts_file': 'py08site_accounts.json',
	'state_file': 'py08site_state.json',
}
SEED_SITE_ACCOUNTS = [
	{'name': 'py08-token-1', 'auth': 'token', 'access_token': 'fictional-site-token', 'user_id': '3001'},
	{'name': 'py08-site-cookie', 'auth': 'cookie', 'cookies': {'session': 'fictional-site-cookie'}, 'api_user': '3002'},
	{'name': 'py08-disabled-1', 'auth': 'token', 'access_token': 'fictional-disabled', 'user_id': '3003', 'disabled': True},
]


def seed_fictional_data(data_dir: Path) -> None:
	"""同一份虚构数据副本：站点、四类账号、旧桶账号、配置、用量与状态文件。"""

	def write(name: str, payload) -> None:
		(data_dir / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

	write(
		'saved_config.json',
		{
			'accounts': [
				{'name': 'py08-cookie-1', 'cookies': {'session': 'fictional-cookie-1'}, 'api_user': '1001'},
				{'name': 'py08-cookie-2', 'cookies': {'session': 'fictional-cookie-2'}, 'api_user': '1002'},
			],
			'email': {
				'smtp_server': 'smtp.py08-fake.invalid',
				'smtp_port': 465,
				'email_user': 'py08@py08-fake.invalid',
				'email_pass': 'fictional-smtp-pass',
				'email_to': 'py08@py08-fake.invalid',
			},
			'monitor': {'interval_hours': 6, 'threshold': 10.0},
		},
	)
	write(
		'new_accounts_config.json',
		[
			{'name': 'py08-pat-1', 'access_token': 'fictional-pat-token', 'user_id': '2001', 'provider': 'anyrouter'},
			{'name': 'py08-pat-2', 'access_token': 'fictional-pat-token-2', 'user_id': '2002', 'provider': 'anyrouter'},
		],
	)
	write('agentrouter_accounts.json', [{'name': 'py08-login-1', 'username': 'py08-fake-login', 'password': 'fictional-login-pass'}])
	write('newapi_sites.json', [SEED_SITE])
	write('py08site_accounts.json', SEED_SITE_ACCOUNTS)
	write(
		'py08site_state.json',
		{
			'date': '2026-09-24',
			'running': False,
			'total': 3,
			'signed': 1,
			'already': 0,
			'failed': 0,
			'manual': 0,
			'current': None,
			'next_at': None,
			'logs': [],
			'records': {
				'py08-token-1': {
					'name': 'py08-token-1',
					'user_id': '3001',
					'status': 'signed',
					'checked_at': 1758700000.0,
					'date': '2026-09-24',
				}
			},
		},
	)
	write(
		'daily_usage.json',
		{
			'2026-09-23': {'anyrouter:py08-cookie-1': {'used': 1.5, 'quota': 100.0, 'base': 0.0, 'tier': 'public'}},
			'2026-09-24': {'anyrouter:py08-cookie-1': {'used': 2.5, 'quota': 100.0, 'base': 1.5, 'tier': 'public'}},
		},
	)
	write('checkin_settings.json', {'agentrouter_enabled': True, 'anyrouter_enabled': True})
	write('newapi_health.json', {})
	write('keys_cache.json', {})
	write('checkin_state.json', {'logs': []})
	write('anyrouter_checkin_state.json', {'logs': []})


def install_network_guard() -> dict:
	"""回环放行的网络守卫（与 tests/conftest.py 同语义，独立实现）。"""
	counters = {'session_request': 0, 'connect': 0, 'getaddrinfo': 0}
	real_connect = socket.socket.connect
	real_getaddrinfo = socket.getaddrinfo
	loopback = ('127.0.0.1', '::1', 'localhost')

	def is_loopback(target) -> bool:
		if isinstance(target, (tuple, list)) and target:
			return str(target[0]) in loopback
		return any(host in str(target) for host in loopback)

	class GuardedNetworkAccess(BaseException):
		pass

	def block_request(self, *a, **kw):
		counters['session_request'] += 1
		raise GuardedNetworkAccess(f'curl_cffi 请求被守卫拦截: {a[:2]}')

	def block_connect(self, addr, *a, **kw):
		if is_loopback(addr):
			return real_connect(self, addr, *a, **kw)
		counters['connect'] += 1
		raise GuardedNetworkAccess(f'socket.connect 被守卫拦截: {addr!r}')

	def block_getaddrinfo(host, *a, **kw):
		if str(host) in loopback:
			return real_getaddrinfo(host, *a, **kw)
		counters['getaddrinfo'] += 1
		raise GuardedNetworkAccess(f'socket.getaddrinfo 被守卫拦截: {host!r}')

	import curl_cffi.requests as cffi

	socket.socket.connect = block_connect
	socket.getaddrinfo = block_getaddrinfo
	for attr in ('request', 'get', 'post'):
		setattr(cffi.Session, attr, block_request)
	cffi.request = block_request
	cffi.get = block_request
	return counters


def install_standins(bs) -> tuple[dict, dict]:
	"""把上游边界换成确定性替身。返回 (已应用清单, 调用记录)。"""
	calls: dict = {}
	applied: dict = {}

	def record(name):
		def inner(*a, **kw):
			calls.setdefault(name, 0)
			calls[name] += 1
			return None

		return inner

	waf = {'acw_tc': 'fictional-acw', 'cdn_sec_tc': 'fictional-cdn', 'acw_sc__v2': 'fictional-acw-sc'}

	async def fake_waf_cookies():
		calls['get_waf_cookies'] = calls.get('get_waf_cookies', 0) + 1
		return dict(waf)

	async def fake_waf_if_needed():
		calls['get_waf_cookies_if_needed'] = calls.get('get_waf_cookies_if_needed', 0) + 1
		return dict(waf)

	async def fake_query_balance(account, waf_cookies):
		calls['query_balance'] = calls.get('query_balance', 0) + 1
		return {
			'name': account.name,
			'success': True,
			'quota': 100.0,
			'used': 25.0,
			'remaining': 75.0,
			'identity': account.api_user,
			'tier': 'public',
			'raw': {'status': 'ok'},
		}

	async def fake_query_balance_with_token(account, waf_cookies):
		calls['query_balance_with_token'] = calls.get('query_balance_with_token', 0) + 1
		return {
			'name': account.name,
			'success': True,
			'quota': 200.0,
			'used': 30.0,
			'remaining': 170.0,
			'identity': account.user_id,
			'tier': 'public',
		}

	async def fake_sign_in(account, waf_cookies):
		calls['sign_in'] = calls.get('sign_in', 0) + 1
		return {'name': account.name, 'success': True, 'already': False, 'message': '签到成功', 'reward': 1.0}

	async def fake_sign_in_with_token(account, waf_cookies):
		calls['sign_in_with_token'] = calls.get('sign_in_with_token', 0) + 1
		return {'name': account.name, 'success': True, 'already': False, 'message': '签到成功', 'reward': 2.0}

	async def fake_query_balance_login(account):
		calls['query_balance_login'] = calls.get('query_balance_login', 0) + 1
		return {'name': account.name, 'success': True, 'quota': 300.0, 'used': 10.0, 'remaining': 290.0, 'status': 'signed'}

	async def fake_sign_in_login(account):
		calls['sign_in_login'] = calls.get('sign_in_login', 0) + 1
		return {'name': account.name, 'success': True, 'message': '签到成功', 'reward': 3.0}

	async def fake_query_balance_newapi(site, account):
		calls['query_balance_newapi'] = calls.get('query_balance_newapi', 0) + 1
		return {
			'name': account.name,
			'identity': account.identity,
			'success': True,
			'quota': 400.0,
			'used': 40.0,
			'remaining': 360.0,
			'disabled': False,
		}

	async def fake_sign_in_newapi(site, account, turnstile_token=''):
		calls['sign_in_newapi'] = calls.get('sign_in_newapi', 0) + 1
		return {'name': account.name, 'success': True, 'already': False, 'message': '签到成功', 'reward': 4.0}

	async def fake_turnstile_status(site):
		calls['newapi_turnstile_status'] = calls.get('newapi_turnstile_status', 0) + 1
		return {'enabled': False, 'required': False, 'site': site.id}

	async def fake_checkin_info(site, account):
		calls['newapi_checkin_info'] = calls.get('newapi_checkin_info', 0) + 1
		return {'name': account.name, 'enabled': True, 'signed_today': False, 'min_quota': 1, 'max_quota': 2, 'stats': {}}

	async def fake_newapi_request(site, method, path, headers, json_body=None):
		calls['newapi_request'] = calls.get('newapi_request', 0) + 1
		return {'status_code': 200, 'json': {'success': True}, 'text': '{"success":true}'}

	async def fake_run_login_checkin(trigger='manual'):
		calls['run_login_checkin'] = calls.get('run_login_checkin', 0) + 1
		return None

	async def fake_run_anyrouter_checkin(trigger='manual'):
		calls['run_anyrouter_checkin'] = calls.get('run_anyrouter_checkin', 0) + 1
		return None

	async def fake_run_newapi_checkin(site, trigger='manual'):
		calls['run_newapi_checkin'] = calls.get('run_newapi_checkin', 0) + 1
		return None

	async def fake_resolve_key_ctx(ref):
		calls['resolve_key_ctx'] = calls.get('resolve_key_ctx', 0) + 1
		return None, '虚构探针：引用解析替换'

	async def fake_list_account_keys(ctx, refresh=False, reveal=True):
		calls['list_account_keys'] = calls.get('list_account_keys', 0) + 1
		return {'success': True, 'keys': [], 'total': 0, 'truncated': False}

	def fake_send_alert_email(*a, **kw):
		calls['send_alert_email'] = calls.get('send_alert_email', 0) + 1

	async def fake_probe_tcp(host, port, timeout=2.0):
		calls['probe_tcp'] = calls.get('probe_tcp', 0) + 1
		return True

	async def fake_query_egress_ip():
		calls['_query_egress_ip'] = calls.get('_query_egress_ip', 0) + 1
		return '203.0.113.7'

	async def fake_probe_exit_passes_waf():
		calls['_probe_exit_passes_waf'] = calls.get('_probe_exit_passes_waf', 0) + 1
		return True

	def fake_spawn(coro):
		calls['_spawn'] = calls.get('_spawn', 0) + 1
		if asyncio.iscoroutine(coro):
			coro.close()
		return None

	class FixedDatetime(real_datetime):
		@classmethod
		def now(cls, tz=None):
			return FIXED_NOW if tz is None else FIXED_NOW.replace(tzinfo=tz)

		@classmethod
		def today(cls):
			return FIXED_NOW

	standins = {
		'get_waf_cookies': fake_waf_cookies,
		'_get_waf_cookies_if_needed': fake_waf_if_needed,
		'query_balance': fake_query_balance,
		'query_balance_with_token': fake_query_balance_with_token,
		'sign_in': fake_sign_in,
		'sign_in_with_token': fake_sign_in_with_token,
		'query_balance_login': fake_query_balance_login,
		'sign_in_login': fake_sign_in_login,
		'query_balance_newapi': fake_query_balance_newapi,
		'sign_in_newapi': fake_sign_in_newapi,
		'newapi_turnstile_status': fake_turnstile_status,
		'newapi_checkin_info': fake_checkin_info,
		'newapi_request': fake_newapi_request,
		'run_login_checkin': fake_run_login_checkin,
		'run_anyrouter_checkin': fake_run_anyrouter_checkin,
		'run_newapi_checkin': fake_run_newapi_checkin,
		'resolve_key_ctx': fake_resolve_key_ctx,
		'list_account_keys': fake_list_account_keys,
		'send_alert_email': fake_send_alert_email,
		'probe_tcp': fake_probe_tcp,
		'_query_egress_ip': fake_query_egress_ip,
		'_probe_exit_passes_waf': fake_probe_exit_passes_waf,
		'_spawn': fake_spawn,
		'datetime': FixedDatetime,
	}
	for name, value in standins.items():
		if hasattr(bs, name):
			setattr(bs, name, value)
			applied[name] = True
		else:
			applied[name] = False
	# 实现所在模块：拆包后 `waf_warmup` 等实现已迁到 backend 模块，
	# 入口同名只是兼容转发；两边都换替身，才能保证对比的是同一逻辑边界。
	try:
		from backend import upstream as upstream_module  # type: ignore

		for entry_name, impl_name in (
			('get_waf_cookies', 'get_waf_cookies'),
			('_get_waf_cookies_if_needed', 'get_waf_cookies_if_needed'),
		):
			if hasattr(upstream_module, impl_name):
				setattr(upstream_module, impl_name, standins[entry_name])
				applied[f'backend.upstream.{impl_name}'] = True
	except ImportError:
		pass
	return applied, calls


def normalize(value, path: str = ''):
	"""递归规范化：只把显式列出的动态键替换成占位符，其余原样保留（含排序）。"""
	if isinstance(value, dict):
		out = {}
		for key in sorted(value):
			if key in DYNAMIC_KEYS:
				out[key] = '<dynamic>'
			elif key == 'logs' and isinstance(value[key], list):
				out[key] = [normalize(item, f'{path}.logs[]') for item in value[key]]
			else:
				out[key] = normalize(value[key], f'{path}.{key}')
		return out
	if isinstance(value, list):
		return [normalize(item, f'{path}[]') for item in value]
	return value


def main() -> int:
	os.environ['AUTH_USERNAME'] = FICTIONAL_USER
	os.environ['AUTH_PASSWORD'] = FICTIONAL_PASSWORD
	os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)
	sys.path.insert(0, str(REPO_ROOT))
	seed_fictional_data(DATA_DIR)
	counters = install_network_guard()

	import balance_server as bs  # noqa: E402
	from fastapi.routing import APIRoute  # noqa: E402
	from fastapi.testclient import TestClient  # noqa: E402

	applied, calls = install_standins(bs)

	report: dict = {
		'repo_root': str(REPO_ROOT),
		'stub_directive': '重构前 HEAD 与最终修订使用同一探针、同一虚构数据、同一组替身',
		'standins_applied': applied,
		'dynamic_keys_exempted': sorted(DYNAMIC_KEYS),
	}
	routes = []
	for route in bs.app.routes:
		if not isinstance(route, APIRoute):
			continue
		routes.append(
			{
				'method': sorted(route.methods)[0],
				'path': route.path,
				'handler': route.endpoint.__name__,
				'module': route.endpoint.__module__,
			}
		)
	report['routes'] = routes
	report['framework_route_paths'] = sorted(
		getattr(r, 'path', '') for r in bs.app.routes if not isinstance(r, APIRoute) and getattr(r, 'path', None)
	)

	client = TestClient(bs.app)

	def do(method: str, path: str, *, json_body=None, headers=None, params=None) -> dict:
		try:
			resp = client.request(method, path, json=json_body, headers=headers, params=params)
		except BaseException as exc:  # noqa: BLE001
			return {'exception': type(exc).__name__, 'message': str(exc)[:160]}
		ct = resp.headers.get('content-type', '')
		entry = {'status': resp.status_code, 'content_type': ct.split(';')[0]}
		if ct.startswith('application/json'):
			entry['body'] = normalize(resp.json())
		else:
			entry['body_sha256_len'] = [len(resp.content)]
		return entry

	def login_headers() -> dict:
		body = client.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}).json()
		return {'Authorization': f"Bearer {body.get('token')}"}

	def plain_headers() -> dict:
		return {}

	responses: dict = {}

	# 未鉴权 / 鉴权语义（三条公开路由 + 受保护入口的缺票与错票）
	responses['POST /api/login 错误密码'] = do('POST', '/api/login', json_body={'username': FICTIONAL_USER, 'password': 'wrong'})
	responses['POST /api/login 正确'] = normalize(do('POST', '/api/login', json_body={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}))
	responses['GET /api/check-auth 无票'] = do('GET', '/api/check-auth')
	responses['GET /api/check-auth 有票'] = do('GET', '/api/check-auth', headers=login_headers())
	responses['GET /api/sites 无票'] = do('GET', '/api/sites')
	responses['GET /api/sites 错票'] = do('GET', '/api/sites', headers={'Authorization': 'Bearer not-a-real-token'})
	responses['POST /api/logout'] = do('POST', '/api/logout', headers=login_headers())

	# 52 条路由（与路由探针同一份输入清单）
	route_requests: list[tuple[str, str, dict]] = [
		('POST', '/api/login', {'json_body': {'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}}),
		('POST', '/api/logout', {}),
		('GET', '/api/check-auth', {}),
		('GET', '/api/config', {}),
		('POST', '/api/config', {'json_body': {}}),
		('GET', '/api/token/accounts', {}),
		('POST', '/api/token/accounts', {'json_body': {'accounts': []}}),
		('GET', '/api/login-accounts/accounts', {}),
		('POST', '/api/login-accounts/accounts', {'json_body': {'accounts': []}}),
		('GET', '/api/site/py08site/accounts', {}),
		('POST', '/api/site/py08site/accounts', {'json_body': {'accounts': SEED_SITE_ACCOUNTS}}),
		('GET', '/api/sites', {}),
		('POST', '/api/sites', {'json_body': {'sites': [SEED_SITE]}}),
		('POST', '/api/sites/probe', {'json_body': {'domain': 'https://py08-fake.invalid'}}),
		('POST', '/api/query', {'json_body': {'accounts': [{'name': 'py08-cookie-1', 'cookies': {'session': 'x'}, 'api_user': '1001'}]}}),
		('POST', '/api/token/query', {'json_body': {'accounts': [{'name': 'py08-pat-1', 'access_token': 'fictional-pat-token', 'user_id': '2001'}]}}),
		('POST', '/api/login-accounts/query', {}),
		('GET', '/api/login-accounts/balances', {}),
		('POST', '/api/site/py08site/query', {'json_body': {'names': []}}),
		('POST', '/api/checkin', {'json_body': {'accounts': [{'name': 'py08-cookie-1', 'cookies': {'session': 'x'}, 'api_user': '1001'}]}}),
		('POST', '/api/token/checkin', {'json_body': {'accounts': [{'name': 'py08-pat-1', 'access_token': 'fictional-pat-token', 'user_id': '2001'}]}}),
		('POST', '/api/login-accounts/checkin/fast', {}),
		('POST', '/api/login-accounts/checkin/start', {}),
		('POST', '/api/login-accounts/checkin/stop', {}),
		('GET', '/api/login-accounts/checkin/status', {}),
		('GET', '/api/checkin/settings', {}),
		('POST', '/api/checkin/settings', {'json_body': {}}),
		('POST', '/api/anyrouter/checkin/start', {}),
		('GET', '/api/anyrouter/checkin/status', {}),
		('GET', '/api/anyrouter/cookie-status', {}),
		('POST', '/api/anyrouter/renew', {'json_body': {}}),
		('POST', '/api/site/py08site/checkin/start', {}),
		('GET', '/api/site/py08site/turnstile', {}),
		('GET', '/api/site/py08site/checkin/status', {}),
		(
			'POST',
			'/api/site/py08site/checkin/confirm',
			{
				'json_body': {
					'confirmed': [
						{'name': 'py08-token-1', 'auth': 'token', 'user_id': '3001', 'status': 'signed', 'checked_at': 1758700000.0}
					]
				}
			},
		),
		('POST', '/api/site/py08site/checkin/cookie', {'json_body': {'name': 'py08-site-cookie', 'turnstile': 'fictional-turnstile'}}),
		('POST', '/api/site/py08site/checkin/sync', {'json_body': {'confirmed': []}}),
		('GET', '/api/site/py08site/checkin/info', {}),
		('GET', '/api/sites/health', {}),
		('POST', '/api/keys/list', {'json_body': {'ref': 'cookie:0'}}),
		('POST', '/api/keys/create', {'json_body': {'ref': 'cookie:0'}}),
		('POST', '/api/keys/delete', {'json_body': {'ref': 'cookie:0'}}),
		(
			'POST',
			'/api/monitor/start',
			{
				'json_body': {
					'accounts': [],
					'email': {
						'smtp_server': 'smtp.py08-fake.invalid',
						'smtp_port': 465,
						'email_user': 'py08@py08-fake.invalid',
						'email_pass': 'fictional-smtp-pass',
						'email_to': 'py08@py08-fake.invalid',
					},
					'interval_hours': 6,
					'threshold': 10.0,
				}
			},
		),
		('POST', '/api/monitor/stop', {}),
		('GET', '/api/monitor/status', {}),
		('GET', '/api/usage/today', {}),
		('GET', '/api/usage/history', {}),
		('POST', '/api/usage/snapshot', {}),
		('GET', '/api/waf/warmup', {}),
		('GET', '/api/system/proxy-info', {}),
		('GET', '/', {}),
		('GET', '/py08/deep/spa/path', {}),
	]
	for method, path, kwargs in route_requests:
		# 公开路径不带票；其余每条请求都重新登录一次（`POST /api/logout` 会撤销共享 token）
		if (method, path) in {('POST', '/api/login'), ('POST', '/api/logout'), ('GET', '/api/check-auth'), ('GET', '/')}:
			headers = {}
		else:
			headers = login_headers()
		responses[f'{method} {path}'] = do(method, path, headers=headers, **kwargs)

	# 方法/未知路径语义
	responses['GET /api/query（错方法）'] = do('GET', '/api/query', headers=login_headers())
	responses['POST /api/sites/health（错方法）'] = do('POST', '/api/sites/health', headers=login_headers())
	responses['GET /api/definitely/not/a/route'] = do('GET', '/api/definitely/not/a/route', headers=login_headers())
	responses['GET /api'] = do('GET', '/api', headers=login_headers())
	responses['GET /api/sites/probe（应为 404）'] = do('GET', '/api/sites/probe', headers=login_headers())

	report['responses'] = responses
	report['standin_call_counts'] = calls
	report['network_guard_attempts'] = counters
	report['empty_headers_used'] = plain_headers()
	report['probe_self_hash'] = __import__('hashlib').sha256(Path(__file__).read_bytes()).hexdigest()
	OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False), encoding='utf-8')
	print(f'wrote {OUT_PATH}')
	print(f'routes={len(routes)} responses={len(responses)} guard={counters} stubs_called={sorted(calls)}')
	return 0


if __name__ == '__main__':
	raise SystemExit(main())
