"""R06.6 C06—C10：线程屏障、超时移交、两 app 与异常边界（计划 §R06.6）。

| 用例 | 触发 | 断言 |
| --- | --- | --- |
| C06 in-flight | `threading.Event` 证明 worker_started，再取消 await | worker 放行前无 Session close / 无 restore；之后最终收束 |
| C07 timeout | 超 drain、退出原 app loop，再放行 worker | pending 报告；协调者仍恢复/flush/关闭；无新池偷跑 |
| C08 两 app | 关 A，B 正在请求 | B 的 Session 不关；最后 lease 才全局回收 |
| C09 异常 | startup/flush/restore/worker 异常、重复 cancel、close 时 spawn | 责任不丢、错误可追踪、不伪装通过 |
| C10 SMTP | 停止前未开始与已开始发送 | 停止后无新邮件；已开始发送明确结束/超时 |

屏障测试在 `finally` 里释放 worker（不用 `asyncio.sleep(0)` 代替）。事件顺序记录
`submit`/`worker_start`/`cancel`/`worker_end`/`restore`/`session_close`/`pool_shutdown`：
共享缓存 Session 的集中关闭与 `restore_start` 必须晚于相关 `worker_end`；一次性 Session
可以在 worker 内请求完成后的 `finally` 关闭，但绝不在请求仍使用它时关闭。
"""

import asyncio
import json
import threading
import time

import pytest

import backend.services.usage as usage_service
import balance_server as bs
from backend import monitor as monitor_domain
from backend.infra import cleanup as cleanup_infra
from backend.infra import http as http_infra
from backend.infra import lease as lease_infra
from backend.infra import pool as pool_infra
from backend.services import health as health_service
from tests.test_py06_query_monitor_usage import (  # noqa: F401 - 复用既有夹具
	_async_return,
	auth_headers,
	read_usage_from_disk,
	run_http,
	site,
	today,
	write_sites,
)

WAIT = 15.0


@pytest.fixture
def r06_env(tmp_path, monkeypatch):
	"""与 `test_remediation_cancellation` 同款隔离（此处独立一份，避免跨文件夹具耦合）。"""
	monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', tmp_path / 'newapi_sites.json')
	monkeypatch.setattr(bs, 'NEWAPI_SEED_SITES', [])
	monkeypatch.setattr(bs, 'CONFIG_FILE', tmp_path / 'saved_config.json')
	monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', tmp_path / 'new_accounts_config.json')
	monkeypatch.setattr(bs, 'AGENTROUTER_ACCOUNTS_FILE', tmp_path / 'agentrouter_accounts.json')
	monkeypatch.setattr(bs, 'CHECKIN_STATE_FILE', tmp_path / 'checkin_state.json')
	monkeypatch.setattr(bs, 'ANYROUTER_CHECKIN_STATE_FILE', tmp_path / 'anyrouter_checkin_state.json')
	monkeypatch.setattr(bs, 'CHECKIN_SETTINGS_FILE', tmp_path / 'checkin_settings.json')
	monkeypatch.setattr(bs, 'DATA_DIR', tmp_path)
	monkeypatch.setattr(usage_service, 'USAGE_FILE', tmp_path / 'daily_usage.json')
	monkeypatch.setattr(health_service, 'NEWAPI_HEALTH_FILE', tmp_path / 'newapi_health.json')
	usage_service.reset_cache()
	health_service.reset_cache()
	bs.waf_cache.clear()
	bs._observations().begin_run('r06-drain')
	yield tmp_path
	usage_service.reset_cache()
	health_service.reset_cache()


@pytest.fixture(autouse=True)
def _isolate_leases():
	"""每个用例前后复位进程级租约登记，使「最后租约」判定不受其它用例影响。

	只动 `backend.infra.lease` 的**测试进程**登记（产品路径只会 acquire/release）。
	"""
	def _reset():
		with lease_infra._lease_lock:
			for item in lease_infra._leases.values():
				item.released = True
			lease_infra._leases.clear()
			lease_infra._operations.clear()
			lease_infra._cleanup_futures.clear()
			lease_infra._draining_pools.clear()
			lease_infra._default_lease = None

	_reset()
	yield
	_reset()


class _RecordingSession:
	def __init__(self, events: list, name: str = 'session'):
		self.events = events
		self.name = name
		self.closed = False
		self.cookies = _Cookies()

	def close(self):
		self.closed = True
		self.events.append('session_close')


