"""Production resource ownership and cross-app delayed finalization regressions."""

import asyncio
import json
import threading
from datetime import datetime
from types import SimpleNamespace

import pytest

from backend.app import AppDeps, create_app
from backend.infra import cleanup, http, lease, pool
from backend.infra.ledger import Observation
from backend.models import NewapiSite
from backend.providers import agentrouter, anyrouter, newapi
from backend.services.usage import UsageService

WAIT = 3.0


def app_at(path, **kwargs):
	path.mkdir(parents=True, exist_ok=True)
	return create_app(AppDeps(data_dir=path, app_id=path.name, auth_username='fictional',
		auth_password='fictional', frontend_dist=path / 'dist', legacy_index=path / 'index.html', **kwargs))


async def started(event):
	deadline = asyncio.get_running_loop().time() + WAIT
	while not event.is_set():
		assert asyncio.get_running_loop().time() < deadline
		await asyncio.sleep(0.005)


@pytest.fixture(autouse=True)
def finish_resources():
	cleanup.egress_gate().clear()
	yield
	assert cleanup.coordinator().wait_idle(WAIT)
	cleanup.egress_gate().clear()
	async def close():
		for item in lease.active_leases():
			await lease.release(item, timeout=WAIT)
	asyncio.run(close())


@pytest.mark.parametrize('provider', ['newapi', 'anyrouter', 'agentrouter'])
def test_real_provider_belongs_to_app_after_cancel(tmp_path, monkeypatch, provider):
	entered, release = threading.Event(), threading.Event()
	def request(*_args, **_kwargs):
		entered.set()
		assert release.wait(WAIT)
		return SimpleNamespace(status_code=200, text='', json=lambda: {'success': True, 'data': {}})
	from curl_cffi.requests import Session
	monkeypatch.setattr(Session, 'request', request)
	monkeypatch.setattr(Session, 'get', request)
	application = app_at(tmp_path / 'A')
	async def scenario():
		async with application.router.lifespan_context(application):
			runtime = application.state.runtime
			if provider == 'newapi':
				coro = newapi.request(NewapiSite(id='fake', label='Fake', domain='https://fake.invalid'), 'GET', '/api/user/self', {})
			elif provider == 'anyrouter':
				coro = anyrouter.request('GET', 'https://fake.invalid/api/user/self', {})
			else:
				coro = agentrouter.real_balance({}, '101')
			task = asyncio.create_task(coro)
			try:
				await started(entered)
				assert runtime.lease.in_flight() == runtime.operations.in_flight() == 1
				entry = runtime.operations.snapshot()[0]
				assert entry.lease is runtime.lease and entry.app_id == runtime.app_id
				task.cancel()
				with pytest.raises(asyncio.CancelledError):
					await task
				assert runtime.lease.in_flight() == 1
			finally:
				release.set()
				await asyncio.gather(task, return_exceptions=True)
	asyncio.run(scenario())


def test_same_labels_are_distinct_and_stop_rejects_submission(tmp_path):
	entered, release = threading.Event(), threading.Event()
	def work():
		entered.set()
		assert release.wait(WAIT)
	async def scenario():
		application = app_at(tmp_path / 'A')
		async with application.router.lifespan_context(application):
			runtime = application.state.runtime
			try:
				first = lease.submit_operation('same', work)
				second = lease.submit_operation('same', work)
				await started(entered)
				assert runtime.lease.in_flight() == runtime.operations.in_flight() == 2
				runtime.operations.begin_stop()
				with pytest.raises(RuntimeError):
					lease.submit_operation('after-stop', lambda: None)
			finally:
				release.set()
				await asyncio.gather(asyncio.wrap_future(first), asyncio.wrap_future(second))
	asyncio.run(scenario())


def test_second_lifespan_renews_registry_and_old_scope_is_closed(tmp_path):
	application = app_at(tmp_path / 'A')
	async def scenario():
		async with application.router.lifespan_context(application):
			old = application.state.runtime.operations
			assert await lease.run_operation('first', lambda: 1) == 1
		async with application.router.lifespan_context(application):
			assert application.state.runtime.operations is not old
			assert await lease.run_operation('second', lambda: 2) == 2
	asyncio.run(scenario())


