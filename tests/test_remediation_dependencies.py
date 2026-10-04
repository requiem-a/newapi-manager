"""R04 门槛回归：单一权威所有者 + 无反向入口依赖 + 无生产函数覆盖 + 无第二个万能入口。

对应用户手册 §R04.5 末行：

> 门槛：单一权威所有者在 load/reset 后仍成立；入口无独立业务状态，无动态反向调用、
> 生产函数覆盖或另一万能入口；R02/R03 行为仍通过。

§R04.5 明确要求：静态检查 import / owner / getattr / 函数覆盖 / 入口闭包，**并且**
经 HTTP / startup 激活各域、由 fake 记录调用；静态命中逐条分类，零命中也不替代生产执行。
静态 AST 扫描看不到 `getattr` 动态读取（S02 曾经因此「绿着但问题仍在」），所以两类证据都要。

本文件分四组：

1. **静态**：`backend/**` 不 import 入口、不按名读入口模块、不覆盖生产函数、
   各域不再有 `_owner` / `_name` / `_call` / `install`；
2. **运行期所有权**：状态只在服务实例字段上；入口无独立业务状态；
   在 load/reset 之后对象同一性仍成立（R02.7 的「load/reset 单一所有者」）；
3. **运行期反向调用**：只导入下层模块的子进程里入口不进 `sys.modules`；
   下层模块对象不持有入口模块或其函数对象；
4. **运行期生产执行**：经真实 HTTP / lifespan 激活查询、签到、监控、用量四个域，
   由 fake 记录调用 —— 证明依赖真的被生产路径取用（不是静态零命中）。

R04-e/f 的注入约定（与 R04-c/d 的 `_build_key_deps` 一致，见 e-report/f-report）：
各域依赖集合的字段是 `lambda: <入口兼容名>`，取用时现读。因此本文件对
「反向调用」的判据是**入口模块对象与入口业务状态不被下层持有**，而不是
「入口一个兼容函数都不许被调到」—— 兼容转发本身有显式调用者清单（见
`test_py07_thin_entry_system.py` 的转发快照）。
"""

import ast
import asyncio
import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

import backend.checkin as checkin_domain
import backend.monitor as monitor_domain
import backend.query as query_domain
import backend.services.health as health_service
import backend.services.keys as keys_service
import backend.services.usage as usage_service
import backend.usage_schedule as usage_domain
import balance_server as bs

ROOT = Path(bs.__file__).resolve().parent
BACKEND = ROOT / 'backend'


# ═══════════════════════════════════════════════════════════════════════════
# 1. 静态：下层不 import 入口、不按名读入口、不覆盖生产函数
# ═══════════════════════════════════════════════════════════════════════════


def _call_name(node) -> str:
	func = node.func
	if isinstance(func, ast.Name):
		return func.id
	if isinstance(func, ast.Attribute):
		return func.attr
	return ''


# R05：入口里唯一允许出现 `getattr(<对象>, <字符串>)` 的对象是**本模块组装的路径绑定器**
# （`backend.runtime.PathBinder`）。它的取值域由 `backend.runtime.FILE_KEYS` 闭合，
# 拿不到模块/服务/业务状态；白名单按**对象**判定，不是按函数名或参数名放行。
_PATH_BINDER_NAMES = {'binder'}


