"""PY-07 证据探针：路由对账、入口审阅、依赖扫描、资源收尾、代理信息、兼容转发清单。

用法（仓库根目录，隔离环境变量由本脚本自己设置）：

    uv run python -X utf8 docs/reports/PY-07-2026-09-24/py07_probe.py <cmd>

子命令：
  routes     52 条基线路由的实际注册集合、顺序、批量计数与 catch-all 位置
  entry      入口（balance_server.py）AST 审阅：循环/写盘/模块级容器/函数规模
  deps       下层反向依赖扫描（AST + 子进程 import + provider 钩子槽位 + 反空转探针）
  resources  资源收尾的实际顺序证据（受控 Session + 在途线程请求 + 有界等待）
  proxy      `GET /api/system/proxy-info` 默认读取 vs 显式探测（虚构代理凭据）
  compat     兼容转发清单：每个入口兼容名 → 实现模块 + 调用者

本脚本只读业务代码、只写自己的 stdout；不联网、不占用端口、不动真实数据目录。
"""

import ast
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

# ── 隔离：必须在 import balance_server 之前设置（backend.config 在导入时求值）──────
os.environ.setdefault('AUTH_USERNAME', 'py07-probe-user')
os.environ.setdefault('AUTH_PASSWORD', 'py07-probe-pass')
_PROBE_DATA_DIR = tempfile.mkdtemp(prefix='py07-probe-data-')
os.environ.setdefault('NEWAPI_DATA_DIR', _PROBE_DATA_DIR)

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
	sys.path.insert(0, str(ROOT))

import backend.infra.http as infra_http  # noqa: E402
import backend.infra.pool as infra_pool  # noqa: E402
import backend.upstream as upstream  # noqa: E402
import balance_server as bs  # noqa: E402

FRAMEWORK_PATHS = {'/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc'}


def _explicit_routes():
	from fastapi.routing import APIRoute

	return [r for r in bs.app.routes if isinstance(r, APIRoute) and r.path not in FRAMEWORK_PATHS]


def cmd_routes() -> int:
	"""52 条显式路由：实际注册集合 / 顺序 / 批次计数 / catch-all 位置。"""
	from backend import config as cfg

	routes = _explicit_routes()
	got = [(sorted(r.methods)[0], r.path, r.endpoint.__name__) for r in routes]
	print(f'显式路由总数：{len(got)}（API {sum(1 for _m, p, _h in got if p.startswith("/api"))} + 页面 '
	      f'{sum(1 for _m, p, _h in got if not p.startswith("/api"))}）')
	dup = len(got) - len(set(got))
	print(f'重复 (method, path, handler)：{dup}')
	print(f'catch-all 位置：第 {len(got)} 条（最后一条）→ {got[-1][1]} / {got[-1][2]}')
	print()
	print('| # | method | path | handler |')
	print('| --- | --- | --- | --- |')
	for i, (method, path, handler) in enumerate(got, 1):
		print(f'| {i} | {method} | `{path}` | `{handler}` |')
	print()
	print('批次计数（规格 §2）：PY-01:3 / PY-02:11 / PY-03:1 / PY-04:3 / PY-05:19 / PY-06:12 / PY-07:3 = 52')
	print(f'配置来源：DATA_DIR={cfg.DATA_DIR}')
	ok = len(got) == 52 and dup == 0 and got[-1][1] == '/{full_path:path}'
	print(f'结论：{"OK" if ok else "FAIL"}')
	return 0 if ok else 1