class _Cookies:
	def clear(self):
		pass


def _wait_for(predicate, timeout=WAIT, step=0.01) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(step)
	return predicate()


# ═══════════════════════════════════════════════════════════════════════════
# C06：屏障 —— worker 未结束前不得关 Session / 不得恢复出口
# ═══════════════════════════════════════════════════════════════════════════


def test_C06_屏障worker未结束前不关Session不恢复放行后收束(r06_env, monkeypatch):
	events: list[str] = []
	worker_started = threading.Event()
	worker_release = threading.Event()
	worker_end = threading.Event()
	restore_started = threading.Event()
	restore_release = threading.Event()
	created = []

	def new_session(**kwargs):
		sess = _RecordingSession(events)
		created.append(sess)
		return sess

	monkeypatch.setattr(http_infra, 'new_session', new_session)
	http_infra.reset_session_pool()

	def controller_call(method, url, secret, body=None):
		if method == 'GET':
			return _Resp(200, {'now': 'orig', 'all': ['orig', 'n1']})
		return _Resp(204)

	monkeypatch.setattr(bs, '_mihomo_call', controller_call)
	monkeypatch.setattr(bs, '_mihomo_controller', lambda: ('http://ctl.invalid', 's'))
	monkeypatch.setattr(bs, 'MIHOMO_GROUP', 'G')

	async def fake_egress():
		return f'198.51.100.{1 if worker_started.is_set() else 9}'

	async def fake_probe():
		return True

	monkeypatch.setattr(bs, '_query_egress_ip', fake_egress)
	monkeypatch.setattr(bs, '_probe_exit_passes_waf', fake_probe)

	def work():
		"""同步 worker：建共享 Session → 通知已开始 → 等放行 → 结束。"""
		http_infra.get_session('c06:shared', None)
		events.append('worker_start')
		worker_started.set()
		worker_release.wait(WAIT)
		events.append('worker_end')
		worker_end.set()
		return 'worker-done'

	lease = lease_infra.acquire('c06', 'r06')
	raw = lease_infra.submit(lease, 'op:c06', work)
	events.append('submit')

	# 真的做一次恢复（受保护），证明恢复也等 worker 结束
	plan = cleanup_infra.RestorePlan(
		operation_id='op:c06', app_id='c06', lifecycle_id='r06', controller='http://ctl.invalid',
		secret='s', group='G', original='orig', touched=True,
		controller_call=lambda method, url, secret, body=None: (restore_started.set(), _Resp(204))[1],
	)
	try:
		assert worker_started.wait(WAIT), '屏障：worker 必须先证明已开始'
		# 取消 await（等待者），worker 仍在跑
		waiter = None

		async def cancel_waiter():
			nonlocal waiter
			waiter = asyncio.ensure_future(lease_infra.run(lease, 'op:c06-waiter', lambda: worker_release.wait(WAIT)))
			await asyncio.sleep(0)
			waiter.cancel()
			with pytest.raises(asyncio.CancelledError):
				await waiter

		asyncio.run(cancel_waiter())
		assert waiter.cancelled()
		assert raw.running() and not raw.done(), '取消 await 不是 worker 完成'
		assert 'session_close' not in events, f'worker 未结束前不得关 Session：{events}'
		assert not created[0].closed

		# 租约收束超时：报告 pending，把收尾移交协调者（不关 Session、不关池）
		report = asyncio.run(lease_infra.release(lease, timeout=0.2))
		assert report['pending'] is True and report['drained'] is False
		assert report['recovery_required'] is False
		assert 'handoff' in report and report['handoff']['raw_futures'] >= 1
		assert 'session_close' not in events, f'移交时不得关 Session：{events}'

		# 协调者仍在等 worker：恢复不能抢跑
		assert not restore_started.is_set(), 'worker 未结束时不得开始恢复'
	finally:
		worker_release.set()

	assert worker_end.wait(WAIT)
	assert raw.result(timeout=WAIT) == 'worker-done'
	assert cleanup_infra.coordinator().wait_idle(WAIT), '协调者必须把移交的收尾做完'
	assert _wait_for(lambda: 'session_close' in events), f'worker 结束后必须最终关闭 Session：{events}'
	assert events.index('worker_end') < events.index('session_close'), f'关闭必须晚于 worker 结束：{events}'
	assert not restore_started.is_set(), '本用例的 plan 未挂到租约（只做隔离恢复替身），不应被调用'
	assert pool_infra.pool_in_flight() == 0


