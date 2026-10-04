"""Whole-rotation recovery regressions; only fictional transports are used."""

import asyncio
import re
import threading

import pytest

from backend import query
from backend.infra import cleanup, http, lease
from backend.models import LoginAccountItem, NewapiAccountItem, NewapiSite
from backend.services import keys

WAIT = 8.0


class Response:
	def __init__(self, status=200, data=None):
		self.status_code = status
		self._data = data

	def json(self):
		return self._data


class Controller:
	def __init__(self, *, fail_restore=False, block_select=False, block_reveal=False):
		self.current = 'original'
		self.events = []
		self.fail_restore = fail_restore
		self.block_select = block_select
		self.block_reveal = block_reveal
		self.select_started = threading.Event()
		self.reveal_started = threading.Event()
		self.restore_finished = threading.Event()
		self.release_select = threading.Event()
		self.release_reveal = threading.Event()

	def call(self, method, url, secret, body=None):
		if method == 'GET':
			self.events.append('controller_get')
			return Response(data={'now': self.current, 'all': ['original', 'candidate']})
		node = body['name']
		if node == 'original':
			self.events.append('restore_start')
			if self.fail_restore:
				self.events.append('restore_false')
				self.restore_finished.set()
				return Response(500)
			self.current = node
			self.events.append('restore_end')
			self.restore_finished.set()
			return Response(204)
		self.events.append('select_start')
		self.select_started.set()
		if self.block_select:
			assert self.release_select.wait(WAIT), 'test did not release selection worker'
		self.current = node
		self.events.append('select_end')
		return Response(204)

	def reveal(self):
		self.events.append('worker_start')
		self.reveal_started.set()
		if self.block_reveal:
			assert self.release_reveal.wait(WAIT), 'test did not release reveal worker'
		self.events.append('worker_end')
		return Response(data={'success': True, 'data': {'keys': {'8': 'FICTIONAL-KEY-8'}}})

	def release(self):
		self.release_select.set()
		self.release_reveal.set()


async def wait_for_event(event):
	deadline = asyncio.get_running_loop().time() + WAIT
	while not event.is_set():
		assert asyncio.get_running_loop().time() < deadline, 'worker event was not observed'
		await asyncio.sleep(0.01)


@pytest.fixture(autouse=True)
def release_test_resources():
	cleanup.egress_gate().clear()
	yield
	assert cleanup.coordinator().wait_idle(WAIT), 'test left unfinished cleanup'
	cleanup.egress_gate().clear()

	async def close():
		for active in lease.active_leases():
			await lease.release(active, timeout=WAIT)

	asyncio.run(close())
	cleanup.egress_gate().clear()


def make_keys_service(tmp_path, controller):
	site = NewapiSite(id='egress-test', label='Fictional', domain='https://egress.invalid')
	account = NewapiAccountItem(name='fictional', access_token='FICTIONAL-PAT', user_id='101')
	service = keys.KeysService(cache_path=tmp_path / 'keys_cache.json')
	service.lease = lease.acquire('keys-test', 'round-1')

	async def request(_site, method, path, headers, json_body=None):
		if method == 'GET':
			return Response(data={'success': True, 'data': {
				'total': 1, 'items': [{'id': 8, 'name': 'key8', 'key': 'FICTIONAL****'}],
			}})
		return Response(429)

	async def proxied(_site, method, path, headers, json_body=None):
		return await service.deps.run('fictional-reveal', controller.reveal)

	async def select(node):
		response = await service.deps.run(
			'fictional-select', controller.call, 'PUT', 'http://controller.invalid/proxies/G',
			'FICTIONAL', {'name': node},
		)
		return response.status_code < 300

	async def egress_ip():
		return '198.51.100.10'

	service.deps = keys.KeyDeps(
		keys_cache_path=lambda: tmp_path / 'keys_cache.json',
		get_newapi_site=lambda sid: site if sid == site.id else None,
		load_site_accounts=lambda _: [account],
		newapi_request=request,
		proxied_newapi_request=proxied,
		lease=service.lease,
		mihomo_controller=lambda: ('http://controller.invalid', 'FICTIONAL'),
		mihomo_call=controller.call,
		mihomo_group='G',
		select_node=select,
		query_egress_ip=egress_ip,
	)
	return service


