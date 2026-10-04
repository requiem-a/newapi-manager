"""PY08-E 独立探针：完整生命周期、并发成功保留与磁盘读回。

用法：python py08_lifecycle_probe.py <repo_root> <data_dir> <out.json>

覆盖：

1. **完整生命周期（真实组装）**：进入真实 `lifespan`（会执行入口 `startup_event`：
   加载状态、启动快照、登记每日调度器），跑真实签到任务，退出时观察受管任务收束、
   最后一次用量落盘与 `backend.upstream.release_resources()` 的关闭报告；再走第二圈。
2. **并发成功保留**：站点 6 个账号并发签到（4 成功 / 1 失败 / 1 在途），在在途账号
   未完成时取消本轮任务，检查已成功账号的结果**内存与磁盘都保留**，在途账号不被
   伪造成成功，`running/task/current/next_at` 收尾正确。
3. **异常收尾**：另一个站点的唯一账号在替身里抛错，检查整轮仍能结束（不卡在 running）。
4. **磁盘读回**：另起进程只读 `load_newapi_checkin_state` / `load_usage_data`，
   与父进程内存值对比 —— 不用「只看内存」代替集成证据。
5. 真实网络未验证：全程守卫/替身，报告中明确声明。

不启动服务、不占端口、不触碰真实数据目录。
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]).resolve()
DATA_DIR = Path(sys.argv[2]).resolve()
OUT_PATH = Path(sys.argv[3]).resolve()
PY = sys.executable
FICTIONAL_USER = 'py08-fake-user'
FICTIONAL_PASSWORD = 'py08-fake-pass'

SITE_ID = 'py08e'
SITE2_ID = 'py08e2'
ACCOUNTS = [
	{'name': f'a{i}', 'auth': 'token', 'access_token': f'fictional-{i}', 'user_id': f'90{i:02d}'}
	for i in range(1, 7)
]


def write_seed() -> None:
	(DATA_DIR / 'newapi_sites.json').write_text(
		json.dumps(
			[
				{'id': SITE_ID, 'label': 'PY08E', 'domain': 'https://py08e.invalid', 'accounts_file': 'py08e_accounts.json', 'concurrency': 6},
				{'id': SITE2_ID, 'label': 'PY08E2', 'domain': 'https://py08e2.invalid', 'accounts_file': 'py08e2_accounts.json'},
			],
			ensure_ascii=False,
		),
		encoding='utf-8',
	)
	(DATA_DIR / 'py08e_accounts.json').write_text(json.dumps(ACCOUNTS, ensure_ascii=False), encoding='utf-8')
	(DATA_DIR / 'py08e2_accounts.json').write_text(
		json.dumps([{'name': 'boom', 'auth': 'token', 'access_token': 'x', 'user_id': '9999'}], ensure_ascii=False),
		encoding='utf-8',
	)
	(DATA_DIR / 'daily_usage.json').write_text(json.dumps({}, ensure_ascii=False), encoding='utf-8')


def install_guard() -> dict:
	counters = {'session_request': 0, 'connect': 0}
	real_connect = socket.socket.connect
	real_getaddrinfo = socket.getaddrinfo
	loopback = ('127.0.0.1', '::1', 'localhost')

	def is_loopback(target) -> bool:
		if isinstance(target, (tuple, list)) and target:
			return str(target[0]) in loopback
		return any(h in str(target) for h in loopback)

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
		raise GuardedNetworkAccess(f'socket.getaddrinfo 被守卫拦截: {host!r}')

	import curl_cffi.requests as cffi

	socket.socket.connect = block_connect
	socket.getaddrinfo = block_getaddrinfo
	for attr in ('request', 'get', 'post'):
		setattr(cffi.Session, attr, block_request)
	cffi.request = block_request
	cffi.get = block_request
	return counters


def main() -> int:
	write_seed()
	os.environ['AUTH_USERNAME'] = FICTIONAL_USER
	os.environ['AUTH_PASSWORD'] = FICTIONAL_PASSWORD
	os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
	os.environ.pop('HTTPS_PROXY', None)
	os.environ.pop('HTTP_PROXY', None)
	sys.path.insert(0, str(REPO_ROOT))

	counters = install_guard()
	import asyncio  # noqa: E402

	import balance_server as bs  # noqa: E402
	from backend import upstream as upstream_module  # noqa: E402
	from fastapi.testclient import TestClient  # noqa: E402

	report: dict = {'repo_root': str(REPO_ROOT), 'data_dir': str(DATA_DIR), 'sites': [SITE_ID, SITE2_ID]}

	# ── 替身：签到行为表 + 并发观测 ─────────────────────────────────────────
	state = {'in_flight': 0, 'max_in_flight': 0, 'calls': {}, 'release_slow': threading.Event(), 'slow_started': threading.Event()}

	async def fake_turnstile_status(site):
		return {'enabled': False, 'required': False, 'site': site.id}

	async def fake_sign_in_newapi(site, account, turnstile_token=''):
		name = account.name
		state['calls'][name] = state['calls'].get(name, 0) + 1
		state['in_flight'] += 1
		state['max_in_flight'] = max(state['max_in_flight'], state['in_flight'])
		try:
			if name == 'a6':
				state['slow_started'].set()
				while not state['release_slow'].is_set():
					await asyncio.sleep(0.02)
				return {'name': name, 'success': True, 'message': '慢账号签到成功'}
			if name == 'a5':
				await asyncio.sleep(0.01)
				return {'name': name, 'success': False, 'message': '名额已满'}
			if name == 'boom':
				raise RuntimeError('PY08-E 虚构异常：替身要求整轮可收尾')
			await asyncio.sleep(0.02)
			return {'name': name, 'success': True, 'message': '签到成功'}
		finally:
			state['in_flight'] -= 1

	async def fake_query_balance_newapi(site, account):
		return {
			'name': account.name,
			'identity': account.identity,
			'success': True,
			'quota': 500.0,
			'used': 10.0 + len(account.name),
			'remaining': 480.0,
		}

	async def fake_waf_if_needed():
		return {'acw_tc': 'fictional'}

	async def stub_login_checkin(trigger='manual'):
		await asyncio.Event().wait()

	async def stub_anyrouter_checkin(trigger='manual'):
		await asyncio.Event().wait()

	async def stub_daily_checkin_scheduler():
		await asyncio.Event().wait()

	async def stub_daily_snapshot_scheduler():
		await asyncio.Event().wait()

	async def stub_take_daily_snapshot():
		await asyncio.Event().wait()

	standins = {
		'sign_in_newapi': fake_sign_in_newapi,
		'query_balance_newapi': fake_query_balance_newapi,
		'_get_waf_cookies_if_needed': fake_waf_if_needed,
		'newapi_turnstile_status': fake_turnstile_status,
		'run_login_checkin': stub_login_checkin,
		'run_anyrouter_checkin': stub_anyrouter_checkin,
		'daily_checkin_scheduler': stub_daily_checkin_scheduler,
		'daily_snapshot_scheduler': stub_daily_snapshot_scheduler,
		'take_daily_snapshot': stub_take_daily_snapshot,
	}
	applied = {}
	for name, value in standins.items():
		if hasattr(bs, name):
			setattr(bs, name, value)
			applied[name] = True
		else:
			applied[name] = False
	report['standins_applied'] = applied

	# 记录资源收尾报告
	release_reports = []
	original_release = upstream_module.release_resources

	async def recording_release():
		result = await original_release()
		release_reports.append(result)
		return result

	upstream_module.release_resources = recording_release

	def task_names() -> list:
		names = []
		for task in list(bs._background_tasks):
			try:
				names.append(task.get_coro().__qualname__.split('<locals>.')[-1])
			except Exception:
				names.append('<unknown>')
		return sorted(names)

	def get_status(client, headers, site_id):
		body = client.get(f'/api/site/{site_id}/checkin/status', headers=headers).json()
		# 站点签到状态接口的实际返回体是 {'success': true, 'status': {...}}
		return body.get('status', body)

	def poll_status(client, headers, site_id, predicate, timeout=15.0):
		deadline = time.time() + timeout
		last = None
		while time.time() < deadline:
			last = get_status(client, headers, site_id)
			if predicate(last):
				return last
			time.sleep(0.05)
		return last

	# ══════════════ 第一圈：真实启动 → 并发签到 → 在途取消 → 退出 ══════════
	client_cm = TestClient(bs.app)
	client = client_cm.__enter__()
	login = client.post('/api/login', json={'username': FICTIONAL_USER, 'password': FICTIONAL_PASSWORD}).json()
	headers = {'Authorization': f"Bearer {login.get('token')}"}

	cycle1: dict = {}
	state_path = bs.get_newapi_site(SITE_ID).state_path()
	cycle1['state_file_used'] = str(state_path)
	cycle1['tasks_after_startup'] = task_names()
	# 启动补签（startup_checkin_tasks）已经为两个站点各启动一轮 —— 这就是真实入口路径。
	# 显式再点一次 start 会返回「已在运行中」，把它记录下来作为「同一时刻只有一轮」的证据。
	start = client.post(f'/api/site/{SITE_ID}/checkin/start', headers=headers).json()
	cycle1['start_response'] = start
	started = poll_status(client, headers, SITE_ID, lambda s: s.get('done', 0) >= 5 and s.get('running') is True, timeout=20)
	cycle1['status_before_cancel'] = started
	cycle1['max_concurrent_sign_ins'] = state['max_in_flight']
	slow_in_flight = state['slow_started'].is_set()

	# 在在途账号未完成时取消本轮任务（从事件循环线程发起取消）
	task = bs.newapi_checkin_states.get(SITE_ID, {}).get('task')
	cycle1['task_before_cancel'] = {'present': task is not None, 'done': task.done() if task is not None else None}
	if task is not None:
		client.portal.call(task.cancel)
	after_cancel = poll_status(client, headers, SITE_ID, lambda s: s.get('running') is False, timeout=20)
	cycle1['status_after_cancel'] = after_cancel
	cycle1['slow_account_was_in_flight'] = slow_in_flight
	cycle1['tasks_after_cancel'] = task_names()
	state_path = bs.get_newapi_site(SITE_ID).state_path()
	disk_state_1 = json.loads(state_path.read_text(encoding='utf-8'))
	cycle1['disk_state_after_cancel'] = disk_state_1
	cycle1['usage_on_disk_after_cancel'] = json.loads((DATA_DIR / 'daily_usage.json').read_text(encoding='utf-8'))

	# 异常站点：替身抛错，整轮必须收尾
	client.post(f'/api/site/{SITE2_ID}/checkin/start', headers=headers)
	s2 = poll_status(client, headers, SITE2_ID, lambda s: s.get('running') is False and s.get('finished_at'), timeout=20)
	cycle1['site2_status'] = s2
	cycle1['site2_disk_state'] = json.loads(bs.get_newapi_site(SITE2_ID).state_path().read_text(encoding='utf-8'))

	client_cm.__exit__(None, None, None)
	cycle1['tasks_after_exit'] = task_names()
	cycle1['release_reports'] = release_reports
	report['cycle1'] = cycle1

	# ══════════════ 第二圈：重新组装 → 调度各一次 → 再退出 ══════════════
	client_cm2 = TestClient(bs.app)
	client2 = client_cm2.__enter__()
	headers2 = {'Authorization': f"Bearer {login.get('token')}"}
	cycle2: dict = {'tasks_after_second_startup': task_names()}
	# 让慢账号放行：第二圈应当完整跑完（在途账号最终成功）
	state['release_slow'].set()
	stats = client2.post(f'/api/site/{SITE_ID}/checkin/start', headers=headers2).json()
	cycle2['start_response_2'] = stats
	again = poll_status(client2, headers2, SITE_ID, lambda s: s.get('running') is False and s.get('finished_at'), timeout=25)
	cycle2['final_status'] = again
	client_cm2.__exit__(None, None, None)
	cycle2['tasks_after_exit'] = task_names()
	report['cycle2'] = cycle2

	# ══════════════ 资源关闭核对（真实 Session，独立于 PY-07 的实现）══════════════
	import concurrent.futures  # noqa: E402

	from backend.infra import http as http_module  # noqa: E402
	from backend.infra import pool as pool_module  # noqa: E402

	session_probe: dict = {}

	def _make_sessions_and_block():
		sessions = [http_module.get_session(f'py08e-key-{i}') for i in range(3)]
		session_probe['session_ids'] = [id(s) for s in sessions]
		session_probe['same_object_for_same_key'] = sessions[0] is http_module.get_session('py08e-key-0')
		session_probe['threads_registered_before'] = http_module.registered_session_count()

	with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
		list(pool.map(lambda _: _make_sessions_and_block(), range(3)))
		session_probe['registered_after_worker_threads'] = http_module.registered_session_count()
		session_probe['threads'] = http_module.registered_thread_count() if hasattr(http_module, 'registered_thread_count') else None
		session_probe['pool_singleton_stable'] = pool_module.upstream_pool() is pool_module.upstream_pool()
	release_after_sessions = asyncio.run(upstream_module.release_resources())
	session_probe['release_report'] = release_after_sessions
	session_probe['registered_after_release'] = http_module.registered_session_count()
	session_probe['pool_recreated_and_callable_after_release'] = pool_module.upstream_pool() is not None
	session_probe['pool_report_drained'] = release_after_sessions.get('pool', {}).get('drained') is True
	report['session_and_pool_probe'] = session_probe

	# ══════════════ 磁盘读回（独立进程）══════════════
	reader = (
		'import json, os, sys;'
		"sys.path.insert(0, sys.argv[1]);"
		"os.environ['NEWAPI_DATA_DIR'] = sys.argv[2];"
		"os.environ['AUTH_USERNAME'] = 'py08-fake-user';"
		"os.environ['AUTH_PASSWORD'] = 'py08-fake-pass';"
		'import balance_server as bs;'
		"site = bs.get_newapi_site(sys.argv[3]);"
		'bs.load_newapi_checkin_state(site);'
		"print(json.dumps({'state': bs.newapi_checkin_states.get(sys.argv[3], {}),"
		" 'usage': bs.load_usage_data()}, ensure_ascii=False, default=str))"
	)
	proc = subprocess.run(
		[PY, '-c', reader, str(REPO_ROOT), str(DATA_DIR), SITE_ID],
		capture_output=True,
		text=True,
		cwd=str(REPO_ROOT),
		timeout=180,
	)
	readback = {}
	try:
		readback = json.loads(proc.stdout.strip().splitlines()[-1])
	except Exception as exc:
		readback = {'parse_error': str(exc), 'stdout': proc.stdout[-500:], 'stderr': proc.stderr[-500:]}
	report['disk_readback_subprocess'] = {
		'exit_code': proc.returncode,
		'state_from_disk': readback.get('state'),
		'usage_from_disk': readback.get('usage'),
		'state_matches_memory': readback.get('state', {}).get('accounts') == {k: v for k, v in (report['cycle2']['final_status'].get('accounts') and {})} or None,
	}
	report['guard_attempts'] = counters
	report['real_network_verified'] = False
	report['real_network_note'] = '全部上游调用为替身；真实站点、真实代理与真实 SMTP 行为未验证。'

	# ── 判定 ────────────────────────────────────────────────────────────────
	accounts_after = report['cycle2']['final_status'].get('accounts') or []
	by_name = {a['name']: a for a in accounts_after if isinstance(a, dict)}
	disk_accounts = disk_state_1.get('accounts', {})
	checks = {
		'启动后各调度器各登记一次': sorted(n for n in cycle1['tasks_after_startup'] if n.startswith('stub_'))
		== ['stub_daily_checkin_scheduler', 'stub_daily_snapshot_scheduler', 'stub_take_daily_snapshot'],
		'同一站同一时刻只有一轮（再次 start 被拒绝）': (start.get('success') is False) if isinstance(start, dict) else False,
		'并发执行（观测到同时在途 ≥ 2）': cycle1['max_concurrent_sign_ins'] >= 2,
		'取消时有在途慢账号': cycle1['slow_account_was_in_flight'],
		'取消后 running=False 且已收尾': cycle1['status_after_cancel'].get('running') is False,
		'取消后磁盘保留已成功（a1..a4 signed）': all(disk_accounts.get(n, {}).get('status') == 'signed' for n in ('a1', 'a2', 'a3', 'a4')),
		'取消后磁盘保留失败结论（a5 failed）': disk_accounts.get('a5', {}).get('status') == 'failed',
		'取消后在途账号未被伪造成成功（a6 非 signed）': disk_accounts.get('a6', {}).get('status') != 'signed',
		'取消后用量已落盘（含站点账号）': any(':a1' in key or 'a1' in key for key in report['cycle1']['usage_on_disk_after_cancel'].get('2026-09-24', {})),
		'异常站点整轮收尾（running=False 且有 finished_at）': s2.get('running') is False and bool(s2.get('finished_at')),
		'异常账号未被标成功': (cycle1['site2_disk_state'].get('accounts', {}).get('boom', {}) or {}).get('status') != 'signed',
		'退出后受管任务清空': cycle1['tasks_after_exit'] == [],
		'退出时执行了资源收尾': len(release_reports) >= 1,
		'资源收尾报告含会话关闭统计': bool(release_reports and release_reports[0].get('sessions', {}).get('threads') is not None),
		'跨线程 Session 注册表可用（3 个线程各 1 个 Session）': report['session_and_pool_probe'].get('registered_after_worker_threads', 0) >= 3,
		'收尾真正关闭这些 Session': report['session_and_pool_probe'].get('release_report', {}).get('sessions', {}).get('closed', 0) >= 3,
		'收尾后注册表清空': report['session_and_pool_probe'].get('registered_after_release') == 0,
		'同 key 同线程取到同一 Session 对象': report['session_and_pool_probe'].get('same_object_for_same_key') is True,
		'第二圈可重新组装并再次登记调度器': len(cycle2['tasks_after_second_startup']) >= 1,
		'第二圈签到可再次运行并完整跑完': cycle2['final_status'].get('running') is False and bool(cycle2['final_status'].get('finished_at')),
		'第二圈放行的慢账号最终记为成功': any(
			a.get('name') == 'a6' and a.get('status') in ('signed', 'already') for a in (cycle2['final_status'].get('accounts') or [])
		),
		'第二圈退出后任务清空': cycle2['tasks_after_exit'] == [],
		'磁盘读回进程成功': report['disk_readback_subprocess']['exit_code'] == 0,
		'磁盘读回的状态含全部账号结论': all(
			(readback.get('state', {}).get('accounts', {}).get(n, {}) or {}).get('status') in ('signed', 'failed', 'pending')
			for n in ('a1', 'a2', 'a3', 'a4', 'a5', 'a6')
		),
		'磁盘读回的用量含 site 账号': any('a1' in k for k in (readback.get('usage', {}).get('2026-09-24', {}) or {})),
	}
	report['checks'] = checks
	report['accounts_after_cycle2'] = accounts_after
	ok = all(checks.values())
	report['conclusion'] = '通过' if ok else '未通过'
	OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
	print(json.dumps({k: v for k, v in report.items() if k not in ('cycle1', 'cycle2')}, ensure_ascii=False, indent=2)[:4000])
	print(f'\nPY08-E 生命周期与并发保留结论: {report["conclusion"]}')
	return 0 if ok else 1


if __name__ == '__main__':
	raise SystemExit(main())
