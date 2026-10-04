"""F04: cleanup ownership survives caller timeouts and a closed app loop."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from backend.infra import cleanup
from backend.infra.ledger import CompletionLedger, Observation

WAIT = 3.0
BOUND = 0.04


def _response(node=None, status=200):
	return SimpleNamespace(status_code=status, json=lambda: {'now': node})


def _plan(call, operation_id='rotation', original='original'):
	return cleanup.RestorePlan(
		operation_id=operation_id, app_id='hard-cleanup', lifecycle_id='round-1',
		controller='http://controller.invalid', group='group', original=original,
		touched=True, controller_call=call,
	)


def _record(plan):
	return cleanup.RecoveryRecord(
		app_id=plan.app_id, lifecycle_id=plan.lifecycle_id, operation_id=plan.operation_id,
		controller=plan.controller, group=plan.group, original=plan.original, plan=plan,
	)


def _job(**kwargs):
	return cleanup.CleanupJob(
		app_id='hard-cleanup', lifecycle_id='round-1', reason='cancelled-request',
		lease=None, timeout=BOUND, **kwargs,
	)


def test_raw_work_remains_owned_after_loop_and_two_timeout_intervals(monkeypatch):
	started, release = threading.Event(), threading.Event()
	events = []
	coordinator = cleanup.CleanupCoordinator()
	monkeypatch.setattr(cleanup, '_gate', cleanup.EgressGate())
	with ThreadPoolExecutor(max_workers=2) as executor:
		def work():
			events.append('worker_start')
			started.set()
			assert release.wait(WAIT)
			events.append('worker_end')

		def restore(*_args):
			events.append('restore')
			return _response(status=204)

		raw = executor.submit(work)
		job = _job(
			raw_futures=[raw], restore_plans=[_plan(restore)],
			submit_cleanup=lambda _id, fn: executor.submit(fn),
			finalize=lambda _job: events.append('finalize') or {'reclaimed': True},
		)
		async def original_loop():
			coordinator.submit(job)
		try:
			assert started.wait(WAIT)
			asyncio.run(original_loop())
			assert not coordinator.wait_idle(BOUND * 4)
			assert coordinator.jobs() == [job]
			assert job.report()['pending'] and not job.report()['completed']
			assert events == ['worker_start']
			assert coordinator._thread.daemon is False
		finally:
			release.set()
			assert coordinator.wait_idle(WAIT)
		assert events == ['worker_start', 'worker_end', 'restore', 'finalize']
		assert job.report()['completed']
		assert coordinator._stopped.wait(WAIT)


def test_restore_raw_stays_pending_without_opening_recovery_gate(monkeypatch):
	started, release = threading.Event(), threading.Event()
	events = []
	gate = cleanup.EgressGate()
	monkeypatch.setattr(cleanup, '_gate', gate)
	coordinator = cleanup.CleanupCoordinator()
	with ThreadPoolExecutor(max_workers=1) as executor:
		def restore(*_args):
			events.append('restore_start')
			started.set()
			assert release.wait(WAIT)
			events.append('restore_end')
			return _response(status=204)

		job = _job(
			restore_plans=[_plan(restore)], submit_cleanup=lambda _id, fn: executor.submit(fn),
			finalize=lambda _job: events.append('finalize') or {'reclaimed': True},
		)
		try:
			coordinator.submit(job)
			assert started.wait(WAIT)
			assert not coordinator.wait_idle(BOUND * 4)
			report = job.report()
			assert report['pending'] and report['raw_in_flight'] == 1
			assert not report['completed']
			assert gate.current() is None
			assert events == ['restore_start']
		finally:
			release.set()
			assert coordinator.wait_idle(WAIT)
		assert events == ['restore_start', 'restore_end', 'finalize']
		assert job.report()['completed']


def test_deferred_commit_flushes_before_finalize(tmp_path):
	ledger = CompletionLedger()
	observation = Observation('site', 'alice', 7, 42, '2026-09-29')
	ledger.confirm('run:alice', observation)
	events, committed = [], []
	path = tmp_path / 'usage.json'
	def persist(value):
		committed.append(value.name)
		events.append('persist')
		return True

	def flush():
		path.write_text(json.dumps(committed), encoding='utf-8')
		events.append('flush')

	job = _job(
		ledger=ledger, persist=persist, flush=flush,
		finalize=lambda _job: events.append('finalize') or {'reclaimed': True},
	)
	job.run()
	assert json.loads(path.read_text(encoding='utf-8')) == ['alice']
	assert events == ['persist', 'flush', 'finalize']
	assert job.report()['completed']


@pytest.mark.parametrize('stage', ['persist', 'flush'])
def test_persistence_failure_is_retained_without_an_idle_thread(stage):
	ledger = CompletionLedger()
	ledger.confirm('run:alice', Observation('site', 'alice', 7, 42, '2026-09-29'))
	def fail(*_args):
		raise OSError('fake storage failure')

	kwargs = {'ledger': ledger, 'persist': fail if stage == 'persist' else lambda _row: True}
	if stage == 'flush':
		kwargs['flush'] = fail
	job = _job(**kwargs)
	coordinator = cleanup.CleanupCoordinator()
	coordinator.submit(job)
	assert coordinator.wait_idle(WAIT)
	assert coordinator._stopped.wait(WAIT)
	assert not job.report()['completed']
	assert job.report()['persistence_failed']
	assert coordinator.failed_jobs() == [job]
	if stage == 'persist':
		assert ledger.pending_count() == 1


def test_pending_finalization_is_not_reported_completed():
	job = _job(finalize=lambda _job: {'reclaimed': False, 'pending': 1})
	coordinator = cleanup.CleanupCoordinator()
	coordinator.submit(job)
	assert coordinator.wait_idle(WAIT)
	assert job.report()['pending']
	assert not job.report()['completed']
	assert coordinator.failed_jobs() == [job]


def test_recovery_put_requires_get_confirmation():
	calls = []
	def controller(method, *_args):
		calls.append(method)
		return _response('still-candidate', status=204 if method == 'PUT' else 200)

	gate = cleanup.EgressGate()
	record = _record(_plan(controller))
	gate.mark(record)
	result = gate.ensure_recovered()
	assert not result['recovered']
	assert calls == ['GET', 'PUT', 'GET']
	assert gate.current() is record


def test_recovery_success_checks_then_clears():
	calls = []
	def controller(method, *_args):
		calls.append(method)
		return _response('original' if len(calls) == 3 else 'candidate', status=204 if method == 'PUT' else 200)

	gate = cleanup.EgressGate()
	gate.mark(_record(_plan(controller)))
	assert gate.ensure_recovered()['recovered']
	assert calls == ['GET', 'PUT', 'GET']
	assert gate.check_available()


def test_recovery_calls_are_serialized():
	first_started, release, duplicate = threading.Event(), threading.Event(), threading.Event()
	call_count = 0
	lock = threading.Lock()
	def controller(*_args):
		nonlocal call_count
		with lock:
			call_count += 1
			if call_count > 1:
				duplicate.set()
		first_started.set()
		assert release.wait(WAIT)
		return _response('original')

	gate = cleanup.EgressGate()
	gate.mark(_record(_plan(controller)))
	with ThreadPoolExecutor(max_workers=2) as executor:
		first = executor.submit(gate.ensure_recovered)
		try:
			assert first_started.wait(WAIT)
			second = executor.submit(gate.ensure_recovered)
			assert not duplicate.wait(BOUND * 4)
		finally:
			release.set()
		assert first.result(WAIT)['recovered']
		assert second.result(WAIT)['recovered']
	assert call_count == 1


def test_mark_during_recovery_cannot_be_cleared_by_old_result():
	started, release = threading.Event(), threading.Event()
	def controller(*_args):
		started.set()
		assert release.wait(WAIT)
		return _response('original')

	gate = cleanup.EgressGate()
	first = _record(_plan(controller))
	second = _record(_plan(lambda *_args: _response('other'), 'later-operation', 'other'))
	gate.mark(first)
	with ThreadPoolExecutor(max_workers=1) as executor:
		future = executor.submit(gate.ensure_recovered)
		try:
			assert started.wait(WAIT)
			gate.mark(second)
			assert gate.current() is first
		finally:
			release.set()
		assert not future.result(WAIT)['recovered']
	assert gate.current() is second
	assert not gate.check_available()


def test_waiting_job_does_not_starve_job_it_depends_on():
	from concurrent.futures import Future
	dependency = Future()
	coordinator = cleanup.CleanupCoordinator()
	first = _job(raw_futures=[dependency])
	second = _job(finalize=lambda _job: dependency.set_result(True) or {'pending': 0})
	coordinator.submit(first)
	coordinator.submit(second)
	assert coordinator.wait_idle(WAIT)
	assert first.report()['completed'] and second.report()['completed']