def test_R04_静态_下层不import入口也不动态反向取名字():
	"""`backend/**` 不得 import 入口，也不得按名字从入口取对象（`getattr`/`_name`/`_call`）。

	比 `test_py07_thin_entry_system` 的静态扫描更严：那份只扫 import / import_module /
	`__import__` / `sys.modules` 下标（因此 `getattr(bs, 'x')` 完全逃过，S02 就是这样
	「绿着」的）。这里把**按名字读取入口模块**的形态逐类扫出来：

	  · `import balance_server` / `from balance_server import ...` / `import_module(...)`
	    / `__import__(...)` / `sys.modules['balance_server']`；
	  · `getattr(<入口>, '<name>')`、`globals()['balance_server']` 这类动态取名字；
	  · 残留的域 `_owner` / `_name` / `_call` / `install(owner)` 机制。

	静态命中**逐条分类**：本用例要求清单为空（R04-e/f 后这些机制已整体删除），
	但「静态为零」不等于通过 —— 见下面第 3、4 组运行期用例。
	"""
	hits: list[str] = []
	for path in sorted(BACKEND.rglob('*.py')):
		tree = ast.parse(path.read_text(encoding='utf-8'))
		rel = path.relative_to(ROOT).as_posix()
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				for alias in node.names:
					if 'balance_server' in alias.name:
						hits.append(f'{rel}:{node.lineno} import {alias.name}')
			elif isinstance(node, ast.ImportFrom):
				if node.module and 'balance_server' in node.module:
					hits.append(f'{rel}:{node.lineno} from {node.module}')
			elif isinstance(node, ast.Call) and _call_name(node) in {'import_module', '__import__'}:
				for arg in node.args:
					if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and 'balance_server' in arg.value:
						hits.append(f'{rel}:{node.lineno} {_call_name(node)}({arg.value!r})')
			elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
				if isinstance(node.slice.value, str) and 'balance_server' in node.slice.value:
					hits.append(f'{rel}:{node.lineno} 下标引用 {node.slice.value!r}')
			elif isinstance(node, ast.Call) and _call_name(node) == 'getattr':
				# 动态按名读取：第一个实参是入口模块名/入口模块对象的形态
				args = node.args
				if len(args) >= 2 and isinstance(args[1], ast.Constant) and isinstance(args[1].value, str):
					first = args[0]
					text = ast.unparse(first)
					if 'balance_server' in text or text in {'bs', 'entry', 'owner'}:
						hits.append(f'{rel}:{node.lineno} getattr({text}, {args[1].value!r})')
	assert hits == [], f'下层出现反向入口依赖（含动态取名字）：{hits}'


@pytest.mark.parametrize('module_name', [
	'backend.query', 'backend.checkin', 'backend.monitor', 'backend.usage_schedule',
	'backend.upstream', 'backend.app', 'backend.services.keys',
])
def test_R04_静态_各域不再有owner安装链(module_name):
	"""四个域 + upstream + app：`_owner` / `_owner_attr` / `_name` / `_call` / `install` 全部删除。

	R04-c 删了 upstream 的，R04-e 删了 query/checkin/monitor/usage_schedule 的，
	R04-f 删了 `TaskRegistry.owner` / `bind` / `_live_tasks`。这里逐模块核对，
	避免「改名不删」或「留下未被调用的旧链」。
	"""
	module = __import__(module_name, fromlist=['x'])
	for absent in ('_owner', '_owner_attr', '_name', '_call', 'install'):
		assert not hasattr(module, absent), f'{module_name} 仍有 {absent}（owner 安装链未删除）'


