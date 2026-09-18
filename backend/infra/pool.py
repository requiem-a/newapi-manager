"""上游请求专用线程池。

curl_cffi 是同步库，只能靠线程池并发。此前用的是 asyncio 默认线程池，容量固定为
min(32, cpu_count + 4)，本机 4 核 = 8 个 worker，成了真正的瓶颈：实测 162 个请求在
Semaphore=15 / 池=8 下 14.2s，池放到 20 后 7.5s —— 光加 Semaphore 无效。

池由本模块单独持有，所有 provider 共用；测试可替换成小池或替身。
"""

from concurrent.futures import ThreadPoolExecutor

from backend import config as cfg

_pool: ThreadPoolExecutor | None = None

# 测试可替换的构造器
def _make_pool() -> ThreadPoolExecutor:
	return ThreadPoolExecutor(max_workers=cfg.UPSTREAM_POOL_SIZE, thread_name_prefix='upstream')


def upstream_pool() -> ThreadPoolExecutor:
	"""取全局上游线程池，首次调用时创建。"""
	global _pool
	if _pool is None:
		_pool = _make_pool()
	return _pool


def shutdown_upstream_pool(wait: bool = True) -> None:
	"""关闭线程池。应用关停时调用，避免残留工作线程。"""
	global _pool
	if _pool is not None:
		_pool.shutdown(wait=wait)
		_pool = None
