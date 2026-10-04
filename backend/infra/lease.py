"""共享上游资源的最小租约接口（R04-c，计划 §R06.3）。

`backend.upstream` 是进程级共享上游资源（线程池 + 按线程隔离的 Session）的唯一编排者；
本模块提供 §R06.3 表的**窄接口实现**，放在 infra 职责内，使 provider 能直接借用而不反向
依赖上层协调模块：

| 接口 | 语义 |
| --- | --- |
| `acquire(app_id, lifecycle_id) -> ResourceLease` | 同一进程资源所有者下的借用句柄；旧 generation draining 时不能另开池逃避 |
| `submit(lease, operation_id, fn, *args) -> concurrent.futures.Future` | 登记**原始** Future；只有真正完成才扣在途 |
| `run(lease, operation_id, fn, *args)` | async 适配 submit；`shield(wrap_future(raw))` 保护完成跟踪，等待者取消**不是** worker 完成 |
| `begin_stop(lease)` | 拒绝该 lease 新业务；尚未开始且 `raw.cancel()` 成功才可当未执行 |
| `finish_operation(operation, restore_plan)` | 进程所有者接管不可丢失的收尾 Job，返回可等待完成凭证 |
| `release(lease, timeout) -> DrainReport` | 收束本 lease；最后租约且全部实际工作完成才全局回收 |

`release` 的全局回收顺序与 §R06.4 一致：等池排空（`shutdown(wait=True)`）→ 关全部 Session
→ 关明确登记的独立同步设施。**非最后租约绝不全局关池/关 Session**：另一个 app 还在跑时
先退出的那个不得关掉共享资源。

## S05 修复：超时后不得关闭仍在途请求使用的 Session（§R06.5）

旧 `drain_pool_bounded()` 在等满上界后 `shutdown(wait=False)`，随后 `global_reclaim()`
**无条件** `close_all_sessions()`。线程仍在跑时关掉它的 Session 就是 S05 记录的缺陷
（`thread_future_running=true` 与 `closed_while_running=[true]` 同时存在）。

现在分两层：

- **排空判定**：`pool.in_flight()`（`TrackedPool` 的在途计数）是唯一判据；`in_flight() > 0`
  时**绝不**关 Session、**绝不**宣布已排空；
- **超时移交**：等满上界仍有在途 → 返回 `pending=True` 的报告，把 raw Future、ledger、
  RestorePlan 与释放责任交给进程级 `CleanupCoordinator`（`cleanup.handoff`），由它等真正
  结束后再恢复、flush、关闲置 Session、关池。`shutdown(wait=False)` 的返回**不是**排空证据。
"""

import asyncio
import contextlib
import contextvars
import itertools
import threading
import time

from backend.infra import http, pool

# 有界等待在途线程请求结束的上界（秒）。单次上游请求的传输超时是 30 秒
# （`infra.http.get_session` 里 `timeout=30`），取略大于它的值：正常情况会提前返回，
# 只有请求真的卡住时才会等满这个上界。
POOL_DRAIN_TIMEOUT = 35.0

# 有界等待的轮询间隔（秒）。不占用线程池、不阻塞事件循环。
_DRAIN_POLL_INTERVAL = 0.02
_LEASE_POLL_INTERVAL = 0.02
# 发业务租约前有界确认「旧 generation 已无在途工作」的上界（秒）。
_GENERATION_SETTLE_TIMEOUT = 5.0

_lease_lock = threading.RLock()
_reclaiming = False
_recovering = False
_binding = contextvars.ContextVar('resource_binding', default=None)
_raw_group = contextvars.ContextVar('resource_raw_group', default=None)
_rotation_context = contextvars.ContextVar('resource_rotation', default=None)
_selection_plan = contextvars.ContextVar('resource_selection', default=None)
_rotation_owner = None
_rotation_ids = itertools.count(1)


def rotation():
	return _rotation_context.get()


@contextlib.contextmanager
def selecting(plan):
	token = _selection_plan.set(plan)
	try:
		yield
	finally:
		_selection_plan.reset(token)


class RotationOperation:
	def __init__(self, lease, label):
		from concurrent.futures import Future

		from backend.infra.cleanup import RestorePlan
		self.lease = lease
		self.plan = RestorePlan(operation_id=f'{label}#{next(_rotation_ids)}',
			app_id=lease.app_id, lifecycle_id=lease.lifecycle_id)
		self.raw = []
		self.job = None
		self.completion = Future()
		self.plan.managed = True