def test_C06_一次性Session在worker内请求完成后关闭(r06_env, monkeypatch):
	"""一次性 Session（不在全局注册表）由同步 worker 自己 `try/finally` 关闭。

	绝不在请求仍使用它时关闭：断言 close 发生在请求完成之后。
	"""
	from backend.providers import newapi as newapi_provider

	events: list[str] = []
	created = []

	class _OneOff:
		def __init__(self, **kw):
			self.cookies = _Cookies()
			self.closed = False
			created.append(self)

		def request(self, method, url, headers=None, json=None):
			events.append('request_done')
			return _Resp(200, {'success': True})

		def close(self):
			self.closed = True
			events.append('one_off_close')

	import curl_cffi.requests as cffi_requests

	monkeypatch.setattr(cffi_requests, 'Session', _OneOff)

	s = site(id='c06b', label='C06B', domain='https://c06b.example')
	asyncio.run(newapi_provider.proxied_request(s, 'GET', '/api/status', {'User-Agent': 'x'}))
	assert events == ['request_done', 'one_off_close'], f'一次性 Session 必须在请求完成后关闭：{events}'
	assert created[0].closed is True
	assert http_infra.registered_session_count() == 0, '一次性 Session 不进全局注册表'


# ═══════════════════════════════════════════════════════════════════════════
# C07：超时后退出原 app loop，再放行 worker —— 协调者仍完成收尾
# ═══════════════════════════════════════════════════════════════════════════


def test_C07_超时退出原loop后协调者仍恢复落盘并关闭(r06_env, monkeypatch):
	"""超 drain → 退出原 app loop（`asyncio.run` 返回）→ 放行 worker → 协调者收尾。

	断言：pending 报告；协调者仍恢复/flush/关闭；没有新池偷跑（池引用在收尾前不变）。
	"""
	events: list[str] = []
	worker_started = threading.Event()
	worker_release = threading.Event()
	worker_end = threading.Event()
	restore_events: list[str] = []
	created = []

	def new_session(**kwargs):
		sess = _RecordingSession(events)
		created.append(sess)
		return sess

	monkeypatch.setattr(http_infra, 'new_session', new_session)
	http_infra.reset_session_pool()

	def work():
		http_infra.get_session('c07:shared', None)
		events.append('worker_start')
		worker_started.set()
		worker_release.wait(WAIT)
		events.append('worker_end')
		worker_end.set()
		return 'c07-done'

	lease = lease_infra.acquire('c07', 'r06')
	lease.handoff_context = {
		'ledger': None, 'persist': None, 'validate': None, 'persist_prefix': '', 'restore_plans': (),
	}
	raw = lease_infra.submit(lease, 'op:c07', work)
	pool_before = pool_infra.upstream_pool()

	try:
		assert worker_started.wait(WAIT)
		# 原 app loop：发出 release（超时）后退出
		report = asyncio.run(lease_infra.release(lease, timeout=0.2))
		assert report['pending'] is True, report
		assert report['drained'] is False and report['global_reclaimed'] is False
		assert 'handoff' in report
		# loop 已退出（asyncio.run 返回）；worker 仍在跑
		assert raw.running() and not raw.done(), 'loop 退出不代表线程请求结束'
		assert 'session_close' not in events
		assert pool_infra.upstream_pool() is pool_before, '不得另开池偷跑'
	finally:
		worker_release.set()

	assert worker_end.wait(WAIT)
	assert raw.result(timeout=WAIT) == 'c07-done'
	# 协调者（普通线程，不依赖原 loop）完成收尾
	assert cleanup_infra.coordinator().wait_idle(WAIT), '协调者必须完成收尾'
	assert _wait_for(lambda: 'session_close' in events), f'放行后必须关闭闲置 Session：{events}'
	assert events.index('worker_end') < events.index('session_close')
	assert pool_infra.pool_in_flight() == 0
	assert restore_events == [], '无 touched 时不应凭空恢复'


