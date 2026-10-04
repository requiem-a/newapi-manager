"""R14-b / 计划 §8 第 5 条：SMTP 停止边界与关闭接管。

覆盖已确认缺口（修复前必红）：

- monitor 曾**先提交**（`pool_infra.submit_independent`）**后登记**（`SendTracker.start`）：
  停止与提交并发时会出现「已提交未登记」的缝隙；
- `SendTracker` 没有取消能力，排队项在停止后仍会被执行；
- `shutdown_independent_pool(wait=False)` 既不等待也不取消，app 关闭时剩余发送被弃置。

全程离线：`send_alert_email` 是屏障替身，绝不建立真实 SMTP 连接；独立同步设施被替换成
本用例自己的小池；conftest 的 curl_cffi/socket/DNS 守卫全程生效。
"""

import asyncio
import threading
from datetime import datetime

import pytest

from backend import monitor as monitor_domain
from backend.infra import pool as pool_infra

WAIT = 15.0
BOUND = 0.1


def _request():
	from backend.models import AccountItem, EmailConfig, MonitorStartRequest

	return MonitorStartRequest(
		accounts=[AccountItem(name='m1', cookies={'session': 's'}, api_user='1')],
		email=EmailConfig(
			smtp_server='smtp.example.invalid', smtp_port=465,
			email_user='fake@example.invalid', email_pass='fake', email_to='ops@example.invalid',
		),
		interval_hours=1 / 3600,  # 1 秒一轮，便于观察「停止后不再调度」
		threshold=10.0,
	)


@pytest.fixture
def smtp_env(monkeypatch):
	"""独立同步设施替换成本用例的小池（不碰进程里其它在途任务）。"""
	monkeypatch.setattr(pool_infra, '_independent_pool', pool_infra.TrackedPool(max_workers=2))
	yield
	# 释放可能残留的屏障工作，避免线程泄漏到其它用例
	for raw in pool_infra.independent_pool().pending_futures():
		raw.cancel()


def _service(monkeypatch, *, fake_send, fake_query=None):
	"""构造隔离的 MonitorService + 依赖集合（不触碰默认实例与真实入口）。"""
	svc = monitor_domain.MonitorService()

	async def fake_waf():
		return {'acw_tc': 'w'}

	async def query(acc, waf):
		if fake_query is not None:
			return await fake_query(acc, waf)
		return {'name': acc.name, 'success': True, 'quota': 1.0, 'used': 0.0}

	def spawn(coro):
		return asyncio.get_running_loop().create_task(coro)

	def log(msg):
		svc.monitor_state['logs'].append({'time': 'x', 'message': msg})

	deps = monitor_domain.MonitorDeps(
		datetime=lambda: datetime,
		# 依赖约定：字段是零参可调用对象，返回「当前的函数对象」。
		add_monitor_log=lambda: log,
		_spawn=lambda: spawn,
		monitor_loop=lambda: (lambda req: monitor_domain.monitor_loop(req, service=svc)),
		_get_waf_cookies_if_needed=lambda: fake_waf,
		query_balance=lambda: query,
		send_alert_email=lambda: fake_send,
		ANYROUTER_CONCURRENCY=lambda: 1,
	)
	monitor_domain.configure(deps, service=svc)
	return svc


async def _wait_until_async(predicate, timeout=WAIT):
	deadline = asyncio.get_running_loop().time() + timeout
	while asyncio.get_running_loop().time() < deadline:
		if predicate():
			return True
		await asyncio.sleep(0.01)
	return False