@contextlib.asynccontextmanager
async def rotation_scope(lease, label, *, wait=True):
	"""Serialize controller ownership across apps, including delayed cleanup."""
	global _rotation_owner
	from backend.infra import cleanup
	operation = RotationOperation(lease, label)
	while True:
		with _lease_lock:
			if lease.released or not lease.accepting:
				raise ResourceLeaseClosed('rotation lease is stopped')
			if not cleanup.egress_gate().check_available():
				raise EgressRecoveryRequired('previous rotation requires recovery')
			if _rotation_owner is None and not any(op.uses_egress and not op.done for op in _operations.values()):
				_rotation_owner = operation
				lease.cleanups = {f for f in lease.cleanups if not f.done()}
				lease.cleanups.add(operation.completion)
				break
		if not wait:
			yield None
			return
		await asyncio.sleep(_LEASE_POLL_INTERVAL)
	group_token = _raw_group.set(operation.raw)
	rotation_token = _rotation_context.set(operation)
	previous_binding = _binding.get()
	binding_token = bind(lease, lease.registry, previous_binding[2] if previous_binding else 'lease')
	try:
		yield operation
	finally:
		unbind(binding_token)
		_rotation_context.reset(rotation_token)
		_raw_group.reset(group_token)
		def finalized(_job):
			global _rotation_owner
			with _lease_lock:
				if _rotation_owner is operation:
					_rotation_owner = None
			return {'reclaimed': False, 'pending': 0}
		job = cleanup.CleanupJob(
			app_id=lease.app_id, lifecycle_id=lease.lifecycle_id, reason='rotation-finished', lease=lease,
			raw_futures=operation.raw, restore_plans=[operation.plan], finalize=finalized,
			submit_cleanup=lambda label, fn: submit_cleanup(lease, label, fn),
		)
		operation.job = job
		job.completion.add_done_callback(lambda future: operation.completion.set_result(future.result()))
		cleanup.coordinator().submit(job)
		# Cancellation hands ownership over immediately; ordinary success observes restore outcome.
		bound = 0.2 if asyncio.current_task().cancelling() else POOL_DRAIN_TIMEOUT
		try:
			await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(job.completion)), timeout=bound)
		except TimeoutError:
			pass  # The coordinator retains the same job and raw futures.


def bind(lease, registry=None, owner='request'):
	return _binding.set((lease, registry, owner))


def unbind(token):
	_binding.reset(token)


def has_binding():
	return _binding.get() is not None


def current_lease():
	bound = _binding.get()
	if bound is None:
		return default_lease()  # standalone compatibility calls only
	if bound[0] is None:
		raise ResourceLeaseClosed('app has no active resource lifecycle')
	return bound[0]


def current_session_scope():
	bound = _binding.get()
	return bound[0].session_scope if bound is not None and bound[0] is not None else ''
_leases: dict[int, 'ResourceLease'] = {}
_lease_ids = itertools.count(1)
# 进程级操作登记：operation_id -> ResourceOperation（原始 Future 的强引用在此）
_operations: dict[str, 'ResourceOperation'] = {}
# 进程所有者接管的收尾 Job（finish_operation 登记；全局回收前必须完成）
_cleanup_futures: set = set()
# 进程级默认租约：本批接入的 keys / query 调用方在没有显式租约时借用它
_default_lease: 'ResourceLease | None' = None
# 旧 generation 的 draining 池（超时移交后由 CleanupCoordinator 收尾；新生命周期不得复用）
_draining_pools: set = set()


class ResourceLeaseClosed(RuntimeError):
	"""租约已 begin_stop / release：拒绝新业务。"""


class EgressRecoveryRequired(RuntimeError):
	"""出口状态未知（恢复失败/不确定）：业务 acquire 被门禁拒绝（§R06.5.7）。"""


class ResourceOperation:
	"""一次受控提交的登记记录（**持有原始 Future 的强引用**）。"""

	__slots__ = ('operation_id', 'lease_id', 'future', 'restore_plan', 'cleanup_future', 'cleanup_only', 'uses_egress')

	def __init__(self, operation_id: str, lease_id: int, future):
		self.operation_id = operation_id
		self.lease_id = lease_id
		self.future = future
		self.restore_plan = None
		self.cleanup_future = None
		self.cleanup_only = False
		self.uses_egress = True

	@property
	def done(self) -> bool:
		return self.future.done()

	def result(self, timeout=None):
		return self.future.result(timeout)


class OperationCredential:
	"""`finish_operation` 返回的可等待完成凭证（收尾 Job 的真实完成，不是协程状态）。"""

	__slots__ = ('future', 'operation_id')

	def __init__(self, future, operation_id: str):
		self.future = future
		self.operation_id = operation_id

	def done(self) -> bool:
		return self.future.done()

	async def wait(self):
		"""等待收尾 Job 真正结束（等待者取消不影响它继续跑）。"""
		return await asyncio.shield(asyncio.wrap_future(self.future))


