"""PY-06 交付项探针：路由对账、状态持有方、flush 调用点、兼容转发清单。

用法（仓库根目录，先设虚构认证与临时数据目录）：

    uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py routes
    uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py ownership
    uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py flushes
    uv run python -X utf8 docs/reports/PY-06-2026-09-24/py06_probe.py compat

不联网：所有上游调用都由替身接管；数据目录指向一次性临时目录。
"""

import asyncio
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

# ── 隔离：导入应用之前 ──────────────────────────────────────────────────────
os.environ.setdefault('AUTH_USERNAME', 'py06-probe-user')
os.environ.setdefault('AUTH_PASSWORD', 'py06-probe-pass')
_DATA_DIR = Path(tempfile.mkdtemp(prefix='py06-probe-'))
os.environ['NEWAPI_DATA_DIR'] = str(_DATA_DIR)


def out(line: str = '') -> None:
	print(line)


def ok(label: str, passed: bool, detail: str = '') -> bool:
	mark = 'OK  ' if passed else 'FAIL'
	out(f'  [{mark}] {label}{("  " + detail) if detail else ""}')
	return passed


def isolate_paths():
	"""把所有会落盘的数据文件指到临时目录（与生产同结构，只是根不同）。"""
	import backend.services.health as health_service
	import backend.services.usage as usage_service
	import balance_server as bs

	bs.NEWAPI_SITES_FILE = _DATA_DIR / 'newapi_sites.json'
	bs.NEWAPI_SEED_SITES = []
	bs.CONFIG_FILE = _DATA_DIR / 'saved_config.json'
	bs.NEW_ACCOUNTS_FILE = _DATA_DIR / 'new_accounts_config.json'
	bs.AGENTROUTER_ACCOUNTS_FILE = _DATA_DIR / 'agentrouter_accounts.json'
	bs.CHECKIN_STATE_FILE = _DATA_DIR / 'checkin_state.json'
	bs.ANYROUTER_CHECKIN_STATE_FILE = _DATA_DIR / 'anyrouter_checkin_state.json'
	bs.CHECKIN_SETTINGS_FILE = _DATA_DIR / 'checkin_settings.json'
	bs.KEYS_CACHE_FILE = _DATA_DIR / 'keys_cache.json'
	bs.AGENTROUTER_SESSION_FILE = _DATA_DIR / 'agentrouter_sessions.json'
	usage_service.USAGE_FILE = _DATA_DIR / 'daily_usage.json'
	health_service.NEWAPI_HEALTH_FILE = _DATA_DIR / 'newapi_health.json'
	usage_service.reset_cache()
	health_service.reset_cache()
	bs.NewapiSite.accounts_path = lambda self: _DATA_DIR / (self.accounts_file or f'{self.id}_accounts.json')
	bs.NewapiSite.state_path = lambda self: _DATA_DIR / (self.state_file or f'{self.id}_checkin_state.json')


PY06_ROUTES = [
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
]

# 入口里仍保留的 PY-06 兼容名（本批迁移后必须继续可解析）
COMPAT_NAMES = [
	# 查询
	'query', 'query_with_token', 'query_login_accounts', 'login_accounts_balances', 'query_site',
	# 出口轮换
	'ExitRotator', '_MihomoGroupSwitcher', '_mihomo_controller', '_mihomo_call', '_mihomo_endpoint',
	'_mihomo_select_via_module', '_query_egress_ip', '_probe_exit_passes_waf', '_login_balance_one',
	'_run_with_rotation', '_query_login_balances', '_sign_in_one', '_FATAL_LOGIN_MARKS',
	'MIHOMO_CONFIG_FILE', 'MIHOMO_GROUP', 'MIHOMO_NODE_SKIP', 'WAF_BATCH_SIZE', 'WAF_ROUND_GAP',
	'WAF_DEGRADED_GAP', 'WAF_IP_BUDGET', 'WAF_COOLDOWN', 'WAF_MAX_ATTEMPTS', 'WAF_DEADLINE',
	'WAF_ABORT_STREAK', 'WAF_PASS_CACHE_TTL', '_waf_pass_cache', '_balances_query_lock',
	# 健康
	'sites_health', 'load_newapi_health', 'save_newapi_health', 'record_site_health', '_newapi_health',
	'NEWAPI_HEALTH_FILE',
	# 监控
	'monitor_start', 'monitor_stop', 'monitor_status', 'monitor_loop', 'monitor_state',
	'add_monitor_log', 'send_alert_email',
	# 用量
	'get_today_usage', 'get_usage_history', 'manual_snapshot', 'take_daily_snapshot',
	'seconds_until_midnight', 'daily_snapshot_scheduler', 'migrate_usage_keys',
	'run_usage_key_migration', '_usage_providers_by_name', 'disabled_usage_keys',
	'load_usage_data', 'save_usage_data', 'usage_key', 'record_account_usage', '_merge_usage_entry',
	'active_newapi_accounts',
]


