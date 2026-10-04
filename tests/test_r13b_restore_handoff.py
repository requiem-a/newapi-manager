"""F06 / R13-b：keys 取全量的出口恢复责任必须活过请求本身。

反例（独立复验 F06）：直连补取 429 → 切到 candidate 成功 → 代理补取成功 →
恢复 original 的 PUT 被控制器接受（2xx）但节点实际没切回（布尔 select 契约失败 /
结果不可核对）。旧行为：`_reveal_accounts_impl` 的 finally 丢弃局部结果、托管
`RestorePlan.run_sync` 只按 PUT 响应判成功 → 恢复记录缺失，下一次业务请求在
candidate 上继续跑。

本文件只使用**虚构**传输/控制器，不触碰真实站点、代理或控制器。
"""

import asyncio
import threading

import pytest

from backend.infra import cleanup, lease
from backend.models import NewapiAccountItem, NewapiSite
from backend.services import keys

WAIT = 8.0
FULL_KEY = 'FICTIONAL-KEY-8'
ORIGINAL = 'original'
CANDIDATE = 'candidate'


class Response:
	def __init__(self, status=200, data=None):
		self.status_code = status
		self._data = data

	def json(self):
		return self._data


class Controller:
	"""虚构 mihomo 控制器：GET 报告真实节点；PUT original 可配置为“接受但不生效”。

	`apply_restore_put=False` 模拟 F06 反例：恢复 PUT 返回 2xx，但 `current` 只在
	布尔 select 通道里变化 —— 节点仍停在 candidate，恢复结果不可核对。
	"""

	def __init__(self, *, apply_restore_put=True, block_reveal=False):
		self.current = ORIGINAL
		self.events = []
		self.apply_restore_put = apply_restore_put
		self.block_reveal = block_reveal
		self.reveal_started = threading.Event()
		self.restore_finished = threading.Event()
		self.release_reveal = threading.Event()

	def call(self, method, url, secret, body=None):
		if method == 'GET':
			self.events.append('controller_get')
			return Response(data={'now': self.current, 'all': [ORIGINAL, CANDIDATE]})
		node = body['name']
		if node == ORIGINAL:
			self.events.append('restore_start')
			if self.apply_restore_put:
				self.current = node
			self.events.append('restore_end')
			self.restore_finished.set()
			return Response(204)
		self.events.append(f'put:{node}')
		return Response(204)

	def reveal(self):
		self.events.append('worker_start')
		self.reveal_started.set()
		if self.block_reveal:
			assert self.release_reveal.wait(WAIT), 'test did not release reveal worker'
		self.events.append('worker_end')
		return Response(data={'success': True, 'data': {'keys': {'8': FULL_KEY}}})

	def release(self):
		self.release_reveal.set()


def make_keys_service(tmp_path, controller, *, direct_reveals=False):
	site = NewapiSite(id='r13b', label='Fictional', domain='https://r13b.invalid')
	account = NewapiAccountItem(name='fictional', access_token='FICTIONAL-PAT', user_id='101')
	service = keys.KeysService(cache_path=tmp_path / 'keys_cache.json')
	service.lease = lease.acquire('keys-r13b', 'round-1')

	async def request(_site, method, path, headers, json_body=None):
		if method == 'GET':
			return Response(data={'success': True, 'data': {
				'total': 1, 'items': [{'id': 8, 'name': 'key8', 'key': 'FICTIONAL****'}],
			}})
		if direct_reveals:
			return Response(data={'success': True, 'data': {'keys': {'8': FULL_KEY}}})
		return Response(429)

	async def proxied(_site, method, path, headers, json_body=None):
		return await service.deps.run('fictional-reveal', controller.reveal)

	async def select(node):
		# 布尔 select 契约：original 恢复失败（F06 反例）；candidate 真的切走出口。
		if node == ORIGINAL:
			return False
		controller.current = node
		return True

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


def run_list(service, refresh=False):
	return asyncio.run(service.keys_list({'refs': ['site:r13b:0'], 'refresh': refresh}))


