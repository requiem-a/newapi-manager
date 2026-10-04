"""PY-07 场景证据（下半）：入口选择、完整启动与关闭、资源收尾、薄入口与代理信息。

对应 `docs/acceptance/python-refactor.md` §12 的 PY07-C—PY07-G。设计要点：

- **入口选择**用子进程 + 拦截 runner 验证（`uvicorn.run` 被替换成记录器），**不占用 8003**；
- **资源收尾给实际证据**：受控 Session 替身 + 在线程池里真实跑的受控请求，观测
  「取消等待者 ≠ 线程请求结束」、有界等待上界、以及关闭顺序；
- **薄入口审阅**用 AST 扫描（下层无反向导入、入口无业务循环/写盘实现/独立状态），
  并额外检查 provider 保存的钩子不是入口业务对象、入口闭包是「按名现读」而非快照；
- 全部离线：上游调用、代理探测都是替身，conftest 的 curl_cffi/socket/DNS 守卫全程生效。
"""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import backend.infra.http as infra_http
import backend.infra.pool as infra_pool
import backend.services.usage as usage_service
import backend.upstream as upstream
import balance_server as bs
from tests.test_py07_routes_static import _wait_until

PROJECT_ROOT = Path(bs.__file__).resolve().parent


# ═══════════════════════════════════════════════════════════════════════════
# PY07-C：两条入口路径（拦截 runner，不占端口）
# ═══════════════════════════════════════════════════════════════════════════

# 子进程里执行：拦截 `uvicorn.run`（记录但不监听），分别按
#   1. `python balance_server.py`（`__main__` 分支）
#   2. `uvicorn balance_server:app`（uvicorn 的真实装载器 + CLI 的调用形状）
# 两条路径装载，并输出可对账的组装摘要。**不绑定任何端口**。
ENTRY_PROBE_SRC = r'''
import json, runpy, sys, uvicorn

mode = sys.argv[1]
state = {}
rec = []

def fake_run(app=None, **kw):
	from fastapi.routing import APIRoute
	routes = [[sorted(r.methods)[0], r.path, r.endpoint.__name__] for r in app.routes
	          if isinstance(r, APIRoute) and r.path not in {'/openapi.json', '/docs', '/docs/oauth2-redirect', '/redoc'}]
	state['run_app'] = app
	rec.append({
		'host': kw.get('host'), 'port': kw.get('port'), 'routes': routes,
		'lifespan': app.router.lifespan_context is not None,
		'data_dir': str(app.state.data_dir),
	})

uvicorn.run = fake_run

if mode == 'script':
	ns = runpy.run_path('balance_server.py', run_name='__main__')
	app = ns['app']
	registry = app.state.task_registry
	# R04-f：TaskRegistry 不再有 owner/bind/_live_tasks 回读入口。任务表由组合层创建并
	# 注入，`app.state.task_registry.tasks` 就是唯一权威集合；入口 `_spawn` 转发到它。
	registry_owns_tasks = registry.tasks is ns['_task_registry'].tasks
	spawn_uses_registry = ns['_spawn'] is not None and registry.tasks is not None
else:
	from uvicorn.importer import import_from_string
	import balance_server as imported
	app = import_from_string('balance_server:app')
	uvicorn.run(app, host='127.0.0.1', port=8003)
	ns = {'app': app, '_task_registry': imported._task_registry}
	registry = app.state.task_registry
	registry_owns_tasks = registry is imported._task_registry and registry.tasks is imported._task_registry.tasks
	spawn_uses_registry = True

print(json.dumps({
	'mode': mode,
	'rec': rec,
	'run_target_is_module_app': state.get('run_app') is app,
	'routes': rec[0]['routes'],
	'data_dir': str(app.state.data_dir),
	'lifespan': rec[0]['lifespan'],
	'registry_has_owner_attr': hasattr(registry, 'owner') or hasattr(registry, 'bind'),
	'registry_owns_tasks': bool(registry_owns_tasks and spawn_uses_registry),
	'auth_routes': sorted(r[1] for r in rec[0]['routes'] if r[2] in ('login', 'logout', 'check_auth')),
}))
'''


