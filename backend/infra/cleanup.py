"""超时收尾：进程级 CleanupCoordinator、RestorePlan 与出口恢复门禁（计划 §R06.5）。

## 为什么需要它

正常关闭（§R06.4）由 app 的 lifespan 编排：停业务 → 收束受管协程 → 等 raw Future 真正结束
→ 恢复 original → 释放租约。但有一类情况**不能在退出协程里完成**：有界等待超时后，底层
线程请求仍在跑，而调用方（原 app 的事件循环）已经退出。此时若直接关 Session / 关池，
就是 S05 记录的缺陷（`thread_future_running=true` 与 `closed_while_running=[true]` 同时
存在）；若不关，资源就永远留着。

本模块提供**惰性普通线程 + Queue** 的收尾协调者，只做延后收尾：

- 不新增业务调度、不建第二个业务池（恢复经**原池**的 cleanup-only submit 发出）；
- 非 daemon 线程，全部 Job 结束后退出；不依赖原 app loop 存活，也不放进正在关闭的
  TaskRegistry；
- Job 持有强引用：raw Futures、completion ledger、最小持久化能力、lease、RestorePlan；
- `RestorePlan` 只保存 controller/group/original/touched/同步控制器调用/owner token，
  **不保存入口模块或 asyncio Task/Lock**；底层 `_mihomo_call` 本就是同步函数，不需要新 loop。

## 责任逐条对照（计划 §R06.5 的九条）

| # | 责任 | 落点 |
| --- | --- | --- |
| 1 | 所有者接收 raw Futures / ledger / 持久化能力 / lease / RestorePlan 并保持强引用；原 app 停新工作、不关在用 Session、不切出口 | `CleanupJob.__init__`（强引用）+ `handoff_lease`（不 close 任何东西） |
| 2 | 所有权用 `threading.Lock` 保护的 token/状态，不依附已退出 loop 的 asyncio.Lock；取消等待者不释放持有者 | `CleanupJob.owner_token` + `_jobs_lock`；lease 的 `threading.Lock` 登记 |
| 3 | 等业务 raw Futures 结束后，经 cleanup-only submit 在原池发恢复并等 raw 结果；最终 flush/释放与 pool.shutdown 在池外 | `CleanupJob.run()` 的步骤 1—5；`shutdown(wait=True)` 在 coordinator 线程里调用 |
| 4 | 延后提交观测用同步、实例明确、受锁保护的接口；配置/身份重查同样可用；不持整个 app、不依赖已关 loop | `persist` / `validate` 回调（由组合层在登记时按**实例**捕获） |
| 5 | DrainReport 区分 completed/pending/recovery_required/persistence_failed，列 operation ID、计数、时间与非秘密诊断 | `CleanupJob.report()` / `drain_report()` |
| 6 | 最后 lease 超时后旧 generation 保持 draining；新生命周期不能复用旧池或另开池争用出口 | `lease._draining_leases` + `acquire()` 拒绝 |
| 7 | 正常 bool 恢复成功按原语义完成，不无条件加 GET；失败/不确定/超时保留 recovery_required 与 original，门禁覆盖依赖未知出口的业务提交；`ensure_recovered` 在业务 acquire 之前执行 | `RestorePlan.run_sync`（只 PUT）+ `EgressGate.mark/ensure_recovered` |
| 8 | 恢复请求自己超时但 raw Future 仍在途时先等它结束，不能立即发第二个恢复请求；Session 也等恢复使用结束后才关 | `CleanupJob._run_restore`（等 raw 结果，不重发）+ finalize 在恢复之后 |
| 9 | 所有 HTTP/控制器/SMTP 设置有效请求超时 | 控制器 `_mihomo_call(timeout=8)`、`http.get_session(timeout=30)`、`smtplib(timeout=30)`（既有，本模块只引用） |

## 与 draining / recovery_required 的区别

- **draining（仍有 raw work）**：Job 继续持有，等真实工作结束再收尾；
- **recovery_required（已无在途但恢复失败）**：Job 把最小 `RecoveryRecord` 交给进程级
  `EgressGate`、留下失败报告后结束 —— 空队列的 coordinator 因此可以退出，不会为了等下一次
  用户操作永不退出。退出**不清掉**恢复失败记录；门禁一直保留到 `ensure_recovered` 成功。
"""