def test_R04_静态_没有生产函数覆盖也没有第二个万能入口():
	"""入口不得覆盖下层生产函数；不得有 `get(name)` 式的万能取用口。

	两件事：
	  1. 组装块不做 `module.func = <proxy>` 形态的**生产函数覆盖**（R04-d 删除的
	     `_install_entry_hooks` 就是这种形态）；
	  2. 组合层不暴露 `runtime.get(name)` / `service_of(name)` 之类的字符串取用口。

	R05 形状变化（`_wire_runtime_services` 的 `_bind_paths` 用 `getattr(binder, name)` 把
	依赖集合的路径字段改指该 app 的 `PathBinder`）需要把第 2 条判定写准：**白名单只看
	「取用的对象」是不是受控的路径绑定器**，不看函数名或参数名 ——
	  · 允许：`getattr(<PathBinder 实例>, <路径字段名>)`（参数名形如 `_file`/`root`，
	    取值域被 `PathBinder.FILE_KEYS` 闭合，拿不到模块/服务/业务状态）；
	  · 仍然禁止：对**模块对象**（`backend.*`、`balance_server`、入口别名）做
	    `getattr(..., <字符串>)` —— 那才是「第二个万能入口」。
	下面按 AST 核对第一个实参的类型，白名单不是「跳过这个函数名」。
	"""
	src = Path(bs.__file__).read_text(encoding='utf-8')
	tree = ast.parse(src)

	# 1) 生产函数覆盖：`<lower>.<attr> = ...` 形态的模块级赋值（白名单：兼容别名指向同一对象）
	lower_aliases = {
		'anyrouter_provider', 'agentrouter_provider', 'newapi_provider', 'upstream',
		'keys_service', 'usage_service', 'health_service', 'checkin_domain', 'query_domain',
		'monitor_domain', 'usage_domain', 'accounts_repo', 'sites_repo', 'settings_repo',
		'accounts_service', 'auth_service', 'static_site_domain', 'system_domain', 'app_factory',
	}
	overwrites = []
	for node in ast.walk(tree):
		if not isinstance(node, ast.Assign):
			continue
		for target in node.targets:
			if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
				if target.value.id in lower_aliases:
					overwrites.append(f'{target.value.id}.{target.attr} = ...')
	assert overwrites == [], f'入口覆盖了下层生产函数/属性：{overwrites}'

	# 2) 万能取用口：两种**真正的按名取用**形态（R05 把判定写准，白名单不是「跳过函数名」）：
	#    a) `getattr(<任意对象>, <非字面量>)` —— 属性名来自变量/参数，这才是万能入口
	#       （`def get(name): return getattr(obj, name)`）；
	#    b) `getattr(<模块对象>, <字符串>)` —— 按名从模块取对象，即「第二个万能入口」。
	#    固定属性读（`getattr(runtime, 'tasks')`、`getattr(app, 'state')`）不是按名取用：
	#    属性名是字面量、对象是 runtime/app 实例，取值域不开放。
	_MODULE_ALIASES = lower_aliases | {
		'checkin_domain', 'query_domain', 'monitor_domain', 'usage_domain',
		'runtime_mod', 'json_store', 'auth_api', 'app_factory', 'cfg',
		# 入口模块自身的别名/回读形态：`getattr(bs, ...)` / `getattr(balance_server, ...)`
		# 是「第二个万能入口」的典型，必须同样命中（R04.2 禁止按名回读入口）。
		'bs', 'balance_server', 'sys', 'owner', '_mod', '_owner',
	}

	def _is_controlled_path_binder(node) -> bool:
		"""第一个实参是否为本模块组装的路径绑定器（`PathBinder`，取值域闭合于 FILE_KEYS）。"""
		if isinstance(node, ast.Name):
			return node.id in _PATH_BINDER_NAMES
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
			return node.func.id == 'PathBinder'
		return False

	def _base_object_name(node):
		"""剥掉 `getattr(x, 'a')` 嵌套，返回最内层被取属性的对象名（拿不到就 None）。"""
		if isinstance(node, ast.Name):
			return node.id
		if isinstance(node, ast.Call) and _call_name(node) == 'getattr' and node.args:
			return _base_object_name(node.args[0])
		return None

	def _dynamic_reads(func_node) -> list[str]:
		hits = []
		for n in ast.walk(func_node):
			if not isinstance(n, ast.Call) or _call_name(n) != 'getattr' or len(n.args) < 2:
				continue
			target, attr = n.args[0], n.args[1]
			if _is_controlled_path_binder(target):
				# 受控例外：取值域闭合于 `PathBinder.FILE_KEYS` 的路径绑定器。
				continue
			if not (isinstance(attr, ast.Constant) and isinstance(attr.value, str)):
				# (a) 属性名不是字面量 → 动态按名取用
				hits.append(f'{func_node.name}: getattr({ast.unparse(target)}, <非字面量>)')
				continue
			base = _base_object_name(target)
			if base in _MODULE_ALIASES:
				# (b) 对模块对象按名字取属性
				hits.append(f'{func_node.name}: getattr({ast.unparse(target)}, {attr.value!r})')
		return hits

	dynamic_hits: list[str] = []
	for node in ast.walk(tree):
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			dynamic_hits.extend(_dynamic_reads(node))
	assert dynamic_hits == [], f'入口出现按名取用的万能口：{dynamic_hits}'
	# 下层也不许有：`Runtime.get(name)` 形态（R04.1 明确禁止）
	for path in sorted(BACKEND.rglob('*.py')):
		tree2 = ast.parse(path.read_text(encoding='utf-8'))
		for node in ast.walk(tree2):
			if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ('get', 'get_service', 'get_object'):
				params = [a.arg for a in node.args.args]
				if any(p in ('name', 'key') for p in params) and 'getattr(' in ast.unparse(node):
					raise AssertionError(
						f'{path.relative_to(ROOT).as_posix()}:{node.lineno} 出现万能 get(name) 取用口'
					)