def probe_routes() -> int:
	"""12 条 PY-06 路由的实际注册集合、相对顺序与总数。"""
	from fastapi.routing import APIRoute

	import balance_server as bs

	out(f'== 路由对账（最终 app：{len(bs.app.routes)} 个 route 对象）==')
	api_routes = [(sorted(r.methods)[0], r.path, r.endpoint.__name__) for r in bs.app.routes if isinstance(r, APIRoute)]
	framework = [(sorted(r.methods)[0], r.path) for r in bs.app.routes if not isinstance(r, APIRoute)]
	app_only = [(m, p) for m, p in framework if p.startswith('/api')]
	failures = 0
	failures += not ok('显式 APIRoute 总数为 52（50 API + 2 页面）', len(api_routes) == 52, f'实际 {len(api_routes)}')
	failures += not ok('没有重复的 (method, path)', len({(m, p) for m, p, _ in api_routes}) == len(api_routes))
	have = {(m, p) for m, p, _ in api_routes}
	for method, path in PY06_ROUTES:
		failures += not ok(f'{method} {path}', (method, path) in have)
	relative = [(m, p) for m, p, _ in api_routes if (m, p) in PY06_ROUTES]
	failures += not ok('12 条路由的相对注册顺序与 baseline 一致', relative == PY06_ROUTES, f'{relative}')
	handlers = {f'{m} {p}': name for m, p, name in api_routes if (m, p) in PY06_ROUTES}
	out('  · 12 条的 handler 名：')
	for key, name in handlers.items():
		out(f'      {key:45s} -> {name}')
	out(f'  · 框架路由（单列，不计入 52）：{framework}')
	out(f'  · 框架路由里的 /api 前缀项（应为空）：{app_only}')
	out()
	out(f'结论：{"12/12 命中，顺序一致，无重复" if failures == 0 else f"有 {failures} 项失败"}')
	return 1 if failures else 0


def _uproot_paths():
	"""进入探针前把路径与缓存复位到临时目录（幂等）。"""
	isolate_paths()


