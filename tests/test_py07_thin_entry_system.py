"""PY-07 场景证据（收尾）：薄入口审阅（PY07-F）与代理信息读取/探测（PY07-G）。

PY07-F 的判据不是「字符串里没有 `import balance_server`」，而是：

1. `backend/**/*.py` 的 AST 里没有对入口的 import / `__import__` / `importlib` / `sys.modules`
   反向调用；
2. 只导入下层模块的子进程里 `balance_server` 不出现在 `sys.modules`；
3. **provider / 服务保存的函数与对象不是入口业务对象**：三个 provider 的上下文是
   `ProviderContext` **实例**（R04-c 起，不再是模块级 `_session_getter` /
   `_request_sender` / `status_cache` 全局槽位），共享缓存是同一个 dict，注入的访问器
   按入口名现读；
4. 入口自身没有业务循环、没有直接写盘实现、没有第二份状态副本（模块级容器清单 +
   别名同一性）；
5. 兼容转发**按名现读**（重绑入口名字后服务侧依赖跟着变），所以这些名字不能凭「函数名」
   判断它已经不在依赖链上。

PY07-G 用带虚构用户名/密码的代理地址验证：默认读取**不发探测请求**，显式 `?probe=true`
只命中替身，响应不泄露凭据且字段兼容。
"""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import backend.upstream as upstream
import balance_server as bs
from tests.test_py07_routes_static import _req, apply_py07_env, auth_headers, run_http

ROOT = Path(bs.__file__).resolve().parent
FRAMEWORK_PATHS = {'/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc'}


@pytest.fixture
def py07_env(tmp_path, monkeypatch):
	"""PY-07 本模块夹具：隔离内容见 `apply_py07_env`（同一份实现，避免真就地副本）。"""
	apply_py07_env(tmp_path, monkeypatch)
	yield tmp_path


def _backend_files() -> list[Path]:
	return sorted((ROOT / 'backend').rglob('*.py'))


def _call_name(node) -> str:
	func = node.func
	if isinstance(func, ast.Name):
		return func.id
	if isinstance(func, ast.Attribute):
		return func.attr
	return ''


def test_PY07F_下层无反向导入且只导入下层时不加载入口():
	"""静态 AST 扫描 + 子进程 import：下层对入口没有 import 或等价动态反向调用。"""
	hits: list[str] = []
	for path in _backend_files():
		tree = ast.parse(path.read_text(encoding='utf-8'))
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				for alias in node.names:
					if 'balance_server' in alias.name:
						hits.append(f'{path.name}:{node.lineno} import {alias.name}')
			elif isinstance(node, ast.ImportFrom):
				if node.module and 'balance_server' in node.module:
					hits.append(f'{path.name}:{node.lineno} from {node.module}')
			elif isinstance(node, ast.Call) and _call_name(node) in {'import_module', '__import__'}:
				for arg in node.args:
					if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and 'balance_server' in arg.value:
						hits.append(f'{path.name}:{node.lineno} {_call_name(node)}({arg.value!r})')
			elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
				if isinstance(node.slice.value, str) and 'balance_server' in node.slice.value:
					hits.append(f'{path.name}:{node.lineno} 下标引用 {node.slice.value!r}')
	assert hits == [], f'下层出现反向依赖：{hits}'

	code = (
		'import sys, json;'
		'import backend.upstream, backend.checkin, backend.query, backend.monitor, backend.usage_schedule,'
		'backend.static_site, backend.system, backend.services.accounts, backend.services.keys;'
		'print(json.dumps({"loaded": "balance_server" in sys.modules}))'
	)
	proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], cwd=str(ROOT),
	                      capture_output=True, text=True, timeout=300)
	assert proc.returncode == 0, proc.stderr[-2000:]
	assert json.loads(proc.stdout.strip().splitlines()[-1]) == {'loaded': False}, '导入下层不得连带加载入口'