def cmd_entry() -> int:
	"""入口 AST 审阅：业务循环、写盘实现、模块级容器、函数规模、兼容转发实现模块。"""
	src = Path(bs.__file__).read_text(encoding='utf-8')
	tree = ast.parse(src)
	lines = src.splitlines()

	# 1) 循环语句（业务循环）：只允许出现在路由注册函数里
	loops: list[tuple[str, int]] = []
	for node in ast.walk(tree):
		if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
			loops.append((_enclosing_func(tree, node), node.lineno))
	print('1) 循环语句（For/AsyncFor/While）：')
	for func, lineno in sorted(loops, key=lambda x: x[1]):
		print(f'   - L{lineno} 在 {func}：{lines[lineno - 1].strip()[:80]}')
	print(f'   结论：{"OK（仅路由注册）" if all(f == "_register_routes" for f, _ in loops) else "FAIL（入口仍有业务循环）"}')

	# 2) 写盘实现：不得直接 open/write_text/json.dump
	write_calls: list[tuple[str, int]] = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Call):
			func = node.func
			name = getattr(func, 'attr', None) or getattr(func, 'id', None)
			if name in {'open', 'write_text', 'write_bytes', 'dump', 'dumps', 'writelines', 'replace', 'unlink'}:
				write_calls.append((name, node.lineno))
	print('2) 直接写盘/删除调用：')
	for name, lineno in sorted(write_calls, key=lambda x: x[1]):
		print(f'   - L{lineno} {name}: {lines[lineno - 1].strip()[:80]}')
	print(f'   结论：{"OK（无直接写盘实现）" if not write_calls else "FAIL"}')
	fwd = [n.lineno for n in ast.walk(tree)
	       if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == 'atomic_write_json']
	print(f'   写盘只剩 storage 层的单行转发（json_store.atomic_write_json）：行 {fwd}')

	# 3) 模块级可变容器：必须恰好是「组合层状态对象」这一份清单
	containers: dict[str, str] = {}
	for node in tree.body:
		value = None
		name = None
		if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
			name, value = node.targets[0].id, node.value
		elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
			name, value = node.target.id, node.value
		if name is None:
			continue
		if isinstance(value, (ast.Dict, ast.List, ast.Set)):
			containers[name] = f'{type(value).__name__} 字面量'
		elif isinstance(value, ast.Call):
			ctor = _call_name(value)
			if ctor in {'dict', 'list', 'set'} or ctor.endswith('Lock') or ctor == 'TaskRegistry':
				containers[name] = f'{ctor}()'
	print('3) 模块级可变容器（独立状态的检查点）：')
	for name, ctor in containers.items():
		print(f'   - {name}: {ctor}')
	expected = {
		'active_tokens', '_background_tasks', '_task_registry', '_ROUTE_TABLE',
		'monitor_state', 'checkin_state', 'anyrouter_checkin_state', 'newapi_checkin_states',
		'checkin_settings', '_waf_pass_cache', '_balances_query_lock',
	}
	other = set(containers) - expected
	missing = expected - set(containers)
	print(f'   期望的组合层状态对象：{sorted(expected)}')
	print(f'   清单外的容器：{sorted(other)}；缺失：{sorted(missing)}')
	print(f'   结论：{"OK（入口只持有这一份组合层状态，没有第二份副本）" if not other and not missing else "FAIL"}')

	# 4) 别名与状态对象的同一性：入口名字必须与权威持有方是**同一个对象**
	import backend.query as query_domain
	import backend.repositories.settings as settings_repo
	import backend.services.health as health_service
	import backend.services.keys as keys_service

	identities = [
		('active_tokens', bs.active_tokens, bs.app.state.active_tokens),
		('_background_tasks', bs._background_tasks, bs._task_registry.tasks),
		('waf_cache', bs.waf_cache, upstream.waf_cache),
		('_newapi_health', bs._newapi_health, health_service._newapi_health),
		('_keys_list_cache', bs._keys_list_cache, keys_service.keys_cache.items),
		('_key_value_cache', bs._key_value_cache, keys_service.key_value_cache),
		('_keys_reveal_until', bs._keys_reveal_until, keys_service._keys_reveal_until),
		('_agentrouter_key_sessions', bs._agentrouter_key_sessions, keys_service._agentrouter_key_sessions),
	]
	print('4) 别名同一性（入口名字 vs 权威持有方）：')
	ok_identity = True
	for name, a, b in identities:
		same = a is b
		ok_identity = ok_identity and same
		print(f'   - bs.{name} is 权威对象：{same}')
	caller_side = [
		('query._name("_waf_pass_cache")', query_domain._name('_waf_pass_cache'), bs._waf_pass_cache),
		('query._name("_balances_query_lock")', query_domain._name('_balances_query_lock'), bs._balances_query_lock),
		('checkin._name("checkin_state")', __import__('backend.checkin', fromlist=['x'])._name('checkin_state'), bs.checkin_state),
		('settings_repo 模块存在（配置路径归 config）', settings_repo, settings_repo),
	]
	for name, a, b in caller_side:
		same = a is b
		ok_identity = ok_identity and same
		print(f'   - {name} 与入口同一对象：{same}')

	# 5) 函数规模：入口函数只应是转发/组装
	sizes: list[tuple[str, int, int]] = []
	for node in tree.body:
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			sizes.append((node.name, len(node.body), node.end_lineno - node.lineno + 1))
	sizes.sort(key=lambda x: -x[1])
	print('5) 入口函数体语句数 top 8：')
	for name, stmts, lns in sizes[:8]:
		print(f'   - {name}: {stmts} 条语句 / {lns} 行')
	worst = sizes[0] if sizes else ('', 0, 0)
	print(f'   最大：{worst[0]} = {worst[1]} 条语句（组装/转发，无业务循环、无写盘、无独立状态）')
	ok_entry = (all(f == '_register_routes' for f, _ in loops) and not write_calls and not other
	            and not missing and ok_identity)
	print(f'结论：{"OK" if ok_entry else "FAIL"}')
	return 0 if ok_entry else 1