def _run_entry_probe(mode: str, data_dir: Path) -> dict:
	"""在子进程里跑一次入口装载探针（runner 被拦截，不监听端口）。"""
	env = {
		**os.environ,
		'AUTH_USERNAME': 'py07-entry-user',
		'AUTH_PASSWORD': 'py07-entry-pass',
		'NEWAPI_DATA_DIR': str(data_dir),
		'PYTHONIOENCODING': 'utf-8',
	}
	proc = subprocess.run(
		[sys.executable, '-X', 'utf8', '-c', ENTRY_PROBE_SRC, mode],
		cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, timeout=300,
	)
	assert proc.returncode == 0, f'入口探针({mode})退出码 {proc.returncode}：{proc.stderr[-3000:]}'
	return json.loads(proc.stdout.strip().splitlines()[-1])


def test_PY07C_两条入口路径装载同一组装流程且不占用端口(tmp_path):
	"""`python balance_server.py` 与 `uvicorn balance_server:app` 得到同一份组装结果。"""
	data_dir = tmp_path / 'entry-data'
	data_dir.mkdir()
	script = _run_entry_probe('script', data_dir)
	uvicorn_mode = _run_entry_probe('uvicorn', data_dir)

	# 两条路径都进入真实组装：同一个 uvicorn runner 调用形状、同一个 52 条路由集合与顺序
	for probe in (script, uvicorn_mode):
		assert len(probe['rec']) == 1, f'{probe["mode"]} 必须恰好调用一次 uvicorn.run'
		assert probe['rec'][0]['host'] == '127.0.0.1' and probe['rec'][0]['port'] == 8003
		assert probe['lifespan'] is True, 'app 必须带生命周期（否则启动/收尾都不发生）'
		assert len(probe['routes']) == 52, f'{probe["mode"]} 路由数 {len(probe["routes"])}'
		assert probe['routes'][-1][1] == '/{full_path:path}', 'catch-all 必须在最后'
		assert probe['auth_routes'] == ['/api/check-auth', '/api/login', '/api/logout']
		# 进程环境优先：数据根是注入的临时目录，不是仓库根，也没读真实数据目录
		assert probe['data_dir'] == str(data_dir), probe['data_dir']

	assert script['routes'] == uvicorn_mode['routes'], '两条入口路径的组装结果必须一致'
	assert script['run_target_is_module_app'] is True, '`python balance_server.py` 必须运行模块级 app'
	assert uvicorn_mode['run_target_is_module_app'] is True, '`balance_server:app` 必须解析到模块级 app'
	# R04-f：registry 属当前 app（不再有 owner/bind 回读入口）；任务表就是 app 上那一份
	assert script['registry_has_owner_attr'] is False, 'TaskRegistry 不得再有 owner/bind（R04-f）'
	assert uvicorn_mode['registry_has_owner_attr'] is False
	assert script['registry_owns_tasks'] is True, '模块级 __main__ 运行的任务表必须是 app 上那一份'
	assert uvicorn_mode['registry_owns_tasks'] is True, '`balance_server:app` 的任务表必须是同一份'

	# 两条路径都没有真正监听：拦截器取代了 uvicorn.run，进程内没有 server 对象
	# （本用例只做进程内断言，不探测 8003 —— 该端口属于用户自己的进程）


# ═══════════════════════════════════════════════════════════════════════════
# PY07-D：完整组装启动 → 挂起实际入口任务 → 关闭 → 再启动一次
# ═══════════════════════════════════════════════════════════════════════════


class RecordingSession:
	"""受控 Session 替身：只记录 close，不碰真实网络与 TLS。"""

	def __init__(self, log: list):
		self.log = log
		self.closed = False
		self.cookies: dict = {}

	def close(self):
		self.closed = True
		self.log.append('session-closed')