import asyncio
import contextlib
import itertools
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field
from urllib.parse import quote

from backend.infra import http, pool

# 等业务 raw Future 结束的轮询间隔（秒）；协调者是独立线程，轮询不占事件循环。
_POLL_INTERVAL = 0.02

# 默认的 cleanup-only 恢复传输上界（秒）：控制器单次调用 8s，留出提交与排队余量。
CLEANUP_TIMEOUT = 35.0


@dataclass
class RestorePlan:
	"""不可丢失的同步恢复责任（§R06.5：只存 controller/group/original/同步调用/token）。

	`controller_call(method, url, secret, body)` 是**同步**控制器调用（既有 `_mihomo_call`），
	在登记时按注入依赖取一次函数对象 —— 不保存入口模块，也不新建 asyncio loop。
	`run_sync()` 只发一次恢复 PUT（原语义：成功恢复才 bump 出口代数），不登录、不重试、
	不发任何新业务请求。
	"""

	operation_id: str = ''
	app_id: str = ''
	lifecycle_id: str = ''
	controller: str = ''
	secret: str = ''
	group: str = ''
	original: str | None = None
	touched: bool = False
	controller_call: object = None
	managed: bool = False

	def active(self) -> bool:
		"""是否仍有恢复责任（从未真正切换过就没有责任，不凭空恢复）。"""
		return bool(self.touched and self.original and self.controller)

	def describe(self) -> dict:
		"""非秘密诊断（不包含 secret 与任何凭据）。"""
		return {
			'operation_id': self.operation_id,
			'app_id': self.app_id,
			'lifecycle_id': self.lifecycle_id,
			'group': self.group,
			'original': self.original,
			'touched': bool(self.touched),
		}

	def run_sync(self) -> bool:
		"""同步恢复 original；返回是否真的恢复成功。"""
		if not self.active() or self.controller_call is None:
			return False
		url = f'{self.controller}/proxies/{quote(self.group)}'
		try:
			resp = self.controller_call('PUT', url, self.secret, {'name': self.original})
		except Exception:
			return False
		if resp is None or getattr(resp, 'status_code', 500) >= 300:
			return False
		http.bump_exit_generation()  # 恢复原节点后同样要重新建连（原语义）
		return True


@dataclass
class RecoveryRecord:
	"""最小恢复记录（交给进程 manager；不含 app 对象、loop、秘密）。"""

	app_id: str = ''
	lifecycle_id: str = ''
	operation_id: str = ''
	controller: str = ''
	secret: str = ''
	group: str = ''
	original: str | None = None
	error: str = ''
	at: float = 0.0
	plan: RestorePlan | None = None

	def describe(self) -> dict:
		return {
			'app_id': self.app_id,
			'lifecycle_id': self.lifecycle_id,
			'operation_id': self.operation_id,
			'group': self.group,
			'original': self.original,
			'error': self.error,
			'at': self.at,
		}