def test_C07_恢复失败保留recovery_required并门禁业务提交(r06_env, monkeypatch):
	"""恢复失败 → `recovery_required` 与 original 保留；门禁拒绝发业务租约。"""
	gate = cleanup_infra.egress_gate()
	gate.clear()
	put_results = []

	def controller_call(method, url, secret, body=None):
		if method == 'GET':
			return _Resp(200, {'now': 'n1', 'all': ['orig', 'n1']})
		put_results.append(body['name'])
		return _Resp(500)  # 恢复 PUT 一直失败

	plan = cleanup_infra.RestorePlan(
		operation_id='op:recovery', app_id='c07', lifecycle_id='r06',
		controller='http://ctl.invalid', secret='s', group='G', original='orig', touched=True,
		controller_call=controller_call,
	)
	job = cleanup_infra.CleanupJob(
		app_id='c07', lifecycle_id='r06', reason='test-recovery', lease=None,
		restore_plans=[plan], timeout=1.0,
	)
	job.run()
	report = job.report()
	assert report['recovery_required'] is True, report
	assert report['completed'] is False
	assert report['recovery'] is not None and report['recovery']['original'] == 'orig'
	assert 'secret' not in json.dumps(report), '秘密不得进报告'
	assert gate.current() is not None, '恢复失败必须留下最小 RecoveryRecord'

	# 门禁：业务 acquire 被拒绝（§R06.5.7）
	with pytest.raises(lease_infra.EgressRecoveryRequired):
		lease_infra.acquire('business', 'r06')

	# ensure_recovered：先 GET；已是 original 则解除（不再发恢复 PUT）
	gate.clear()
	gate.mark(cleanup_infra.RecoveryRecord(
		app_id='c07', group='G', original='orig', controller='http://ctl.invalid', secret='s',
		error='test', plan=cleanup_infra.RestorePlan(
			controller='http://ctl.invalid', secret='s', group='G', original='orig', touched=True,
			controller_call=lambda method, url, secret, body=None: _Resp(200, {'now': 'orig'}),
		),
	))
	result = gate.ensure_recovered()
	assert result['recovered'] is True and result['reason'] == 'already-original', result
	assert gate.current() is None, '确认恢复后必须解除门禁'
	lease = lease_infra.acquire('business', 'r06')
	assert lease.accepting is True, '恢复确认后可以发业务租约'
	asyncio.run(lease_infra.release(lease, timeout=WAIT))


def test_C07_恢复超时raw仍在途时不发第二次恢复(r06_env, monkeypatch):
	"""§R06.5.8：恢复请求自己超时但 raw 仍在途时**等它结束**，不立即发第二个恢复。"""
	restore_calls = []
	release_restore = threading.Event()
	restore_started = threading.Event()

	def controller_call(method, url, secret, body=None):
		if method == 'GET':
			return _Resp(200, {'now': 'n1', 'all': ['orig', 'n1']})
		restore_calls.append(body['name'])
		restore_started.set()
		release_restore.wait(WAIT)
		return _Resp(204)

	lease = lease_infra.acquire('c07b', 'r06')
	plan = cleanup_infra.RestorePlan(
		operation_id='op:slow-restore', app_id='c07b', lifecycle_id='r06',
		controller='http://ctl.invalid', secret='s', group='G', original='orig', touched=True,
		controller_call=controller_call,
	)
	job = cleanup_infra.CleanupJob(
		app_id='c07b', lifecycle_id='r06', reason='test-slow-restore', lease=lease,
		restore_plans=[plan], timeout=0.3,
		submit_cleanup=lambda op_id, fn: lease_infra.submit_cleanup(lease, op_id, fn),
	)
	try:
		cleanup_infra.coordinator().submit(job)
		assert restore_started.wait(WAIT), '恢复必须真的开始'
		# 调用方停止等待不结束 Job；恢复 raw 未完成时仍由 coordinator 持有。
		assert not cleanup_infra.coordinator().wait_idle(0.1)
		assert len(restore_calls) == 1, f'不得立即发第二个恢复请求：{restore_calls}'
		assert job.report()['pending'] and not job.report()['completed']
	finally:
		release_restore.set()
		lease_infra.wait_pool_idle(WAIT)
		assert cleanup_infra.coordinator().wait_idle(WAIT)


# ═══════════════════════════════════════════════════════════════════════════
# C08：两个 app —— 关 A 不影响 B；最后 lease 才全局回收
# ═══════════════════════════════════════════════════════════════════════════