class ResourceLease:
	"""一个 app（一轮生命周期）对进程级共享上游资源的借用句柄。"""

	__slots__ = ('lease_id', 'app_id', 'lifecycle_id', 'accepting', 'operations', 'released',
	             'handoff_context', 'registry', 'cleanups', '_ids')

	def __init__(self, lease_id: int, app_id: str, lifecycle_id: str):
		self.lease_id = lease_id
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id
		self.accepting = True
		self.operations: dict[str, ResourceOperation] = {}
		self.released = False
		# 超时移交时随租约一起交给 CleanupCoordinator 的收尾上下文（§R06.5.1）：
		# ledger / persist / validate / persist_prefix / restore_plans。组合层在取得
		# 租约后填写；`release` 超时时用它移交，因此 `release` 的既有签名保持不变。
		self.handoff_context: dict = {}
		self.registry = None
		self.cleanups = set()
		self._ids = itertools.count(1)

	@property
	def session_scope(self) -> str:
		"""该租约的 Session 缓存 scope（租约/认证上下文隔离用，不是鉴权凭据）。"""
		return f'app:{self.app_id}/lc:{self.lifecycle_id}/lease:{self.lease_id}'

	def in_flight(self) -> int:
		"""仍未真正完成的原始 Future 数（取消 asyncio wrapper 不改变它）。"""
		with _lease_lock:
			return sum(1 for op in self.operations.values() if not op.future.done())

	def begin_stop(self) -> dict:
		"""拒绝新业务；尚未开始的 raw 尝试取消（成功才算未执行）。"""
		with _lease_lock:
			self.accepting = False
			ops = list(self.operations.values())
		cancelled = 0
		for op in ops:
			if op.cleanup_only or op.future.done():
				continue
			if op.future.cancel():
				cancelled += 1
		return {'accepting': False, 'cancelled_not_started': cancelled, 'in_flight': self.in_flight()}


def acquire(app_id: str, lifecycle_id: str, *, timeout: float | None = None) -> ResourceLease:
	"""借用进程级共享上游资源；返回一个租约句柄（不新建池、不新建 Session）。

	§R06.5.6/§R06.5.7：发业务 lease **之前**由资源 manager 执行内部 `ensure_recovered`：

	1. 出口门禁有恢复失败记录（恢复 False/不确定/超时）时先做一次恢复确认（cleanup-only，
	   GET → 已是 original 直接解除，否则最多一次恢复 PUT + 核对）；确认不了就拒绝发租约，
	   不把业务放上未知出口。
	2. 旧 generation 仍在 draining（有在途工作）时，先有界确认它已无在途工作，再发租约；
	   既不复用旧池、也不另开池与它争用出口。

	`ensure_recovered` 与 `acquire` 不互相等待：恢复用的是登记时捕获的同步控制器调用，
	不需要先拿 lease（否则就是「acquire 等恢复、恢复等 acquire」的死锁）。
	"""
	global _recovering
	from backend.infra import cleanup  # 惰性：cleanup 只依赖 http/pool，无环

	bound = _GENERATION_SETTLE_TIMEOUT if timeout is None else timeout
	for stale in draining_pools():
		if not wait_pool_idle(bound, stale):
			raise EgressRecoveryRequired('old generation still has raw work')
		if stale in draining_pools():
			raise EgressRecoveryRequired('old generation cleanup has not finalized')
	with _lease_lock:
		if _rotation_owner is not None and _rotation_owner.job is not None:
			raise EgressRecoveryRequired('rotation cleanup still owns the exit')
	gate = cleanup.egress_gate()
	if gate.current() is not None:
		with _lease_lock:
			if process_in_flight() or _rotation_owner is not None or _reclaiming or _recovering:
				raise EgressRecoveryRequired('recovery must wait for old raw work and cleanup')
			_recovering = True
		try:
			result = gate.ensure_recovered()
		finally:
			with _lease_lock:
				_recovering = False
		if not result.get('recovered'):
			raise EgressRecoveryRequired(f'出口恢复未确认，拒绝发业务租约：{result.get("reason")}')

	with _lease_lock:
		if _reclaiming or _recovering:
			raise ResourceLeaseClosed('shared resources are being reclaimed')
		if not gate.check_available():
			raise EgressRecoveryRequired('a new recovery record is pending')
		lease = ResourceLease(next(_lease_ids), str(app_id), str(lifecycle_id))
		_leases[lease.lease_id] = lease
	return lease