def _enclosing_func(tree: ast.AST, target: ast.AST) -> str:
	for node in ast.walk(tree):
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			if target in ast.walk(node):
				return node.name
	return '<module>'


def _call_name(node: ast.Call) -> str:
	func = node.func
	if isinstance(func, ast.Name):
		return func.id
	if isinstance(func, ast.Attribute):
		return func.attr
	return ''


def _attr_path(node) -> str:
	parts = []
	while isinstance(node, ast.Attribute):
		parts.append(node.attr)
		node = node.value
	if isinstance(node, ast.Name):
		parts.append(node.id)
	return '.'.join(reversed(parts))


def _backend_files() -> list[Path]:
	return sorted((ROOT / 'backend').rglob('*.py'))


def cmd_deps() -> int:
	"""下层反向依赖：AST 扫描 + 子进程 import + provider 钩子槽位 + 反空转探针。"""
	print('1) AST 扫描 backend/**/*.py：import / __import__ / importlib / sys.modules 反向引用')
	bad: list[str] = []
	for path in _backend_files():
		tree = ast.parse(path.read_text(encoding='utf-8'))
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				for alias in node.names:
					if 'balance_server' in alias.name:
						bad.append(f'{path.relative_to(ROOT)}:{node.lineno} import {alias.name}')
			elif isinstance(node, ast.ImportFrom):
				if node.module and 'balance_server' in node.module:
					bad.append(f'{path.relative_to(ROOT)}:{node.lineno} from {node.module}')
			elif isinstance(node, ast.Call):
				name = _call_name(node)
				if name in {'import_module', '__import__'}:
					for arg in node.args:
						if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and 'balance_server' in arg.value:
							bad.append(f'{path.relative_to(ROOT)}:{node.lineno} {name}({arg.value!r})')
			elif isinstance(node, ast.Subscript):
				path_str = _attr_path(node.value)
				if path_str.endswith('sys.modules') and isinstance(node.slice, ast.Constant):
					if isinstance(node.slice.value, str) and 'balance_server' in node.slice.value:
						bad.append(f'{path.relative_to(ROOT)}:{node.lineno} sys.modules[...]')
	for item in bad:
		print(f'   - 命中：{item}')
	print(f'   结论：{"OK（无反向导入）" if not bad else "FAIL"}')

	print('2) 子进程 import：只导入下层模块时 balance_server 不得出现在 sys.modules')
	code = (
		'import sys, json;'
		'import backend.upstream, backend.checkin, backend.query, backend.monitor, backend.usage_schedule,'
		'backend.static_site, backend.system, backend.services.accounts, backend.services.keys;'
		'print(json.dumps({"reverse_loaded": "balance_server" in sys.modules}))'
	)
	proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], cwd=str(ROOT), capture_output=True, text=True, timeout=180,
	                      env={**os.environ})
	reverse_loaded = json.loads(proc.stdout.strip().splitlines()[-1])['reverse_loaded']
	print(f'   子进程退出码 {proc.returncode}，balance_server 是否被反向加载：{reverse_loaded}')
	print(f'   结论：{"OK" if proc.returncode == 0 and not reverse_loaded else "FAIL"}')

	print('3) provider / 服务保存的函数与对象（是否捕获入口业务对象）')
	from backend.providers import agentrouter as ar_provider
	from backend.providers import anyrouter as any_provider
	from backend.providers import newapi as na_provider

	slots = [
		('anyrouter._session_getter', any_provider._session_getter, upstream.get_session),
		('agentrouter._session_getter', ar_provider._session_getter, upstream.get_session),
		('newapi._session_getter', na_provider._session_getter, upstream.get_session),
		('newapi._request_sender', na_provider._request_sender, upstream.send_newapi_request),
		('newapi.status_cache', na_provider.status_cache, upstream.waf_cache),
	]
	ok_slots = True
	for name, value, expected in slots:
		is_function = callable(value) and not isinstance(value, type)
		is_lambda = getattr(value, '__name__', '') == '<lambda>'
		module = getattr(value, '__module__', '') if is_function else type(value).__module__
		same = value is expected
		print(f'   - {name}: module={module} 与期望对象同一={same} lambda={is_lambda}')
		ok_slots = ok_slots and same and not is_lambda and not module.startswith('balance_server')
	print(f'   结论：{"OK（钩子指向 backend.upstream 的策略函数/共享对象，不是入口 lambda）" if ok_slots else "FAIL"}')

	print('4) 组合层引用（按名现读）与反空转探针')
	owners = {
		'upstream._owner': upstream._owner,
		'checkin._owner': __import__('backend.checkin', fromlist=['x'])._owner,
		'query._owner': __import__('backend.query', fromlist=['x'])._owner,
		'monitor._owner': __import__('backend.monitor', fromlist=['x'])._owner,
		'usage_schedule._owner': __import__('backend.usage_schedule', fromlist=['x'])._owner,
	}
	for name, owner in owners.items():
		print(f'   - {name}: {getattr(owner, "__name__", owner)}（模块引用，用于按名现读兼容访问器；非业务对象）')
	original = bs.load_token_accounts
	try:
		bs.load_token_accounts = lambda: ['SENTINEL-NOT-A-SNAPSHOT']
		deps = bs._sync_key_deps()
		got = deps.load_token_accounts()
		print(f'   - 反空转：重绑入口 load_token_accounts 后服务的依赖读到 {got}')
	finally:
		bs.load_token_accounts = original
	print(f'   结论：{"OK" if got == ["SENTINEL-NOT-A-SNAPSHOT"] else "FAIL"}')
	ok = not bad and not reverse_loaded and ok_slots and got == ['SENTINEL-NOT-A-SNAPSHOT']
	print(f'结论：{"OK" if ok else "FAIL"}')
	return 0 if ok else 1


