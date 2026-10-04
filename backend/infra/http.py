"""上游 HTTP 会话管理：按线程复用 curl_cffi Session，并用出口代数强制重建连接。

两件事必须同时成立，缺一样线上就出问题：

1. **复用**：curl_cffi 是同步库，每次新建 Session 都要重做 TLS 握手与代理 CONNECT
   隧道，实测单请求中位耗时 0.56s → 0.19s。所以按「key + 线程」缓存 Session。
2. **清 cookie**：同一个 Session 会被不同账号轮流复用，而 curl_cffi 会把请求传入的
   cookie 累积进 jar 并在后续请求继续发送，因此每次取用前必须清空，否则上一个账号的
   session cookie 会串到下一个账号身上。

出口代数解决的是另一类问题：mihomo 切换节点不会杀掉已建立的 keep-alive 隧道，
复用 Session 会继续从旧出口出去（实测连切三个节点、出口 IP 纹丝不动）。轮换时把
代数 +1，Session key 随之变化，请求被迫重新建连。

## 所有权与关闭（PY-07 资源收尾）

- **Session 的唯一所有者是本模块**：Session 建在请求线程的 thread-local 字典里，
  但每个线程的字典**同时**登记在模块级注册表 `_sessions_by_thread` 里（同一个 dict
  对象，不是拷贝），因此其它线程可以遍历并关闭它们 —— 这是「不把协程取消当线程请求
  结束」之后能给出实际收尾证据的前提。
- `reset_session_pool()` 只清**调用线程**的缓存（既有语义，测试与就地复位用）。
  **跨线程的关闭**走 `close_all_sessions()`：它关掉注册表里所有 Session 并就地清空
  这些字典，之后 `get_session` 会重新创建（可重新创建，不是一次性资源）。
- 关闭时机由 `backend.upstream.release_resources()` 统一编排（先等在上游线程池里跑的
  请求结束，再关 Session），本模块只提供「关闭全部」这一个动作，不自己决定顺序。
"""

import threading

_thread_local = threading.local()

# 每线程 Session 字典的注册表：thread ident -> 该线程的 sessions dict（同一对象）。
# 加锁只为注册表本身；Session 的取用仍在各自线程内进行，没有新增跨线程共享。
_registry_lock = threading.Lock()
_sessions_by_thread: dict[int, dict] = {}

_exit_generation = 0


def new_session(**kwargs):
	"""创建 curl_cffi Session。抽成函数便于测试替换，不用碰真实网络。"""
	from curl_cffi import requests as cffi_requests

	return cffi_requests.Session(**kwargs)


def reset_session_pool() -> None:
	"""清掉当前线程的 Session 池（测试与关停时用）。"""
	_thread_local.__dict__.pop('sessions', None)
	with _registry_lock:
		_sessions_by_thread.pop(threading.get_ident(), None)


def close_all_sessions() -> dict:
	"""关闭**所有线程**缓存的 Session，并清空注册表（PY-07）。

	调用前提：调用方已确认没有在途请求还要用这些 Session（见
	`backend.upstream.release_resources()` 的关闭顺序：先等在途线程请求结束，再关
	Session）。本函数不理解「请求是否结束」，那是调用方的责任。

	返回一份可核对的收尾报告（数量与错误），供关停证据直接引用，而不是靠函数名推断
	「应该关过了」。没有 `close()` 的对象（测试替身）计入 `skipped`，不算错误。
	"""
	with _registry_lock:
		pools = list(_sessions_by_thread.values())
		_sessions_by_thread.clear()

	closed = 0
	skipped = 0
	errors: list[str] = []
	for pool in pools:
		for key, sess in list(pool.items()):
			closer = getattr(sess, 'close', None)
			if closer is None:
				skipped += 1
			else:
				try:
					closer()
					closed += 1
				except Exception as e:  # 单个 Session 关不掉不阻断其余收尾
					errors.append(f'{key}: {type(e).__name__}: {e}')
		pool.clear()

	_thread_local.__dict__.pop('sessions', None)
	return {'closed': closed, 'skipped': skipped, 'threads': len(pools), 'errors': errors}


def _thread_sessions() -> dict:
	"""取（必要时建）当前线程的 Session 字典，并在模块级注册表登记同一个对象。"""
	pool = getattr(_thread_local, 'sessions', None)
	if pool is None:
		pool = {}
		_thread_local.sessions = pool
		with _registry_lock:
			_sessions_by_thread[threading.get_ident()] = pool
	return pool


def registered_session_count() -> int:
	"""当前跨线程注册表里的 Session 总数（关停证据与测试断言用）。"""
	with _registry_lock:
		return sum(len(p) for p in _sessions_by_thread.values())


def exit_generation() -> int:
	"""当前出口代数。"""
	return _exit_generation


def bump_exit_generation() -> int:
	"""出口切换后调用：代数 +1，逼后续请求重建连接。"""
	global _exit_generation
	_exit_generation += 1
	return _exit_generation


def session_key(base: str, scope: str = '') -> str:
	"""连接池 key，带出口代数；`scope` 非空时再带上租约/认证上下文。

	R04-c（§R06.3）：共享池 Session 仍按线程隔离，缓存键还须包含**租约/必要认证上下文**
	与出口代数，防止残留 Cookie 串 app/账号。scope 由调用方显式传入（租约
	`session_scope` 或 provider 的站点上下文），不是鉴权凭据。
	"""
	prefix = f'{scope}|' if scope else ''
	return f'{prefix}{base}:g{_exit_generation}'


def get_session(key: str, proxies: dict | None = None, *, scope: str = ''):
	"""取当前线程的 curl_cffi Session（按 key 区分不同站点/代理配置）。

	每次取用都清空 cookie —— 见模块开头说明。新建的 Session 会随当前线程的字典一起
	登记进跨线程注册表，供 `close_all_sessions()` 在关停时关闭。

	`scope`（R04-c）非空时并入连接池 key：同一 base key 在不同租约/认证上下文下
	拿到的不是同一个 Session，避免残留 cookie 跨 app/账号。
	"""
	from backend.infra.lease import current_session_scope
	owner_scope = current_session_scope()
	if owner_scope:
		scope = f'{owner_scope}|{scope}'
	pool = _thread_sessions()
	cache_key = session_key(key, scope) if scope else key
	sess = pool.get(cache_key)
	if sess is None:
		sess = new_session(impersonate='chrome131', proxies=proxies, timeout=30)
		pool[cache_key] = sess
	sess.cookies.clear()
	return sess