class EgressGate:
	"""进程级出口恢复门禁（§R06.5.7）。

	恢复失败/不确定/超时后，出口状态未知：所有依赖该出口的业务提交都被门禁拒绝，
	直到 `ensure_recovered()` 确认已经是 original（先 GET；不是则最多一次恢复 PUT + 核对）。
	`acquire()` 在发业务 lease 之前调用它，因此不会「先发租约再恢复」。
	"""

	def __init__(self):
		self._lock = threading.Lock()
		self._recovery_lock = threading.Lock()
		self._records: list[RecoveryRecord] = []
		self._recoveries = 0

	def mark(self, record: RecoveryRecord) -> None:
		with self._lock:
			if not any(r.operation_id == record.operation_id and r.app_id == record.app_id
			           and r.lifecycle_id == record.lifecycle_id for r in self._records):
				self._records.append(record)

	def current(self) -> RecoveryRecord | None:
		with self._lock:
			return self._records[0] if self._records else None

	def clear(self) -> None:
		with self._lock:
			self._records.clear()

	def check_available(self) -> bool:
		return self.current() is None

	def _recovered(self, record, reason) -> dict:
		with self._lock:
			if self._records and self._records[0] is record:
				self._records.pop(0)
			return {'recovered': not self._records, 'reason': reason, 'node': record.original}

	def attempts(self) -> int:
		with self._lock:
			return self._recoveries

	def ensure_recovered(self) -> dict:
		with self._recovery_lock:
			return self._ensure_recovered()

	def _ensure_recovered(self) -> dict:
		"""同步执行一次恢复确认；返回可核对报告（不抛异常，调用方按 `recovered` 判定）。

		规则（§R06.5.7）：先 GET 看当前节点，已是 original 直接解除；否则**最多一次**
		恢复 PUT 并核对；失败保留门禁与 original。使用 cleanup-only 能力，不要求业务 lease。
		"""
		record = self.current()
		if record is None:
			return {'recovered': True, 'reason': 'no-recovery-required'}
		with self._lock:
			self._recoveries += 1
		call = record.plan.controller_call if record.plan is not None else None
		if call is None or not record.group:
			return {'recovered': False, 'reason': 'no-controller-call', 'record': record.describe()}
		base = record.controller
		try:
			current = call('GET', f'{base}/proxies/{quote(record.group)}', record.secret, None)
			now = None
			if current is not None and getattr(current, 'status_code', 500) < 300:
				try:
					now = (current.json() or {}).get('now')
				except Exception:
					now = None
			if now is not None and now == record.original:
				return self._recovered(record, 'already-original')
			if record.original is None:
				return {'recovered': False, 'reason': 'no-original', 'record': record.describe()}
			put = call('PUT', f'{base}/proxies/{quote(record.group)}', record.secret, {'name': record.original})
			ok = put is not None and getattr(put, 'status_code', 500) < 300
			if ok:
				check = call('GET', f'{base}/proxies/{quote(record.group)}', record.secret, None)
				if check is not None and getattr(check, 'status_code', 500) < 300 and (check.json() or {}).get('now') == record.original:
					http.bump_exit_generation()
					return self._recovered(record, 'restored')
			return {'recovered': False, 'reason': 'restore-failed', 'record': record.describe()}
		except Exception as e:
			return {'recovered': False, 'reason': f'{type(e).__name__}: {e}', 'record': record.describe()}


_gate = EgressGate()


def egress_gate() -> EgressGate:
	"""进程级出口恢复门禁（唯一实例）。"""
	return _gate


# ── CleanupJob：一次不可丢失的延后收尾 ──────────────────────────────────────


_job_ids = itertools.count(1)