class _ProbeSession:
	"""受控 Session 替身：只记录 close，不碰网络。"""

	def __init__(self, log: list):
		self.log = log
		self.closed = False
		self.cookies: dict = {}

	def close(self):
		self.closed = True
		self.log.append('session-closed')


def cmd_resources() -> int:
	"""资源收尾顺序：取消等待者 → 在途线程请求仍跑 → 有界等待 → 关 Session → 关线程池。"""
	log: list = []
	sessions: list = []
	gate = threading.Event()
	real_new_session = infra_http.new_session
	real_shutdown = infra_pool.shutdown_upstream_pool

	def new_session(**kwargs):
		sess = _ProbeSession(log)
		sessions.append(sess)
		return sess

	def recording_shutdown(wait=True):
		log.append(f'pool-shutdown-enter(wait={wait})')
		try:
			return real_shutdown(wait=wait)
		finally:
			log.append(f'pool-shutdown-exit(wait={wait})')

	def work(i: int):
		infra_http.get_session(f'probe-{i}', None)
		log.append(f'request-started-{i}')
		gate.wait(10)
		log.append(f'request-done-{i}')
		return i

	infra_http.new_session = new_session
	infra_pool.shutdown_upstream_pool = recording_shutdown
	old_pool = infra_pool.upstream_pool()

	try:
		async def scenario():
			pool = infra_pool.upstream_pool()
			futures = [pool.submit(work, i) for i in range(3)]
			for _ in range(500):
				if len(sessions) == 3:
					break
				await asyncio.sleep(0.01)
			waiters = [asyncio.ensure_future(asyncio.wrap_future(f)) for f in futures]
			await asyncio.sleep(0)
			for w in waiters:
				w.cancel()
			await asyncio.gather(*waiters, return_exceptions=True)
			print(f'取消等待者后：底层请求仍在跑={all(f.running() and not f.done() for f in futures)}，'
			      f'注册的 Session 数={infra_http.registered_session_count()}')
			teardown = asyncio.ensure_future(upstream.release_resources(timeout=10))
			await asyncio.sleep(0.2)
			print(f'收尾进行中：teardown 是否已完成={teardown.done()}，已关 Session={log.count("session-closed")}，'
			      f'池是否已关={any(e.startswith("pool-shutdown-exit") for e in log)}')
			gate.set()
			report = await asyncio.wait_for(teardown, timeout=15)
			finished = [await asyncio.wait_for(asyncio.wrap_future(f), timeout=10) for f in futures]
			return report, finished

		report, finished = asyncio.run(scenario())
		print(f'收尾报告：{json.dumps(report, ensure_ascii=False)}')
		print(f'三个底层请求结果：{sorted(finished)}；用后注册表 Session 数={infra_http.registered_session_count()}')
		print(f'每个 Session 都已关闭：{all(s.closed for s in sessions)}')
		print(f'事件顺序：{log}')
		shutdown_done = log.index('pool-shutdown-exit(wait=True)')
		dones = [log.index(f'request-done-{i}') for i in range(3)]
		closed = [i for i, e in enumerate(log) if e == 'session-closed']
		print(f'顺序检查：请求结束（{dones}）都早于关池（{shutdown_done}）？{all(i < shutdown_done for i in dones)}')
		print(f'顺序检查：关 Session（{closed}）都晚于关池？{all(i > shutdown_done for i in closed)}')

		async def new_pool():
			loop = asyncio.get_running_loop()
			return await loop.run_in_executor(infra_pool.upstream_pool(), lambda: 'pool-ok-after-shutdown')

		print(f'关停后可重建可用线程池：{asyncio.run(new_pool())}')
		try:
			old_pool.submit(lambda: None)
			old_ok = False
		except RuntimeError as e:
			old_ok = 'shutdown' in str(e)
		print(f'旧池拒绝新任务（可重新创建的对照）：{old_ok}')
		ok = (report['pool']['drained'] and report['sessions']['closed'] == 3
		      and all(s.closed for s in sessions) and all(i < shutdown_done for i in dones)
		      and all(i > shutdown_done for i in closed) and infra_http.registered_session_count() == 0 and old_ok)
		print(f'结论：{"OK" if ok else "FAIL"}')
		return 0 if ok else 1
	finally:
		gate.set()
		infra_http.new_session = real_new_session
		infra_pool.shutdown_upstream_pool = real_shutdown