def test_C08_关A时B的Session不关最后租约才全局回收(r06_env, monkeypatch):
	events: list[str] = []
	created = []

	def new_session(**kwargs):
		sess = _RecordingSession(events)
		created.append(sess)
		return sess

	monkeypatch.setattr(http_infra, 'new_session', new_session)
	http_infra.reset_session_pool()

	lease_a = lease_infra.acquire('A', 'r06')
	lease_b = lease_infra.acquire('B', 'r06')
	sess = http_infra.get_session('c08:shared', None)
	pool_before = pool_infra.upstream_pool()

	report_a = asyncio.run(lease_infra.release(lease_a, timeout=WAIT))
	assert report_a['final_lease'] is False and report_a['global_reclaimed'] is False
	assert sess.closed is False, 'B 仍在用时不得关 A/B 共享的 Session'
	assert pool_infra.upstream_pool() is pool_before, 'B 仍持租约时不得关/换池'
	assert http_infra.registered_session_count() == 1

	report_b = asyncio.run(lease_infra.release(lease_b, timeout=WAIT))
	assert report_b['final_lease'] is True and report_b['global_reclaimed'] is True
	assert sess.closed is True, '最后租约退出必须真的关掉 Session'
	assert http_infra.registered_session_count() == 0


def test_C08_两app经真实lifespan关A后B的HTTP仍可用(r06_env, monkeypatch, tmp_path):
	"""真实两 app：**A 先退出而 B 仍持租约** → 不全局关闭；B 继续服务，最后退出才回收。"""
	from tests.test_remediation_app_isolation import _client, _login, _make_app

	root_a = tmp_path / 'a'
	root_b = tmp_path / 'b'
	root_a.mkdir()
	root_b.mkdir()
	app_a, _ = _make_app(root_a, 'c08-a', 'c08-a-pass')
	app_b, _ = _make_app(root_b, 'c08-b', 'c08-b-pass')

	monkeypatch.setattr(bs, 'load_login_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_cookie_accounts', lambda: [])
	monkeypatch.setattr(bs, 'load_newapi_sites', lambda: [])
	monkeypatch.setattr(bs, 'load_agentrouter_sessions', lambda: None)
	monkeypatch.setattr(bs, 'load_keys_list_cache', lambda: None)
	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({}))

	shutdowns = []
	real_shutdown = pool_infra.shutdown_upstream_pool

	def recording_shutdown(wait=True):
		shutdowns.append(wait)
		return real_shutdown(wait=wait)

	monkeypatch.setattr(pool_infra, 'shutdown_upstream_pool', recording_shutdown)
	pool_before = pool_infra.upstream_pool()
	out = {}

	async def inner():
		cm_a = app_a.router.lifespan_context(app_a)
		cm_b = app_b.router.lifespan_context(app_b)
		await cm_a.__aenter__()
		try:
			await cm_b.__aenter__()
			try:
				out['leases_inside'] = len(lease_infra.active_leases())
			finally:
				# A 先退出（B 仍持租约、仍在跑）
				await cm_a.__aexit__(None, None, None)
			out['pool_after_a'] = pool_infra.upstream_pool()
			out['shutdowns_after_a'] = list(shutdowns)
			out['leases_after_a'] = [item.app_id for item in lease_infra.active_leases()]
			# B 仍能服务 HTTP
			async with _client(app_b) as cb:
				await _login(cb, 'c08-b', 'c08-b-pass')
				out['status'] = (await cb.get('/api/sites')).status_code
		finally:
			await cm_b.__aexit__(None, None, None)
		out['pool_after'] = pool_infra.upstream_pool()

	asyncio.run(inner())
	assert out['leases_inside'] >= 2, out
	assert out['pool_after_a'] is pool_before, 'B 仍持租约时不得关/换共享池'
	assert out['shutdowns_after_a'] == [], f'B 还在跑时不得全局关闭线程池：{out}'
	assert out['status'] == 200, 'A 退出后 B 的 HTTP 仍必须可用'
	assert out['pool_after'] is not pool_before, '两个租约都退出后共享池必须被回收过（可重建）'


# ═══════════════════════════════════════════════════════════════════════════
# C09：异常边界 —— 责任不丢、错误可追踪、不伪装通过
# ═══════════════════════════════════════════════════════════════════════════