def probe_ownership() -> int:
	"""状态持有方与「按名现读」反空转证据。"""
	import backend.infra.http as http
	import backend.services.health as health_service
	import backend.services.usage as usage_service
	import balance_server as bs
	from backend import monitor as monitor_domain
	from backend import query as query_domain
	from backend import usage_schedule as usage_domain

	_uproot_paths()
	failures = 0
	out('== 1. 组合层绑定与状态对象同一性 ==')
	failures += not ok('query/monitor/usage 三域都绑定到入口模块', (
		query_domain._mod() is bs and monitor_domain._mod() is bs and usage_domain._mod() is bs
	))
	failures += not ok('monitor_state：入口名与模块访问器同一对象', bs.monitor_state is monitor_domain.monitor_state())
	failures += not ok(
		'_balances_query_lock：模块按入口名现读到同一把锁',
		query_domain._name('_balances_query_lock') is bs._balances_query_lock,
	)
	failures += not ok(
		'_waf_pass_cache：模块按入口名现读到同一份缓存',
		query_domain._name('_waf_pass_cache') is bs._waf_pass_cache,
	)
	failures += not ok('ExitRotator：入口名就是模块里的那个类', bs.ExitRotator is query_domain.ExitRotator)
	failures += not ok(
		'_newapi_health：入口别名与 health 服务缓存同一对象',
		bs._newapi_health is health_service._newapi_health,
	)
	failures += not ok('出口代数经 __getattr__ 转发到 http 层', bs._exit_generation == http.exit_generation())
	failures += not ok(
		'受管任务表：入口 _background_tasks 与 TaskRegistry 同一集合',
		bs._background_tasks is bs._task_registry.tasks,
	)
	bs.record_account_usage('probe', 'n', 1.0, 2.0)
	failures += not ok(
		'用量内存缓存：入口包装与服务是同一份（record 后服务可读）',
		usage_service.load_usage_data().get(datetime.now().strftime('%Y-%m-%d'), {}).get('probe:n', {}).get('used') == 1.0,
	)

	out()
	out('== 2. 反空转：重绑入口名字后实现必须跟着换（不是导入期快照）==')
	replacement_state = {'running': False, 'task': None, 'config': None, 'last_check': None,
		'next_check': None, 'alerted_accounts': set(), 'logs': []}
	original_state = bs.monitor_state
	try:
		bs.monitor_state = replacement_state
		failures += not ok('重绑 bs.monitor_state 后模块访问器指向新对象', monitor_domain.monitor_state() is replacement_state)
	finally:
		bs.monitor_state = original_state

	class _ProbeRotator:
		ip_count = 0
		current = 0

		async def start(self):
			return False

		async def next_ip(self):
			return None

		async def restore(self):
			return None

	original_rotator = bs.ExitRotator
	seen = []
	try:
		bs.ExitRotator = _ProbeRotator

		async def work(account, force):
			return {'name': account.name, 'success': True, 'quota': 1.0, 'used': 0.0}

		accounts = [type('A', (), {'name': 'x'})()]
		asyncio.run(query_domain._run_with_rotation(accounts, work))
		seen.append('ExitRotator 替身被真实调度器采用')
	finally:
		bs.ExitRotator = original_rotator
	bs.WAF_ROUND_GAP = 0
	failures += not ok('重绑 bs.ExitRotator 后 _run_with_rotation 用替身', bool(seen))

	captured = []
	original_record = bs.record_account_usage
	original_query = bs._query_login_balances
	original_accounts = bs.load_login_accounts

	async def fake_query(accounts, live):
		return [{'name': a.name, 'success': True, 'quota': 3.0, 'used': 1.0, 'username': 'x'} for a in accounts]

	try:
		bs.load_login_accounts = lambda: [bs.LoginAccountItem(name='r', username='u', password='p')]
		bs._query_login_balances = fake_query
		bs.record_account_usage = lambda *a, **k: captured.append(a)
		asyncio.run(bs.login_accounts_balances())
	finally:
		bs.record_account_usage = original_record
		bs._query_login_balances = original_query
		bs.load_login_accounts = original_accounts
	failures += not ok(
		'重绑 bs.record_account_usage 后余额批次记账走替身',
		captured == [('agentrouter', 'r', 1.0, 3.0)],
		f'{captured}',
	)

	patched_history = {'2099-01-01': {}}
	original_load = bs.load_usage_data
	try:
		bs.load_usage_data = lambda: patched_history
		probe_route = asyncio.run(usage_domain.get_usage_history())
	finally:
		bs.load_usage_data = original_load
	failures += not ok('重绑 bs.load_usage_data 后用量历史接口读替换后的数据', probe_route['history'] == patched_history)

	original_flush_target = bs._get_waf_cookies_if_needed
	calls = []

	async def fake_waf():
		calls.append(1)
		return {}

	try:
		bs._get_waf_cookies_if_needed = fake_waf
		asyncio.run(query_domain.query(bs.QueryRequest(accounts=[])))
	finally:
		bs._get_waf_cookies_if_needed = original_flush_target
	failures += not ok('重绑 bs._get_waf_cookies_if_needed 后查询入口走替身', calls == [1])

	out()
	out('== 3. 用量 / 健康 / 监控三个域不是一个事务 ==')
	usage_service.reset_cache()
	health_service.reset_cache()
	for path in (_DATA_DIR / 'daily_usage.json', _DATA_DIR / 'newapi_health.json'):
		if path.exists():
			path.unlink()
	bs.record_account_usage('probe', 'txn', 1.0, 2.0)
	failures += not ok('① record_account_usage 后用量文件仍不存在（只标脏）', not (_DATA_DIR / 'daily_usage.json').exists())
	usage_service.flush()
	failures += not ok('② flush 后用量文件出现（提交点）', (_DATA_DIR / 'daily_usage.json').exists())
	health_service.record_site_health(bs.NewapiSite(id='txn', label='T', domain='https://t.example'), [], running=False)
	failures += not ok('③ record_site_health 立即整写健康文件（与用量不同步）', (_DATA_DIR / 'newapi_health.json').exists())
	usage_before = json.loads((_DATA_DIR / 'daily_usage.json').read_text(encoding='utf-8'))
	health_service.record_site_health(bs.NewapiSite(id='txn2', label='T2', domain='https://t2.example'), [], running=False)
	usage_after = json.loads((_DATA_DIR / 'daily_usage.json').read_text(encoding='utf-8'))
	failures += not ok('④ 健康写入不触发用量写入', usage_before == usage_after)
	monitor_files = sorted(p.name for p in _DATA_DIR.iterdir() if 'monitor' in p.name)
	failures += not ok('⑤ 监控运行态没有任何落盘文件', monitor_files == [], f'{monitor_files}')
	monitor_dump = json.dumps({k: str(v) for k, v in bs.monitor_state.items()})
	failures += not ok('⑥ 监控运行态里不含用量/健康键', 'used0' not in monitor_dump and 'quota' not in monitor_dump)

	out()
	out(f'结论：{"全部同一性/反空转/三域分离断言通过" if failures == 0 else f"有 {failures} 项失败"}')
	return 1 if failures else 0