def test_r13b_failed_restore_hands_off_recovery_and_blocks_next_egress(tmp_path):
	"""(a) F06 反例：恢复 PUT 2xx 但节点没切回 → 门禁关闭、后续 egress 业务被拒。"""
	controller = Controller(apply_restore_put=False)
	service = make_keys_service(tmp_path, controller)

	first = run_list(service)
	acc = first['accounts'][0]
	assert acc['success'] is True, acc
	assert acc['keys'][0]['key'] == FULL_KEY and acc['keys'][0]['masked'] is False, acc
	assert controller.current == CANDIDATE

	gate = cleanup.egress_gate()
	record = gate.current()
	assert record is not None, '恢复失败/不可核对必须在请求结束后仍留下恢复记录'
	assert record.original == ORIGINAL
	assert gate.check_available() is False
	# 计划是唯一恢复所有者：整个请求只发了一次恢复 PUT（没有本地 restore 的第二次）。
	assert controller.events.count('restore_start') == 1, controller.events

	# 依赖该出口的业务提交被门禁拒绝；直连（非 egress）业务仍可用。
	with pytest.raises(lease.EgressRecoveryRequired):
		lease.submit(service.lease, 'egress-probe', lambda: 'ran')
	assert lease.submit(service.lease, 'direct-probe', lambda: 'ok', uses_egress=False).result(WAIT) == 'ok'

	# 下一次业务请求被门禁拒绝，而不是在 candidate 上静默继续。
	before = list(controller.events)
	with pytest.raises(lease.EgressRecoveryRequired):
		run_list(service, refresh=True)
	assert controller.events == before, '被拒的请求不得再碰控制器/出口'

	# 控制器报告已经是 original → ensure_recovered 清掉门禁。
	controller.current = ORIGINAL
	result = gate.ensure_recovered()
	assert result['recovered'] is True, result
	assert gate.check_available() is True
	assert gate.current() is None


def test_r13b_reveal_without_switch_leaves_gate_available(tmp_path):
	"""(b) 从未真正切换过 → 不凭空恢复、无恢复记录。"""
	controller = Controller()
	service = make_keys_service(tmp_path, controller, direct_reveals=True)

	result = run_list(service)
	assert result['accounts'][0]['keys'][0]['masked'] is False
	assert not any(e.startswith('put:') for e in controller.events), controller.events
	assert 'restore_start' not in controller.events
	assert cleanup.egress_gate().current() is None
	assert cleanup.egress_gate().check_available() is True


def test_r13b_successful_restore_leaves_no_recovery_record(tmp_path):
	"""(c) 恢复成功：无恢复记录、只有一次恢复 PUT，下一次请求正常运行。"""
	controller = Controller(apply_restore_put=True)
	service = make_keys_service(tmp_path, controller)

	first = run_list(service)
	assert first['accounts'][0]['keys'][0]['key'] == FULL_KEY
	assert controller.current == ORIGINAL
	assert controller.events.count('restore_start') == 1, controller.events
	assert cleanup.egress_gate().current() is None
	assert cleanup.egress_gate().check_available() is True

	second = run_list(service, refresh=True)
	assert second['accounts'][0]['success'] is True, second


def test_r13b_recovery_get_put_get_clears_gate(tmp_path):
	"""(d) 恢复先不可核对（门禁关闭），ensure_recovered 走 GET → PUT → GET 后清掉。

	计划上的同步恢复调用在唯一一次 PUT 之后自带一次 GET 核对（PUT 2xx 不代表节点已切回）；
	ensure_recovered 再按文档做最终 GET 确认。整个确认过程仍然**最多一次 PUT**。
	"""
	controller = Controller(apply_restore_put=False)
	service = make_keys_service(tmp_path, controller)

	run_list(service)
	gate = cleanup.egress_gate()
	assert gate.current() is not None

	# 第二次确认时控制器恢复正常：GET 报 candidate → PUT original → GET 报 original。
	controller.apply_restore_put = True
	controller.events.clear()
	result = gate.ensure_recovered()
	assert result['recovered'] is True, result
	assert controller.events == [
		'controller_get',  # ensure_recovered 的入口 GET：当前是 candidate
		'restore_start', 'restore_end',  # 唯一一次恢复 PUT，控制器接受并生效
		'controller_get',  # 计划同步调用在 PUT 之后的核对 GET
		'controller_get',  # ensure_recovered 的最终确认 GET
	], controller.events
	assert gate.check_available() is True


def test_r13b_repeated_cancel_keeps_unconfirmed_restore_responsibility(tmp_path):
	"""(e) 重复取消 + worker 仍在跑：责任不随请求丢失，恢复只在 worker 结束后发生。"""
	controller = Controller(apply_restore_put=False, block_reveal=True)
	service = make_keys_service(tmp_path, controller)

	async def scenario():
		task = asyncio.create_task(service.keys_list({'refs': ['site:r13b:0']}))
		try:
			await wait_for_event(controller.reveal_started)
			task.cancel()
			await asyncio.sleep(0.05)
			task.cancel()
			assert 'restore_start' not in controller.events, 'worker 未结束不得恢复出口'
			with pytest.raises(asyncio.CancelledError):
				await asyncio.wait_for(task, WAIT)
		finally:
			controller.release()
		await wait_for_event(controller.restore_finished)
		assert controller.events.index('worker_end') < controller.events.index('restore_start')
		assert controller.events.count('restore_start') == 1

	asyncio.run(scenario())
	assert cleanup.coordinator().wait_idle(WAIT)
	record = cleanup.egress_gate().current()
	assert record is not None, '取消路径的恢复责任不得被清掉'
	assert record.original == ORIGINAL
	assert controller.current == CANDIDATE
