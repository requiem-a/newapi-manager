"""PY08-A 独立探针：最终路由对账 + 真实 HTTP 分发到域服务。

用法：

	python py08_routes_probe.py <repo_root> <data_dir> [routes_baseline.json]

三件事各自独立取证：

1. **集合对账**：枚举最终 app 实际注册的 `APIRoute`，与规格 §2 手工转录的 52 条
   （API 50 + 页面 2）以及 PY-00 生成的 `routes-baseline.json` 三方比对：
   重复、缺失、多余、方法、路径、注册顺序、handler 名逐条核对；框架路由单列。
2. **分发归属（静态）**：对每条路由的 endpoint 做 AST 解析，找出它转发到的域模块
   （`return backend.xxx.func(...)` 这类），得到「该路由应实际调用的域模块」。
3. **分发归属（运行时）**：把这些域模块的模块级函数包一层记录器（委派原实现），
   然后按方法/路径真实发 HTTP 请求，记录每条请求实际进入的域函数；
   比对第 2 步的静态期望 —— 证明新 app 调的是域服务，不是入口内联实现。

全程离线：网络出口（curl_cffi Session/Session.request/socket.connect/getaddrinfo）
被守卫拦下（回环放行），不启动服务、不占端口。
"""

import ast
import inspect
import json
import os
import socket
import sys
import textwrap
import types
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]).resolve()
DATA_DIR = Path(sys.argv[2]).resolve()
BASELINE_PATH = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
FICTIONAL_USER = 'py08-fake-user'
FICTIONAL_PASSWORD = 'py08-fake-pass'

# 规格 §2 的手工转录：批次 → 完整 (method, path) 列表。用于独立于 PY-00 产物的第二次核对。
SPEC_ROUTES = {
	'PY-01': [
		('POST', '/api/login'),
		('POST', '/api/logout'),
		('GET', '/api/check-auth'),
	],
	'PY-02': [
		('GET', '/api/config'),
		('POST', '/api/config'),
		('GET', '/api/token/accounts'),
		('POST', '/api/token/accounts'),
		('GET', '/api/login-accounts/accounts'),
		('POST', '/api/login-accounts/accounts'),
		('GET', '/api/site/{site_id}/accounts'),
		('POST', '/api/site/{site_id}/accounts'),
		('GET', '/api/sites'),
		('POST', '/api/sites'),
		('POST', '/api/sites/probe'),
	],
	'PY-03': [('GET', '/api/waf/warmup')],
	'PY-04': [
		('POST', '/api/keys/list'),
		('POST', '/api/keys/create'),
		('POST', '/api/keys/delete'),
	],
	'PY-05': [
		('POST', '/api/checkin'),
		('POST', '/api/token/checkin'),
		('POST', '/api/login-accounts/checkin/fast'),
		('POST', '/api/login-accounts/checkin/start'),
		('POST', '/api/login-accounts/checkin/stop'),
		('GET', '/api/login-accounts/checkin/status'),
		('GET', '/api/checkin/settings'),
		('POST', '/api/checkin/settings'),
		('POST', '/api/anyrouter/checkin/start'),
		('GET', '/api/anyrouter/checkin/status'),
		('GET', '/api/anyrouter/cookie-status'),
		('POST', '/api/anyrouter/renew'),
		('POST', '/api/site/{site_id}/checkin/start'),
		('GET', '/api/site/{site_id}/turnstile'),
		('GET', '/api/site/{site_id}/checkin/status'),
		('POST', '/api/site/{site_id}/checkin/confirm'),
		('POST', '/api/site/{site_id}/checkin/cookie'),
		('POST', '/api/site/{site_id}/checkin/sync'),
		('GET', '/api/site/{site_id}/checkin/info'),
	],
	'PY-06': [
		('POST', '/api/query'),
		('POST', '/api/token/query'),
		('POST', '/api/login-accounts/query'),
		('GET', '/api/login-accounts/balances'),
		('POST', '/api/site/{site_id}/query'),
		('GET', '/api/sites/health'),
		('POST', '/api/monitor/start'),
		('POST', '/api/monitor/stop'),
		('GET', '/api/monitor/status'),
		('GET', '/api/usage/today'),
		('GET', '/api/usage/history'),
		('POST', '/api/usage/snapshot'),
	],
	'PY-07': [
		('GET', '/api/system/proxy-info'),
		('GET', '/'),
		('GET', '/{full_path:path}'),
	],
}

