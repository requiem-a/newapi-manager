"""R04-c 门槛证据：provider 实例上下文 + 最小共享资源租约（计划 §R04.3 / §R06.3）。

门槛原文：**「建 B 后 A 替身不被覆盖；单一池、raw Future 登记、最后租约才正常关闭」**。
本文件按这四项逐条给出可核对的断言，另附本批点名的两处收尾修复：

1. **建 B 后 A 替身不被覆盖**：provider 上下文与密钥服务依赖都是**实例**；
   再 configure 一次只改目标实例，不写模块全局（旧形态是 provider 模块级
   `set_*` 槽位 + `keys._deps` 全局单例，后建 app 覆盖前一个）。
2. **单一池**：租约借用的池就是 `backend.infra.pool` 的进程单例；池关停重建后
   轮换器/服务都不拿旧快照（U-5：`KeyDeps.pool_executor` 值快照已删除）。
3. **raw Future 登记**：`submit` 返回 `concurrent.futures.Future`；取消 asyncio 等待者
   **不**减少在途；只有真正完成才从登记里消失。
4. **最后租约才正常关闭**：非最后租约 `release` 不关池、不关 Session；
   最后租约且无在途才走全局回收，报告里逐项可核对。
5. **一次性 Session 由同步 worker 自己关闭**（`get_waf_cookies` 的挑战页 Session）。
6. **Session 缓存键带租约/认证上下文**（R06.3：残留 cookie 不跨 app/账号）。

全程离线：上游调用、SMTP、文件探测都是替身；`get_waf_cookies` 的 curl_cffi Session
用假类替换，不碰真实网络（conftest 的网络守卫全程生效）。
"""

import asyncio
import concurrent.futures
import threading

import pytest

import backend.upstream as upstream
from backend.infra import http, pool
from backend.infra import lease as lease_infra
from backend.providers import anyrouter as anyrouter_provider
from backend.providers import context as provider_context
from backend.providers import newapi as newapi_provider
from backend.services import keys as keys_service

WAIT = 10.0


@pytest.fixture(autouse=True)
def _clean_lease_state():
	"""清空进程级租约/操作登记，使「最后租约」判定不受其它用例影响（测试隔离用）。

	直接操作 `backend.infra.lease` 的进程级登记：它是**测试进程**的隔离复位，
	不改变任何产品行为（产品路径只会 acquire/release）。
	"""
	def _reset():
		with lease_infra._lease_lock:
			for item in lease_infra._leases.values():
				item.released = True
			lease_infra._leases.clear()
			lease_infra._operations.clear()
			lease_infra._cleanup_futures.clear()
			lease_infra._default_lease = None

	_reset()
	yield
	_reset()


def _wait_for(predicate, timeout=WAIT, step=0.01):
	"""有界轮询（同步侧等 worker 线程的受控状态）。"""
	import time

	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(step)
	return predicate()


# ═══════════════════════════════════════════════════════════════════════════
# 门槛 1：建 B 后 A 的替身不被覆盖
# ═══════════════════════════════════════════════════════════════════════════


def test_R04C_provider上下文是实例_B不覆盖A的替身():
	"""两个 ProviderContext 各自保存自己的访问器：configure B 不动 A。"""
	accessor_a = lambda key, proxies=None: 'SESSION-A'
	accessor_b = lambda key, proxies=None: 'SESSION-B'
	sender_a = lambda *a, **kw: 'SEND-A'
	sender_b = lambda *a, **kw: 'SEND-B'
	cache_a: dict = {}
	cache_b: dict = {}

	ctx_a = provider_context.ProviderContext(app_id='A').configure(
		session_getter=accessor_a, request_sender=sender_a, status_cache=cache_a,
	)
	ctx_b = provider_context.ProviderContext(app_id='B').configure(
		session_getter=accessor_b, request_sender=sender_b, status_cache=cache_b,
	)

	# A 的替身没有被 B 覆盖
	assert ctx_a.get_session('k') == 'SESSION-A'
	assert ctx_a.request_sender is sender_a
	assert ctx_a.status_cache is cache_a
	assert ctx_b.get_session('k') == 'SESSION-B' and ctx_b.status_cache is cache_b
	assert ctx_a.session_scope != ctx_b.session_scope, '两个 app 的 Session scope 必须不同'


