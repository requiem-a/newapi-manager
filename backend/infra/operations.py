"""请求内资源操作的登记（R05.3）。

计划 §R05.3 要求：

> fast HTTP 保持请求内执行，不伪装 slow 后台任务。在 OperationRegistry 记录资源操作、
> 取消责任、raw Futures；不随意 cancel 整个 ASGI server task。普通 HTTP 生命周期仍由
> 服务器管理，业务登记用于关闭时停止提交和收尾。

本模块因此只做三件事，**不接管普通 HTTP 生命周期**：

1. **登记**：一个请求内的同步资源操作（经共享资源租约提交到上游线程池）登记成
   `ResourceOperation`，带上「谁负责取消」与「提交时的 raw Future」；
2. **停止提交**：`begin_stop()` 之后拒绝新登记（关闭时先停提交，再收尾）；
3. **收尾可见**：关闭时能列出仍未真正结束的 raw Future，供 R06 的排空/移交判断使用。

「取消责任」是显式字段，不是猜测：

- `owner='request'`：该操作在**请求内**执行（fast 路径）。取消责任在调用方（HTTP 请求
  协程）；登记只为「关闭时知道还有谁在跑」。
- `owner='task'`：该操作由受管后台任务派生。取消责任在创建它的任务/服务。
- `owner='lease'`：操作由租约持有者提交（provider/服务直接借用共享资源）。

**不 cancel 整个 ASGI server task**：登记只记录，不代任何一方取消。普通 HTTP 请求的
生命周期仍由服务器（uvicorn）管理，本模块不 cancel 它们。
"""

import itertools
import threading

_OPERATION_SLOTS = ('operation_id', 'owner', 'label', 'raw_future', 'lease', 'app_id', 'lifecycle_id')


class RequestOperation:
	"""一次请求内/任务内资源操作的登记记录（持有 raw Future 的强引用）。"""

	__slots__ = _OPERATION_SLOTS

	def __init__(self, operation_id, owner, label, raw_future, lease=None, app_id='', lifecycle_id=''):
		self.operation_id = operation_id
		self.owner = owner
		self.label = label
		self.raw_future = raw_future
		self.lease = lease
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id

	@property
	def done(self) -> bool:
		"""raw Future 是否**真正**结束（协程状态不参与判断）。"""
		if self.raw_future is None:
			return True
		return bool(self.raw_future.done())


class OperationRegistry:
	"""一个 app（一轮生命周期）的请求内操作登记。

	与 `TaskRegistry` 的分工：`TaskRegistry` 管**受管协程**（后台调度器及其派生的签到/
	快照任务），`OperationRegistry` 管**同步资源操作**（线程池里真正在跑的 raw Future）。
	关闭时两者都要看：协程取消不等于线程请求结束（PY-07 的既有结论）。
	"""

	def __init__(self, app_id: str = 'app', lifecycle_id: str = 'lc'):
		self.app_id = app_id
		self.lifecycle_id = lifecycle_id
		self.accepting = True
		self.operations: dict[str, RequestOperation] = {}
		self._counter = itertools.count(1)
		self._lock = threading.RLock()

	# ── 登记 / 注销 ─────────────────────────────────────────────────────────

	def next_id(self, label: str) -> str:
		"""生成一个带 label 的 operation_id（同 label 多次提交不会互相覆盖）。"""
		return f'{label}#{next(self._counter)}'

	def record(self, label: str, raw_future, *, owner: str = 'request', operation_id: str | None = None,
	           lease=None, operation=None) -> RequestOperation:
		"""登记一次资源操作；返回登记记录（`begin_stop()` 之后拒绝新登记）。

		`operation` 给定时（共享资源租约的 `ResourceOperation`）沿用它的 id 与 raw Future，
		这样「租约在途」与「请求内操作」看到的是同一个 raw Future。
		"""
		if not self.accepting:
			raise OperationRegistryClosed(f'操作登记已停止接受新提交：{self.app_id}/{self.lifecycle_id}')
		if operation is not None:
			operation_id = operation_id or operation.operation_id
			raw_future = operation.future
		op_id = operation_id or self.next_id(label)
		entry = RequestOperation(op_id, owner, label, raw_future, lease=lease,
		                         app_id=self.app_id, lifecycle_id=self.lifecycle_id)
		with self._lock:
			if not self.accepting:
				raise OperationRegistryClosed('operation registry is stopped')
			self.operations[op_id] = entry
		if raw_future is not None and hasattr(raw_future, 'add_done_callback'):
			raw_future.add_done_callback(lambda _f: self.discard(op_id))
		return entry

	def discard(self, operation_id: str) -> None:
		"""注销一条登记（raw Future 真正完成后调用；也用于显式清理）。"""
		with self._lock:
			self.operations.pop(operation_id, None)

	# ── 查询 / 停止提交 ─────────────────────────────────────────────────────

	def in_flight(self) -> int:
		"""仍未真正结束的 raw Future 数。"""
		return sum(1 for op in self.snapshot() if not op.done)

	def snapshot(self) -> list[RequestOperation]:
		"""当前登记的快照（诊断/收尾用；不返回内部字典）。"""
		with self._lock:
			return list(self.operations.values())

	def begin_stop(self) -> dict:
		"""停止接受新登记（关闭时的第一步：先停提交，再收尾）。"""
		with self._lock:
			self.accepting = False
		return {'accepting': False, 'in_flight': self.in_flight(), 'registered': len(self.operations)}


class OperationRegistryClosed(RuntimeError):
	"""登记已停止接受新提交。"""