def test_PY07F_provider与服务保存的对象不是入口业务对象(monkeypatch):
	"""provider 上下文必须是**实例**，且注入的访问器是「按名现读」而非快照（R04-c）。

	迁移前 provider 的钩子是模块级全局槽位（`_session_getter` / `_request_sender` /
	`status_cache`，由 `upstream.configure(owner)` 写入），后创建的 app 会覆盖前一个。
	R04-c 改成 `backend.providers.context.ProviderContext` 实例；本用例断言：
	  ① 三个 provider 各有独立上下文实例，共享缓存在三者之间是**同一个 dict**；
	  ② 入口注入的访问器调用时按入口名字现读（重绑入口名字后 provider 取到新对象）；
	  ③ 组件层模块不再有 `_owner` 反向回读（R04-c 删除）。
	"""
	from backend.providers import agentrouter as ar_provider
	from backend.providers import anyrouter as any_provider
	from backend.providers import context as provider_context
	from backend.providers import newapi as na_provider

	contexts = {
		'anyrouter': any_provider.context,
		'agentrouter': ar_provider.context,
		'newapi': na_provider.context,
	}
	assert all(isinstance(ctx, provider_context.ProviderContext) for ctx in contexts.values())
	assert len({id(ctx) for ctx in contexts.values()}) == 3, '三个 provider 的上下文必须是不同实例'
	assert any_provider.context.status_cache is upstream.waf_cache is na_provider.context.status_cache, (
		'WAF/Turnstile 共享缓存必须是同一个 dict 对象'
	)

	# 入口注入的访问器是**调用时的名字读取**，不是快照：重绑入口名字，provider 取到新对象。
	sentinel = object()
	original = bs._get_cffi_session
	try:
		bs._get_cffi_session = lambda key, proxies=None: sentinel
		assert any_provider.context.get_session('probe') is sentinel, 'provider 上下文拿到了导入期快照'
		assert na_provider.context.get_session('probe') is sentinel
	finally:
		bs._get_cffi_session = original

	# 服务侧依赖同样是「调用时名字读取」：重绑入口名字后依赖跟着变。
	original = bs.load_token_accounts
	try:
		bs.load_token_accounts = lambda: ['SENTINEL-NOT-A-SNAPSHOT']
		deps = bs._build_key_deps()
		assert deps.load_token_accounts() == ['SENTINEL-NOT-A-SNAPSHOT'], '服务侧依赖拿到了导入期快照'
	finally:
		bs.load_token_accounts = original

	# 组件层模块不再持有组合层模块引用做按名回读（R04-c：upstream._owner 已删除；
	# 其余四个域的迁移属 R04-e，未完成前仍保留 _owner，本用例只对 upstream 断言）。
	assert not hasattr(upstream, '_owner'), 'upstream._owner 必须已删除（R04-c）'
	assert not hasattr(upstream, '_owner_attr'), 'upstream._owner_attr 必须已删除（R04-c）'
	# 兼容名 `get_session` / `send_newapi_request` 仍在（显式 infra/provider 实现，不再回读入口）
	assert callable(upstream.get_session) and callable(upstream.send_newapi_request)
	assert getattr(upstream.get_session, '__module__', '') == 'backend.upstream'