def default_lease() -> ResourceLease:
	"""进程级默认租约：本批接入的 keys / query 调用方在没有显式租约时借用它。

	**收束过的默认租约必须能重新取到可用的那一份**：`release_resources()` 会
	`begin_stop()` 并释放默认租约（进程级回收的正常语义），此后再有调用方借用默认租约
	（下一轮 lifespan，或直接调用兼容转发的测试）时，必须拿到**新的**可用租约，而不是那个
	已 `accepting=False` 的旧对象 —— 否则一次正常退出就会让后续所有 `submit` 抛
	`ResourceLeaseClosed`。
	"""
	global _default_lease
	with _lease_lock:
		if _reclaiming or _recovering:
			raise ResourceLeaseClosed('shared resources are being reclaimed')
		if _default_lease is None or _default_lease.released or not _default_lease.accepting:
			_default_lease = ResourceLease(next(_lease_ids), 'default', 'process')
			_leases[_default_lease.lease_id] = _default_lease
		return _default_lease


def active_leases() -> list[ResourceLease]:
	"""当前未收束的租约（诊断/测试用）。"""
	with _lease_lock:
		return list(_leases.values())


def shared_pool():
	"""进程唯一上游线程池（唯一持有方仍是 `backend.infra.pool`）。"""
	return pool.upstream_pool()


def _register_operation(lease: ResourceLease, operation_id: str, raw) -> ResourceOperation:
	op = ResourceOperation(operation_id, lease.lease_id, raw)
	lease.operations[operation_id] = op
	with _lease_lock:
		_operations[(lease.lease_id, operation_id)] = op
	return op


def _release_operation(op: ResourceOperation) -> None:
	with _lease_lock:
		_operations.pop((op.lease_id, op.operation_id), None)


def operation_of(lease: ResourceLease, operation_id: str) -> 'ResourceOperation | None':
	"""按 operation_id 取本租约的登记记录（诊断/测试与 `finish_operation` 用）。"""
	if lease is None:
		return None
	return lease.operations.get(operation_id)


def attach_restore_plan(lease: ResourceLease | None, operation_id: str, plan) -> None:
	"""把不可丢失的恢复责任挂到一条已登记的 operation 上（§R06.5.1）。

	只有**真正切换过出口**的操作才应挂 plan（`plan.active()` 为假时不做任何恢复）。
	超时移交时 `handoff_timeout` 会把它连同 raw Future 一起强引用给 CleanupJob。
	"""
	if lease is None:
		return
	op = lease.operations.get(operation_id)
	if op is not None:
		op.restore_plan = plan


def submit(lease: ResourceLease, operation_id: str, fn, *args, uses_egress=True):
	"""把一次同步工作提交到共享池，返回**原始** `concurrent.futures.Future`。

	原始 Future 在租约与进程级登记里都有强引用；完成回调只做「注销登记」——
	在途计数由 `future.done()` 现读，因此不存在「wrapper 取消被当成完成」的窗口。

	`accepting=False`（`begin_stop` / 超时移交后）时拒绝**新业务**提交；**内部 cleanup
	submit**（恢复/落盘等收尾动作）走 `submit_cleanup` —— §R06.4 第 4 步明确允许
	「此时只允许内部 cleanup submit」，因此它不检查 `accepting`。
	"""
	with _lease_lock:
		if _reclaiming or lease is None or lease.released or not lease.accepting:
			raise ResourceLeaseClosed(f'租约不接受新业务：{getattr(lease, "app_id", None)}')
		from backend.infra import cleanup
		if uses_egress and not cleanup.egress_gate().check_available():
			raise EgressRecoveryRequired('egress recovery is required')
		if uses_egress and _rotation_owner is not None and _rotation_owner is not rotation():
			raise EgressRecoveryRequired('another operation owns the proxy exit')
		if rotation() is not None and rotation().job is not None:
			raise ResourceLeaseClosed('rotation has handed off its raw work')
		registry = lease.registry
		if registry is None:
			return _submit_registered(lease, operation_id, fn, *args, uses_egress=uses_egress)
		with registry._lock:
			if not registry.accepting:
				raise ResourceLeaseClosed('app operation registry is stopped')
			return _submit_registered(lease, operation_id, fn, *args, uses_egress=uses_egress)


def submit_cleanup(lease: ResourceLease, operation_id: str, fn, *args):
	"""内部 cleanup submit（§R06.4 第 4 步）：停止业务后仍允许的收尾提交。

	只放宽 `accepting` 检查：已 `release` 注销的租约仍拒绝（那时资源责任已经移交）。
	"""
	with _lease_lock:
		if _reclaiming or lease is None or lease.released:
			raise ResourceLeaseClosed(f'租约已释放，拒绝收尾提交：{getattr(lease, "app_id", None)}')
		return _submit_registered(lease, operation_id, fn, *args, cleanup_only=True)