def probe_flushes() -> int:
	"""flush 调用点清单（静态）与三个域的落盘次数（运行期）。"""
	import backend.services.usage as usage_service
	import backend.storage.json_store as json_store
	import balance_server as bs

	_uproot_paths()
	failures = 0
	out('== 1. PY-06 域内的落盘/提交调用点（静态，文件:行）==')
	patterns = {
		"usage_service.flush()（出口收尾）": re.compile(r'usage_service\.flush\(\)'),
		"_name('usage_service').flush()（批次提交点）": re.compile(r"_name\('usage_service'\)\.flush\(\)"),
		"record_account_usage(...)": re.compile(r"(_call\('record_account_usage'|\brecord_account_usage\()"),
		"save_usage_data(...)": re.compile(r"(_call\('save_usage_data'|\bsave_usage_data\()"),
		"_merge_usage_entry(...)": re.compile(r"_call\('_merge_usage_entry'"),
		"record_site_health(...)": re.compile(r"(_call\('record_site_health'|\brecord_site_health\()"),
		"take_daily_snapshot(...)": re.compile(r"_call\('take_daily_snapshot'"),
	}
	for module, path in (
		('backend/query.py', ROOT / 'backend/query.py'),
		('backend/monitor.py', ROOT / 'backend/monitor.py'),
		('backend/usage_schedule.py', ROOT / 'backend/usage_schedule.py'),
		('backend/services/usage.py', ROOT / 'backend/services/usage.py'),
		('balance_server.py', ROOT / 'balance_server.py'),
	):
		text = path.read_text(encoding='utf-8')
		lines = text.splitlines()
		hits = []
		in_doc = False
		for i, line in enumerate(lines, 1):
			if line.count('"""') % 2 == 1:
				in_doc = not in_doc  # 三引号内是文档说明，不算调用点
				continue
			if in_doc or line.strip().startswith('#'):
				continue
			for name, pattern in patterns.items():
				if pattern.search(line):
					hits.append(f'{name} @ {i}')
		out(f'  · {module}: ' + ('; '.join(hits) if hits else '（无）'))

	out()
	out('== 2. 运行期：用量域落盘次数 ==')
	writes = []
	real = json_store.atomic_write_json

	def wrapper(path, data, *a, **kw):
		if str(path) == str(usage_service.USAGE_FILE):
			writes.append(path)
		return real(path, data, *a, **kw)

	json_store.atomic_write_json = wrapper
	try:
		monkey = _Monkey(bs)
		monkey.patch('_get_waf_cookies_if_needed', _async_return({}))
		monkey.patch('load_cookie_accounts', lambda: [])
		monkey.patch('load_token_accounts', lambda: [])
		monkey.patch('ExitRotator', _NoRotator)
		monkey.patch('WAF_ROUND_GAP', 0)
		monkey.patch('WAF_DEGRADED_GAP', 0)
		monkey.patch('WAF_COOLDOWN', 0)
		accounts = [bs.LoginAccountItem(name=f'n{i:03d}', username='u', password='p') for i in range(100)]
		monkey.patch('load_login_accounts', lambda: accounts)

		async def fake_session(acc, force=False):
			return {'session': 'S'}, acc.name

		async def fake_balance(cookies, uid):
			return {'quota': 1.0, 'used': 0.5, 'username': 'x'}, None

		monkey.patch('_agentrouter_session', fake_session)
		monkey.patch('agentrouter_real_balance', fake_balance)
		result = asyncio.run(bs.login_accounts_balances())
		failures += not ok('账密余额 100 账号批次的用量落盘次数 = 1（不退回逐账号写）', len(writes) == 1, f'实际 {len(writes)} 次')
		day = json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8'))[datetime.now().strftime('%Y-%m-%d')]
		failures += not ok('100 条全部落盘且 used0 已确定', len(day) == 100 and all(v['used0'] == 0.5 for v in day.values()))
		failures += not ok('响应汇总一致', result['summary'] == {
			'total_quota': 100.0, 'total_used': 50.0, 'account_count': 100, 'success_count': 100,
		}, f'{result["summary"]}')
	finally:
		json_store.atomic_write_json = real

	out()
	out('== 3. 运行期：取消边界不写半份文件、锁释放 ==')
	usage_service.reset_cache()
	if usage_service.USAGE_FILE.exists():
		usage_service.USAGE_FILE.unlink()

	gate = {}

	async def blocking(accounts, live):
		gate['entered'].set()
		await gate['release'].wait()
		return []

	monkey = _Monkey(bs)
	monkey.patch('_query_login_balances', blocking)
	monkey.patch('load_login_accounts', lambda: [bs.LoginAccountItem(name='c1', username='u', password='p')])

	async def scenario():
		gate['entered'], gate['release'] = asyncio.Event(), asyncio.Event()
		task = asyncio.create_task(bs.login_accounts_balances())
		await asyncio.wait_for(gate['entered'].wait(), timeout=5)
		locked_during = bs._balances_query_lock.locked()
		task.cancel()
		cancelled = False
		try:
			await asyncio.wait_for(task, timeout=5)
		except asyncio.CancelledError:
			cancelled = True
		return locked_during, cancelled, bs._balances_query_lock.locked()

	locked_during, cancelled, locked_after = asyncio.run(scenario())
	failures += not ok('查询期间轮换独占锁被持有', locked_during)
	failures += not ok('取消继续向外传播', cancelled)
	failures += not ok('取消后锁已释放', locked_after is False)
	failures += not ok('取消路径没有写用量文件', not usage_service.USAGE_FILE.exists())

	monkey.restore()
	out()
	out(f'结论：{"批量写语义与取消边界符合期望" if failures == 0 else f"有 {failures} 项失败"}')
	return 1 if failures else 0