def test_PY07F_入口无业务循环无写盘实现无独立状态():
	"""入口 AST 审阅（R05 重写）：循环只在路由注册与 runtime 路径绑定；无直接写盘；模块级容器只剩组合对象。

	R04-a U-7：入口形状快照在形状变化时按**新形状整体重写一次**，不逐个放宽。
	迁移前这里有 11 个模块级容器（含三套签到状态、监控运行态、探测缓存、轮换锁）；
	R04-e 把业务状态全部迁到各域服务实例，入口现在只剩三个**组合对象**：

	- `active_tokens`：本管理器登录态（与 `app.state.active_tokens` 同一 dict）；
	- `_task_registry`：基座受管任务表（每轮 lifespan 另有自己的任务表，R05.1）；
	- `_ROUTE_TABLE`：路由注册表（组合层暂存，注册进 app 后不再变）。

	R05 新增的 `_wire_runtime_services` 里有一处**路径绑定**循环（把显式 app 的依赖集合
	路径字段改指该 app 的 `PathBinder`）。它不是业务循环：循环体只做 `setattr` 到依赖
	集合字段，不遍历/累积任何业务数据，也不是「入口在跑业务」。断言因此收紧为
	**恰好这两个函数**（新增第三个含循环的函数仍会失败），并额外核对循环体规模上限。

	下面同时用**运行期断言**核对「入口没有业务状态对象」—— 静态扫描看不到
	`getattr` 动态读取（这正是 S02 曾经「绿着但仍存在」的原因），所以两类证据都要。
	"""
	src = Path(bs.__file__).read_text(encoding='utf-8')
	tree = ast.parse(src)

	# 1) 循环只在路由注册与 runtime 路径绑定两个组装函数里（不多不少）
	loop_funcs: list[tuple[str, int]] = []
	for node in ast.walk(tree):
		if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
			for func in ast.walk(tree):
				if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and node in ast.walk(func):
					loop_funcs.append((func.name, node.lineno))
					break
			else:
				loop_funcs.append(('<module>', node.lineno))
	assert {name for name, _ln in loop_funcs} == {'_register_routes', '_wire_runtime_services'}, (
		f'入口仍有业务循环：{sorted(set(loop_funcs))}'
	)
	# 组装循环的规模上限：循环体（含嵌套语句）不超过 6 行 AST 语句 —— 再大就是业务逻辑。
	for func in tree.body:
		if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name == '_wire_runtime_services':
			for node in ast.walk(func):
				if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
					assert len(node.body) <= 6, f'路径绑定循环出现业务实现嫌疑：{ast.unparse(node)[:200]}'

	# 2) 无直接写盘/删除实现
	banned = {'open', 'write_text', 'write_bytes', 'dump', 'dumps', 'writelines', 'unlink', 'rmtree'}
	write_hits = [
		(_call_name(n), n.lineno) for n in ast.walk(tree)
		if isinstance(n, ast.Call) and _call_name(n) in banned
	]
	assert write_hits == [], f'入口存在直接写盘调用：{write_hits}'

	# 3) 模块级可变容器恰好是三个组合对象这一份清单（R04-f 新形状）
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
			containers[name] = type(value).__name__
		elif isinstance(value, ast.Call) and (_call_name(value) in {'dict', 'list', 'set', 'TaskRegistry'} or _call_name(value).endswith('Lock')):
			containers[name] = _call_name(value)
	expected = {'active_tokens', '_task_registry', '_ROUTE_TABLE'}
	assert set(containers) == expected, f'入口模块级容器清单变化：{sorted(containers)}'

	# 4) 运行期：入口**没有**业务状态对象（S06 的判据，静态扫描看不到 getattr 动态读取）
	for absent in ('checkin_state', 'anyrouter_checkin_state', 'newapi_checkin_states',
	               'checkin_settings', 'monitor_state', '_waf_pass_cache', '_balances_query_lock',
	               '_background_tasks'):
		assert not hasattr(bs, absent), f'入口仍持有独立业务状态：{absent}'
	# 状态只在服务实例字段上，且入口取到的就是同一个实例
	assert bs._checkin_service().checkin_state is bs._checkin_service().checkin_state
	assert bs._monitor_service().monitor_state is bs._monitor_service().monitor_state
	assert bs._query_service().waf_pass_cache is bs._query_service().waf_pass_cache
	# `_spawn` 登记进的就是 app 的任务表（R05.1：未进入生命周期时指向基座表）
	assert bs._task_registry is bs.app.state.task_registry
	assert bs._task_registry.tasks is bs.app.state.task_registry.tasks

	# 4b) 运行期：每轮 lifespan 的任务表与基座表分开，退出后回到基座表（R05.1）
	import asyncio

	async def _round_registry_probe():
		async with bs._lifespan(bs.app):
			inside = bs.app.state.task_registry
			return {
				'inside_is_base': inside is bs._task_registry,
				'inside_tasks_is_base': inside.tasks is bs._task_registry.tasks,
				'runtime_tasks_is_base': bs._runtime().tasks is bs._task_registry,
			}

	probe = asyncio.run(_round_registry_probe())
	assert probe['inside_is_base'] is False, '本轮任务表不得就是基座表（否则退出会永久关闭基座表）'
	assert probe['inside_tasks_is_base'] is False, '本轮任务集合不得与基座表共享'
	assert probe['runtime_tasks_is_base'] is False, 'runtime.tasks 在本轮内必须指向本轮任务表'
	assert bs.app.state.task_registry is bs._task_registry, '退出后 app.state 必须回到基座表'
	assert bs._runtime().tasks is bs._task_registry, '退出后 runtime.tasks 必须回到基座表'

	# 5) 别名同一性：入口名字与权威持有方是同一个对象（没有第二份副本）
	import backend.services.health as health_service
	import backend.services.keys as keys_service

	pairs = [
		('active_tokens', bs.active_tokens, bs.app.state.active_tokens),
		('waf_cache', bs.waf_cache, upstream.waf_cache),
		('_newapi_health', bs._newapi_health, health_service._newapi_health),
		('_keys_list_cache', bs._keys_list_cache, keys_service.keys_cache.items),
		('_key_value_cache', bs._key_value_cache, keys_service.key_value_cache),
		('_keys_reveal_until', bs._keys_reveal_until, keys_service._keys_reveal_until),
		('_agentrouter_key_sessions', bs._agentrouter_key_sessions, keys_service._agentrouter_key_sessions),
	]
	for name, a, b in pairs:
		assert a is b, f'{name} 出现了第二份副本'

	# 6) 入口函数规模：只应是转发/组装（最大的是启动组装编排）
	sizes = [
		(node.name, len(node.body)) for node in tree.body
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
	]
	worst = max(sizes, key=lambda x: x[1])
	assert worst[1] <= 20, f'入口出现大函数（业务实现嫌疑）：{worst}'