def test_delayed_a_release_does_not_close_idle_b(monkeypatch):
	entered, release = threading.Event(), threading.Event()
	events = []
	a, b = lease.acquire('A', '1'), lease.acquire('B', '1')
	old_pool = pool.upstream_pool()
	original = http.close_all_sessions
	monkeypatch.setattr(http, 'close_all_sessions', lambda: events.append('close') or original())
	def work():
		entered.set()
		assert release.wait(WAIT)
	lease.submit(a, 'blocked', work)
	try:
		assert entered.wait(WAIT)
		report = asyncio.run(lease.release(a, timeout=0.02))
		assert report['pending']
	finally:
		release.set()
	assert cleanup.coordinator().wait_idle(WAIT)
	assert not events and pool.upstream_pool() is old_pool
	assert lease.submit(b, 'still-alive', lambda: 7).result(WAIT) == 7
	asyncio.run(lease.release(b))
	assert events == ['close']


def test_production_committer_keeps_app_when_called_from_thread(tmp_path):
	import balance_server as bs
	application = app_at(tmp_path / 'A', service_wiring=bs._wire_runtime_services)
	runtime = application.state.runtime
	committer = runtime.observations
	committer.begin_run('thread')
	day = datetime.now().strftime('%Y-%m-%d')
	committer.register(Observation('fictional-site', 'A-only', 7, 42, day))
	errors = []
	def commit():
		try:
			assert committer.commit_pending() == 1
			committer.flush()
		except BaseException as exc:
			errors.append(exc)
	thread = threading.Thread(target=commit)
	thread.start()
	thread.join(WAIT)
	assert not thread.is_alive() and not errors
	assert UsageService(runtime.paths.usage_file).load()[day]['fictional-site:A-only']['used'] == 7
	assert 'fictional-site:A-only' not in bs._usage_service().load().get(day, {})


def test_lifecycle_handoff_flushes_late_observation_to_own_app(tmp_path, monkeypatch):
	import balance_server as bs
	entered, release = threading.Event(), threading.Event()
	application = app_at(tmp_path / 'A', service_wiring=bs._wire_runtime_services)
	runtime = application.state.runtime
	day = datetime.now().strftime('%Y-%m-%d')
	monkeypatch.setattr(lease, 'POOL_DRAIN_TIMEOUT', 0.03)
	def work():
		entered.set()
		assert release.wait(WAIT)
		runtime.observations.register(Observation('late', 'A', 8, 41, day), run_token='fixed-run')
	async def scenario():
		async with application.router.lifespan_context(application):
			lease.submit_operation('late-response', work)
			await started(entered)
		assert runtime.lease.handoff_context['release_job'].report()['pending']
	try:
		asyncio.run(scenario())
		assert not runtime.paths.usage_file.exists()
	finally:
		release.set()
	assert cleanup.coordinator().wait_idle(WAIT)
	assert UsageService(runtime.paths.usage_file).load()[day]['late:A']['used'] == 8
	assert 'late:A' not in bs._usage_service().load().get(day, {})


def test_last_reclaim_rejects_concurrent_acquire_and_submit(monkeypatch):
	entered, release = threading.Event(), threading.Event()
	a = lease.acquire('closing', '1')
	original = http.close_all_sessions
	def close():
		entered.set()
		assert release.wait(WAIT)
		return original()
	monkeypatch.setattr(http, 'close_all_sessions', close)
	thread = threading.Thread(target=lambda: lease._sync_finalize_sessions_and_pool(WAIT, a))
	thread.start()
	try:
		assert entered.wait(WAIT)
		with pytest.raises(lease.ResourceLeaseClosed):
			lease.acquire('racing', '1')
		with pytest.raises(lease.ResourceLeaseClosed):
			lease.submit(a, 'racing', lambda: None)
	finally:
		release.set()
		thread.join(WAIT)
	assert not thread.is_alive()
	c = lease.acquire('new', '2')
	assert lease.submit(c, 'works', lambda: 9).result(WAIT) == 9


def test_observation_tokens_do_not_follow_other_tasks():
	from backend.services.observations import ObservationCommitter
	committer = ObservationCommitter()
	row = Observation('site', 'same', 1, 2, '2026-09-30')
	async def scenario():
		first_started, second_started = asyncio.Event(), asyncio.Event()
		async def first():
			token = committer.begin_run('first')
			first_started.set()
			await second_started.wait()
			committer.register(row)
			return token
		async def second():
			await first_started.wait()
			token = committer.begin_run('second')
			committer.register(row)
			second_started.set()
			return token
		return await asyncio.gather(first(), second())
	first, second = asyncio.run(scenario())
	assert len(committer.ledger.pending(first + ':')) == 1
	assert len(committer.ledger.pending(second + ':')) == 1