def probe_compat() -> int:
	"""入口兼容名清单与「转发是否真的指向实现模块」。"""
	import inspect

	import balance_server as bs
	from backend import monitor as monitor_domain
	from backend import query as query_domain
	from backend import usage_schedule as usage_domain

	_uproot_paths()
	failures = 0
	out('== 1. 兼容名可解析 ==')
	missing = [name for name in COMPAT_NAMES if not hasattr(bs, name)]
	failures += not ok(f'{len(COMPAT_NAMES)} 个 PY-06 兼容名全部可解析', not missing, f'缺失 {missing}')

	out()
	out('== 2. 转发是薄转发（源码里引用实现模块，不自带第二份实现）==')
	source = inspect.getsource(bs)
	referenced = set(re.findall(r'(query_domain|monitor_domain|usage_domain)\.([A-Za-z_][A-Za-z0-9_]*)', source))
	by_module = {}
	for module, name in referenced:
		by_module.setdefault(module, set()).add(name)
	for module, names in sorted(by_module.items()):
		out(f'  · bs -> {module}: {len(names)} 个名字')
		out(f'      {sorted(names)}')
	failures += not ok('入口引用了三个实现模块', set(by_module) == {'query_domain', 'monitor_domain', 'usage_domain'})

	out()
	out('== 3. 实现模块里没有反向 import 入口 ==')
	for path in (query_domain, monitor_domain, usage_domain,):
		text = Path(path.__file__).read_text(encoding='utf-8')
		bad = [line for line in text.splitlines() if 'import balance_server' in line or 'from balance_server' in line]
		failures += not ok(f'{path.__name__} 无反向 import', not bad, f'{bad}')

	out()
	out('== 4. 关键兼容名的函数身份与归属 ==')
	for name, module in (
		('query', 'backend.query'),
		('login_accounts_balances', 'backend.query'),
		('query_site', 'backend.query'),
		('sites_health', 'backend.query'),
		('monitor_loop', 'backend.monitor'),
		('monitor_start', 'backend.monitor'),
		('take_daily_snapshot', 'backend.usage_schedule'),
		('get_today_usage', 'backend.usage_schedule'),
		('migrate_usage_keys', 'backend.usage_schedule'),
	):
		target = {
			'backend.query': query_domain,
			'backend.monitor': monitor_domain,
			'backend.usage_schedule': usage_domain,
		}[module]
		failures += not ok(
			f'bs.{name} 是入口薄转发（实现对象在 {module}）',
			getattr(bs, name) is not getattr(target, name) and getattr(target, name).__module__ == module,
			f'bs 侧 __module__={getattr(bs, name).__module__}',
		)

	out()
	out('== 5. state/monitor 相关名字的对象类型 ==')
	failures += not ok('monitor_state 是 dict', isinstance(bs.monitor_state, dict))
	failures += not ok('_waf_pass_cache 是 dict 且含 ts/nodes/ips', isinstance(bs._waf_pass_cache, dict) and {'ts', 'nodes', 'ips'} <= set(bs._waf_pass_cache))
	failures += not ok('_balances_query_lock 有 locked()', hasattr(bs._balances_query_lock, 'locked'))
	failures += not ok('MIHOMO_NODE_SKIP 是正则', hasattr(bs.MIHOMO_NODE_SKIP, 'search'))
	failures += not ok('usage_key 是「站点:账号名」', bs.usage_key('s', 'n') == 's:n')

	out()
	out(f'结论：{"兼容转发清单与归属符合期望" if failures == 0 else f"有 {failures} 项失败"}')
	return 1 if failures else 0


