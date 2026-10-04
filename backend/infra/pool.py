"""上游请求专用线程池。

curl_cffi 是同步库，只能靠线程池并发。此前用的是 asyncio 默认线程池，容量固定为
min(32, cpu_count + 4)，本机 4 核 = 8 个 worker，成了真正的瓶颈：实测 162 个请求在
Semaphore=15 / 池=8 下 14.2s，池放到 20 后 7.5s —— 光加 Semaphore 无效。

池由本模块单独持有，所有 provider 共用；测试可替换成小池或替身。

## 关闭与可重新创建（PY-07）

- `shutdown_upstream_pool(wait=True)` 会**等待**已提交的任务跑完（含等待期间被取消的
  协程所对应的那次线程请求 —— 协程取消不会撤销线程里的同步请求），然后关闭池并把
  `_pool` 置回 `None`。
- 置空之后 `upstream_pool()` 会**重新创建一个可用池**：关停不是一次性的，重启一轮
  组装（PY-07 的「挂起→关闭→再启动」）拿到的是新池。因此所有调用方都必须**现读**
  `upstream_pool()`（或入口的活代理名），不能保存池的实例快照 —— 快照会指向已关闭的
  旧池，`run_in_executor` 随后报 `RuntimeError: cannot schedule new futures after
  shutdown`。
- 只能从**非本池工作线程**调用关闭：在池内的工作线程里 `shutdown(wait=True)` 会等
  自己结束，构成死锁。实现见 `backend.upstream.release_resources()`（另起一次性线程）。
"""

import threading
from concurrent.futures import ThreadPoolExecutor

from backend import config as cfg


class TrackedPool(ThreadPoolExecutor):
	"""带**在途计数**的线程池（R06.5：有界排空不能靠 `shutdown(wait=False)` 的返回）。

	`shutdown(wait=True)` 是唯一能可靠等到「所有已提交任务结束」的原语，但它同时把池
	关掉 —— 而 §R06.4/§R06.5 要求超时路径**先等业务 raw Futures 结束，再经同一个池
	提交恢复**，恢复必须发生在关池之前。因此这里显式维护「已提交未完成」计数：

	- `submit` 时 +1，Future 完成回调里 -1（排队中与运行中都算在途）；
	- `in_flight() == 0` 是「可以安全关池/关 Session」的可核对判据；
	- 计数在锁内维护，跨线程读安全。

	`shutdown(wait=False)` 的返回**不是**排空证据（§R06.4 末条）：本类不把任何返回值
	当排空，排空一律读 `in_flight()`。
	"""

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self._in_flight = 0
		self._futures = set()
		self._in_flight_lock = threading.Lock()

	def submit(self, fn, /, *args, **kwargs):
		with self._in_flight_lock:
			self._in_flight += 1
		try:
			future = super().submit(fn, *args, **kwargs)
		except BaseException:
			with self._in_flight_lock:
				self._in_flight -= 1
			raise
		with self._in_flight_lock:
			self._futures.add(future)
		future.add_done_callback(self._on_done)
		return future

	def _on_done(self, _future) -> None:
		with self._in_flight_lock:
			self._in_flight -= 1
			self._futures.discard(_future)

	def pending_futures(self):
		with self._in_flight_lock:
			return tuple(self._futures)

	def in_flight(self) -> int:
		"""已提交但**尚未真正完成**的任务数（排队中与运行中都算）。"""
		with self._in_flight_lock:
			return self._in_flight


def pool_in_flight(pool_obj=None) -> int:
	"""某个上游池的在途任务数；不支持计数的替身返回 0（视为无在途）。"""
	target = upstream_pool() if pool_obj is None else pool_obj
	counter = getattr(target, 'in_flight', None)
	if counter is None:
		return 0
	return int(counter())


_pool: ThreadPoolExecutor | None = None


# 测试可替换的构造器
def _make_pool() -> ThreadPoolExecutor:
	return TrackedPool(max_workers=cfg.UPSTREAM_POOL_SIZE, thread_name_prefix='upstream')