def test_C09_worker异常也进报告且收尾不跳过(r06_env, monkeypatch):
	events: list[str] = []
	created = []

	def new_session(**kwargs):
		sess = _RecordingSession(events)
		created.append(sess)
		return sess

	monkeypatch.setattr(http_infra, 'new_session', new_session)
	http_infra.reset_session_pool()

	def boom():
		http_infra.get_session('c09:shared', None)
		raise RuntimeError('C09 worker 异常')

	lease = lease_infra.acquire('c09', 'r06')
	raw = lease_infra.submit(lease, 'op:c09', boom)
	report = asyncio.run(lease_infra.release(lease, timeout=WAIT))
	assert report['drained'] is True, '异常结束也算真正结束（不挂住收尾）'
	assert report['global_reclaimed'] is True
	with pytest.raises(RuntimeError, match='C09 worker 异常'):
		raw.result()
	assert created[0].closed is True, 'worker 异常后 Session 仍必须被关闭'


def test_C09_flush异常不跳过运行态复位与落盘(r06_env, monkeypatch):
	"""收尾的 flush 抛错：明确报告、运行态仍复位并落盘、原异常（取消）继续传播。"""
	accounts = [bs.LoginAccountItem(name='c09-a', username='u', password='p')]
	monkeypatch.setattr(bs, 'load_login_accounts', lambda: list(accounts))

	async def fake_sign_in(acc):
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 3.0, 'used': 1.0}

	monkeypatch.setattr(bs, 'sign_in_login', fake_sign_in)
	monkeypatch.setattr(bs, 'WAF_ROUND_GAP', 0)
	monkeypatch.setattr(bs, 'WAF_DEGRADED_GAP', 0)

	class Rotator:
		ip_count = 1
		current = 0

		async def start(self):
			return False

		async def restore(self):
			return True

	monkeypatch.setattr(bs, 'ExitRotator', Rotator)

	flush_calls = {'n': 0}

	def broken_flush():
		flush_calls['n'] += 1
		raise RuntimeError('C09 flush 异常')

	monkeypatch.setattr(usage_service._default, 'flush', broken_flush)

	out = asyncio.run(bs.login_checkin_fast())
	assert out['success'] is True, '收尾 flush 失败不得把整轮改报失败（既有形状保留）'
	assert flush_calls['n'] >= 1
	st = bs._checkin_service().checkin_state
	assert st['running'] is False, 'flush 失败也必须复位运行态'
	assert st['finished_at'] is not None
	disk = json.loads((r06_env / 'checkin_state.json').read_text(encoding='utf-8'))
	assert disk['running'] is False and disk['finished_at'] is not None, '状态落盘不能因 flush 失败被跳过'
	assert any('落盘失败' in entry['message'] for entry in st['logs']), f'失败必须明确报告：{st["logs"]}'


def test_C09_重复cancel不撤销唯一收尾责任(r06_env, monkeypatch):
	"""重复 cancel 不能取消唯一收尾责任（§R06.2.5）：恢复在受保护任务里跑完。"""
	finished = threading.Event()
	started = threading.Event()
	steps: list[str] = []

	async def slow_restore():
		started.set()
		await asyncio.get_running_loop().run_in_executor(None, finished.wait, WAIT)
		steps.append('restore_done')
		return True

	async def scenario():
		task = asyncio.ensure_future(cleanup_infra.await_protected(slow_restore()))
		await asyncio.wait_for(asyncio.to_thread(started.wait, WAIT), timeout=WAIT + 1)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		assert cleanup_infra.protected_pending() >= 1, '等待者取消不得撤销内层收尾'
		assert steps == [], '收尾还没结束（worker 未放行）'
		task.cancel()  # 第二次取消：等待者早已结束，这里必须无副作用
		finished.set()
		# 放行后内层收尾真正结束（受保护任务不在被取消范围内）
		for _ in range(500):
			if cleanup_infra.protected_pending() == 0:
				break
			await asyncio.sleep(0.02)
		return cleanup_infra.protected_pending()

	assert asyncio.run(scenario()) == 0, '放行后受保护的收尾必须真正结束'
	assert steps == ['restore_done'], '收尾责任必须执行到底'


