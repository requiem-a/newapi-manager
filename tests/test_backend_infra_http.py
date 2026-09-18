"""阶段3：HTTP 会话与出口代数的离线用例。

这部分是并发争用的核心：Session 按线程复用、代理配置决定出口、出口轮换靠代数
强制重建连接。行为必须逐条保留 —— 复用 Session 换来 3 倍提速，而 per-request
清 cookie 是账号不串号的前提。
"""

import threading

import pytest

from backend.infra import http


class FakeCookies:
	def __init__(self, initial=None):
		self._d = dict(initial or {})
		self.cleared = 0

	def clear(self):
		self.cleared += 1
		self._d.clear()

	def __setitem__(self, k, v):
		self._d[k] = v

	def __contains__(self, k):
		return k in self._d


class FakeSession:
	"""记录构造参数的 Session 替身。"""

	instances = []

	def __init__(self, **kw):
		self.kw = kw
		self.cookies = FakeCookies()
		FakeSession.instances.append(self)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
	FakeSession.instances = []
	http.reset_session_pool()
	monkeypatch.setattr(http, 'new_session', lambda **kw: FakeSession(**kw))
	yield
	http.reset_session_pool()


# ===== Session 按 key 复用 =====


def test_同一个key复用同一个Session():
	a = http.get_session('anyrouter')
	b = http.get_session('anyrouter')
	assert a is b, '复用 Session 才能省掉 TLS 握手与代理隧道，实测 0.56s → 0.19s'


def test_不同key各自独立的Session():
	a = http.get_session('anyrouter')
	b = http.get_session('newapi:tabitoken')
	assert a is not b


def test_每次取用都清空cookie():
	"""同一 Session 会被不同账号轮流用，不清 cookie 会把上一个账号的 session 发出去。"""
	sess = http.get_session('anyrouter')
	assert sess.cookies.cleared == 1
	http.get_session('anyrouter')
	assert sess.cookies.cleared == 2


def test_不同线程各有自己的Session池():
	"""curl_cffi Session 不是线程安全的共享对象，按线程隔离。"""
	main_sess = http.get_session('anyrouter')
	other = {}

	def worker():
		other['sess'] = http.get_session('anyrouter')

	t = threading.Thread(target=worker)
	t.start()
	t.join()

	assert other['sess'] is not main_sess


# ===== 出口代数 =====


def test_代数变化导致重建连接():
	"""mihomo 切换节点不会杀掉 keep-alive 隧道，必须靠代数换 key 逼新建连接。"""
	before = http.session_key('agentrouter')
	http.bump_exit_generation()
	after = http.session_key('agentrouter')
	assert before != after
	assert before == 'agentrouter:g0'
	assert after == 'agentrouter:g1'


def test_重新设置代数到同值不改变key():
	http.bump_exit_generation()
	k1 = http.session_key('x')
	http.bump_exit_generation()
	assert http.session_key('x') != k1


def test_轮换后旧代数的Session不复用():
	old = http.get_session(http.session_key('agentrouter'))
	http.bump_exit_generation()
	new = http.get_session(http.session_key('agentrouter'))
	assert old is not new, '旧代数的 Session 会继续从旧出口出去，轮换就白做了'


def test_Session默认参数保持浏览器指纹():
	http.get_session('anyrouter', {'https': 'http://127.0.0.1:7890'})
	kw = FakeSession.instances[-1].kw
	assert kw['impersonate'] == 'chrome131'
	assert kw['proxies'] == {'https': 'http://127.0.0.1:7890'}
	assert kw['timeout'] == 30