# ═══════════════════════════════════════════════════════════════════════════
# 2. 运行期所有权：状态只在服务实例字段上；load/reset 后仍成立
# ═══════════════════════════════════════════════════════════════════════════


def test_R04_运行期_单一权威所有者在load_reset后仍成立(monkeypatch, tmp_path):
	"""每个域的状态对象只有一份，且 load/reset 之后**对象同一性不变**（不重绑）。

	R02.7 的「load/reset 就地更新权威容器」在 R04-e 迁实例后必须继续成立：
	持有者（服务实例字段）与读写者看到的是同一个 dict / Lock 对象。
	"""
	# 入口不再有独立业务状态（S06）
	for absent in ('checkin_state', 'anyrouter_checkin_state', 'newapi_checkin_states',
	               'checkin_settings', 'monitor_state', '_waf_pass_cache', '_balances_query_lock',
	               '_background_tasks', '_sites_repo' if False else 'no_such_name'):
		if absent == 'no_such_name':
			continue
		assert not hasattr(bs, absent), f'入口仍持有独立业务状态：{absent}'

	# 状态对象同一性：load/reset 前后是同一个对象
	svc = bs._checkin_service()
	before = svc.checkin_state
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	checkin_domain.load_checkin_state(svc)
	checkin_domain.save_checkin_state(svc)
	assert svc.checkin_state is before, 'load/save 不得重绑签到状态 dict'

	a_before = svc.anyrouter_state
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	checkin_domain.load_anyrouter_checkin_state(svc)
	assert svc.anyrouter_state is a_before, 'load 不得重绑 AnyRouter 状态 dict'

	container_before = svc.newapi_states
	site = bs.NewapiSite(id='r04-owner', label='O', domain='https://o.example')
	checkin_domain.newapi_state(site, svc)
	assert svc.newapi_states is container_before, '站点状态容器不得被重绑'

	settings_before = svc.settings
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	bs.load_checkin_settings()
	bs.save_checkin_settings()
	assert svc.settings is settings_before, 'load/save 不得重绑签到设置 dict'

	query_svc = bs._query_service()
	lock_before = query_svc.balances_query_lock
	cache_before = query_svc.waf_pass_cache
	usage_domain.run_usage_key_migration()
	assert query_svc.balances_query_lock is lock_before
	assert query_svc.waf_pass_cache is cache_before

	monitor_svc = bs._monitor_service()
	monitor_before = monitor_svc.monitor_state
	usage_service.reset_cache()
	health_service.reset_cache()
	assert monitor_svc.monitor_state is monitor_before, '监控运行态不得被重绑'

	# keys 服务（R04-b/d）同样是实例字段，load/reset 就地更新
	keys_svc = bs._keys_service()
	assert keys_svc.keys_cache.items is keys_service.keys_cache.items
	keys_svc.reset_keys_list_cache()
	assert keys_svc.keys_cache.items is keys_service.keys_cache.items


def test_R04_运行期_各域服务实例是同一对象且依赖已注入():
	"""组合层取到的服务实例就是模块默认实例，依赖集合非空（组装真的跑了）。"""
	assert bs._query_service() is query_domain.default_service()
	assert bs._monitor_service() is monitor_domain.default_service()
	assert bs._checkin_service() is checkin_domain.default_service()
	# 用量域没有自己的可变业务状态，服务实例只承载依赖集合
	assert usage_domain.default_service().deps is usage_domain.deps_of()
	for name, deps in (
		('query', query_domain.deps_of()),
		('checkin', checkin_domain.deps_of()),
		('monitor', monitor_domain.deps_of()),
		('usage', usage_domain.deps_of()),
	):
		assert deps is not None, f'{name} 域依赖未注入'
		missing = [slot for slot in deps.__slots__ if getattr(deps, slot) is None]
		assert missing == [], f'{name} 域依赖缺字段：{missing}'