def test_R14B_池占满时停止取消排队项且不再调度(smtp_env, monkeypatch):
	"""两个 worker 被屏障占满 → 第三个发送排队；stop 必须取消它并报告事实。"""
	blockers_started = [threading.Event(), threading.Event()]
	blockers_release = threading.Event()

	def blocker(index):
		def work():
			blockers_started[index].set()
			blockers_release.wait(WAIT)

		return work

	sent: list[str] = []
	send_started = threading.Event()

	def fake_send(cfg, subject, body):
		send_started.set()
		sent.append(subject)

	svc = _service(monkeypatch, fake_send=fake_send)
	pool_infra.submit_independent(blocker(0))
	pool_infra.submit_independent(blocker(1))
	assert blockers_started[0].wait(WAIT) and blockers_started[1].wait(WAIT), '两个 worker 必须真正占住'
	assert pool_infra.independent_in_flight() == 2

	async def scenario():
		assert (await monitor_domain.monitor_start(_request(), service=svc))['success'] is True
		task = svc.monitor_state['task']
		# 等排队项被登记（提交与登记在同一个边界内完成）
		assert await _wait_until_async(lambda: svc.send_tracker.snapshot()['total'] == 1), (
			f'排队发送必须已登记：{svc.send_tracker.snapshot()}'
		)
		queued = svc.send_tracker._futures[0]
		assert not queued.done(), '池被占满时发送必须处于排队（未开始）'
		assert not send_started.is_set(), '排队项不得开始执行'

		stop = await monitor_domain.monitor_stop(service=svc)
		assert stop == {'success': True, 'message': '监控已停止'}
		report = svc.send_tracker.last_cancel_report
		assert report is not None and report['cancelled_not_started'] == 1, (
			f'停止必须尝试取消排队项并报告成功取消：{report}'
		)
		assert queued.cancelled(), '排队项必须真的被取消（raw.cancel 返回 True）'
		assert not send_started.is_set(), '被取消的排队项绝不能开始执行'
		# 调度协程被取消并收尾（不是软停止）
		await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=WAIT)
		assert task.cancelled(), '停止语义仍是取消调度协程'
		# 停止后不再登记/调度任何新发送
		assert svc.send_tracker.start(object()) is False
		assert svc.send_tracker.snapshot()['total'] == 1
		return True

	try:
		assert asyncio.run(scenario()) is True
	finally:
		blockers_release.set()
	assert not send_started.wait(0.3), '放行阻塞者后也不得出现被取消的发送'
	assert sent == []
	# 独立设施排空后没有残留
	assert pool_infra.drain_independent_pool(WAIT)['pending'] == 0


def test_R14B_已开始的发送被追踪并在放行后明确完成(smtp_env, monkeypatch):
	"""已在跑的发送：cancel 失败 → 继续按在途追踪；放行后明确结束。"""
	send_started = threading.Event()
	send_release = threading.Event()
	send_finished = threading.Event()
	sent: list[str] = []

	def fake_send(cfg, subject, body):
		send_started.set()
		assert send_release.wait(WAIT), '测试必须在有界时间内放行'
		sent.append(subject)
		send_finished.set()

	svc = _service(monkeypatch, fake_send=fake_send)

	async def scenario():
		assert (await monitor_domain.monitor_start(_request(), service=svc))['success'] is True
		task = svc.monitor_state['task']
		entered = await asyncio.to_thread(send_started.wait, WAIT)
		assert entered, '发送必须真正开始（进入同步线程）'
		stop = await monitor_domain.monitor_stop(service=svc)
		assert stop['success'] is True
		# 已开始的发送：raw.cancel 失败（False），按已开始/在途继续追踪
		report = svc.send_tracker.last_cancel_report
		assert report is not None and report['cancelled_not_started'] == 0, report
		assert svc.send_tracker.in_flight() == 1, '已开始的发送必须仍可见（等待者结束 ≠ 发送结束）'
		assert sent == [], 'stop 不等待、不撤销在途发送'
		# 调度协程按既有语义被取消并结束，但发送责任不随协程丢失
		await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=WAIT)
		assert task.cancelled()
		return True

	try:
		assert asyncio.run(scenario()) is True
		assert svc.send_tracker.in_flight() == 1
	finally:
		send_release.set()

	assert send_finished.wait(WAIT), '放行后已开始的发送必须明确结束'
	assert sent == ['⚠️ AnyRouter 余额告警：1 个账号余额不足']
	report = svc.wait_for_sends(WAIT)
	assert report['pending'] == 0 and report['completed'] == 1 and report['timed_out'] is False, report