def test_PY07F_兼容转发仍按名现读且resolved到迁移后实现():
	"""兼容名不能被函数名「看起来还在」蒙混：入口函数体必须显式转发到迁移后的实现。

	两类证据：
	  1. 三条鉴权路由的 handler **就是** `backend.api.auth` 的函数对象（工厂 include 的同一个）；
	  2. 其余兼容名的**入口函数体**里必须出现 `实现模块别名.实现函数`（AST 反解源码比对）——
	     函数名相同不代表还在入口实现里，接口调用点才是真假之分。
	"""
	from backend.api import auth as auth_api
	from backend.services import keys as keys_service

	# 1) 函数对象同一
	for name in ('login', 'logout', 'check_auth'):
		assert getattr(bs, name) is getattr(auth_api, name), f'{name} 不是 backend.api.auth 的实现'
	# 键服务的类型/纯函数也是同一个对象（只列仍有调用者的四个；R04-f 已删除无调用者别名）
	for name in ('KeyCtx', '_parse_token_items', '_token_row', 'list_account_keys'):
		assert getattr(bs, name) is getattr(keys_service, name), f'{name} 不是 backend.services.keys 的对象'

	# 2) 入口函数体的转发目标（模块别名.函数，与 balance_server.py 里的调用形态一致）
	#
	# R04-a U-7：这份清单在 R04-f 完成时按**新形状整体重写一次**。迁移前有 47 条，
	# 其中一批在 R04-e/f 之后已没有调用者（入口不再有对应模块级状态、也没有测试引用），
	# 已随实现一起删除（不是留在入口当空壳）。下面只列**仍有显式调用者**的兼容转发：
	#   · 组合层：路由表注册、`_build_*_deps` 注入、app 组装；
	#   · 既有测试：`monkeypatch.setattr(bs, '<名字>', ...)` 的替换点。
	# 每条都必须是「入口函数体显式转发到实现模块」，函数名相同不代表还在入口实现里。
	tree = ast.parse(Path(bs.__file__).read_text(encoding='utf-8'))
	func_src = {
		node.name: ast.unparse(node)
		for node in tree.body
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
	}
	forwards = {
		# 仓储 / 账号服务
		'load_token_accounts': 'accounts_repo.load_token_accounts',
		'load_login_accounts': 'accounts_repo.load_login_accounts',
		'load_cookie_accounts': 'accounts_repo.load_cookie_accounts',
		'save_renewed_sessions': 'settings_repo.save_renewed_sessions',
		'get_config': 'settings_repo.read_config',
		'save_config': 'settings_repo.write_config',
		'get_token_accounts': 'accounts_service.token_accounts_payload',
		'save_token_accounts': 'accounts_service.save_token_accounts',
		'get_login_accounts': 'accounts_service.login_accounts_payload',
		'save_login_accounts': 'accounts_service.save_login_accounts',
		'get_sites': 'accounts_service.sites_payload',
		'save_sites': 'accounts_service.save_sites',
		'probe_site': 'accounts_service.probe_site',
		'get_site_accounts': 'accounts_service.site_accounts_payload',
		'post_site_accounts': 'accounts_service.save_site_accounts',
		'active_newapi_accounts': 'sites_repo.active_accounts',
		# 上游 provider / upstream
		'query_balance': 'anyrouter_provider.query_balance',
		'query_balance_with_token': 'anyrouter_provider.query_balance_with_token',
		'sign_in': 'anyrouter_provider.sign_in',
		'sign_in_with_token': 'anyrouter_provider.sign_in_with_token',
		'waf_warmup': 'upstream.waf_warmup',
		'_get_waf_cookies_if_needed': 'upstream.get_waf_cookies_if_needed',
		# 系统诊断（R04-f：参数来自 app runtime 取用点）
		'probe_tcp': 'system_domain.probe_tcp',
		'get_proxy_info': 'system_domain.proxy_info',
		# 静态资源（R04-f：静态根来自 app runtime 取用点）
		'frontend_index': 'static_site_domain.frontend_index',
		'index': 'static_site_domain.index_response',
		'frontend_catch_all': 'static_site_domain.catch_all_response',
		# 签到域
		'daily_checkin_scheduler': 'checkin_domain.daily_checkin_scheduler',
		'checkin': 'checkin_domain.checkin',
		'checkin_with_token': 'checkin_domain.checkin_with_token',
		'_session_is_authenticated': 'checkin_domain._session_is_authenticated',
		'run_login_checkin': 'checkin_domain.run_login_checkin',
		'start_login_checkin': 'checkin_domain.start_login_checkin',
		'run_anyrouter_checkin': 'checkin_domain.run_anyrouter_checkin',
		'start_anyrouter_checkin': 'checkin_domain.start_anyrouter_checkin',
		'run_newapi_checkin': 'checkin_domain.run_newapi_checkin',
		'start_newapi_checkin': 'checkin_domain.start_newapi_checkin',
		'renew_one_cookie': 'checkin_domain.renew_one_cookie',
		'newapi_state': 'checkin_domain.newapi_state',
		'load_checkin_state': 'checkin_domain.load_checkin_state',
		'save_checkin_state': 'checkin_domain.save_checkin_state',
		'load_checkin_settings': 'settings_repo.load_checkin_settings_into',
		'save_checkin_settings': 'settings_repo.save_checkin_settings_data',
		# 查询域
		'query': 'query_domain.query',
		'query_with_token': 'query_domain.query_with_token',
		'login_accounts_balances': 'query_domain.login_accounts_balances',
		'query_site': 'query_domain.query_site',
		'sites_health': 'query_domain.sites_health',
		'_run_with_rotation': 'query_domain._run_with_rotation',
		'_query_login_balances': 'query_domain._query_login_balances',
		'_login_balance_one': 'query_domain._login_balance_one',
		'_sign_in_one': 'query_domain._sign_in_one',
		'_mihomo_controller': 'query_domain._mihomo_controller',
		'_mihomo_call': 'query_domain._mihomo_call',
		'_query_egress_ip': 'query_domain._query_egress_ip',
		'_probe_exit_passes_waf': 'query_domain._probe_exit_passes_waf',
		# 监控域
		'monitor_start': 'monitor_domain.monitor_start',
		'monitor_stop': 'monitor_domain.monitor_stop',
		'monitor_status': 'monitor_domain.monitor_status',
		'monitor_loop': 'monitor_domain.monitor_loop',
		'add_monitor_log': 'monitor_domain.add_monitor_log',
		'send_alert_email': 'monitor_domain.send_alert_email',
		# 用量域（R05.1：`load_usage_data` / `save_usage_data` / `record_account_usage` /
		# `load_newapi_health` / `record_site_health` 改经 `_usage_service()` /
		# `_health_service()` 取**当前 app** 的实例，不再是模块默认实例的薄转发）
		'take_daily_snapshot': 'usage_domain.take_daily_snapshot',
		'get_today_usage': 'usage_domain.get_today_usage',
		'get_usage_history': 'usage_domain.get_usage_history',
		'manual_snapshot': 'usage_domain.manual_snapshot',
		'daily_snapshot_scheduler': 'usage_domain.daily_snapshot_scheduler',
		'seconds_until_midnight': 'usage_domain.seconds_until_midnight',
		'disabled_usage_keys': 'usage_domain.disabled_usage_keys',
		'migrate_usage_keys': 'usage_domain.migrate_usage_keys',
		'_usage_providers_by_name': 'usage_domain._usage_providers_by_name',
		'usage_key': 'usage_service.usage_key',
		'_merge_usage_entry': 'usage_service.merge_entry',
		'load_usage_data': '_usage_service().load',
		'save_usage_data': '_usage_service().save',
		'record_account_usage': '_usage_service().record',
		'load_newapi_health': '_health_service().load',
		'record_site_health': '_health_service().record',
		# 密钥域
		'keys_list': '_keys_service().keys_list',
		'keys_create': '_keys_service().keys_create',
		'keys_delete': '_keys_service().keys_delete',
		'resolve_key_ctx': 'keys_service.resolve_key_ctx',
		'load_keys_list_cache': '_keys_service().load_keys_list_cache',
		'load_agentrouter_sessions': '_keys_service().load_agentrouter_sessions',
		'save_agentrouter_sessions': 'session_cache_payload',
		'_agentrouter_session': 'keys_service._agentrouter_session',
	}
	for name, target in forwards.items():
		assert name in func_src, f'入口缺少兼容名 {name}'
		assert target in func_src[name], f'{name} 的入口函数体没有转发到 {target}：{func_src[name][:200]}'
	# 3) 反向核对（R04-f 门槛）：**每个公开入口函数都必须有显式调用者** ——
	#    要么是路由表注册的 handler，要么被组合层引用（`_build_*_deps` 注入、app 组装），
	#    要么被测试按名引用（monkeypatch 替换点/直接调用）。
	#    这条把「留在入口但没人调用」的空壳转发挡在门外（不允许出现第二个万能入口）。
	public_defs = {
		node.name for node in tree.body
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith('_')
	}
	# 入口内部引用（组合层依赖注入 / 路由注册）：统计除自身定义以外的全部 Load 名字。
	entry_calls: set[str] = set()
	for node in tree.body:
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			body_names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
			body_names.discard(node.name)
			entry_calls |= body_names
		else:
			entry_calls |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
	registered = {r.endpoint.__name__ for r in bs._ROUTE_TABLE}
	test_dir = Path(bs.__file__).resolve().parent / 'tests'
	test_names: set[str] = set()
	for path in sorted(test_dir.glob('*.py')):
		text = path.read_text(encoding='utf-8')
		for match in re.finditer(r'\bbs\.([A-Za-z_][A-Za-z0-9_]*)', text):
			test_names.add(match.group(1))
		for match in re.finditer(r"setattr\(\s*bs\s*,\s*'([A-Za-z_][A-Za-z0-9_]*)'", text):
			test_names.add(match.group(1))
		for match in re.finditer(r"\bgetattr\(\s*bs\s*,\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]", text):
			test_names.add(match.group(1))
	unreferenced = sorted(
		name for name in public_defs
		if name not in registered and name not in test_names and name not in entry_calls
	)
	assert unreferenced == [], f'入口出现没有调用者的公开函数（空壳转发）：{unreferenced}'