# ═══════════════════════════════════════════════════════════════════════════
# 3. 运行期反向调用：下层不持有入口模块 / 入口函数对象
# ═══════════════════════════════════════════════════════════════════════════


def test_R04_运行期_只导入下层时入口不进sys_modules且下层不持有入口对象():
	"""子进程只导入下层模块：入口不进 `sys.modules`，下层也不持有入口模块/入口函数对象。

	这是「无动态反向调用」的**运行期**证据：静态 AST 看不到 `getattr` 与运行期赋值，
	所以这里在下层模块的命名空间里逐个检查有没有对象 `is balance_server`
	或其 `__module__ == 'balance_server'`。
	"""
	code = (
		'import sys, json;'
		'import backend.query, backend.checkin, backend.monitor, backend.usage_schedule,'
		' backend.upstream, backend.app, backend.services.keys, backend.services.usage,'
		' backend.services.health;'
		'entry = sys.modules.get("balance_server");'
		'mods = {n: m for n, m in sys.modules.items() if n.startswith("backend.")};'
		'held = [];'
		'\nfor name, mod in mods.items():'
		'\n    for attr, value in vars(mod).items():'
		'\n        if value is entry and entry is not None:'
		'\n            held.append(f"{name}.{attr}")'
		'\n        elif callable(value) and getattr(value, "__module__", "") == "balance_server":'
		'\n            held.append(f"{name}.{attr}")'
		'\nprint(json.dumps({"loaded": entry is not None, "held": held}))'
	)
	proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], cwd=str(ROOT),
	                      capture_output=True, text=True, timeout=300)
	assert proc.returncode == 0, proc.stderr[-3000:]
	report = json.loads(proc.stdout.strip().splitlines()[-1])
	assert report == {'loaded': False, 'held': []}, f'下层仍持有入口：{report}'


def test_R04_运行期_组合层注入的是依赖而非入口模块():
	"""各域依赖集合的字段是**取用回调**，不是入口模块对象，也不是入口模块的字典。

	R04.2 禁止「保存入口模块、sys.modules、捕获入口业务状态的 lambda」：
	这里逐字段核对字段值既不是模块，也不是 dict/list（入口业务状态），而是可调用对象。
	"""
	for name, deps in (
		('query', query_domain.deps_of()),
		('checkin', checkin_domain.deps_of()),
		('monitor', monitor_domain.deps_of()),
		('usage', usage_domain.deps_of()),
	):
		for slot in deps.__slots__:
			value = getattr(deps, slot)
			assert callable(value), f'{name}.{slot} 不是取用回调：{type(value)}'
			assert not inspect.ismodule(value), f'{name}.{slot} 保存了模块对象：{value}'
			assert not isinstance(value, (dict, list, set)), f'{name}.{slot} 保存了入口业务状态容器'


# ═══════════════════════════════════════════════════════════════════════════
# 4. 运行期生产执行：经真实 HTTP / lifespan 激活各域，由 fake 记录调用
# ═══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def r04_env(tmp_path, monkeypatch):
	"""R04 门槛夹具：数据文件全部指到 tmp_path，上游全部替换成记录器。"""
	from tests.test_py07_routes_static import apply_py07_env

	apply_py07_env(tmp_path, monkeypatch)
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()


def test_R04_运行期_查询域经真实HTTP取用注入依赖(r04_env, monkeypatch):
	"""`POST /api/query` 的真实 HTTP 分发必须命中**注入依赖**（fake 记录调用）。

	证明「静态零命中」之外的生产执行：请求经中间件与路由进入
	`backend.query.query`，它从 `QueryDeps` 取 `_get_waf_cookies_if_needed` 与
	`query_balance`，两者都是组合层注入的取用回调。
	"""
	from tests.test_py07_routes_static import _req, auth_headers, run_http

	calls: list = []

	async def fake_waf():
		calls.append('waf')
		return {'acw_tc': 'r04'}

	async def fake_balance(acc, waf):
		calls.append(('balance', acc.name))
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.5, 'username': 'u'}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', fake_waf)
	monkeypatch.setattr(bs, 'query_balance', fake_balance)
	h = auth_headers()

	async def scenario(http):
		return await _req(http, 'post', '/api/query', headers=h, step='POST /api/query',
		                  json={'accounts': [{'name': 'r04', 'cookies': {}, 'api_user': '1'}]})

	resp = run_http(scenario)
	assert resp.status_code == 200, resp.text
	assert calls == ['waf', ('balance', 'r04')], f'注入依赖未被生产路径取用：{calls}'
	body = resp.json()
	assert body['summary']['success_count'] == 1