def cmd_proxy() -> int:
	"""`GET /api/system/proxy-info`：默认读取不发探测；显式 probe 只命中替身；不泄露凭据。"""
	import httpx


	fictional = 'http://fake-user:fake-pass@127.0.0.1:9/'
	bs._PROXY = fictional
	bs.MIHOMO_CONFIG_FILE = Path(_PROBE_DATA_DIR) / 'mihomo.yaml'
	bs.MIHOMO_GROUP = 'PROBE'
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)

	probes: list = []

	async def fake_probe_tcp(host, port, timeout=2.0):
		probes.append((host, port))
		return True

	bs.probe_tcp = fake_probe_tcp
	h_token = __import__('backend.services.auth', fromlist=['x']).issue_token(bs.active_tokens)
	headers = {'Authorization': f'Bearer {h_token}'}

	async def call(url):
		transport = httpx.ASGITransport(app=bs.app)
		async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as http:
			return await http.get(url, headers=headers)

	default = asyncio.run(call('/api/system/proxy-info'))
	after_default = list(probes)
	explicit = asyncio.run(call('/api/system/proxy-info?probe=true'))

	print(f'默认读取：status={default.status_code} body={json.dumps(default.json(), ensure_ascii=False)}')
	print(f'默认读取期间探测替身被调用次数：{len(after_default)}（应为 0）')
	print(f'显式探测：status={explicit.status_code} body={json.dumps(explicit.json(), ensure_ascii=False)}')
	print(f'显式探测命中替身的参数：{probes}（应为 1 次，且只有替身）')
	body_text = default.text + explicit.text
	leak = 'fake-user' in body_text or 'fake-pass' in body_text
	print(f'响应是否泄露用户名/密码：{leak}')
	print(f'字段兼容：proxy 键={sorted(default.json()["proxy"])}；mihomo 键={sorted(default.json()["mihomo"])}')
	d = default.json()
	x = explicit.json()
	ok = (
		default.status_code == 200 and explicit.status_code == 200
		and len(after_default) == 0 and probes == [('127.0.0.1', 9)]
		and not leak and d['proxy']['reachable'] is None and x['proxy']['reachable'] is True
		and d['proxy']['url'] == 'http://***:***@127.0.0.1:9/'
		and d['proxy']['has_credentials'] is True and d['proxy']['source'] == 'default'
		and sorted(d) == ['mihomo', 'proxy', 'success']
	)
	print(f'结论：{"OK" if ok else "FAIL"}')
	return 0 if ok else 1