# ═══════════════════════════════════════════════════════════════════════════
# PY07-G：代理信息默认读取与显式探测
# ═══════════════════════════════════════════════════════════════════════════

FICTIONAL_PROXY = 'http://fake-user:fake-pass@127.0.0.1:9/'


def _manage_proxy_env(monkeypatch):
	monkeypatch.delenv('HTTPS_PROXY', raising=False)
	monkeypatch.delenv('HTTP_PROXY', raising=False)


def test_PY07G_默认读取不发探测请求且不泄露凭据(py07_env, monkeypatch):
	"""默认 GET 只读配置：不发探测、reachable=None、凭据打码。"""
	from backend import system as system_domain

	_manage_proxy_env(monkeypatch)
	monkeypatch.setattr(bs, '_PROXY', FICTIONAL_PROXY)
	monkeypatch.setattr(bs, 'MIHOMO_GROUP', '')
	monkeypatch.setattr(bs, 'MIHOMO_CONFIG_FILE', py07_env / 'mihomo.yaml')

	probes: list = []

	async def forbidden_probe(*args, **kwargs):  # pragma: no cover - 被调用即失败
		probes.append(args)
		raise AssertionError('默认读取不得发起探测请求')

	monkeypatch.setattr(bs, 'probe_tcp', forbidden_probe)
	monkeypatch.setattr(system_domain, 'probe_tcp', forbidden_probe)

	h = auth_headers()

	async def scenario(http):
		return await _req(http, 'get', '/api/system/proxy-info', headers=h, step='GET /api/system/proxy-info')

	resp = run_http(scenario)
	assert resp.status_code == 200
	body = resp.json()
	assert probes == [], '默认读取触发了探测'
	assert sorted(body) == ['mihomo', 'proxy', 'success']
	assert sorted(body['proxy']) == ['has_credentials', 'reachable', 'source', 'url']
	assert sorted(body['mihomo']) == ['config_exists', 'config_path', 'group', 'rotation_enabled']
	assert body['proxy']['url'] == 'http://***:***@127.0.0.1:9/', body['proxy']['url']
	assert body['proxy']['reachable'] is None
	assert body['proxy']['has_credentials'] is True
	assert body['proxy']['source'] == 'default'
	assert body['mihomo']['group'] == '' and body['mihomo']['rotation_enabled'] is False
	assert body['mihomo']['config_exists'] is False
	assert 'fake-user' not in resp.text and 'fake-pass' not in resp.text, '响应泄露了代理凭据'

	# 环境变量来源标注（HTTPS_PROXY 优先）同样是只读，不发探测
	monkeypatch.setenv('HTTPS_PROXY', 'http://env-user:env-pass@127.0.0.1:8/')

	async def env_scenario(http):
		return await _req(http, 'get', '/api/system/proxy-info', headers=h, step='GET (env)')

	env_resp = run_http(env_scenario)
	assert env_resp.json()['proxy']['source'] == 'HTTPS_PROXY'
	assert env_resp.json()['proxy']['url'] == 'http://***:***@127.0.0.1:9/', '代理地址来自配置而不是环境变量'
	assert 'env-user' not in env_resp.text and 'env-pass' not in env_resp.text