def test_R04C_configure只写实例属性不写模块全局():
	"""`upstream.configure` 写的是 provider 的 context 实例属性，没有模块级 set_* 槽位。"""
	anyrouter_ctx = anyrouter_provider.context
	newapi_ctx = newapi_provider.context
	accessor = lambda key, proxies=None: 'INJECTED'

	before = (anyrouter_ctx.session_getter, newapi_ctx.session_getter, newapi_ctx.request_sender)
	try:
		upstream.configure(session_getter=accessor)
		assert anyrouter_provider.context is anyrouter_ctx, 'context 实例身份必须稳定（不是重建）'
		assert newapi_provider.context is newapi_ctx
		assert anyrouter_ctx.session_getter is accessor
		assert newapi_ctx.session_getter is accessor
		# 省略的字段保持原值：再 configure 一次不得把 request_sender 清掉
		assert newapi_ctx.request_sender is before[2], 'configure 省略的字段必须保持原值'
	finally:
		upstream.configure(session_getter=before[0])
		newapi_ctx.request_sender = before[2]

	# 旧形态（模块级全局槽位）必须已删除
	for module in (anyrouter_provider, newapi_provider):
		assert not hasattr(module, '_session_getter'), f'{module.__name__} 仍有模块级 _session_getter'
		assert not hasattr(module, 'set_session_getter'), f'{module.__name__} 仍有 set_session_getter'
	assert not hasattr(newapi_provider, '_request_sender')
	assert not hasattr(newapi_provider, 'set_request_sender')
	assert not hasattr(newapi_provider, 'set_status_cache')
	assert not hasattr(upstream, '_owner')
	assert not hasattr(upstream, '_owner_attr')
	assert not hasattr(upstream, 'configure') or 'owner' not in upstream.configure.__code__.co_varnames


def test_R04C_密钥服务依赖按实例隔离_B不覆盖A():
	"""两个 KeysService 各自保存自己的 KeyDeps：configure B 后 A 的依赖不变。"""
	svc_a = keys_service.KeysService(cache_path=lambda: 'A.json')
	svc_b = keys_service.KeysService(cache_path=lambda: 'B.json')
	deps_a = keys_service.KeyDeps(load_token_accounts=lambda: ['A'])
	deps_b = keys_service.KeyDeps(load_token_accounts=lambda: ['B'])

	keys_service.configure(deps_a, service=svc_a)
	keys_service.configure(deps_b, service=svc_b)

	assert svc_a.deps is deps_a and svc_b.deps is deps_b
	assert svc_a.deps.load_token_accounts() == ['A'], 'B 的 configure 覆盖了 A 的依赖'
	assert svc_b.deps.load_token_accounts() == ['B']
	# 依赖不再挂在模块全局上
	assert svc_a.keys_cache is not svc_b.keys_cache
	assert svc_a.agentrouter_sessions is not svc_b.agentrouter_sessions


def test_R04C_密钥服务租约按实例隔离():
	"""每个服务实例借用**自己的**租约：B 的租约不改变 A 的租约句柄。"""
	svc_a = keys_service.KeysService(cache_path=lambda: 'A.json')
	svc_b = keys_service.KeysService(cache_path=lambda: 'B.json')
	lease_a = lease_infra.acquire('A', '1')
	lease_b = lease_infra.acquire('B', '1')
	svc_a.lease, svc_b.lease = lease_a, lease_b

	assert svc_a.current_lease() is lease_a and svc_b.current_lease() is lease_b
	lease_b.begin_stop()
	assert svc_a.current_lease().accepting is True, 'B 停业务不得影响 A'


# ═══════════════════════════════════════════════════════════════════════════
# 门槛 2：单一池 + 池重建后不拿旧快照（U-5）
# ═══════════════════════════════════════════════════════════════════════════


def test_R04C_租约借用的就是进程唯一池():
	assert lease_infra.shared_pool() is pool.upstream_pool(), '租约必须借用进程唯一池'
	assert upstream.default_lease() is lease_infra.default_lease(), '默认租约只有一份'