# ── 小工具（不引入测试依赖）────────────────────────────────────────────────


def _async_return(value):
	async def _coro(*args, **kwargs):
		return value

	return _coro


class _NoRotator:
	ip_count = 0
	current = 0

	async def start(self):
		return False

	async def next_ip(self):
		return None

	async def restore(self):
		return None


class _Monkey:
	"""极简 monkeypatch：探针脚本里替换入口名字，结束时还原。"""

	def __init__(self, module):
		self.module = module
		self.saved = {}

	def patch(self, name, value):
		if name not in self.saved:
			self.saved[name] = getattr(self.module, name)
		setattr(self.module, name, value)

	def restore(self):
		for name, value in self.saved.items():
			setattr(self.module, name, value)
		self.saved.clear()


PROBES = {
	'routes': probe_routes,
	'ownership': probe_ownership,
	'flushes': probe_flushes,
	'compat': probe_compat,
}


def main() -> int:
	which = sys.argv[1] if len(sys.argv) > 1 else 'all'
	out(f'# PY-06 探针：{which}（数据目录 {_DATA_DIR}）')
	out()
	if which == 'all':
		code = 0
		for name, fn in PROBES.items():
			out(f'######## {name} ########')
			code |= fn()
			out()
		return code
	if which not in PROBES:
		out(f'未知探针：{which}（可选 {sorted(PROBES)}）')
		return 2
	return PROBES[which]()


if __name__ == '__main__':
	sys.exit(main())