def _submit_registered(lease: ResourceLease, operation_id: str, fn, *args, cleanup_only=False, uses_egress=True):
	label = operation_id
	for key, previous in list(lease.operations.items()):
		if previous.done and previous.restore_plan is None and previous.cleanup_future is None:
			lease.operations.pop(key, None)
	while operation_id in lease.operations:
		operation_id = f'{label}#{next(lease._ids)}'
	context = contextvars.copy_context()
	context.run(_binding.set, (lease, lease.registry, 'lease'))
	selection = _selection_plan.get()
	def work():
		result = fn(*args)
		if selection is not None and (result is True or (result is not None and getattr(result, 'status_code', 500) < 300)):
			selection.touched = True
		return result
	raw = shared_pool().submit(context.run, work)
	op = _register_operation(lease, operation_id, raw)
	op.cleanup_only = cleanup_only
	op.uses_egress = uses_egress
	group = _raw_group.get()
	if group is not None:
		group.append(raw)
	if lease.registry is not None and not cleanup_only:
		bound = _binding.get()
		lease.registry.record(label, raw, lease=lease, operation=op, owner=bound[2] if bound else 'lease')
	raw.add_done_callback(lambda _f: _release_operation(op))
	return raw


async def run(lease: ResourceLease, operation_id: str, fn, *args, uses_egress=True):
	"""async 适配 `submit`：`shield(wrap_future(raw))` 保护完成跟踪。

	等待者被取消（超时/任务取消）时抛 `CancelledError`，但**原始 Future 仍在登记里继续跑**；
	只有 raw 真正完成才从在途里消失（计划 §R06.3）。
	"""
	raw = submit(lease, operation_id, fn, *args, uses_egress=uses_egress)
	wrapper = asyncio.wrap_future(raw)

	def _consume(f) -> None:
		# 取消后没人取结果时，避免「exception was never retrieved」噪声。
		with contextlib.suppress(asyncio.CancelledError, Exception):
			f.exception()

	wrapper.add_done_callback(_consume)
	return await asyncio.shield(wrapper)


async def run_operation(operation_id: str, fn, *args, uses_egress=True):
	"""使用提交方绑定的本轮租约；只有无 app 上下文的兼容调用借默认租约。"""
	return await run(current_lease(), operation_id, fn, *args, uses_egress=uses_egress)


def submit_operation(operation_id: str, fn, *args):
	"""按当前生命周期提交同步工作，返回真实 Future。"""
	return submit(current_lease(), operation_id, fn, *args)


def begin_stop(lease: ResourceLease) -> dict:
	"""拒绝该租约新业务（§R06.3）。"""
	return lease.begin_stop()


def finish_operation(operation, restore_plan) -> OperationCredential:
	"""进程所有者接管不可丢失的**同步**收尾 Job，返回可等待完成凭证。

	`restore_plan` 必须是不登录、不重试、不再发新业务请求的纯同步收尾动作
	（计划 §R06.1 对 decoder / §R06.4 第 4 步的约束）；异步收尾由 R06 的
	CleanupCoordinator 负责，本批不提前实现。
	"""
	operation_id = operation.operation_id if isinstance(operation, ResourceOperation) else str(operation)
	if not callable(restore_plan):
		raise TypeError('restore_plan 必须是同步可调用对象')

	with _lease_lock:
		if _reclaiming or _recovering:
			raise ResourceLeaseClosed('resources are being reclaimed')
		raw = shared_pool().submit(restore_plan)
		_cleanup_futures.add(raw)

	def completed(_future):
		with _lease_lock:
			_cleanup_futures.discard(raw)
	raw.add_done_callback(completed)
	credential = OperationCredential(raw, operation_id)
	if isinstance(operation, ResourceOperation):
		operation.restore_plan = restore_plan
		operation.cleanup_future = raw
	return credential


def process_in_flight() -> int:
	"""进程内仍在途的实际工作数（全部租约的原始 Future + 收尾 Job）。"""
	with _lease_lock:
		lease_total = sum(lease.in_flight() for lease in _leases.values())
		cleanup_pending = sum(1 for f in _cleanup_futures if not f.done())
	return lease_total + cleanup_pending