def test_R04C_池重建后轮换器用新池不拿旧快照():
	"""U-5：`KeyDeps` 不再保存 executor 值；池关停重建后 `_MihomoSwitcherBase` 仍可用。

	旧实现把 `pool_executor` 立即求值成池实例并保存进 `_deps`，池关停后继续用它提交会
	抛 `RuntimeError: cannot schedule new futures after shutdown`。
	"""
	calls = []

	def controller_call(method, url, secret, body=None):
		calls.append((method, url))

		class _Resp:
			status_code = 204

		return _Resp()

	deps = keys_service.KeyDeps(mihomo_call=controller_call, mihomo_group='G')
	switcher = keys_service._MihomoSwitcherBase(deps)
	switcher._base, switcher._secret = 'http://controller.invalid', 's'

	asyncio.run(switcher._api('PUT', '/proxies/G', {'name': 'n'}))
	old_pool = pool.upstream_pool()
	pool.shutdown_upstream_pool(wait=True)
	new_pool = pool.upstream_pool()
	assert new_pool is not old_pool, '关停后必须能重建池'
	# 关键断言：用旧快照会在这里抛 RuntimeError
	asyncio.run(switcher._api('PUT', '/proxies/G', {'name': 'n'}))
	assert len(calls) == 2, calls
	assert 'pool_executor' not in keys_service.KeyDeps.__slots__, 'U-5：不得再有 pool_executor 值快照'
	assert not hasattr(deps, 'pool_executor')


def test_R04C_密钥服务提交经租约落到共享池():
	"""`KeyDeps.run` 在共享池上执行（线程名可核对），不新建第二个池。"""
	seen = {}
	lease = lease_infra.acquire('keys', 'submit')
	deps = keys_service.KeyDeps(lease=lease)

	def work():
		seen['thread'] = threading.current_thread().name
		return 'ok'

	assert asyncio.run(deps.run('keys:probe', work)) == 'ok'
	assert seen['thread'].startswith('upstream'), f'必须落在共享上游池线程：{seen}'
	assert lease.in_flight() == 0, '完成后必须从在途登记里消失'


# ═══════════════════════════════════════════════════════════════════════════
# 门槛 3：raw Future 登记（取消等待者 ≠ worker 完成）
# ═══════════════════════════════════════════════════════════════════════════


def test_R04C_submit返回原始Future且完成才扣在途():
	gate = threading.Event()
	started = threading.Event()

	def work():
		started.set()
		gate.wait(WAIT)
		return 'done'

	lease = lease_infra.acquire('raw', 'future')
	raw = lease_infra.submit(lease, 'op:one', work)
	try:
		assert isinstance(raw, concurrent.futures.Future), 'submit 必须返回原始 concurrent Future'
		assert started.wait(WAIT)
		assert lease.in_flight() == 1
		assert raw.done() is False
	finally:
		gate.set()
	assert raw.result(timeout=WAIT) == 'done'
	assert _wait_for(lambda: lease.in_flight() == 0), '真正完成后必须从在途登记里消失'
	# 进程级登记同步注销（强引用不泄漏）
	assert 'op:one' not in lease_infra._operations


def test_R04C_取消asyncio等待者不算raw完成():
	gate = threading.Event()
	started = threading.Event()

	def work():
		started.set()
		gate.wait(WAIT)
		return 'worker-done'

	lease = lease_infra.acquire('raw', 'cancel-waiter')
	task_holder = {}

	async def scenario():
		task = asyncio.create_task(lease_infra.run(lease, 'op:waiter', work))
		task_holder['task'] = task
		await asyncio.wait_for(asyncio.to_thread(started.wait, WAIT), timeout=WAIT + 1)
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task

	asyncio.run(scenario())
	assert task_holder['task'].cancelled() is True, '等待者确实被取消了'
	# 关键断言：raw 仍在跑、仍在登记里 —— 取消 wrapper 不是完成证据
	assert lease.in_flight() == 1, 'asyncio wrapper 取消不得减少在途'
	raw_ops = [op for op in lease.operations.values() if not op.future.done()]
	assert len(raw_ops) == 1 and raw_ops[0].future.running()
	gate.set()
	assert _wait_for(lambda: lease.in_flight() == 0), '放行后 raw 真正完成才扣在途'