@pytest.fixture
def py07_env(tmp_path, monkeypatch):
	"""PY-07（下半）隔离：数据文件、静态根、认证、默认上游替身都指向 tmp_path。"""
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'CONFIG_FILE', tmp_path / 'saved_config.json')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'new_accounts_config.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', tmp_path / 'agentrouter_accounts.json')
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	monkeypatch.setattr(bs, 'KEYS_CACHE_FILE', tmp_path / 'keys_cache.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_SESSION_FILE', tmp_path / 'agentrouter_sessions.json')
	# R04-b：站点路径的数据根由组合层显式绑定（`bs.DATA_DIR`），模型不再有隐式全局根。
	# 把绑定根指到 tmp_path 就隔离了真实读写的账号/状态文件，且走的是生产解析链。
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	monkeypatch.setattr(bs, 'FRONTEND_DIST', tmp_path / 'dist')
	monkeypatch.setattr(bs, 'LEGACY_INDEX', tmp_path / 'templates' / 'index.html')
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'py07-fake-user')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'py07-fake-pass')
	usage_service.reset_cache()
	bs.active_tokens.clear()
	bs._checkin_service().newapi_states.clear()
	bs.waf_cache.clear()
	# 签到设置用**一份新 dict**（既有用例会就地改模块级 `checkin_settings`，此处必须隔离，
	# 否则「自动签到开关」会被前面的用例留在关闭状态）
	monkeypatch.setattr(bs._checkin_service(), 'settings', {
		'agentrouter_auto': True, 'agentrouter_gap_min': 30, 'agentrouter_gap_max': 60, 'anyrouter_auto': True,
	})
	monkeypatch.setattr(bs._checkin_service(), 'checkin_state', {**bs._checkin_service().checkin_state, 'running': False, 'task': None, 'date': None,
		'total': 0, 'accounts': {}, 'order': [], 'current': None, 'next_at': None, 'logs': []})
	monkeypatch.setattr(bs._checkin_service(), 'anyrouter_state', {**bs._checkin_service().anyrouter_state, 'running': False, 'task': None,
		'date': None, 'total': 0, 'accounts': {}, 'logs': []})
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', lambda: _async_value({}))
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_token_accounts', lambda: [])
	# 今日已有快照：启动不补快照，只登记每日调度器（调度次数可数）
	usage_service.reset_cache()
	usage_service.USAGE_FILE.write_text(json.dumps({_today(): {}}), encoding='utf-8')
	yield tmp_path
	usage_service.reset_cache()


async def _async_value(value):
	return value


def _today() -> str:
	from datetime import datetime

	return datetime.now().strftime('%Y-%m-%d')


def _wait_until_sync(predicate, *, timeout: float = 10.0, step: float = 0.02) -> bool:
	"""同步有界轮询（用于测试线程里等另一个线程的动作，不阻塞事件循环）。"""
	import time

	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(step)
	return predicate()


def _registered_rounds(monkeypatch) -> list:
	"""包装入口 `_spawn`，记录每一轮实际登记的任务名（调度不重复的证据）。"""
	rounds: list = []
	real_spawn = bs._spawn

	def recording_spawn(coro):
		rounds.append(getattr(coro, '__name__', repr(coro)))
		return real_spawn(coro)

	monkeypatch.setattr(bs, '_spawn', recording_spawn)
	return rounds