def is_final_lease(lease: ResourceLease | None) -> bool:
	"""除了本租约之外没有别的租约、且没有待完成的收尾 Job。

	**空闲的进程默认租约不参与判定**：它是 `default_lease()` 惰性建出的**回退句柄**
	（没有显式租约的兼容调用方借用它），不是某个 app 的生命周期。若把它算作「别的租约」，
	任何一次回退借用都会让 `is_final_lease` 恒假 —— 进程此后**再也无法全局回收共享池**，
	R05 的每轮租约退出因此收不掉池、也换不出新池（`pool-shutdown` 永不发生）。
	它**有在途工作时照常计数**：原始 Future 没结束就绝不能回收。
	"""
	with _lease_lock:
		others = [
			other for other in _leases.values()
			if other is not lease and not _is_idle_process_default(other)
		]
		cleanup_pending = any(not f.done() for f in _cleanup_futures)
	return not others and not cleanup_pending


def _is_idle_process_default(lease: ResourceLease) -> bool:
	"""该租约是当前进程默认租约且没有在途原始 Future（见 `is_final_lease`）。"""
	return lease is _default_lease and lease.in_flight() == 0 and all(f.done() for f in lease.cleanups)


def _unregister_lease(lease: ResourceLease) -> None:
	lease.released = True
	with _lease_lock:
		if _leases.get(lease.lease_id) is lease:
			_leases.pop(lease.lease_id, None)


def draining_pools() -> list:
	"""仍处于 draining（有在途工作、尚未关闭）的旧 generation 池。"""
	with _lease_lock:
		return [p for p in _draining_pools]


def _mark_draining(pool_obj) -> None:
	with _lease_lock:
		_draining_pools.add(pool_obj)


def _unmark_draining(pool_obj) -> None:
	with _lease_lock:
		_draining_pools.discard(pool_obj)


async def _await_lease_ops(lease: ResourceLease, timeout: float) -> tuple[bool, float]:
	"""有界等待本租约登记的原始 Future 真正结束。返回 (是否全部结束, 等待秒数)。"""
	waited = 0.0
	while waited < timeout:
		if lease.in_flight() == 0:
			return True, waited
		await asyncio.sleep(_LEASE_POLL_INTERVAL)
		waited += _LEASE_POLL_INTERVAL
	return lease.in_flight() == 0, waited


def wait_pool_idle(timeout: float, pool_obj=None) -> bool:
	"""同步有界等待池内任务真正结束（`TrackedPool.in_flight()` 是唯一判据）。

	供 CleanupCoordinator 的 finalize 使用：它是普通线程，直接阻塞等待即可，不占事件循环。
	`shutdown(wait=False)` 的返回**不是**排空证据，因此这里不看任何 shutdown 返回值。
	"""
	target = pool.upstream_pool() if pool_obj is None else pool_obj
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if pool.pool_in_flight(target) == 0:
			return True
		time.sleep(_DRAIN_POLL_INTERVAL)
	return pool.pool_in_flight(target) == 0


async def _shutdown_pool_now(timeout: float, target) -> dict:
	"""池已无在途时关掉它（`shutdown(wait=True)` 在一次性线程里做，不阻塞事件循环）。"""
	done = threading.Event()
	result: dict = {}

	def _worker() -> None:
		try:
			pool.shutdown_upstream_pool(wait=True)
			result['drained'] = True
		except Exception as e:  # 关闭失败也要放行，不能卡住退出
			result['error'] = f'{type(e).__name__}: {e}'
		finally:
			done.set()

	threading.Thread(target=_worker, name='upstream-pool-shutdown', daemon=True).start()
	waited = 0.0
	while not done.is_set() and waited < max(timeout, 0.001):
		await asyncio.sleep(_DRAIN_POLL_INTERVAL)
		waited += _DRAIN_POLL_INTERVAL
	drained = done.is_set() and bool(result.get('drained'))
	report = {
		'drained': drained,
		'timed_out': not drained,
		'pending': 0 if drained else pool.pool_in_flight(target),
		'waited_seconds': round(waited, 3),
		'timeout': timeout,
	}
	if result.get('error'):
		report['error'] = result['error']
	return report