# ── 明确登记的独立同步设施（R04-c，§R06.3）───────────────────────────────────
# 上游线程池只服务「HTTP/WAF/探测/切换/恢复」；SMTP 与本地文件探测这类阻塞 IO
# **不占上游并发预算**，也不能落在 asyncio 默认 executor 上（默认 executor 不归本
# 模块管、关停时序与容量都不可核对）。这里给出一个**明确登记**的独立设施：
#   · 惰性创建（不在模块导入时建池），容量固定且小；
#   · `submit_independent` 返回**原始 Future**，可核对完成；池本身是 `TrackedPool`，
#     因此 `independent_in_flight()` 可直接核对在途；
#   · 关停由 `backend.upstream.release_resources()` 统一编排（先上游池、后本设施）。
# 语义与迁移前一致：已提交的同步发送**不会**因为协程取消而撤销（见 monitor 文档）。
_independent_pool: ThreadPoolExecutor | None = None

INDEPENDENT_POOL_SIZE = 2


def _make_independent_pool() -> ThreadPoolExecutor:
	# TrackedPool：与上游池同一份「已提交未完成」计数，供 app 退出时**有界等待**
	# 剩余发送（R14 §8.5：接管责任，而不是取消整个 server task 或直接弃置）。
	return TrackedPool(max_workers=INDEPENDENT_POOL_SIZE, thread_name_prefix='sync-io')


def independent_pool() -> ThreadPoolExecutor:
	"""取（必要时建）独立同步设施；只服务非上游 HTTP 的阻塞 IO（SMTP / 本地探测）。"""
	global _independent_pool
	if _independent_pool is None:
		_independent_pool = _make_independent_pool()
	return _independent_pool


def submit_independent(fn, *args):
	"""把一次阻塞调用提交到独立同步设施，返回**原始** concurrent Future。"""
	return independent_pool().submit(fn, *args)


def independent_in_flight(pool_obj=None) -> int:
	"""独立同步设施里「已提交但尚未真正完成」的任务数（排队中与运行中都算）。"""
	target = independent_pool() if pool_obj is None else pool_obj
	counter = getattr(target, 'in_flight', None)
	if counter is None:
		return 0
	return int(counter())


def drain_independent_pool(timeout: float) -> dict:
	"""有界等待独立同步设施里剩余的任务真正结束（**不关池、不取消**）。

	R14 §8.5：app 关闭要**接管**剩余 SMTP 发送责任 —— 等它们自己结束或明确超时，
	而不是取消整个 ASGI server task、也不是直接弃置。返回可核对报告：
	`{'total', 'pending', 'completed', 'timed_out', 'waited_seconds'}`；
	`total` 是等待开始时在途的任务数，`completed` 是等待期间真正结束的数目。

	只能从非本池工作线程调用（池内线程调用会等自己，形成死锁）。
	"""
	import time as _time

	# 池从未创建过就没有剩余责任：不要为了「排空」反而新建一个池。
	if _independent_pool is None:
		return {'total': 0, 'pending': 0, 'completed': 0, 'timed_out': False, 'waited_seconds': 0.0}
	pool_obj = _independent_pool
	started = independent_in_flight(pool_obj)
	deadline = _time.monotonic() + max(0.0, float(timeout))
	while _time.monotonic() < deadline:
		if independent_in_flight(pool_obj) == 0:
			break
		_time.sleep(0.02)
	pending = independent_in_flight(pool_obj)
	return {
		'total': started,
		'pending': pending,
		'completed': max(0, started - pending),
		'timed_out': pending > 0,
		'waited_seconds': round(max(0.0, float(timeout)) - max(0.0, deadline - _time.monotonic()), 3),
	}


def shutdown_independent_pool(wait: bool = False) -> None:
	"""关闭独立同步设施（进程级回收时调用；之后可再次创建）。

	`wait=True` 会等待已提交任务真正结束 —— app 关闭接管剩余发送时用
	`drain_independent_pool(timeout)` 先有界等待，再决定是否关池；本函数保持既有签名。
	"""
	global _independent_pool
	current = _independent_pool
	if current is not None:
		current.shutdown(wait=wait)
		if _independent_pool is current:
			_independent_pool = None


def upstream_pool() -> ThreadPoolExecutor:
	"""取全局上游线程池，首次调用（或上次关闭后）创建。"""
	global _pool
	if _pool is None:
		_pool = _make_pool()
	return _pool


def shutdown_upstream_pool(wait: bool = True) -> None:
	"""关闭线程池。应用关停时调用，避免残留工作线程；之后可再次 `upstream_pool()` 重建。

	只清空**当前这个**池的引用：超时收尾会在另一个线程里还在等 `wait=True` 返回，
	若此时已经有调用方重建了新池，晚到的清空不得把新池丢掉。
	"""
	global _pool
	current = _pool
	if current is not None:
		current.shutdown(wait=wait)
		if _pool is current:
			_pool = None