def test_PY07D_完整组装启动挂起实际任务关闭再启动(py07_env, monkeypatch):
	"""真实 lifespan：进入 → 挂起实际入口任务 → 关闭（任务收束 + 最后 flush + 资源收尾）→ 再进入。"""
	order: list = []
	entered = {'n': 0}

	async def worker(trigger='manual'):
		"""实际入口任务体（替换 run_login_checkin）：进入后挂起，收尾时记一笔用量。"""
		entered['n'] += 1
		order.append('task-entered')
		try:
			await asyncio.Event().wait()
		finally:
			await asyncio.sleep(0)
			usage_service.record_account_usage('offline', 'py07d', 3.0, 9.0)
			order.append('task-cleaned')

	monkeypatch.setattr(bs, 'run_login_checkin', worker)
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [bs.LoginAccountItem(name='a', username='u', password='p')])
	rounds = _registered_rounds(monkeypatch)

	# R05.1 注入点迁移：退出收尾的 flush 现在走**当前 app 的用量服务实例**
	# （`balance_server._usage_service().flush`），不再是模块级 `usage_service.flush`
	# 的薄转发。默认入口 app 的 runtime 显式指向模块默认实例（`usage_service._default`），
	# 所以替换实例方法等价于替换原模块函数 —— 业务断言（顺序 + 落盘）逐字保留。
	real_flush = usage_service._default.flush

	def recording_flush():
		order.append('flush')
		return real_flush()

	monkeypatch.setattr(usage_service._default, 'flush', recording_flush)
	real_shutdown = infra_pool.shutdown_upstream_pool

	def recording_shutdown(wait=True):
		order.append(f'pool-shutdown(wait={wait})')
		return real_shutdown(wait=wait)

	monkeypatch.setattr(infra_pool, 'shutdown_upstream_pool', recording_shutdown)

	old_pool = infra_pool.upstream_pool()

	async def scenario():
		async with bs._lifespan(bs.app):
			# 启动补签登记的是**实际入口任务**（入口 startup → backend.checkin.startup_checkin_tasks）
			await _wait_until(lambda: bs._checkin_service().checkin_state.get('task') is not None, timeout=10)
			await _wait_until(lambda: entered['n'] == 1, timeout=10)
			first_task = bs._checkin_service().checkin_state['task']
			assert not first_task.done(), '挂起的实际任务此刻不应结束'
		after_first = {
			'first_done': first_task.done(),
			'rounds': list(rounds),
			'order': list(order),
			'remaining': len(bs._task_registry.tasks),
			'pool_replaced': infra_pool.upstream_pool() is not old_pool,
		}
		# 再进入一次：调度不重复，资源可重建
		async with bs._lifespan(bs.app):
			second_task = bs._checkin_service().checkin_state['task']
			await _wait_until(lambda: entered['n'] == 2, timeout=10)
			assert second_task is not None and not second_task.done()
		after_second = {'second_done': second_task.done(), 'remaining': len(bs._task_registry.tasks)}
		return after_first, after_second

	after_first, after_second = asyncio.run(scenario())

	assert after_first['first_done'] is True, '退出必须等待并结束已登记的实际任务'
	assert after_second['second_done'] is True, '第二轮退出同样必须收束任务'
	assert after_first['remaining'] == 0, f'退出后受管任务表必须清空：{after_first["remaining"]}'
	assert after_second['remaining'] == 0
	assert order.count('task-entered') == 2 and order.count('task-cleaned') == 2

	# 调度不重复：该轮登记「每日调度器」与「每日快照调度器」各恰一次，补签也恰一次
	first_round = after_first['rounds']
	assert first_round.count('daily_checkin_scheduler') == 1, first_round
	assert first_round.count('daily_snapshot_scheduler') == 1, first_round
	assert first_round.count('worker') == 1, f'启动补签每轮只登记一次：{first_round}'
	assert 'take_daily_snapshot' not in first_round, '今日已有快照时不得补快照'

	# 顺序：任务收尾 → 最后 flush → 资源收尾（线程池关闭）
	assert after_first['order'].index('task-cleaned') < after_first['order'].index('flush')
	assert after_first['order'].index('flush') < after_first['order'].index('pool-shutdown(wait=True)')
	assert after_first['pool_replaced'] is True, '关闭后必须能重新创建可用线程池'

	# 最后数据 flush：被收束任务在 finally 里记的账必须落盘
	disk = json.loads(usage_service.USAGE_FILE.read_text(encoding='utf-8'))
	assert disk[_today()]['offline:py07d']['used'] == 3.0, disk.get(_today())

	# 资源可重新创建：新池能真正跑任务，旧池拒绝新任务
	async def new_pool_works():
		loop = asyncio.get_running_loop()
		return await loop.run_in_executor(infra_pool.upstream_pool(), lambda: 'pool-ok')

	assert asyncio.run(new_pool_works()) == 'pool-ok'
	with pytest.raises(RuntimeError):
		old_pool.submit(lambda: None)


def test_PY07D_关闭后重建的Session是新的可用对象(py07_env, monkeypatch):
	"""Session 收尾后仍可重新创建：close 不是一次性的，关掉的是旧对象。"""
	log: list = []
	created: list = []

	def new_session(**kwargs):
		sess = RecordingSession(log)
		created.append(sess)
		return sess

	monkeypatch.setattr(infra_http, 'new_session', new_session)
	infra_http.close_all_sessions()
	first = infra_http.get_session('py07d-session', None)
	assert first in created and infra_http.registered_session_count() == 1

	report = infra_http.close_all_sessions()
	assert report['closed'] == 1 and report['errors'] == []
	assert first.closed is True
	assert infra_http.registered_session_count() == 0

	second = infra_http.get_session('py07d-session', None)
	assert second is not first, '关闭后必须能重新创建 Session'
	assert second.closed is False
	infra_http.close_all_sessions()