def test_R04C_begin_stop拒绝新业务且只把未开始的当未执行():
	gate = threading.Event()
	started = threading.Event()

	def blocking():
		started.set()
		gate.wait(WAIT)
		return 'blocking-done'

	lease = lease_infra.acquire('stop', 'begin')
	try:
		lease_infra.submit(lease, 'op:blocking', blocking)
		assert started.wait(WAIT)
		report = lease_infra.begin_stop(lease)
		assert report['accepting'] is False
		assert report['cancelled_not_started'] == 0, '已在跑的 raw 不能被当成未执行'
		assert report['in_flight'] == 1
		with pytest.raises(lease_infra.ResourceLeaseClosed):
			lease_infra.submit(lease, 'op:after-stop', lambda: 'nope')
	finally:
		gate.set()
	assert _wait_for(lambda: lease.in_flight() == 0)


def test_R04C_finish_operation返回可等待凭证():
	lease = lease_infra.acquire('cleanup', 'job')
	ran = []
	raw = lease_infra.submit(lease, 'op:work', lambda: 'work-done')
	operation = lease_infra.operation_of(lease, 'op:work')
	assert operation is not None and operation.future is raw
	credential = lease_infra.finish_operation(operation, lambda: ran.append('restored') or 'restore-done')

	assert credential.done() is False or ran == ['restored']
	asyncio.run(credential.wait())
	assert ran == ['restored'], '收尾 Job 必须真的执行'
	assert operation.restore_plan is not None and operation.cleanup_future is not None
	assert credential.operation_id == 'op:work'
	operation.future.result(timeout=WAIT)


# ═══════════════════════════════════════════════════════════════════════════
# 门槛 4：最后租约才正常关闭
# ═══════════════════════════════════════════════════════════════════════════


def test_R04C_非最后租约不关池不关Session(monkeypatch):
	"""A 先退出：B 仍持租约时不得全局 close/shutdown（§R06.4 第 6 条）。"""
	created = []

	class _Sess:
		def __init__(self, **kw):
			self.kw = kw
			self.cookies = _Cookies()
			self.closed = False
			created.append(self)

		def close(self):
			self.closed = True

	class _Cookies:
		def clear(self):
			pass

	monkeypatch.setattr(http, 'new_session', lambda **kw: _Sess(**kw))
	http.reset_session_pool()

	lease_a = lease_infra.acquire('A', '1')
	lease_b = lease_infra.acquire('B', '1')
	sess = http.get_session('r04c:probe', None)
	shared = pool.upstream_pool()

	report_a = asyncio.run(lease_infra.release(lease_a, timeout=WAIT))
	assert report_a['final_lease'] is False, report_a
	assert report_a['global_reclaimed'] is False, report_a
	assert report_a['drained'] is True and report_a['in_flight'] == 0
	assert pool.upstream_pool() is shared, 'B 还在用池时不得关闭/替换它'
	assert sess.closed is False, 'B 还在用 Session 时不得关闭它'
	assert http.registered_session_count() == 1

	# 最后租约：走全局回收（等池排空 → 关 Session → 关独立同步设施）
	report_b = asyncio.run(lease_infra.release(lease_b, timeout=WAIT))
	assert report_b['final_lease'] is True, report_b
	assert report_b['global_reclaimed'] is True
	assert report_b['pool']['drained'] is True and report_b['pool']['timed_out'] is False
	assert report_b['sessions']['closed'] == 1
	assert sess.closed is True, '最后租约退出必须真的关掉 Session'
	assert http.registered_session_count() == 0
	# 关停不是一次性的：新的池与 Session 仍可创建
	assert pool.upstream_pool() is not shared