def test_cancelled_release_hands_off_before_original_loop_exits():
	entered, release = threading.Event(), threading.Event()
	a = lease.acquire('cancel-release', '1')
	def work():
		entered.set()
		assert release.wait(WAIT)
	lease.submit(a, 'slow', work)
	async def scenario():
		await started(entered)
		task = asyncio.create_task(lease.release(a, timeout=WAIT))
		await asyncio.sleep(0.01)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		assert a.handoff_context['release_job'].report()['pending']
	try:
		asyncio.run(scenario())
	finally:
		release.set()
	assert cleanup.coordinator().wait_idle(WAIT)
	assert a.released


def test_recovery_gate_blocks_existing_lease_but_allows_direct_work():
	a = lease.acquire('A', '1')
	cleanup.egress_gate().mark(cleanup.RecoveryRecord(operation_id='failed', original='original'))
	with pytest.raises(lease.EgressRecoveryRequired):
		lease.submit(a, 'proxy', lambda: None)
	assert lease.submit(a, 'direct', lambda: 3, uses_egress=False).result(WAIT) == 3


def test_identical_app_labels_still_have_distinct_session_scopes():
	a = lease.acquire('app', 'app-r1')
	b = lease.acquire('app', 'app-r1')
	assert a.session_scope != b.session_scope


def test_rotation_waits_for_other_app_proxy_worker():
	a, b = lease.acquire('A', '1'), lease.acquire('B', '1')
	entered, release = threading.Event(), threading.Event()
	rotation_started = []
	def work():
		entered.set()
		assert release.wait(WAIT)
	lease.submit(a, 'proxy', work)
	async def scenario():
		async def rotate():
			async with lease.rotation_scope(b, 'B-rotation'):
				rotation_started.append(True)
		task = asyncio.create_task(rotate())
		try:
			await started(entered)
			await asyncio.sleep(0.06)
			assert rotation_started == []
		finally:
			release.set()
			await task
	asyncio.run(scenario())


def test_real_query_http_and_background_task_share_app_registry(tmp_path, monkeypatch):
	import httpx
	from curl_cffi.requests import Session

	import balance_server as bs
	entered, release = threading.Event(), threading.Event()
	application = app_at(tmp_path / 'http', service_wiring=bs._wire_runtime_services)
	bs._register_routes(application)
	runtime = application.state.runtime
	site = NewapiSite(id='http-site', label='Fictional', domain='https://fictional.invalid')
	runtime.paths.sites_file.write_text(json.dumps([site.model_dump()]), encoding='utf-8')
	runtime.paths.site_accounts(site).write_text(json.dumps([
		{'name': 'fake', 'access_token': 'FICTIONAL-PAT', 'user_id': '101'},
	]), encoding='utf-8')
	def request(*_args, **_kwargs):
		entered.set()
		assert release.wait(WAIT)
		return SimpleNamespace(status_code=200, json=lambda: {
			'success': True, 'data': {'quota': 500000, 'used_quota': 1000000},
		})
	monkeypatch.setattr(Session, 'request', request)
	async def scenario():
		async with application.router.lifespan_context(application):
			async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url='http://test') as client:
				login = await client.post('/api/login', json={'username': 'fictional', 'password': 'fictional'})
				task = asyncio.create_task(client.post('/api/site/http-site/query', headers={
					'Authorization': f'Bearer {login.json()["token"]}',
				}))
				try:
					await started(entered)
					entry = runtime.operations.snapshot()[0]
					assert entry.owner == 'request' and entry.lease is runtime.lease
				finally:
					release.set()
				assert (await task).json()['success']
			entered.clear()
			release.clear()
			background = runtime.tasks.spawn(lease.run_operation('background', request), label='background')
			try:
				await started(entered)
				entry = runtime.operations.snapshot()[0]
				assert entry.owner == 'task' and entry.lease is runtime.lease
			finally:
				release.set()
				await background
	asyncio.run(scenario())