# ═══════════════════════════════════════════════════════════════════════════
# PY07-E：取消等待者 ≠ 线程请求结束；资源按顺序回收
# ═══════════════════════════════════════════════════════════════════════════


def test_PY07E_取消等待者在途线程请求仍按顺序回收(py07_env, monkeypatch):
	"""工作线程上跑受控请求 → 取消等待者 → 最终退出：等待的是线程，不是协程。

	R06 起（S05 修复）：收尾**先等线程请求真正结束，再关 Session、再关池**。等待期间
	`shutdown(wait=True)` 还没被调用（池还要用来恢复出口），因此断言点从「进入 shutdown」
	改成「池在途计数 > 0 时绝不关 Session / 绝不宣布已排空」；放行后请求结束、收尾按
	顺序完成（关池 → 关 Session → 报告 drained）。
	"""
	log: list = []
	sessions: list = []
	gate = threading.Event()

	def new_session(**kwargs):
		sess = RecordingSession(log)
		sessions.append(sess)
		return sess

	monkeypatch.setattr(infra_http, 'new_session', new_session)

	class FakeResponse:
		status_code = 200
		text = '{}'
		cookies: dict = {}

		def json(self):
			return {}

	def work(i: int):
		"""底层「同步请求」：占住工作线程并把 Session 建在该线程上，直到放行。"""
		infra_http.get_session(f'py07e-{i}', None)
		log.append(f'request-started-{i}')
		gate.wait(10)
		log.append(f'request-done-{i}')
		return i

	real_shutdown = infra_pool.shutdown_upstream_pool

	def recording_shutdown(wait=True):
		"""记录关闭的进入与返回：进入 = 开始等在途请求，返回 = 线程池真的关掉了。"""
		log.append(f'pool-shutdown-enter(wait={wait})')
		try:
			return real_shutdown(wait=wait)
		finally:
			log.append(f'pool-shutdown-exit(wait={wait})')

	monkeypatch.setattr(infra_pool, 'shutdown_upstream_pool', recording_shutdown)

	async def scenario():
		pool = infra_pool.upstream_pool()
		# 直接 submit 到线程池：拿到的是 concurrent.futures.Future —— 观察线程侧的真实状态。
		# （`loop.run_in_executor` 返回的 asyncio 包装 future 被取消时会变成 done，
		#   那样就看不到「线程请求仍在跑」这件事。）
		futures = [pool.submit(work, i) for i in range(3)]

		# 工作线程已经拿着 Session 在跑（底层请求尚未完成）
		await _wait_until(lambda: len(sessions) == 3 and not any(e.startswith('request-done') for e in log), timeout=10)

		waiters = [asyncio.ensure_future(asyncio.wrap_future(f)) for f in futures]
		await asyncio.sleep(0)
		for w in waiters:
			w.cancel()
		with contextlib.suppress(asyncio.CancelledError):
			await asyncio.gather(*waiters, return_exceptions=True)

		# 取消等待者**没有**结束线程请求：三个底层请求仍在跑
		assert all(f.running() and not f.done() for f in futures), '协程取消不得被当成线程请求结束'
		assert infra_http.registered_session_count() == 3, '三个 Session 仍被线程持有'

		# 最终退出：真实收尾编排（有界等待 → 关池 → 关 Session）
		teardown = asyncio.ensure_future(upstream.release_resources(timeout=10))
		await asyncio.sleep(0.2)
		assert not teardown.done(), '在途请求未结束时收尾不得提前返回'
		assert 'session-closed' not in log, '在途请求结束前不得关闭 Session'
		assert 'pool-shutdown-enter(wait=True)' not in log, '在途请求结束前不得关池（恢复还要用它）'
		assert all(not f.done() for f in futures)

		gate.set()  # 放行底层请求
		report = await asyncio.wait_for(teardown, timeout=15)
		finished = [await asyncio.wait_for(asyncio.wrap_future(f), timeout=10) for f in futures]
		assert sorted(finished) == [0, 1, 2]
		return report

	report = asyncio.run(scenario())

	# 收尾报告与关闭顺序都可证明：请求全部结束后才关线程池，关池之后才关 Session
	assert report['pool']['drained'] is True and report['pool']['timed_out'] is False
	assert report['sessions']['closed'] == 3 and report['sessions']['errors'] == []
	assert infra_http.registered_session_count() == 0
	assert all(s.closed for s in sessions), '拥有的 Session 必须真的被关闭'
	shutdown_done_at = log.index('pool-shutdown-exit(wait=True)')
	done_at = [log.index(f'request-done-{i}') for i in range(3)]
	closed_at = [i for i, entry in enumerate(log) if entry == 'session-closed']
	assert all(i < shutdown_done_at for i in done_at), f'请求结束必须早于关池完成：{log}'
	assert len(closed_at) == 3 and all(max(done_at) < i < shutdown_done_at for i in closed_at), f'顺序应为请求结束、关 Session、关池：{log}'

	# 关停不是一次性：新的池仍可用
	async def new_pool_works():
		loop = asyncio.get_running_loop()
		return await loop.run_in_executor(infra_pool.upstream_pool(), lambda: 'ok')

	assert asyncio.run(new_pool_works()) == 'ok'