def test_R04C_在途未结束时release不假报已排空():
	gate = threading.Event()
	started = threading.Event()

	def work():
		started.set()
		gate.wait(WAIT)
		return 'late'

	lease = lease_infra.acquire('late', '1')
	try:
		lease_infra.submit(lease, 'op:late', work)
		assert started.wait(WAIT)
		report = asyncio.run(lease_infra.release(lease, timeout=0.2))
		assert report['timed_out'] is True and report['drained'] is False
		assert report['global_reclaimed'] is False, '在途未结束不得全局回收'
		assert report['in_flight'] == 1
		assert 'error' in report
	finally:
		gate.set()
	assert _wait_for(lambda: lease.in_flight() == 0)
	# 责任仍在登记里（旧 operation 仍占资源），随后可正常收束
	report = asyncio.run(lease_infra.release(lease, timeout=WAIT))
	assert report['drained'] is True and report['global_reclaimed'] is True


def test_R04C_release_resources按租约收束且不关别人的池(monkeypatch):
	"""`upstream.release_resources` 只收束默认租约；另一个租约在跑时拒绝全局回收。"""
	other = lease_infra.acquire('other-app', '1')
	upstream.default_lease()  # 默认租约（被接入的 keys/query 调用方借用）

	report = asyncio.run(upstream.release_resources(timeout=WAIT))
	assert report['global_reclaimed'] is False, '别的 app 仍持租约时不得全局回收'
	assert report['final_lease'] is False
	assert pool.upstream_pool() is not None

	# 收束另一个租约后，再回收就走全局路径
	final = asyncio.run(lease_infra.release(other, timeout=WAIT))
	assert final['final_lease'] is True and final['global_reclaimed'] is True


# ═══════════════════════════════════════════════════════════════════════════
# 一次性 Session 与 Session 缓存键（§R06.3）
# ═══════════════════════════════════════════════════════════════════════════


def test_R04C_一次性Session由同步worker自己关闭(monkeypatch):
	"""`get_waf_cookies` 的挑战页 Session 不在全局注册表里，必须由 worker try/finally 关闭。"""
	import curl_cffi.requests as cffi_requests

	created = []

	class FakeSession:
		def __init__(self, **kw):
			self.kw = kw
			self.cookies = {}
			self.closed = False
			created.append(self)

		def get(self, url, headers=None):
			class _Resp:
				status_code = 200
				text = '<html>no challenge</html>'

			return _Resp()

		def close(self):
			self.closed = True

	monkeypatch.setattr(cffi_requests, 'Session', FakeSession)
	upstream.waf_cache.clear()
	registered_before = http.registered_session_count()

	result = asyncio.run(upstream.get_waf_cookies())

	assert result is None or isinstance(result, dict)
	assert len(created) == 1, f'挑战页必须新建独立 Session：{created}'
	assert created[0].closed is True, '一次性 Session 必须由同步 worker 自己关闭'
	assert http.registered_session_count() == registered_before, '它不进全局注册表'


def test_R04C_Session缓存键包含租约与认证上下文(monkeypatch):
	"""R06.3：缓存键含租约/必要认证上下文，残留 cookie 不会跨 app/账号复用。"""
	created = []

	class _Cookies:
		def clear(self):
			pass

	class _Sess:
		def __init__(self, **kw):
			self.kw = kw
			self.cookies = _Cookies()
			created.append(self)

	monkeypatch.setattr(http, 'new_session', lambda **kw: _Sess(**kw))
	http.reset_session_pool()

	a1 = http.get_session('agentrouter-keys', None, scope='app:A/lc:1')
	a2 = http.get_session('agentrouter-keys', None, scope='app:A/lc:1')
	b1 = http.get_session('agentrouter-keys', None, scope='app:B/lc:1')
	plain = http.get_session('agentrouter-keys', None)

	assert a1 is a2, '同 scope 同 key 仍复用'
	assert a1 is not b1, '不同 app 的 scope 必须各持 Session'
	assert a1 is not plain and b1 is not plain, '带 scope 与不带 scope 不是同一个 Session'
	assert len(created) == 3
	assert 'app:A/lc:1' in http.session_key('agentrouter-keys', 'app:A/lc:1')
	assert http.session_key('agentrouter-keys', 'app:A/lc:1') != http.session_key('agentrouter-keys', 'app:B/lc:1')
	http.reset_session_pool()