class CleanupJob:
	"""一次延后收尾 Job（强引用它负责的全部东西，直到真正结束）。

	执行顺序（§R06.4/§R06.5）：

	1. 等业务 raw Futures **真正**结束（不是协程状态）；
	2. 经 cleanup-only submit 在原池执行恢复，并等恢复的 raw 结果（不重发、不并发第二发）；
	3. 延后提交已确认观测（同步、实例明确、受锁保护的 `persist` 回调）；
	4. 释放/回收资源（`finalize` 回调：非最后租约只注销；最后租约才关闲置 Session、关池）；
	5. 恢复失败/不确定 → 留 `RecoveryRecord` 给门禁后结束 Job（空队列 coordinator 退出）。
	"""

	__slots__ = (
		'job_id', 'app_id', 'lifecycle_id', 'reason', 'owner_token', 'lease', 'raw_futures',
		'ledger', 'persist', 'validate', 'persist_prefix', 'restore_plans', 'finalize',
		'submit_cleanup', 'timeout', 'started_at', 'finished_at', 'steps', 'errors', 'recovery',
		'flush', 'finalization_pending', 'completion', '_restore_index', '_restore_raw',
	)

	def __init__(self, *, app_id, lifecycle_id, reason, lease, raw_futures=(), ledger=None,
	             persist=None, validate=None, persist_prefix='', restore_plans=(), finalize=None,
	             submit_cleanup=None, timeout=CLEANUP_TIMEOUT, flush=None):
		self.job_id = f'job#{next(_job_ids)}'
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id
		self.reason = reason
		# owner token：threading.Lock 保护的显式所有权（不依附任何事件循环）
		self.owner_token = f'{app_id}/{lifecycle_id}/{reason}'
		self.lease = lease
		# 强引用：raw Futures（原始 concurrent Future）
		self.raw_futures = tuple(f for f in raw_futures if f is not None)
		self.ledger = ledger
		self.persist = persist
		self.flush = flush
		self.finalization_pending = False
		self._restore_index = 0
		self._restore_raw = None
		from concurrent.futures import Future
		self.completion = Future()
		self.validate = validate
		# 只提交移交时那一轮的登记（带 run token 前缀），不顺手提交别的轮次
		self.persist_prefix = persist_prefix
		self.restore_plans = tuple(p for p in restore_plans if p is not None)
		self.finalize = finalize
		self.submit_cleanup = submit_cleanup
		self.timeout = timeout
		self.started_at = time.time()
		self.finished_at = None
		self.steps: list[dict] = []
		self.errors: list[str] = []
		self.recovery: RecoveryRecord | None = None

	def _step(self, name: str, **extra) -> None:
		self.steps.append({'step': name, 'at': round(time.time(), 3), **extra})

	# ── 执行 ────────────────────────────────────────────────────────────────

	def run(self) -> bool:
		if not self._wait_raw_futures():
			return False
		if not self._run_restores():
			return False
		try:
			self._persist_deferred()
		except Exception as e:  # 收尾步骤异常不能跳过其余责任
			self.errors.append(f'{type(e).__name__}: {e}')
			self._step('error', detail=f'{type(e).__name__}: {e}')
			traceback.print_exc()
		finally:
			try:
				self._finalize()
			except Exception as e:
				self.errors.append(f'finalize: {type(e).__name__}: {e}')
				self._step('finalize-error', detail=f'{type(e).__name__}: {e}')
				traceback.print_exc()
			finally:
				self.finished_at = time.time()
				self._step('finished')
				self.completion.set_result(self.report())
		return True

	def _wait_raw_futures(self) -> bool:
		# Yield to other jobs; a release job may be waiting for a later rotation job.
		return all(f.done() for f in self.raw_futures)

	def _run_restores(self) -> bool:
		while self._restore_index < len(self.restore_plans):
			plan = self.restore_plans[self._restore_index]
			if self._restore_raw is None:
				if not plan.active():
					self._restore_index += 1
					continue
				if self.submit_cleanup is None:
					self._mark_recovery(plan, 'no-cleanup-channel')
					self._restore_index += 1
					continue
				try:
					self._restore_raw = self.submit_cleanup(f'{plan.operation_id}:cleanup-restore', plan.run_sync)
					self.raw_futures += (self._restore_raw,)
				except Exception as e:
					self._mark_recovery(plan, f'submit-failed: {type(e).__name__}: {e}')
					self._restore_index += 1
					continue
			if not self._restore_raw.done():
				return False
			try:
				ok = bool(self._restore_raw.result())
			except Exception:
				ok = False
			if ok:
				plan.touched = False
				self._step('restored', operation_id=plan.operation_id)
			else:
				self._mark_recovery(plan, 'restore-failed')
			self._restore_raw = None
			self._restore_index += 1
		return True

	def _mark_recovery(self, plan: RestorePlan, error: str) -> None:
		"""恢复失败/不确定：留下最小 RecoveryRecord（门禁保留到 ensure_recovered 成功）。"""
		self.recovery = RecoveryRecord(
			app_id=plan.app_id, lifecycle_id=plan.lifecycle_id, operation_id=plan.operation_id,
			controller=plan.controller, secret=plan.secret, group=plan.group,
			original=plan.original, error=error, at=time.time(), plan=plan,
		)
		_gate.mark(self.recovery)
		self.errors.append(f'recovery_required: {plan.operation_id}: {error}')

	def _persist_deferred(self) -> None:
		"""延后提交已确认观测（同步、实例明确、受锁保护；身份/日期按 `validate` 重查）。

		只提交移交时**尚未被认领**的登记项：正常协程在单项成功点已经提交过的条目
		已经不在 `pending()` 里，因此不会重复记账（§R06.1 的认领标记）。
		"""
		if self.ledger is None or self.persist is None:
			self._step('persist-skip', reason='no-ledger-or-persist')
			self._flush()
			return
		committed = 0
		failed: list[str] = []
		for claim_id, observation in self.ledger.pending(self.persist_prefix):
			if self.validate is not None:
				try:
					if not self.validate(observation):
						self._step('persist-drop', claim=observation.name, reason='identity-or-date-changed')
						continue
				except Exception as e:
					failed.append(f'validate: {type(e).__name__}: {e}')
					continue
			try:
				if self.ledger.commit(claim_id, self.persist):
					committed += 1
			except Exception as e:
				failed.append(f'persist: {type(e).__name__}: {e}')
		self._step('persist', committed=committed, failed=len(failed))
		if failed:
			self.errors.extend(failed)
		self._flush()

	def _flush(self) -> None:
		if self.flush is not None:
			try:
				self.flush()
				self._step('flush')
			except Exception as e:
				self.errors.append(f'persist-flush: {type(e).__name__}: {e}')

	def _finalize(self) -> None:
		if self.finalize is None:
			self._step('finalize-skip')
			return
		report = self.finalize(self)
		self.finalization_pending = bool((report or {}).get('pending'))
		self._step('finalized', **{k: v for k, v in (report or {}).items() if k in {'reclaimed', 'pending'}})

	# ── 报告 ────────────────────────────────────────────────────────────────

	def report(self) -> dict:
		pending = any(not f.done() for f in self.raw_futures) or self.finalization_pending
		persistence_failed = [e for e in self.errors if e.startswith(('persist', 'validate'))]
		return {
			'job_id': self.job_id,
			'app_id': self.app_id,
			'lifecycle_id': self.lifecycle_id,
			'reason': self.reason,
			'owner_token': self.owner_token,
			'completed': self.finished_at is not None and not pending and not self.errors,
			'pending': pending,
			'recovery_required': self.recovery is not None,
			'persistence_failed': persistence_failed,
			'operation_ids': [p.operation_id for p in self.restore_plans],
			'raw_futures': len(self.raw_futures),
			'raw_in_flight': sum(1 for f in self.raw_futures if not f.done()),
			'started_at': round(self.started_at, 3),
			'finished_at': None if self.finished_at is None else round(self.finished_at, 3),
			'steps': list(self.steps),
			'errors': list(self.errors),
			'recovery': None if self.recovery is None else self.recovery.describe(),
		}