async def drain_pool_bounded(timeout: float) -> dict:
	"""有界等待上游线程池里的在途请求结束，**只在确认结束后关池**（S05 修复）。

	顺序与约束（§R06.4/§R06.5）：

	1. **先等**池内任务真正结束（`TrackedPool.in_flight()` 是唯一判据，不是任何协程状态，
	   也不是 `shutdown(wait=False)` 的返回）；
	2. 在途未结束时**绝不**关池、**绝不**关 Session：恢复 PUT 还要用这个池，在途请求还在用
	   那些 Session（旧实现超时后 `shutdown(wait=False)` + 无条件 `close_all_sessions()` 就是
	   S05 记录的缺陷）；
	3. 等到归零 → `shutdown(wait=True)`（一次性线程里做，不能在事件循环线程里同步调用，
	   也不能在本池工作线程里调用 —— 那会等自己）；
	4. 等满上界仍有在途 → 池保持 draining（`_pool` 引用不动，新生命周期拿到的还是这个池，
	   不会另开一个争用出口），报告 `pending=True`，责任交进程级 CleanupCoordinator。
	"""
	target = pool.upstream_pool()
	waited = 0.0
	while pool.pool_in_flight(target) > 0:
		if waited >= timeout:
			_mark_draining(target)
			print(
				f'[SHUTDOWN] 上游线程请求等待超过 {timeout:.0f}s：保持 draining，'
				'在途 Session 不关闭，交进程级收尾协调者处理'
			)
			return {
				'drained': False,
				'timed_out': True,
				'pending': pool.pool_in_flight(target),
				'waited_seconds': round(waited, 3),
				'timeout': timeout,
			}
		await asyncio.sleep(_DRAIN_POLL_INTERVAL)
		waited += _DRAIN_POLL_INTERVAL

	report = await _shutdown_pool_now(timeout - waited, target)
	report['waited_seconds'] = round(waited + report['waited_seconds'], 3)
	if report['drained']:
		_unmark_draining(target)
	return report


def _sync_finalize_sessions_and_pool(timeout: float, lease: 'ResourceLease | None' = None) -> dict:
	"""Reserve the last-owner transition atomically; close outside the lock."""
	global _reclaiming
	with _lease_lock:
		if lease is not None and lease.released:
			return {'reclaimed': False, 'pending': 0}
		others = [other for other in _leases.values() if other is not lease and not _is_idle_process_default(other)]
		if others:
			if lease is not None:
				_unregister_lease(lease)
			return {'reclaimed': False, 'pending': 0, 'other_leases': True}
		if _reclaiming or _recovering or any(not f.done() for f in _cleanup_futures):
			return {'reclaimed': False, 'pending': 1}
		if _rotation_owner is not None:
			return {'reclaimed': False, 'pending': 1}
		target = pool.upstream_pool()
		if pool.pool_in_flight(target) or process_in_flight():
			return {'reclaimed': False, 'pending': 1}
		_reclaiming = True
	try:
		sessions = http.close_all_sessions()
		pool.shutdown_upstream_pool(wait=True)
		pool.shutdown_independent_pool(wait=False)
		with _lease_lock:
			_unmark_draining(target)
			if lease is not None:
				_unregister_lease(lease)
			if _default_lease is not None and _is_idle_process_default(_default_lease):
				_unregister_lease(_default_lease)
		return {'pool_drained': True, 'sessions': sessions, 'reclaimed': True, 'pending': 0}
	finally:
		with _lease_lock:
			_reclaiming = False


async def global_reclaim(timeout: float) -> dict:
	target = pool.upstream_pool()
	deadline = time.monotonic() + timeout
	while pool.pool_in_flight(target):
		if time.monotonic() >= deadline:
			break
		await asyncio.sleep(_DRAIN_POLL_INTERVAL)
	result = _sync_finalize_sessions_and_pool(timeout)
	pending = bool(result.get('pending'))
	if pending:
		_mark_draining(target)
	return {
		'pool': {'drained': not pending, 'timed_out': pending, 'pending': pool.pool_in_flight(target),
		         'waited_seconds': round(timeout - max(0, deadline - time.monotonic()), 3), 'timeout': timeout},
		'sessions': result.get('sessions', {'closed': 0, 'skipped_reason': 'raw-in-flight' if pending else 'other-leases'}),
		'sync_io': {'shutdown': result.get('reclaimed', False)},
		'pending': pending, 'recovery_required': False,
	}