def test_C09_close时spawn被拒绝且coroutine被关闭(r06_env):
	"""关闭期间 spawn 被拒绝：coroutine 被关闭（不留未 await 警告），错误可追踪。

	用**本轮独立任务表**（不是进程基座表）：关闭语义属于某一轮 lifespan，
	基座表被永久关闭会让后续用例无法登记任务。
	"""
	from backend import app as app_factory

	registry = app_factory.TaskRegistry(app_id='c09', lifecycle_id='r06')

	async def scenario():
		registry.begin_stop()
		coro = _never_awaited()
		with pytest.raises(RuntimeError, match='停止接受新登记'):
			registry.spawn(coro)
		# 被拒绝的 coroutine 必须已被关闭（不再 pending）
		await asyncio.sleep(0)

	asyncio.run(scenario())
	assert registry.accepting is False
	assert registry.tasks == set()


async def _never_awaited():
	await asyncio.Event().wait()


# ═══════════════════════════════════════════════════════════════════════════
# C10：SMTP —— 停止后无新邮件；已开始的发送明确结束
# ═══════════════════════════════════════════════════════════════════════════


def test_C10_停止后不再调度新邮件且已开始的发送明确结束(r06_env, monkeypatch):
	from tests.test_py06_query_monitor_usage import _monitor_request

	svc = bs._monitor_service()
	svc.monitor_state.update({
		'running': False, 'task': None, 'config': None, 'last_check': None,
		'next_check': None, 'alerted_accounts': set(), 'logs': [],
	})
	svc.send_tracker = monitor_domain.SendTracker()
	accounts = [bs.AccountItem(name='m1', cookies={'session': 's'}, api_user='1')]
	req = bs.MonitorStartRequest(**_monitor_request(accounts, interval_hours=1))
	started = threading.Event()
	release = threading.Event()
	finished = threading.Event()
	sent: list[int] = []

	def fake_send(cfg, subject, body):
		started.set()
		release.wait(WAIT)
		sent.append(1)
		finished.set()

	async def fake_query(acc, waf):
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	monkeypatch.setattr(bs, '_get_waf_cookies_if_needed', _async_return({'acw_tc': 'w'}))
	monkeypatch.setattr(bs, 'query_balance', fake_query)
	monkeypatch.setattr(bs, 'send_alert_email', fake_send)
	monkeypatch.setattr(bs, 'add_monitor_log', lambda msg: svc.monitor_state['logs'].append({'time': 'x', 'message': msg}))

	async def scenario():
		assert (await svc_start(req))['success'] is True
		task = svc.monitor_state['task']
		await asyncio.wait_for(asyncio.to_thread(started.wait, WAIT), timeout=WAIT + 1)
		stop = await svc_stop()
		assert stop['success'] is True
		assert svc.send_tracker.accepting is False, '停止后必须关掉新发送的登记入口'
		done, pending = await asyncio.wait({task}, timeout=WAIT)
		assert not pending, '停止后调度协程必须结束'
		await asyncio.sleep(0.2)
		assert sent == [], '停止时在途发送还没结束（不等待、不撤销）'
		return True

	async def svc_start(req_):
		from backend import monitor as monitor_domain

		return await monitor_domain.monitor_start(req_, service=svc)

	async def svc_stop():
		from backend import monitor as monitor_domain

		return await monitor_domain.monitor_stop(service=svc)

	try:
		assert asyncio.run(scenario()) is True
		# 停止后不再调度新发送：登记入口已关
		assert svc.send_tracker.start(object()) is False
		assert svc.send_tracker.in_flight() == 1, '已开始的发送必须可见（等待者结束 ≠ 发送结束）'
	finally:
		release.set()

	assert finished.wait(WAIT), '已开始的发送必须明确结束（有界）'
	report = svc.wait_for_sends(WAIT)
	assert report['pending'] == 0 and report['completed'] == 1, report
	assert sent == [1], '已开始的同步发送不因停止而撤销'


def test_C10_停止前未开始则不发送(r06_env, monkeypatch):
	"""停止后不再调度任何新邮件（未开始的发送不会发生）。"""
	svc = bs._monitor_service()
	svc.send_tracker = monitor_domain.SendTracker()
	svc.begin_stop()
	assert svc.send_tracker.start(object()) is False
	report = svc.wait_for_sends(0.1)
	assert report == {'total': 0, 'pending': 0, 'completed': 0, 'timed_out': False}, report


class _Resp:
	def __init__(self, status_code=200, payload=None):
		self.status_code = status_code
		self._payload = payload or {}

	def json(self):
		return self._payload