# ── 协调者：惰性非 daemon 线程 + Queue ─────────────────────────────────────


class CleanupCoordinator:
	"""进程级延后收尾协调者（惰性启动、全部 Job 结束后退出）。"""

	def __init__(self):
		self._queue: queue.Queue = queue.Queue()
		self._lock = threading.Lock()
		self._jobs: set[CleanupJob] = set()
		self._failed: list[CleanupJob] = []
		self._thread: threading.Thread | None = None
		self._stopped = threading.Event()

	def _ensure_thread(self) -> None:
		with self._lock:
			if self._thread is not None and self._thread.is_alive():
				return
			# 非 daemon：进程退出前必须让收尾真正跑完（不能靠 daemon 被解释器砍掉）
			self._thread = threading.Thread(target=self._loop, name='cleanup-coordinator', daemon=False)
			self._stopped.clear()
			self._thread.start()

	def submit(self, job: CleanupJob) -> CleanupJob:
		with self._lock:
			self._jobs.add(job)
		self._queue.put(job)
		self._ensure_thread()
		return job

	def _loop(self) -> None:
		while True:
			try:
				job = self._queue.get(timeout=0.1)
			except queue.Empty:
				with self._lock:
					if not self._jobs:
						self._thread = None
						self._stopped.set()
						return
				continue
			finished = job.run()
			self._queue.task_done()
			if not finished:
				self._queue.put(job)
				time.sleep(_POLL_INTERVAL)
				continue
			with self._lock:
				self._jobs.discard(job)
				if not job.report()['completed']:
					self._failed.append(job)
				if not self._jobs:
					self._thread = None
					self._stopped.set()
					return

	def jobs(self) -> list[CleanupJob]:
		with self._lock:
			return list(self._jobs)

	def failed_jobs(self) -> list[CleanupJob]:
		with self._lock:
			return list(self._failed)

	def idle(self) -> bool:
		with self._lock:
			return not self._jobs

	def wait_idle(self, timeout: float) -> bool:
		"""有界等待全部 Job 结束（测试/诊断用；生产不依赖它）。"""
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			if self.idle():
				return True
			time.sleep(_POLL_INTERVAL)
		return self.idle()


