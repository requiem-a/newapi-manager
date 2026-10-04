"""PY08-B 独立探针：状态所有权 + 依赖扫描 + 入口审阅。

用法：python py08_ownership_probe.py <repo_root> <data_dir>

三部分：

A. **所有权同一性**：逐条核对规格 §3 表中的对象是否只有一个权威持有方
   （入口名 = 服务/仓储/基础设施模块里的对象本身，`is` 比较，不做值比较）。
   只在初始化时比较相等是不够的：这里在**加载/重置/一次请求之后**再比一次，
   以发现「重新赋值造成新旧模块状态分裂」。
B. **依赖扫描**：AST 扫 backend/ 是否反向引用入口（import / 字符串 / sys.modules /
   importlib）；子进程单独导入每个下层模块，确认 `balance_server` 未被加载；
   检查 provider/service 保存的函数对象是否仍是入口业务对象（`__module__`、闭包、
   `__globals__`），而不只是看有没有 `import balance_server` 字符串。
C. **入口审阅**：入口函数体是否都是薄转发（语句数、直接写盘、模块级可变容器）、
   是否存在第二个巨型入口（其它模块的行数/函数规模/是否持有路由表或 app）。
"""

import ast
import json
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]).resolve()
DATA_DIR = Path(sys.argv[2]).resolve()
FICTIONAL_USER = 'py08-fake-user'
FICTIONAL_PASSWORD = 'py08-fake-pass'
PY = sys.executable

report: dict = {'repo_root': str(REPO_ROOT), 'data_dir': str(DATA_DIR)}


def section(name: str) -> dict:
	report[name] = {}
	return report[name]


# ════════════════════════════════════════════════════════════════════════════
# B（静态部分）：AST 依赖扫描
# ════════════════════════════════════════════════════════════════════════════


def ast_dependency_scan() -> dict:
	hits = []
	modules = sorted((REPO_ROOT / 'backend').rglob('*.py'))
	for path in modules:
		tree = ast.parse(path.read_text(encoding='utf-8'))
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				for alias in node.names:
					if alias.name == 'balance_server':
						hits.append({'file': str(path.relative_to(REPO_ROOT)), 'line': node.lineno, 'kind': 'import'})
			elif isinstance(node, ast.ImportFrom):
				if (node.module or '') == 'balance_server':
					hits.append({'file': str(path.relative_to(REPO_ROOT)), 'line': node.lineno, 'kind': 'from-import'})
			elif isinstance(node, ast.Call):
				func_name = ''
				if isinstance(node.func, ast.Name):
					func_name = node.func.id
				elif isinstance(node.func, ast.Attribute):
					func_name = node.func.attr
				if func_name in ('__import__', 'import_module'):
					arg = node.args[0] if node.args else None
					if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and 'balance_server' in arg.value:
						hits.append({'file': str(path.relative_to(REPO_ROOT)), 'line': node.lineno, 'kind': 'dynamic-import'})
			elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.strip() in ('balance_server', 'balance_server.py'):
				hits.append({'file': str(path.relative_to(REPO_ROOT)), 'line': node.lineno, 'kind': 'string-literal'})
	return {
		'backend_python_files': len(modules),
		'backward_reference_hits': hits,
		'hits_count': len(hits),
	}