def test_R14B_关闭接管剩余发送不取消整个server任务(smtp_env, monkeypatch):
	"""app 关闭：接管剩余发送（有界等待/追踪），不取消调度任务，也不弃置发送。"""
	send_started = threading.Event()
	send_release = threading.Event()
	send_finished = threading.Event()

	def fake_send(cfg, subject, body):
		send_started.set()
		assert send_release.wait(WAIT)
		send_finished.set()

	svc = _service(monkeypatch, fake_send=fake_send)

	async def scenario():
		assert (await monitor_domain.monitor_start(_request(), service=svc))['success'] is True
		task = svc.monitor_state['task']
		assert await asyncio.to_thread(send_started.wait, WAIT), '发送必须真正开始'
		# 模拟关闭信号（monitor_stop 的语义），但**不取消**调度任务：
		# 接管能力自己必须既不弃置发送、也不取消整个任务。
		svc.monitor_state['running'] = False
		report = await asyncio.to_thread(svc.shutdown_sends, BOUND)
		assert report['accepting'] is False, '关闭后不再接受新的发送登记'
		assert report['pending'] == 1 and report['timed_out'] is True, (
			f'未结束的发送必须被显式追踪为 pending（而不是弃置）：{report}'
		)
		assert not task.done(), 'shutdown_sends 不得取消整个调度任务'
		assert not send_finished.is_set(), 'shutdown_sends 只等待，不代为结束发送'
		# 放行屏障：发送自行结束；收尾继续等待并核对
		send_release.set()
		await asyncio.to_thread(svc.wait_for_sends, WAIT)
		assert send_finished.wait(WAIT)
		await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=WAIT)
		assert not task.cancelled(), '调度任务应按 running=False 正常收尾，不是被关闭取消'
		final = svc.wait_for_sends(WAIT)
		return report, final

	report, final = asyncio.run(scenario())
	assert report['in_flight'] == 1, report
	assert final['pending'] == 0 and final['completed'] == 1 and final['timed_out'] is False, final
	# 独立设施也被排空（能力层同样可核对，且没有残留 worker）
	drained = pool_infra.drain_independent_pool(WAIT)
	assert drained['pending'] == 0 and drained['timed_out'] is False, drained
	assert svc.monitor_state['logs'][-1]['message'] == '监控已停止'


def test_R14B_提交与停止并发无已提交未登记缝隙(smtp_env, monkeypatch):
	"""`submit` 在锁边界内完成提交+登记：停止并发时不存在「已提交未登记」的 worker。"""
	from concurrent.futures import Future

	svc = _service(monkeypatch, fake_send=lambda *a: None)
	seen: list = []

	def fake_submit(fn, *args):
		seen.append((fn, args))
		future = Future()
		future.set_result('sent')
		return future

	accepted, raw, _ = svc.send_tracker.submit(fake_submit, 'f', 1)
	assert accepted is True and raw is not None and len(seen) == 1
	svc.begin_stop()
	# 停止之后再提交：不启动 worker、不登记
	accepted2, raw2, _ = svc.send_tracker.submit(fake_submit, 'f', 2)
	assert accepted2 is False and raw2 is None
	assert len(seen) == 1, '停止后不得再调用提交函数（没有 worker 被启动）'
	assert svc.send_tracker.snapshot()['total'] == 1

	# reopen 后恢复登记能力（下一轮 monitor_start）
	svc.reopen()
	accepted3, _, _ = svc.send_tracker.submit(fake_submit, 'f', 3)
	assert accepted3 is True and len(seen) == 2