def test_R04_运行期_签到域经真实HTTP取用注入依赖(r04_env, monkeypatch):
	"""`POST /api/anyrouter/checkin/start` 经真实 HTTP 进入 `backend.checkin`，
	从 `CheckinDeps` 取任务体与上游依赖，状态写进**签到服务实例**。"""
	from tests.test_py07_routes_static import _req, auth_headers, run_http

	calls: list = []

	async def fake_waf():
		calls.append('waf')
		return {'acw_tc': 'r04'}

	async def fake_sign_in(acc, waf):
		calls.append(('sign_in', acc.name))
		return {'name': acc.name, 'success': True, 'message': '签到成功'}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', fake_waf)
	monkeypatch.setattr(bs, 'sign_in', fake_sign_in)
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [bs.AccountItem(name='c', cookies={}, api_user='1')])
	h = auth_headers()

	async def scenario(http):
		start = await _req(http, 'post', '/api/anyrouter/checkin/start', headers=h, step='start')
		assert start.json()['success'] is True
		task = bs._checkin_service().anyrouter_state['task']
		await asyncio.wait_for(task, timeout=10)
		return await _req(http, 'get', '/api/anyrouter/checkin/status', headers=h, step='status')

	resp = run_http(scenario)
	assert resp.status_code == 200
	status = resp.json()['status']
	assert status['signed'] == 1, status
	assert calls == ['waf', ('sign_in', 'c')], f'注入依赖未被生产路径取用：{calls}'
	# 状态写在服务实例字段上（入口没有第二份）
	assert bs._checkin_service().anyrouter_state['accounts']['c']['status'] == 'signed'


def test_R04_运行期_监控域经真实HTTP取用注入依赖且状态归服务实例(r04_env, monkeypatch):
	"""监控 start/status 经真实 HTTP；监控循环从 `MonitorDeps` 取 `_spawn` /
	`monitor_loop` / `query_balance`，运行态写在 `MonitorService.monitor_state`。"""
	from tests.test_py07_routes_static import _req, auth_headers, run_http

	calls: list = []

	async def fake_loop(config):
		calls.append('loop')

	async def fake_balance(acc, waf):
		calls.append(('balance', acc.name))
		return {'name': acc.name, 'success': True, 'quota': 5.0, 'used': 0.0, 'username': 'u'}

	monkeypatch.setattr(bs, 'monitor_loop', fake_loop)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', lambda: _async({'acw_tc': 'r04'}))
	monkeypatch.setattr(bs, 'query_balance', fake_balance)
	h = auth_headers()
	body = {'accounts': [], 'email': {'smtp_server': 's', 'email_user': 'u', 'email_pass': 'p', 'email_to': 'e'}}

	async def scenario(http):
		start = await _req(http, 'post', '/api/monitor/start', headers=h, step='start', json=body)
		status = await _req(http, 'get', '/api/monitor/status', headers=h, step='status')
		stop = await _req(http, 'post', '/api/monitor/stop', headers=h, step='stop')
		return start, status, stop

	start, status, stop = run_http(scenario)
	assert start.json()['success'] is True
	assert status.json()['running'] is True, status.json()
	assert stop.json()['success'] is True
	assert calls == ['loop'], f'注入依赖未被生产路径取用：{calls}'
	# 运行态在服务实例字段上，且停止后复位
	assert bs._monitor_service().monitor_state['running'] is False
	assert bs._monitor_service().monitor_state['task'] is None