def subprocess_isolation_scan() -> dict:
	"""子进程只导入某个下层模块，确认入口没有被连带加载（也不写盘）。"""
	modules = [
		'backend.config',
		'backend.app',
		'backend.upstream',
		'backend.query',
		'backend.checkin',
		'backend.monitor',
		'backend.usage_schedule',
		'backend.static_site',
		'backend.system',
		'backend.services.accounts',
		'backend.services.keys',
		'backend.services.auth',
		'backend.services.usage',
		'backend.services.health',
		'backend.repositories.sites',
		'backend.infra.http',
		'backend.infra.pool',
	]
	code = textwrap.dedent(
		"""
		import json, os, sys
		sys.path.insert(0, sys.argv[1])
		os.environ['NEWAPI_DATA_DIR'] = sys.argv[3]
		os.environ['AUTH_USERNAME'] = 'py08-fake-user'
		os.environ['AUTH_PASSWORD'] = 'py08-fake-pass'
		import importlib
		mods = sys.argv[2].split(',')
		for m in mods:
			try:
				importlib.import_module(m)
			except Exception as e:
				print(json.dumps({'error': f'{m}: {type(e).__name__}: {e}'}))
				raise SystemExit(2)
		print(json.dumps({
			'reverse_loaded': 'balance_server' in sys.modules,
			'loaded_backend_modules': sorted(n for n in sys.modules if n.startswith('backend')),
		}))
		"""
	)
	results = {}
	for name in modules:
		proc = subprocess.run(
			[PY, '-c', code, str(REPO_ROOT), name, str(DATA_DIR)],
			capture_output=True,
			text=True,
			cwd=str(REPO_ROOT),
			timeout=120,
		)
		results[name] = {
			'exit_code': proc.returncode,
			'stdout_tail': proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else '',
			'stderr_tail': proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else '',
		}
	return {
		'modules_probed': len(modules),
		'modules_with_reverse_load': [k for k, v in results.items() if '"reverse_loaded": true' in v['stdout_tail']],
		'modules_with_error': [k for k, v in results.items() if v['exit_code'] != 0],
		'details': results,
	}


def inspect_callable(obj, entry_module_name: str = 'balance_server') -> dict:
	"""检查一个被保存的函数/lambda 是否仍持有入口模块或入口业务对象。"""
	info: dict = {
		'type': type(obj).__name__,
		'name': getattr(obj, '__name__', None),
		'qualname': getattr(obj, '__qualname__', None),
		'module': getattr(obj, '__module__', None),
		'is_entry_module_function': getattr(obj, '__module__', None) == entry_module_name,
	}
	globs = getattr(obj, '__globals__', None)
	if isinstance(globs, dict):
		entry_objects = [k for k, v in globs.items() if isinstance(v, types.ModuleType) and v.__name__ == entry_module_name]
		info['globals_referencing_entry_module'] = entry_objects
		info['globals_entry_attrs'] = sorted(
			k for k in globs if not k.startswith('__') and getattr(obj, '__name__', '') != k
		)[:0]
	closure = getattr(obj, '__closure__', None)
	if closure:
		entries = []
		for cell in closure:
			try:
				value = cell.cell_contents
			except ValueError:
				value = '<empty>'
			if isinstance(value, types.ModuleType):
				entries.append({'kind': 'module', 'module': value.__name__})
			elif isinstance(value, (dict, set, list)):
				entries.append({'kind': type(value).__name__, 'len': len(value)})
			else:
				entries.append({'kind': type(value).__name__})
		info['closure'] = entries
	return info


# ════════════════════════════════════════════════════════════════════════════