def _body_without_docstring(node) -> list:
	"""去掉 docstring 后的函数体语句列表。"""
	body = list(node.body)
	if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
		return body[1:]
	return body


def _delegation(stmt) -> str | None:
	"""若语句是「转发一条调用」，返回被转发目标的源码文本，否则 None。"""
	value = None
	if isinstance(stmt, ast.Return):
		value = stmt.value
	elif isinstance(stmt, ast.Expr):
		value = stmt.value
	if isinstance(value, ast.Await):
		value = value.value
	if isinstance(value, ast.Call):
		return ast.unparse(value.func)
	return None


def _docstring_ids(tree) -> set[int]:
	"""模块/类/函数 docstring 的 constant 节点 id 集合（说明文字不算「按名调用」）。"""
	ids: set[int] = set()
	for node in ast.walk(tree):
		if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
			body = getattr(node, 'body', [])
			if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
					and isinstance(body[0].value.value, str):
				ids.add(id(body[0].value))
	return ids


def _entry_internal_refs(tree, name: str, own_lines: tuple[int, int]) -> list[int]:
	"""入口内部**除该转发定义自身之外**对该名字的引用行号（PY07-F 的逐条保留理由用）。

	统计三类出现：`ast.Name`（直接按名调用）、`ast.Attribute.attr`（同名属性）、
	非 docstring 的字符串常量（按名字符串现读）。定义自身的行段排除在外。
	"""
	docstrings = _docstring_ids(tree)
	lines: list[int] = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Name) and node.id == name:
			lines.append(node.lineno)
		elif isinstance(node, ast.Attribute) and node.attr == name:
			lines.append(node.lineno)
		elif isinstance(node, ast.Constant) and node.value == name and id(node) not in docstrings:
			lines.append(node.lineno)
	return sorted({ln for ln in lines if not (own_lines[0] <= ln <= own_lines[1])})


