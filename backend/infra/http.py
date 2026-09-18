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
"""

import threading

_thread_local = threading.local()

_exit_generation = 0


def new_session(**kwargs):
	"""创建 curl_cffi Session。抽成函数便于测试替换，不用碰真实网络。"""
	from curl_cffi import requests as cffi_requests

	return cffi_requests.Session(**kwargs)


def reset_session_pool() -> None:
	"""清掉当前线程的 Session 池（测试与关停时用）。"""
	_thread_local.__dict__.pop('sessions', None)


def exit_generation() -> int:
	"""当前出口代数。"""
	return _exit_generation


def bump_exit_generation() -> int:
	"""出口切换后调用：代数 +1，逼后续请求重建连接。"""
	global _exit_generation
	_exit_generation += 1
	return _exit_generation


def session_key(base: str) -> str:
	"""连接池 key，带出口代数。"""
	return f'{base}:g{_exit_generation}'


def get_session(key: str, proxies: dict | None = None):
	"""取当前线程的 curl_cffi Session（按 key 区分不同站点/代理配置）。

	每次取用都清空 cookie —— 见模块开头说明。
	"""
	pool = getattr(_thread_local, 'sessions', None)
	if pool is None:
		pool = {}
		_thread_local.sessions = pool
	sess = pool.get(key)
	if sess is None:
		sess = new_session(impersonate='chrome131', proxies=proxies, timeout=30)
		pool[key] = sess
	sess.cookies.clear()
	return sess