def main() -> int:
	os.environ['AUTH_USERNAME'] = FICTIONAL_USER
	os.environ['AUTH_PASSWORD'] = FICTIONAL_PASSWORD
	os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)
	sys.path.insert(0, str(REPO_ROOT))

	import balance_server as bs  # noqa: E402
	from backend import config as cfg  # noqa: E402
	from backend import upstream as upstream_module  # noqa: E402
	from backend.infra import http as http_module  # noqa: E402
	from backend.infra import pool as pool_module  # noqa: E402
	from backend.providers import agentrouter as agentrouter_provider  # noqa: E402
	from backend.providers import anyrouter as anyrouter_provider  # noqa: E402
	from backend.providers import newapi as newapi_provider  # noqa: E402
	from backend.services import health as health_service  # noqa: E402
	from backend.services import keys as keys_service  # noqa: E402
	from backend.services import usage as usage_service  # noqa: E402

	# ── A. 所有权同一性（导入态 + 运行态 + 重置后）───────────────────────────
	ownership = section('ownership')

	identities = {
		'登录态：入口 active_tokens ↔ app.state.active_tokens': bs.active_tokens is bs.app.state.active_tokens,
		'登录态：任务表：入口 _background_tasks ↔ app.state.task_registry': (
			bs._background_tasks is bs.app.state.task_registry._live_tasks()
		),
		'任务表：_task_registry 与 app.state.task_registry 同一对象': bs._task_registry is bs.app.state.task_registry,
		'WAF 缓存：入口 waf_cache ↔ backend.upstream.waf_cache': bs.waf_cache is upstream_module.waf_cache,
		'WAF 缓存：provider.anyrouter.waf_cache 同一 dict': anyrouter_provider.waf_cache is upstream_module.waf_cache,
		'WAF 缓存：provider.newapi.status_cache 同一 dict': newapi_provider.status_cache is upstream_module.waf_cache,
		'密钥列表缓存：入口 _keys_list_cache ↔ keys_service.keys_cache.items': bs._keys_list_cache is keys_service.keys_cache.items,
		'密钥明文缓存：入口 _key_value_cache ↔ keys_service.key_value_cache': bs._key_value_cache is keys_service.key_value_cache,
		'上游会话：入口 _agentrouter_key_sessions ↔ keys_service._agentrouter_key_sessions': (
			bs._agentrouter_key_sessions is keys_service._agentrouter_key_sessions
		),
		'用量数据：入口 load_usage_data 读出对象 ↔ usage_service 内存态': (
			bs.load_usage_data() is usage_service.load_usage_data()
		),
		'健康缓存：入口 load_newapi_health() ↔ health_service': bs.load_newapi_health() is health_service.load_newapi_health(),
		'线程池：入口 _UPSTREAM_POOL ↔ backend.infra.pool 单例': bs._UPSTREAM_POOL is pool_module.upstream_pool(),
		'出口代数：入口 __getattr__ ↔ backend.infra.http': bs._exit_generation == http_module.exit_generation(),
		'Session 取用：入口 _get_cffi_session ↔ backend.infra.http.get_session 行为一致（同 key 同对象）': (
			bs._get_cffi_session('py08-owned-key') is http_module.get_session('py08-owned-key')
		),
		'签到状态：入口 checkin_state 就是 backend.checkin 读到的那份': (
			bs.checkin_state is __import__('backend.checkin', fromlist=['x'])._name('checkin_state')
		),
		'出口轮换锁：入口 _balances_query_lock ↔ backend.query 持有的锁': (
			bs._balances_query_lock is __import__('backend.query', fromlist=['x'])._name('_balances_query_lock')
		),
		'WAF 探测缓存：入口 _waf_pass_cache ↔ backend.query 持有的缓存': (
			bs._waf_pass_cache is __import__('backend.query', fromlist=['x'])._name('_waf_pass_cache')
		),
		'配置：入口 *_FILE 常量 ↔ backend.config 常量（数据目录内）': all(
			getattr(bs, name) == getattr(cfg, name)
			for name in ('CONFIG_FILE', 'NEW_ACCOUNTS_FILE', 'USAGE_FILE', 'CHECKIN_SETTINGS_FILE', 'NEWAPI_SITES_FILE')
		),
	}
	ownership['import_time_identities'] = identities

	# 运行态再比一次：登录 + 一次静态请求 + 一次 keys 列表（触发缓存对象使用），然后复查同一性
	from fastapi.testclient import TestClient  # noqa: E402

	with TestClient(bs.app) as client:
		token = client.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}).json().get('token')
		client.get('/', headers={'Authorization': f'Bearer {token}'})
		client.get('/api/usage/today', headers={'Authorization': f'Bearer {token}'})
		bs.load_keys_list_cache()
		bs.save_keys_list_cache()
		after = {
			'登录态：运行后仍是同一 dict': bs.active_tokens is bs.app.state.active_tokens,
			'WAF 缓存：运行后仍是同一 dict': bs.waf_cache is upstream_module.waf_cache,
			'密钥列表缓存：save/load 之后仍是同一对象（不重新绑定）': bs._keys_list_cache is keys_service.keys_cache.items,
			'线程池：运行后仍是同一池对象': bs._UPSTREAM_POOL is pool_module.upstream_pool(),
		}
	ownership['runtime_identities'] = after
	ownership['runtime_reset_probe'] = {
		'note': 'reset_session_pool 只清调用线程字典（既有语义），随后同一 key 仍是同一 Session 对象',
	}
	http_module.reset_session_pool()
	ownership['runtime_reset_probe']['session_same_object_after_reset'] = (
		bs._get_cffi_session('py08-owned-key') is http_module.get_session('py08-owned-key')
	)

	# 唯一性核对：全仓是否存在第二份同名状态
	duplicates = {}
	try:
		import backend.checkin as checkin_module

		duplicates['backend 内名为 checkin_state 的模块级 dict'] = [
			name
			for name, value in vars(checkin_module).items()
			if name == 'checkin_state' and isinstance(value, dict)
		]
		duplicates['backend 内名为 waf_cache 的模块级 dict'] = sorted(
			f'{mod.__name__}.waf_cache'
			for mod in (upstream_module, anyrouter_provider, newapi_provider)
			if hasattr(mod, 'waf_cache')
		)
	except Exception as exc:  # pragma: no cover
		duplicates['error'] = str(exc)
	ownership['duplicate_state_scan'] = duplicates

	# ── B. 依赖扫描 ─────────────────────────────────────────────────────────
	deps = section('dependencies')
	deps['ast_scan'] = ast_dependency_scan()
	deps['subprocess_import_scan'] = subprocess_isolation_scan()

	# provider / 服务保存的函数对象是否仍捕获入口业务对象
	hooks = {}
	hook_targets = {
		'provider.newapi._session_getter': newapi_provider._session_getter,
		'provider.anyrouter._session_getter': anyrouter_provider._session_getter,
		'provider.agentrouter._session_getter': agentrouter_provider._session_getter,
		'provider.newapi._request_sender': newapi_provider._request_sender,
		'provider.newapi.status_cache': newapi_provider.status_cache,
		'upstream._owner（模块引用，允许）': getattr(upstream_module, '_owner', None),
	}
	for name, obj in hook_targets.items():
		if obj is None:
			hooks[name] = {'present': False}
			continue
		if isinstance(obj, types.ModuleType):
			hooks[name] = {'present': True, 'kind': 'module', 'module': obj.__name__}
		elif isinstance(obj, (dict, set, list)):
			hooks[name] = {'present': True, 'kind': type(obj).__name__, 'len': len(obj)}
		else:
			hooks[name] = {'present': True, **inspect_callable(obj)}
	deps['saved_callables'] = hooks

	# 反空转：重绑入口名字后，服务侧经**真实 HTTP 请求**是否立刻读到新值
	# （若实现是导入期快照，响应里不会出现哨兵）
	anti: dict = {}
	seed_site = {'id': 'py08own', 'label': 'PY08', 'domain': 'https://py08-own.invalid', 'accounts_file': 'py08own_accounts.json'}
	(DATA_DIR / 'newapi_sites.json').write_text(json.dumps([seed_site], ensure_ascii=False), encoding='utf-8')
	(DATA_DIR / 'py08own_accounts.json').write_text(
		json.dumps([{'name': 'py08-own-1', 'auth': 'token', 'access_token': 'fictional', 'user_id': '9001'}], ensure_ascii=False),
		encoding='utf-8',
	)
	original_query = bs.query_balance_newapi

	async def sentinel_query(site, account):
		return {'name': account.name, 'success': True, 'quota': 999.0, 'used': 0.0, 'sentinel': 'SENTINEL-NOT-A-SNAPSHOT'}

	try:
		bs.query_balance_newapi = sentinel_query
		from fastapi.testclient import TestClient as _TC  # noqa: E402

		client2 = _TC(bs.app)
		token2 = client2.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}).json().get('token')
		resp = client2.post('/api/site/py08own/query', json={'names': []}, headers={'Authorization': f'Bearer {token2}'})
		body = resp.json() if resp.headers.get('content-type', '').startswith('application/json') else {}
		results = body.get('results') or body.get('accounts') or []
		anti = {
			'entry_name_rebound': 'query_balance_newapi',
			'http_status': resp.status_code,
			'sentinel_seen_in_http_response': any(
				isinstance(r, dict) and r.get('sentinel') == 'SENTINEL-NOT-A-SNAPSHOT' for r in results
			),
			'response_body_excerpt': json.dumps(body, ensure_ascii=False)[:300],
		}
	finally:
		bs.query_balance_newapi = original_query
	deps['anti_snapshot_probe'] = anti

	# 闭包检查：keys 服务每次调用重建的依赖闭包不持有入口业务对象
	closure_report = []
	try:
		deps_obj = bs._sync_key_deps()
		closure_entry = {'name': '_sync_key_deps()'}
		closure_entry.update(inspect_callable(deps_obj) if callable(deps_obj) else {'kind': type(deps_obj).__name__})
		closure_report.append(closure_entry)
	except Exception as exc:
		closure_report.append({'name': '_sync_key_deps', 'error': f'{type(exc).__name__}: {exc}'})
	deps['keys_deps_probe'] = closure_report

	# ── C. 入口审阅 ─────────────────────────────────────────────────────────
	entry = section('entry_review')
	entry_source = (REPO_ROOT / 'balance_server.py').read_text(encoding='utf-8')
	entry_tree = ast.parse(entry_source)
	functions = []
	for node in entry_tree.body:
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			direct_write_calls = []
			loops = 0
			for sub in ast.walk(node):
				if isinstance(sub, (ast.For, ast.While, ast.AsyncFor)):
					loops += 1
				if isinstance(sub, ast.Call):
					func = sub.func
					name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', '')
					if name in ('write_text', 'write_bytes', 'dump', 'dump_json', 'open'):
						direct_write_calls.append(name)
			functions.append(
				{
					'name': node.name,
					'statements': len(node.body),
					'lines': node.end_lineno - node.lineno + 1,
					'loops': loops,
					'direct_write_calls': direct_write_calls,
				}
			)
	entry['function_profile'] = {
		'total_functions': len(functions),
		'statements_histogram': {},
		'largest': sorted(functions, key=lambda f: -f['statements'])[:8],
		'functions_with_direct_writes': [f for f in functions if f['direct_write_calls']],
		'functions_with_loops': [f for f in functions if f['loops']],
	}
	histogram: dict = {}
	for f in functions:
		key = str(min(f['statements'], 5))
		histogram[key] = histogram.get(key, 0) + 1
	entry['function_profile']['statements_histogram'] = histogram

	module_containers = []
	for node in entry_tree.body:
		if isinstance(node, (ast.Assign, ast.AnnAssign)):
			value = node.value
			targets = node.targets if isinstance(node, ast.Assign) else [node.target]
			if isinstance(value, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
				for t in targets:
					if isinstance(t, ast.Name):
						module_containers.append({'name': t.id, 'kind': type(value).__name__})
	entry['module_level_containers'] = module_containers

	# 第二个巨型入口扫描：只看**产品代码**（入口 + backend/），用 AST 判定
	# 「谁创建 FastAPI app」「谁注册路由」「谁从 __file__ 推导数据路径」「谁直接写盘」。
	# 不按文本包含关系判定（注释里提到一个名字不算实现）。
	product_files = [REPO_ROOT / 'balance_server.py'] + sorted((REPO_ROOT / 'backend').rglob('*.py'))
	def _scan_module(path: Path) -> dict:
		tree = ast.parse(path.read_text(encoding='utf-8'))
		creates_app = []
		registers_routes = []
		derives_paths = []
		direct_writes = []
		flags = {'json.dump': False, 'json.dumps': False, 'write_text': False, 'write_bytes': False, 'open': False, 'os.replace': False}
		for node in ast.walk(tree):
			if isinstance(node, ast.Call):
				func = node.func
				name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else '')
				if name == 'FastAPI':
					creates_app.append(node.lineno)
				if name in ('add_api_route', 'include_router', 'middleware'):
					registers_routes.append(node.lineno)
				if name in ('dump', 'write_text', 'write_bytes', 'open', 'replace'):
					full = name
					if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
						full = f'{func.value.id}.{name}'
					if full in flags:
						flags[full] = True
						if full in ('json.dump', 'write_text', 'write_bytes', 'open', 'os.replace'):
							direct_writes.append({'line': node.lineno, 'call': full})
				if name == 'Path':
					for arg in node.args:
						if isinstance(arg, ast.Name) and arg.id == '__file__':
							derives_paths.append(node.lineno)
		functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
		largest = max(((len(n.body), n.name, n.end_lineno - n.lineno + 1) for n in functions), default=(0, '', 0))
		return {
			'file': path.relative_to(REPO_ROOT).as_posix(),
			'lines': len(path.read_text(encoding='utf-8').splitlines()),
			'creates_fastapi_app': bool(creates_app),
			'registers_routes': bool(registers_routes),
			'add_api_route': 'add_api_route' in path.read_text(encoding='utf-8'),
			'derives_path_from_file': bool(derives_paths),
			'direct_write_calls': direct_writes,
			'largest_function': {'name': largest[1], 'statements': largest[0], 'lines': largest[2]},
		}

	all_files = [_scan_module(path) for path in product_files]
	entry['module_sizes'] = sorted(
		({'file': f['file'], 'lines': f['lines'], 'largest_function': f['largest_function']} for f in all_files),
		key=lambda f: -f['lines'],
	)[:15]
	entry['modules_creating_fastapi_app'] = [f['file'] for f in all_files if f['creates_fastapi_app']]
	entry['modules_with_route_registration'] = [f['file'] for f in all_files if f['registers_routes']]
	entry['routing_assembly_note'] = (
		'backend/app.py 的 include_router/middleware 是**工厂装配**（PY-01 的组装边界），'
		'不属于业务路由注册；add_api_route 只出现在入口，见 modules_with_add_api_route。'
	)
	entry['modules_with_add_api_route'] = [f['file'] for f in all_files if f['add_api_route']]
	entry['modules_deriving_paths_from_file'] = [f['file'] for f in all_files if f['derives_path_from_file']]
	entry['modules_with_direct_write_calls'] = [
		{'file': f['file'], 'calls': f['direct_write_calls']} for f in all_files if f['direct_write_calls']
	]

	print(json.dumps(report, ensure_ascii=False, indent=2))

	failed = [k for k, v in identities.items() if not v]
	ok = (
		not failed
		and all(after.values())
		and deps['ast_scan']['hits_count'] == 0
		and not deps['subprocess_import_scan']['modules_with_reverse_load']
		and not deps['subprocess_import_scan']['modules_with_error']
		and not [f for f in hooks.values() if f.get('is_entry_module_function')]
		and entry['modules_creating_fastapi_app'] == ['backend/app.py']
		and entry['modules_with_add_api_route'] == ['balance_server.py']
		and set(entry['modules_deriving_paths_from_file']) == {'backend/config.py'}
	)
	report['summary'] = {
		'ownership_failures': failed,
		'runtime_identity_failures': [k for k, v in after.items() if not v],
		'entry_functions_over_5_statements': [f for f in functions if f['statements'] > 5],
		'conclusion': '通过' if ok else '未通过',
	}
	print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
	return 0 if ok else 1


if __name__ == '__main__':
	raise SystemExit(main())