_coordinator = CleanupCoordinator()


def coordinator() -> CleanupCoordinator:
	"""进程级收尾协调者（唯一实例）。"""
	return _coordinator


def drain_report(*, completed=(), pending=(), recovery_required=(), persistence_failed=(), extra=None) -> dict:
	"""统一 DrainReport 形状：completed / pending / recovery_required / persistence_failed。

	秘密不进报告（只列 operation ID、计数、时间与非秘密诊断）。
	"""
	report = {
		'completed': list(completed),
		'pending': list(pending),
		'recovery_required': list(recovery_required),
		'persistence_failed': list(persistence_failed),
		'counts': {
			'completed': len(completed),
			'pending': len(pending),
			'recovery_required': len(recovery_required),
			'persistence_failed': len(persistence_failed),
		},
	}
	if extra:
		report.update(extra)
	return report


def raw_pool_in_flight() -> int:
	"""共享上游池里仍未真正结束的任务数（池不支持计数时返回 0）。"""
	return pool.pool_in_flight()


async def await_protected(coro):
	"""等待一个收尾协程，**重复取消不撤销唯一收尾责任**（§R06.2.5）。

	`asyncio.shield` 保护的是内层 future：外层等待者被取消时内层继续跑。这里额外持有
	强引用（任务登记在 `_protected_tasks`）并消费异常，因此「取消一次」不会丢掉恢复/落盘，
	「取消两次」也只是不再等待它，责任仍在跑（可被诊断）。
	"""
	task = asyncio.ensure_future(coro)
	_protected_tasks.add(task)
	task.add_done_callback(_on_protected_done)
	try:
		return await asyncio.shield(task)
	except asyncio.CancelledError:
		# 等待者被取消（或再次被取消）：内层任务继续执行，不在这里撤销它。
		raise


def _on_protected_done(task) -> None:
	_protected_tasks.discard(task)
	if task.cancelled():
		return
	with contextlib.suppress(Exception):
		task.exception()


_protected_tasks: set = set()


def protected_pending() -> int:
	"""仍在执行的受保护收尾协程数（诊断/测试用）。"""
	return len(_protected_tasks)


@dataclass
class _PendingPlan:  # pragma: no cover - 诊断占位（保留 dataclass 导入语义）
	plan: RestorePlan | None = field(default=None)