def make_query_service(controller):
	service = query.QueryService()

	async def egress_ip():
		return '198.51.100.10' if controller.current == 'original' else '198.51.100.20'

	async def probe():
		return True

	service.deps = query.QueryDeps(
		_mihomo_controller=lambda: lambda: ('http://controller.invalid', 'FICTIONAL'),
		_mihomo_call=lambda: controller.call,
		MIHOMO_GROUP=lambda: 'G',
		MIHOMO_NODE_SKIP=lambda: re.compile(r'^never-match$'),
		WAF_PASS_CACHE_TTL=lambda: 600,
		_query_egress_ip=lambda: egress_ip,
		_probe_exit_passes_waf=lambda: probe,
		ExitRotator=lambda: lambda: query.ExitRotator(service),
		WAF_DEADLINE=lambda: 15,
		WAF_BATCH_SIZE=lambda: 1,
		WAF_IP_BUDGET=lambda: 2,
		WAF_ROUND_GAP=lambda: 0,
		WAF_DEGRADED_GAP=lambda: 0,
		WAF_COOLDOWN=lambda: 0,
		WAF_MAX_ATTEMPTS=lambda: 1,
		WAF_ABORT_STREAK=lambda: 8,
	)
	return service


def test_keys_failed_restore_outlives_the_local_rotator(tmp_path):
	controller = Controller(fail_restore=True)
	service = make_keys_service(tmp_path, controller)
	result = asyncio.run(service.keys_list({'refs': ['site:egress-test:0']}))
	assert result['accounts'][0]['success'] is True
	assert controller.events.count('restore_false') == 1
	record = cleanup.egress_gate().current()
	assert record is not None, 'restore False was lost when the local rotator returned'
	assert record.original == 'original'


def test_keys_cancel_waits_for_reveal_worker_before_restore(tmp_path):
	controller = Controller(block_reveal=True)
	service = make_keys_service(tmp_path, controller)

	async def scenario():
		task = asyncio.create_task(service.keys_list({'refs': ['site:egress-test:0']}))
		try:
			await wait_for_event(controller.reveal_started)
			task.cancel()
			await asyncio.sleep(0.05)
			assert 'restore_start' not in controller.events, 'restored while the request still used the exit'
		finally:
			controller.release()
			with pytest.raises(asyncio.CancelledError):
				await asyncio.wait_for(task, WAIT)
		await wait_for_event(controller.restore_finished)
		assert controller.events.index('worker_end') < controller.events.index('restore_start')
		assert controller.events.count('restore_start') == 1

	asyncio.run(scenario())


def test_query_cancel_during_select_retains_late_success():
	controller = Controller(block_select=True)
	service = make_query_service(controller)
	account = LoginAccountItem(name='fictional', username='fictional-user', password='fictional-password')

	async def work(account, force):
		raise AssertionError('business work must not start after cancellation during prepare')

	async def scenario():
		task = asyncio.create_task(query._run_with_rotation([account], work, service=service))
		try:
			await wait_for_event(controller.select_started)
			task.cancel()
			await asyncio.sleep(0.05)
			assert 'restore_start' not in controller.events
		finally:
			controller.release()
			with pytest.raises(asyncio.CancelledError):
				await asyncio.wait_for(task, WAIT)
		await wait_for_event(controller.restore_finished)
		assert controller.current == 'original'
		assert controller.events.index('select_end') < controller.events.index('restore_start')
		assert controller.events.count('restore_start') == 1

	asyncio.run(scenario())


def test_query_failed_restore_preserves_original_for_next_operation():
	controller = Controller(fail_restore=True)
	service = make_query_service(controller)
	account = LoginAccountItem(name='fictional', username='fictional-user', password='fictional-password')
	before = http.exit_generation()

	async def work(account, force):
		return {'name': account.name, 'success': True, 'quota': 1, 'used': 0}

	results, aborted = asyncio.run(query._run_with_rotation([account], work, service=service))
	assert not aborted and results[0]['success']
	assert http.exit_generation() == before + 1, 'only the successful selection may advance generation'
	record = cleanup.egress_gate().current()
	assert record is not None, 'the service flag is not durable recovery ownership'
	assert record.original == 'original'


def test_repeated_cancel_and_closed_loop_retain_selection_restore():
	controller = Controller(block_select=True)
	service = make_query_service(controller)
	account = LoginAccountItem(name='fictional', username='u', password='fictional')
	async def work(*_args):
		raise AssertionError('cancelled prepare must not start business work')
	async def scenario():
		task = asyncio.create_task(query._run_with_rotation([account], work, service=service))
		await wait_for_event(controller.select_started)
		task.cancel()
		await asyncio.sleep(0.01)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		assert 'restore_start' not in controller.events
	try:
		asyncio.run(scenario())
		assert cleanup.coordinator().jobs()
	finally:
		controller.release()
	assert cleanup.coordinator().wait_idle(WAIT)
	assert controller.current == 'original'
	assert controller.events.count('restore_start') == 1
	assert controller.events.index('select_end') < controller.events.index('restore_start')