def handoff_timeout(
	*, lease: 'ResourceLease | None', app_id: str, lifecycle_id: str, reason: str,
	ledger=None, restore_plans=(), persist=None, validate=None, persist_prefix='', flush=None,
	timeout: float,
) -> dict:
	"""超时移交：把「等 raw 结束 → 恢复 → flush → 关闲置 Session/池」交给进程级协调者。

	返回可核对的移交报告（Job id、强引用的 raw Future 数、pending 计数）。
	"""
	from backend.infra import cleanup  # 惰性：cleanup 只依赖 http/pool，无环

	raw_futures = []
	if lease is not None:
		raw_futures = [op.future for op in lease.operations.values()] + list(lease.cleanups)
	with _lease_lock:
		raw_futures += list(_cleanup_futures)
	if lease is None or is_final_lease(lease):
		target = pool.upstream_pool()
		raw_futures += list(getattr(target, 'pending_futures', lambda: ())())
		if any(not future.done() for future in raw_futures):
			_mark_draining(target)
	plans = [p for p in restore_plans if p is not None and not getattr(p, 'managed', False)]
	plans += [op.restore_plan for op in (lease.operations.values() if lease is not None else [])
	          if isinstance(getattr(op, 'restore_plan', None), cleanup.RestorePlan)
	          and not op.restore_plan.managed]
	plans = list({id(plan): plan for plan in plans}.values())

	def _finalize(_job):
		return _sync_finalize_sessions_and_pool(timeout, lease)

	job = cleanup.CleanupJob(
		app_id=app_id, lifecycle_id=lifecycle_id, reason=reason, lease=lease,
		raw_futures=raw_futures, ledger=ledger, persist=persist, validate=validate,
		persist_prefix=persist_prefix, restore_plans=plans, finalize=_finalize, timeout=timeout, flush=flush,
		submit_cleanup=(lambda op_id, fn: submit_cleanup(lease, op_id, fn)) if lease is not None else None,
	)
	cleanup.coordinator().submit(job)
	if lease is not None:
		lease.handoff_context['release_job'] = job
	return {'job_id': job.job_id, 'raw_futures': len(raw_futures), 'restore_plans': len(plans)}


async def release(
	lease: ResourceLease | None, timeout: float | None = None, *,
	ledger=None, restore_plans=(), persist=None, validate=None, persist_prefix='', flush=None,
) -> dict:
	"""Bound caller waiting; retain outstanding cleanup in the process owner."""
	bound = POOL_DRAIN_TIMEOUT if timeout is None else timeout
	lease.begin_stop()
	context = lease.handoff_context
	old_job = context.get('release_job')
	if old_job is not None:
		try:
			await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(old_job.completion)), timeout=bound)
		except TimeoutError:
			pass
		final = next((s for s in old_job.steps if s['step'] == 'finalized'), {})
		return {'lease_id': lease.lease_id, 'pending': not old_job.completion.done(),
		        'drained': lease.in_flight() == 0, 'global_reclaimed': bool(final.get('reclaimed')),
		        'handoff': {'job_id': old_job.job_id}}
	deadline = time.monotonic() + bound
	try:
		while lease.in_flight() or any(not f.done() for f in lease.cleanups):
			if time.monotonic() >= deadline:
				break
			await asyncio.sleep(_LEASE_POLL_INTERVAL)
	except asyncio.CancelledError:
		handoff_timeout(
			lease=lease, app_id=lease.app_id, lifecycle_id=lease.lifecycle_id, reason='lease-release-cancelled',
			ledger=ledger if ledger is not None else context.get('ledger'),
			restore_plans=restore_plans or context.get('restore_plans', ()),
			persist=persist if persist is not None else context.get('persist'),
			validate=validate if validate is not None else context.get('validate'),
			persist_prefix=persist_prefix or context.get('persist_prefix', ''),
			flush=flush if flush is not None else context.get('flush'), timeout=bound,
		)
		raise
	drained = lease.in_flight() == 0 and all(f.done() for f in lease.cleanups)
	plans = restore_plans or context.get('restore_plans', ())
	report = {
		'lease_id': lease.lease_id, 'app_id': lease.app_id, 'lifecycle_id': lease.lifecycle_id,
		'drained': drained, 'timed_out': not drained, 'timeout': bound,
		'waited_seconds': round(bound - max(0, deadline - time.monotonic()), 3),
		'in_flight': lease.in_flight(), 'pending': not drained, 'recovery_required': False,
		'persistence_failed': [], 'final_lease': is_final_lease(lease), 'global_reclaimed': False,
	}
	if drained and not any(p.active() for p in plans):
		result = _sync_finalize_sessions_and_pool(bound, lease)
		if not result.get('pending'):
			report.update(global_reclaimed=result.get('reclaimed', False), sessions=result.get('sessions', {}))
			report['pool'] = {'drained': True, 'timed_out': False, 'pending': 0,
			                  'waited_seconds': report['waited_seconds'], 'timeout': bound}
			report['sync_io'] = {'shutdown': result.get('reclaimed', False)}
			return report
	report['pending'] = True
	report['error'] = 'raw work or cleanup remains owned by the process coordinator'
	report['handoff'] = handoff_timeout(
		lease=lease, app_id=lease.app_id, lifecycle_id=lease.lifecycle_id, reason='lease-release',
		ledger=ledger if ledger is not None else context.get('ledger'), restore_plans=plans,
		persist=persist if persist is not None else context.get('persist'),
		validate=validate if validate is not None else context.get('validate'),
		persist_prefix=persist_prefix or context.get('persist_prefix', ''),
		flush=flush if flush is not None else context.get('flush'), timeout=bound,
	)
	return report