def test_PY07G_显式探测只命中替身且字段兼容(py07_env, monkeypatch):
	"""`?probe=true` 解析代理地址并连一次（替身），不碰真实端点、不泄露凭据。"""
	_manage_proxy_env(monkeypatch)
	monkeypatch.setattr(bs, '_PROXY', FICTIONAL_PROXY)
	monkeypatch.setattr(bs, 'MIHOMO_GROUP', 'PROBE')
	config_file = py07_env / 'mihomo.yaml'
	config_file.write_text('proxies: []', encoding='utf-8')
	monkeypatch.setattr(bs, 'MIHOMO_CONFIG_FILE', config_file)

	calls: list = []

	async def fake_probe(host, port, timeout=2.0):
		calls.append((host, port, timeout))
		return True

	monkeypatch.setattr(bs, 'probe_tcp', fake_probe)

	h = auth_headers()

	async def scenario(http):
		return await _req(http, 'get', '/api/system/proxy-info?probe=true', headers=h, step='GET ?probe=true')

	resp = run_http(scenario)
	assert resp.status_code == 200
	assert calls == [('127.0.0.1', 9, 2.0)], f'探测必须只命中替身一次：{calls}'
	body = resp.json()
	assert body['proxy']['reachable'] is True
	assert body['proxy']['url'] == 'http://***:***@127.0.0.1:9/'
	assert body['mihomo'] == {
		'group': 'PROBE', 'rotation_enabled': True,
		'config_path': str(config_file), 'config_exists': True,
	}
	assert 'fake-user' not in resp.text and 'fake-pass' not in resp.text

	# 解析不出 host/port 的代理地址：不探测、reachable 保持 None（基线行为）
	monkeypatch.setattr(bs, '_PROXY', 'not-a-url')
	calls.clear()

	async def bad_proxy(http):
		return await _req(http, 'get', '/api/system/proxy-info?probe=true', headers=h, step='GET 非法代理')

	bad = run_http(bad_proxy)
	assert bad.json()['proxy']['reachable'] is None
	assert calls == [], '无法解析的代理地址不得发起探测'