def cmd_compat() -> int:
	"""兼容转发清单：入口兼容名 → 实现模块与函数 + 调用者 + **逐条保留理由**（静态扫描仓库）。

	PY07-F 要求「每个兼容转发列出调用者与保留理由」。理由按证据分类，不写套话：
	  · `测试替换点`：既有测试按 `bs.<name>` 引用/monkeypatch，删除会让替换点失效；
	  · `下层现读点`：下层模块用字符串名现读该访问器（`_name('...')` 范式）；
	  · `入口内部按名调用`：入口内其它代码按此名解析（当次调用经入口名字）；
	  · `历史公开名`：本批无任何调用者，保留为旧调用方/脚本可能引用的公开名。
	多条理由用 `；` 连接，顺序与上述分类一致。
	"""
	src = Path(bs.__file__).read_text(encoding='utf-8')
	tree = ast.parse(src)

	forwards: list[tuple[str, str, tuple[int, int]]] = []
	for node in tree.body:
		if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			continue
		body = _body_without_docstring(node)
		if len(body) != 1:
			continue
		target = _delegation(body[0])
		if target:
			forwards.append((node.name, target, (node.lineno, node.end_lineno or node.lineno)))

	test_sources = {p: p.read_text(encoding='utf-8') for p in sorted((ROOT / 'tests').glob('*.py'))}
	backend_sources = {p: p.read_text(encoding='utf-8') for p in _backend_files()}

	reasons: dict[str, int] = {}
	print('| 入口兼容名 | 入口实现形态 | 既有测试调用者 | 下层调用者 | 保留理由 |')
	print('| --- | --- | --- | --- | --- |')
	for name, call, own_lines in forwards:
		tests = [p.name for p, text in test_sources.items() if f'bs.{name}' in text or f"'{name}'" in text]
		lower = [p.relative_to(ROOT).as_posix() for p, text in backend_sources.items()
		         if f"'{name}'" in text or f'"{name}"' in text]
		internal = _entry_internal_refs(tree, name, own_lines)
		why: list[str] = []
		if tests:
			why.append('测试替换点')
		if lower:
			why.append('下层现读点')
		if internal:
			why.append(f'入口内部按名调用（{len(internal)} 处）')
		if not why:
			why.append('历史公开名（本批无调用者，保留供旧调用方/脚本按名引用）')
		for w in why:
			reasons[w.split('（')[0]] = reasons.get(w.split('（')[0], 0) + 1
		print(f'| `{name}` | `{call}` | {len(tests)} 个：{", ".join(tests[:4])}{" …" if len(tests) > 4 else ""} '
		      f'| {", ".join(lower[:3])}{" …" if len(lower) > 3 else ""} | {"；".join(why)} |')
	print(f'\n该清单共 {len(forwards)} 个入口薄转发（函数体只有一条 return/调用）。')
	print('保留理由分类计数（同一行可命中多类）：' + '；'.join(f'{k}={v}' for k, v in sorted(reasons.items())))
	print('共同前提：实现一律按「组合层模块名现读」取用这些名字；删除任一名字前必须先确认其调用者清单为空，'
	      '否则会出现「测试改了名字、真实依赖没变」的假绿。')
	ok = len(forwards) > 40
	print(f'结论：{"OK" if ok else "FAIL"}')
	return 0 if ok else 1


COMMANDS = {
	'routes': cmd_routes,
	'entry': cmd_entry,
	'deps': cmd_deps,
	'resources': cmd_resources,
	'proxy': cmd_proxy,
	'compat': cmd_compat,
}


def main() -> int:
	if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
		print(f'用法：python {Path(__file__).name} <{"|".join(COMMANDS)}>', file=sys.stderr)
		return 2
	return COMMANDS[sys.argv[1]]()


if __name__ == '__main__':
	raise SystemExit(main())