def test_PY07E_有界等待超时不无限挂住退出(py07_env, monkeypatch):
	"""上界规则写死在代码里：等满 `POOL_DRAIN_TIMEOUT` 就放弃等待并记录，不无限挂住退出。

	R06 起（S05 修复）：超时**不再关闭仍在途请求使用的 Session / 池**（旧实现
	`shutdown(wait=False)` + 无条件 `close_all_sessions()` 会在 worker 仍在跑时关掉它的
	Session）。超时后池保持 draining，责任移交给进程级收尾协调者；放行 worker 后由它
	等真正结束、关闲置 Session、关池（§R06.5）。本用例断言的就是这条新契约。
	"""
	log: list = []
	gate = threading.Event()
	finished = threading.Event()

	def new_session(**kwargs):
		return RecordingSession(log)

	monkeypatch.setattr(infra_http, 'new_session', new_session)
	monkeypatch.setattr(upstream, 'POOL_DRAIN_TIMEOUT', 0.3)

	def slow_work():
		infra_http.get_session('py07e-timeout', None)
		gate.wait(10)  # 一直不放行：模拟卡住的上游请求
		finished.set()
		return 'slow-done'

	real_shutdown = infra_pool.shutdown_upstream_pool

	def recording_shutdown(wait=True):
		log.append(f'pool-shutdown-enter(wait={wait})')
		try:
			return real_shutdown(wait=wait)
		finally:
			log.append(f'pool-shutdown-exit(wait={wait})')

	monkeypatch.setattr(infra_pool, 'shutdown_upstream_pool', recording_shutdown)

	async def scenario():
		loop = asyncio.get_running_loop()
		stuck = loop.run_in_executor(infra_pool.upstream_pool(), slow_work)
		await _wait_until(lambda: infra_http.registered_session_count() == 1, timeout=10)
		report = await upstream.release_resources()
		return report, stuck

	try:
		report, stuck = asyncio.run(scenario())
		assert report['pool']['timed_out'] is True, report
		assert report['pool']['drained'] is False
		assert report['pool']['waited_seconds'] >= 0.3, report['pool']
		assert report['pool']['timeout'] == 0.3
		# S05 修复：超时分支**不关**仍在途请求使用的 Session、也不关池
		assert report['sessions']['closed'] == 0, '在途请求仍在使用 Session 时不得关闭它'
		assert report['sessions'].get('skipped_reason') == 'raw-in-flight'
		assert 'pool-shutdown-enter(wait=True)' not in log, f'在途未结束时不得关池：{log}'
		assert 'session-closed' not in log
		assert infra_http.registered_session_count() == 1, 'Session 责任仍在（未丢）'
		assert infra_pool.upstream_pool() is not None
	finally:
		gate.set()
		# 放行后卡住的线程自行结束；协调者随后完成真正的收尾（关池 + 关闲置 Session）
		assert finished.wait(10), '放行后受控请求必须结束'
		from backend.infra import cleanup as cleanup_infra

		assert cleanup_infra.coordinator().wait_idle(15), '协调者必须把移交的收尾做完'
		assert _wait_until_sync(lambda: 'session-closed' in log, timeout=10), f'放行后 Session 应被关闭：{log}'
		assert _wait_until_sync(lambda: 'pool-shutdown-exit(wait=True)' in log, timeout=10), f'放行后池应关闭：{log}'