def test_R04_运行期_用量域经真实HTTP取用注入依赖且快照合并不覆盖(r04_env, monkeypatch):
	"""用量三条路由经真实 HTTP 分发到 `backend.usage_schedule`；快照走注入依赖，
	「合并而非覆盖」与 `used0` 语义保持。"""
	from tests.test_py07_routes_static import _req, auth_headers, run_http

	today = __import__('datetime').datetime.now().strftime('%Y-%m-%d')
	# 已有当天基线（模拟 Login 签到已增量写入）：快照必须合并，不能覆盖 used0
	usage_service.save_usage_data({today: {'agentrouter:a': {'used': 9.0, 'quota': 5.0, 'used0': 3.0, 'tier': 'public'}}})
	usage_service.reset_cache()

	calls: list = []

	async def fake_waf():
		calls.append('waf')
		return None  # WAF 失败 → 跳过 anyrouter 部分，只跑站点

	site = bs.NewapiSite(id='r04u', label='R04U', domain='https://r04u.example')
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', r04_env / 'sites.json')
	(r04_env / 'sites.json').write_text(json.dumps([site.model_dump()]), encoding='utf-8')
	bs.save_newapi_accounts(site, [bs.NewapiAccountItem(name='n', access_token='t', user_id='1')])

	async def fake_balance_newapi(s, acc):
		calls.append(('site', s.id, acc.name))
		return {'name': acc.name, 'success': True, 'quota': 7.0, 'used': 2.0}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', fake_waf)
	monkeypatch.setattr(bs, 'query_balance_newapi', fake_balance_newapi)
	h = auth_headers()

	async def scenario(http):
		snap = await _req(http, 'post', '/api/usage/snapshot', headers=h, step='snapshot')
		today_resp = await _req(http, 'get', '/api/usage/today', headers=h, step='today')
		history = await _req(http, 'get', '/api/usage/history', headers=h, step='history')
		return snap, today_resp, history

	snap, today_resp, history = run_http(scenario)
	assert snap.json()['success'] is True
	assert calls == ['waf', ('site', 'r04u', 'n')], f'注入依赖未被生产路径取用：{calls}'
	assert today_resp.json()['baseline']['agentrouter:a'] == 3.0, 'used0 基线不得被快照覆盖'
	day = history.json()['history'][today]
	assert day['r04u:n']['used'] == 2.0 and day['r04u:n']['used0'] == 2.0
	assert day['agentrouter:a']['used'] == 9.0, '合并而非覆盖：已有条目保留'


def test_R04_运行期_startup经lifespan激活三域(r04_env, monkeypatch):
	"""真实 lifespan 启动：startup 编排取用注入依赖，三套签到状态归服务实例。

	`_startup_event_impl` 不再直接读入口模块级状态（那些对象已不存在），
	而是调各域服务；这里用记录器核对调用顺序与目标。
	"""
	order: list = []

	def record(name, value):
		def _f(*args, **kwargs):
			order.append(name)
			return value
		return _f

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', record('sessions', None))
	monkeypatch.setattr(bs, 'load_keys_list_cache', record('keys', None))
	monkeypatch.setattr(bs, 'load_checkin_settings', record('settings', None))
	monkeypatch.setattr(bs, 'load_checkin_state', record('checkin_state', None))
	monkeypatch.setattr(bs, 'load_anyrouter_checkin_state', record('anyrouter_state', None))
	monkeypatch.setattr(usage_domain, 'startup_snapshot_tasks', record('snapshot_tasks', '2026-09-28'))

	async def fake_startup_checkin(today):
		order.append(('startup_checkin', today))

	monkeypatch.setattr(checkin_domain, 'startup_checkin_tasks', fake_startup_checkin)
	spawned: list = []

	def fake_spawn(coro):
		spawned.append(getattr(coro, '__name__', repr(coro)))
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', fake_spawn)

	async def scenario():
		async with bs._lifespan(bs.app):
			pass

	asyncio.run(scenario())
	# 顺序与迁移前逐字一致：迁移 → 会话缓存 → 密钥缓存 → 用量侧启动 → 签到设置/状态 → 补签
	assert order[0] == 'sessions', order
	assert order[1] == 'keys', order
	assert order[2] == 'snapshot_tasks', order
	assert order[3] == 'settings', order
	assert order[4] == 'checkin_state', order
	assert order[5] == 'anyrouter_state', order
	assert order[6] == ('startup_checkin', '2026-09-28'), order
	assert spawned == ['daily_checkin_scheduler'], spawned


def _async(value):
	async def _f(*args, **kwargs):
		return value

	return _f