# 每条路由的请求输入（虚构）：用于运行时分发记录。body/params 都是无害的虚构值。
# 站点/账号相关内容在 seed_fictional_data() 里预先写好，否则站点定位会在进服务前就返回错误，
# 那样只能证明「入口的站点定位跑了」，证明不了「服务被调用」。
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
]

REQUESTS = {
	('POST', '/api/login'): {'json': {'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}},
	('POST', '/api/logout'): {},
	('GET', '/api/check-auth'): {},
	('GET', '/api/config'): {},
	('POST', '/api/config'): {'json': {}},
	('GET', '/api/token/accounts'): {},
	('POST', '/api/token/accounts'): {'json': {'accounts': []}},
	('GET', '/api/login-accounts/accounts'): {},
	('POST', '/api/login-accounts/accounts'): {'json': {'accounts': []}},
	('GET', '/api/site/py08site/accounts'): {},
	('POST', '/api/site/{site_id}/accounts'): {'json': {'accounts': SEED_SITE_ACCOUNTS}},
	('GET', '/api/sites'): {},
	('POST', '/api/sites'): {'json': {'sites': [SEED_SITE]}},
	('POST', '/api/sites/probe'): {'json': {'domain': 'https://py08-fake.invalid'}},
	('POST', '/api/query'): {'json': {'accounts': []}},
	('POST', '/api/token/query'): {'json': {'accounts': []}},
	('POST', '/api/login-accounts/query'): {},
	('GET', '/api/login-accounts/balances'): {},
	('POST', '/api/site/py08site/query'): {'json': {'names': []}},
	('POST', '/api/checkin'): {'json': {'accounts': []}},
	('POST', '/api/token/checkin'): {'json': {'accounts': []}},
	('POST', '/api/login-accounts/checkin/fast'): {},
	('POST', '/api/login-accounts/checkin/start'): {},
	('POST', '/api/login-accounts/checkin/stop'): {},
	('GET', '/api/login-accounts/checkin/status'): {},
	('GET', '/api/checkin/settings'): {},
	('POST', '/api/checkin/settings'): {'json': {}},
	('POST', '/api/anyrouter/checkin/start'): {},
	('GET', '/api/anyrouter/checkin/status'): {},
	('GET', '/api/anyrouter/cookie-status'): {},
	('POST', '/api/anyrouter/renew'): {'json': {}},
	('POST', '/api/site/py08site/checkin/start'): {},
	('GET', '/api/site/py08site/turnstile'): {},
	('GET', '/api/site/py08site/checkin/status'): {},
	('POST', '/api/site/{site_id}/checkin/confirm'): {
		'json': {
			'confirmed': [
				{
					'name': 'py08-token-1',
					'auth': 'token',
					'user_id': '3001',
					'status': 'signed',
					'checked_at': 1758700000.0,
				}
			]
		}
	},
	('POST', '/api/site/{site_id}/checkin/cookie'): {'json': {'name': 'py08-site-cookie', 'turnstile': 'fictional-turnstile'}},
	('POST', '/api/site/py08site/checkin/sync'): {'json': {'confirmed': []}},
	('GET', '/api/site/py08site/checkin/info'): {},
	('GET', '/api/sites/health'): {},
	('POST', '/api/keys/list'): {'json': {'ref': 'cookie:0'}},
	('POST', '/api/keys/create'): {'json': {'ref': 'cookie:0'}},
	('POST', '/api/keys/delete'): {'json': {'ref': 'cookie:0'}},
	('POST', '/api/monitor/start'): {
		'json': {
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
	('POST', '/api/monitor/stop'): {},
	('GET', '/api/monitor/status'): {},
	('GET', '/api/usage/today'): {},
	('GET', '/api/usage/history'): {},
	('POST', '/api/usage/snapshot'): {},
	('GET', '/api/waf/warmup'): {},
	('GET', '/api/system/proxy-info'): {},
	('GET', '/'): {},
	('GET', '/py08/deep/spa/path'): {},
}


def seed_fictional_data(data_dir: Path) -> dict:
	"""写入全部虚构数据文件（站点、三类账号、旧桶账号、配置），返回写入清单。"""
	written = {}

	def write(name: str, payload) -> None:
		path = data_dir / name
		path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
		written[name] = str(path)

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
			{'name': 'py08-pat-2', 'access_token': 'fictional-pat-token-2', 'user_id': '2002', 'provider': 'agentrouter'},
		],
	)
	write(
		'agentrouter_accounts.json',
		[{'name': 'py08-login-1', 'username': 'py08-fake-login', 'password': 'fictional-login-pass'}],
	)
	write('newapi_sites.json', [SEED_SITE])
	write('py08site_accounts.json', SEED_SITE_ACCOUNTS)
	write(
		'py08site_state.json',
		{
			'date': '2026-09-24',
			'running': False,
			'total': 2,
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
	write('checkin_settings.json', {'agentrouter_enabled': True, 'anyrouter_enabled': True, 'agentrouter_gap_min': 30, 'agentrouter_gap_max': 60})
	write('newapi_health.json', {})
	write('keys_cache.json', {})
	return written

# 期望「该路由实际进入」的域模块前缀（由静态 AST 分析得出，下面再核对运行时是否命中）。
DOMAIN_PREFIXES = (
	'backend.api.auth',
	'backend.services.auth',
	'backend.query',
	'backend.monitor',
	'backend.checkin',
	'backend.usage_schedule',
	'backend.services.accounts',
	'backend.services.keys',
	'backend.services.health',
	'backend.services.usage',
	'backend.services.checkin_state',
	'backend.upstream',
	'backend.system',
	'backend.static_site',
	'backend.repositories',
)


def install_network_guard() -> dict:
	"""装网络守卫（回环放行，其余抛 BaseException），返回计数容器。"""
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
	cffi.Session.request = block_request
	cffi.Session.get = block_request
	cffi.Session.post = block_request
	cffi.request = block_request
	cffi.get = block_request
	return counters


def parse_function_source(src: str) -> ast.Module:
	"""把 `inspect.getsource` 结果解析成 AST。

	不用 `inspect.cleandoc`：本仓 Python 用 **tab** 缩进，cleandoc 会 expandtabs 打乱缩进；
	用 `textwrap.dedent`（按空白前缀整行对齐去除公共缩进，对 tab 安全）。
	"""
	return ast.parse(textwrap.dedent(src))


def static_forward_targets(entry_module, endpoint) -> list[str]:
	"""AST 解析入口 endpoint 的函数体，返回它转发到的域模块前缀（去重、稳定顺序）。

	解析方式：把函数体里出现的 `名字.属性(...)` 的**基名**拿到入口模块的全局里解析；
	指向域模块（或域模块里的函数）就记下来。这样不依赖源码里的 import 语句，也不靠
	字符串匹配 —— 名字被重命名/别名都能正确归属。
	"""
	try:
		src = inspect.getsource(endpoint)
	except (OSError, TypeError):
		return []
	tree = parse_function_source(src)
	targets: list[str] = []

	def _record(module_name: str) -> None:
		for prefix in DOMAIN_PREFIXES:
			if module_name == prefix or module_name.startswith(prefix + '.'):
				if prefix not in targets:
					targets.append(prefix)
				return

	# endpoint 本身就是域模块里的实现（鉴权三条由 backend.api.auth 直接提供）
	_record(endpoint.__module__)

	for node in ast.walk(tree):
		if not isinstance(node, ast.Attribute):
			continue
		base = node.value
		while isinstance(base, ast.Attribute):
			base = base.value
		if isinstance(base, ast.Name):
			obj = getattr(entry_module, base.id, None)
			if isinstance(obj, types.ModuleType):
				_record(obj.__name__)
			elif obj is not None:
				_record(getattr(obj, '__module__', ''))
	return targets


def wrap_domain_functions(modules: list[types.ModuleType]) -> tuple[dict, dict]:
	"""把域模块的模块级函数/协程函数包一层记录器（委派原实现）。返回 (记录容器, 还原函数)。"""
	trace: dict = {}
	original: dict = {}
	active = {'on': False}

	for module in modules:
		for name, value in vars(module).items():
			if name.startswith('__'):
				continue
			if isinstance(value, (types.FunctionType,)) or inspect.iscoroutinefunction(value):
				original[id(module), name] = value

	for module in modules:
		for name, value in list(vars(module).items()):
			if (id(module), name) not in original:
				continue
			key = f'{module.__name__}.{name}'

			def make(fn, key=key):
				if inspect.iscoroutinefunction(fn):

					async def wrapper(*a, **kw):
						if active['on']:
							trace.setdefault(key, 0)
							trace[key] += 1
						return await fn(*a, **kw)

				else:

					def wrapper(*a, **kw):
						if active['on']:
							trace.setdefault(key, 0)
							trace[key] += 1
						return fn(*a, **kw)

				wrapper.__name__ = fn.__name__
				wrapper.__qualname__ = fn.__qualname__
				wrapper.__module__ = fn.__module__
				wrapper.__doc__ = fn.__doc__
				return wrapper

			setattr(module, name, make(value))

	def restore():
		for module in modules:
			for name, value in list(vars(module).items()):
				orig = original.get((id(module), name))
				if orig is not None:
					setattr(module, name, orig)

	return {'trace': trace, 'active': active}, {'restore': restore}


def main() -> int:
	os.environ['AUTH_USERNAME'] = FICTIONAL_USER
	os.environ['AUTH_PASSWORD'] = FICTIONAL_PASSWORD
	os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)
	sys.path.insert(0, str(REPO_ROOT))

	seeded = seed_fictional_data(DATA_DIR)
	counters = install_network_guard()
	import balance_server as bs  # noqa: E402
	from fastapi.routing import APIRoute  # noqa: E402
	from fastapi.testclient import TestClient  # noqa: E402

	report: dict = {'repo_root': str(REPO_ROOT), 'data_dir': str(DATA_DIR)}

	# ── 1. 注册集合 ───────────────────────────────────────────────────────────
	registered = []
	framework = []
	seen = {}
	duplicates = []
	for route in bs.app.routes:
		if not isinstance(route, APIRoute):
			continue
		entry = {
			'method': sorted(route.methods)[0] if len(route.methods) == 1 else sorted(route.methods),
			'path': route.path,
			'handler': route.endpoint.__name__,
			'handler_module': route.endpoint.__module__,
			'name': route.name,
			'operation_id': route.operation_id,
		}
		if route.path.startswith(('/docs', '/openapi.json', '/redoc')):
			framework.append(entry)
			continue
		registered.append(entry)
		key = (entry['method'], entry['path'])
		if key in seen:
			duplicates.append(entry)
		seen[key] = entry

	# 非 APIRoute 的框架路由单列（/docs、/openapi.json、/redoc 等）
	for route in bs.app.routes:
		if isinstance(route, APIRoute):
			continue
		path = getattr(route, 'path', None)
		if path:
			framework.append({'path': path, 'methods': sorted(getattr(route, 'methods', []) or []), 'handled_by': type(route).__name__})

	spec_flat = [(p[0], p[1]) for batch in SPEC_ROUTES.values() for p in batch]
	spec_set = {(m, p) for m, p in spec_flat}
	pages = {('/', 'GET'), ('/{full_path:path}', 'GET')}
	registered_set = {(e['method'], e['path']) for e in registered}
	baseline = json.loads(BASELINE_PATH.read_text(encoding='utf-8')) if BASELINE_PATH and BASELINE_PATH.exists() else None
	baseline_set = {(r['method'], r['path']) for r in baseline['routes']} if baseline else set()

	report['routes'] = {
		'spec_total': len(spec_flat),
		'spec_api': len(spec_flat) - len(pages),
		'spec_pages': len(pages),
		'spec_per_batch': {k: len(v) for k, v in SPEC_ROUTES.items()},
		'registered_total': len(registered),
		'framework_routes': framework,
		'duplicates': duplicates,
		'missing_vs_spec': sorted(spec_set - registered_set),
		'extra_vs_spec': sorted(registered_set - spec_set),
		'missing_vs_baseline': sorted(baseline_set - registered_set) if baseline else None,
		'extra_vs_baseline': sorted(registered_set - baseline_set) if baseline else None,
		'registered_order': [f"{e['method']} {e['path']}" for e in registered],
		'handler_module_counts': {},
		'catch_all_is_last': registered[-1]['path'] == '/{full_path:path}',
	}
	mod_counts: dict = {}
	for e in registered:
		mod_counts[e['handler_module']] = mod_counts.get(e['handler_module'], 0) + 1
	report['routes']['handler_module_counts'] = mod_counts
	if baseline:
		handler_mismatch = []
		for r in baseline['routes']:
			cur = seen.get((r['method'], r['path']))
			if cur and r['handler'] != cur['handler']:
				handler_mismatch.append({'method': r['method'], 'path': r['path'], 'baseline': r['handler'], 'now': cur['handler']})
		report['routes']['handler_name_mismatch_vs_baseline'] = handler_mismatch
		report['routes']['baseline_batch_counts'] = baseline.get('per_py_counts')

	# ── 2. 静态分发归属：每条路由的 endpoint 转发到哪些域模块 ────────────────
	static_targets = {}
	table = getattr(bs, '_ROUTE_TABLE', [])
	endpoint_by_key = {}
	for entry in table:
		ep = entry.endpoint
		key = (entry.method, entry.registered_path)
		endpoint_by_key[key] = ep
	for key in sorted(registered_set, key=lambda k: (k[1], k[0])):
		ep = endpoint_by_key.get(key)
		if ep is None:
			continue
		static_targets[f'{key[0]} {key[1]}'] = {
			'endpoint': ep.__name__,
			'endpoint_module': ep.__module__,
			'forward_targets': static_forward_targets(bs, ep),
		}
	report['static_forward_targets'] = static_targets

	# ── 3. 运行时分发归属 ────────────────────────────────────────────────────
	domain_modules = []
	for name, module in sorted(sys.modules.items()):
		if not isinstance(module, types.ModuleType):
			continue
		if any(name == p or name.startswith(p + '.') for p in DOMAIN_PREFIXES):
			if name in ('backend.repositories',):
				continue
			domain_modules.append(module)
	recorder, restore_handle = wrap_domain_functions(domain_modules)

	client = TestClient(bs.app)
	login_resp = client.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD})
	login_body = login_resp.json()
	report['seeded_files'] = sorted(seeded)
	report['auth_probe'] = {
		'login_status': login_resp.status_code,
		'login_body': login_body,
		'check_auth': client.get(
			'/api/check-auth', headers={'Authorization': f"Bearer {login_body.get('token')}"}
		).json(),
	}

	runtime = {}
	for key in sorted(registered_set, key=lambda k: (k[1], k[0])):
		label = f'{key[0]} {key[1]}'
		request = dict(REQUESTS.get(key, {}))
		url = key[1].replace('{site_id}', 'py08site').replace('{full_path:path}', 'py08/deep/spa/path')
		# 每条请求单独登录一次取新 token：`POST /api/logout` 会撤销共享 token，
		# 复用同一个 token 会让它之后的所有请求变成 401（本探针第一版就踩了这一点）。
		fresh = client.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}).json()
		headers = {'Authorization': f"Bearer {fresh.get('token')}"}
		recorder['trace'].clear()
		recorder['active']['on'] = True
		outcome = {}
		try:
			resp = client.request(key[0], url, headers=headers, **request)
			outcome['status'] = resp.status_code
			ct = resp.headers.get('content-type', '')
			if ct.startswith('application/json'):
				body = resp.json()
				outcome['json_keys'] = sorted(body.keys()) if isinstance(body, dict) else None
				if isinstance(body, dict) and 'success' in body:
					outcome['success'] = body['success']
				if resp.status_code >= 400 and isinstance(body, dict) and 'detail' in body:
					outcome['detail'] = str(body['detail'])[:200]
			else:
				outcome['content_type'] = ct
				outcome['length'] = len(resp.content)
		except BaseException as exc:  # noqa: BLE001 —— 守卫/业务异常都要记录
			outcome['exception'] = f'{type(exc).__name__}: {str(exc)[:120]}'
		finally:
			recorder['active']['on'] = False
		trace_copy = dict(recorder['trace'])
		modules_hit = sorted({k.rsplit('.', 1)[0] for k in trace_copy})
		expected = static_targets.get(label, {}).get('forward_targets', [])
		runtime[label] = {
			'outcome': outcome,
			'domain_functions_called': trace_copy,
			'domain_modules_hit': modules_hit,
			'expected_modules_from_static_ast': expected,
			'expected_hit': all(any(m == e or m.startswith(e + '.') for m in modules_hit) for e in expected) if expected else None,
		}
	restore_handle['restore']()

	report['runtime_dispatch'] = runtime
	report['runtime_dispatch_summary'] = {
		'total_routes': len(runtime),
		'routes_with_no_domain_call': [k for k, v in runtime.items() if not v['domain_functions_called']],
		'routes_missing_expected_module': [
			k for k, v in runtime.items() if v['expected_hit'] is False
		],
		'guard_network_attempts': counters,
	}
	print(json.dumps(report, ensure_ascii=False, indent=2))
	ok = (
		not duplicates
		and not report['routes']['missing_vs_spec']
		and not report['routes']['extra_vs_spec']
		and report['routes']['catch_all_is_last']
		and not report['runtime_dispatch_summary']['routes_with_no_domain_call']
		and not report['runtime_dispatch_summary']['routes_missing_expected_module']
	)
	print(f'\nPY08-A 路由对账与分发结论: {"通过" if ok else "未通过"}')
	return 0 if ok else 1


if __name__ == '__main__':
	raise SystemExit(main())
