"""阶段3：AnyRouter provider 的离线用例。

这段是 WAF 对抗的核心，出错的代价很直接：算错 acw_sc__v2 就通不过挑战页，
把限流误判成可重试就会给 IP 封禁续命。行为逐条保留。
"""

import asyncio
import json

import pytest

from backend.providers import anyrouter


class FakeResponse:
	def __init__(self, status_code=200, body='', content_type='application/json; charset=utf-8', cookies=None):
		self.status_code = status_code
		self.text = body
		self.headers = {'content-type': content_type}
		self.cookies = cookies or {}

	def json(self):
		return json.loads(self.text)


class FakeSession:
	"""按顺序返回预设响应，并记下每次实际发出的 cookie。"""

	def __init__(self, responses):
		self._responses = list(responses)
		self.sent_cookies = []
		self.sent_urls = []

	def request(self, method, url, headers=None, cookies=None, json=None):
		self.sent_cookies.append(dict(cookies or {}))
		self.sent_urls.append(url)
		return self._responses[min(len(self.sent_cookies) - 1, len(self._responses) - 1)]


CHALLENGE_BODY = "<html><script>var arg1='F1B3F9F67CB65755607C9638E1C6755187AB8CB0';</script></html>"
ESA_403_BODY = (
	'<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>'
	'<p>Sorry, you have been blocked</p><p>Denied by http_ratelimit</p>'
	'<p>RuleID: 21888958</p><p>Performance &amp; Security by ESA</p></body></html>'
)


@pytest.fixture
def sessions(monkeypatch):
	"""替换 Session 获取与线程池执行，全程不出网。"""
	holder = {}

	def install(responses):
		fake = FakeSession(responses)
		holder['fake'] = fake
		monkeypatch.setattr(anyrouter, 'get_session', lambda key, proxies=None: fake)
		return fake

	anyrouter.reset_waf_cache()
	yield install
	anyrouter.reset_waf_cache()


def run(coro):
	return asyncio.run(coro)


# ===== acw_sc__v2 求解 =====


def test_求解挑战参数得到已知正确值():
	"""算法来自挑战页混淆脚本的反混淆，改错就过不了 WAF。"""
	assert anyrouter.solve_acw_sc_v2('F1B3F9F67CB65755607C9638E1C6755187AB8CB0') == '6a78929cc7f06c65e38eb19549127cf348367b1e'


def test_求解结果长度固定():
	got = anyrouter.solve_acw_sc_v2('F1B3F9F67CB65755607C9638E1C6755187AB8CB0')
	assert len(got) == 40


# ===== 拦截识别 =====


def test_ESA限流识别为ratelimit并提示别重试():
	kind, why = anyrouter.block_reason(FakeResponse(403, ESA_403_BODY, 'text/html'))
	assert kind == 'ratelimit'
	assert '限流' in why
	assert '不要反复重试' in why, '限流时反复重试只会给封禁续命'


def test_挑战页识别为challenge():
	kind, why = anyrouter.block_reason(FakeResponse(200, CHALLENGE_BODY, 'text/html'))
	assert kind == 'challenge'
	assert '验证页' in why


def test_正常响应返回None():
	assert anyrouter.block_reason(FakeResponse(200, '{"success":true}')) is None


def test_其它非200识别为http():
	kind, why = anyrouter.block_reason(FakeResponse(500, 'boom', 'text/html'))
	assert kind == 'http'
	assert '500' in why


# ===== 请求与挑战页重试 =====


def test_遇挑战页自动重算cookie并重试(sessions):
	fake = sessions([FakeResponse(200, CHALLENGE_BODY, 'text/html'), FakeResponse(200, '{"success":true}')])
	resp = run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={'acw_tc': 'x'}))

	assert anyrouter.block_reason(resp) is None, '调用方应当拿到重试后的正常响应'
	assert len(fake.sent_cookies) == 2
	assert 'acw_sc__v2' not in fake.sent_cookies[0]
	assert fake.sent_cookies[1]['acw_sc__v2'] == anyrouter.solve_acw_sc_v2('F1B3F9F67CB65755607C9638E1C6755187AB8CB0')
	assert fake.sent_cookies[1]['acw_tc'] == 'x', '重试要保留原有 cookie'


def test_重试成功后回写缓存供后续请求复用(sessions):
	sessions([FakeResponse(200, CHALLENGE_BODY, 'text/html'), FakeResponse(200, '{}')])
	anyrouter.waf_cache['anyrouter'] = {'cookies': {'acw_tc': 'x', 'acw_sc__v2': 'stale'}, 'expires': 9e18}
	run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={'acw_tc': 'x'}))

	# 不回写的话，同一轮里剩下几十个账号会各自再撞一次挑战页，请求量翻倍 → 更容易触发 IP 限流
	assert anyrouter.waf_cache['anyrouter']['cookies']['acw_sc__v2'] == anyrouter.solve_acw_sc_v2(
		'F1B3F9F67CB65755607C9638E1C6755187AB8CB0'
	)


def test_重试沿用挑战页下发的新acw_tc(sessions):
	"""挑战页会顺带补发新的 acw_tc，acw_sc__v2 配着它校验，重试必须用新值。"""
	fake = sessions(
		[
			FakeResponse(200, CHALLENGE_BODY, 'text/html', cookies={'acw_tc': 'NEW', 'session': '不该带上'}),
			FakeResponse(200, '{}'),
		]
	)
	run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={'acw_tc': 'OLD'}))

	assert fake.sent_cookies[1]['acw_tc'] == 'NEW'
	assert 'session' not in fake.sent_cookies[1], '只该沿用 WAF cookie，别把响应里其它 cookie 混进来'


def test_限流页不触发重试(sessions):
	fake = sessions([FakeResponse(403, ESA_403_BODY, 'text/html')])
	resp = run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={}))
	assert len(fake.sent_cookies) == 1
	assert anyrouter.block_reason(resp)[0] == 'ratelimit'


def test_正常响应只发一次请求(sessions):
	fake = sessions([FakeResponse(200, '{"success":true}')])
	run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={}))
	assert len(fake.sent_cookies) == 1


def test_连续两次挑战页不无限重试(sessions):
	fake = sessions([FakeResponse(200, CHALLENGE_BODY, 'text/html')])
	resp = run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={}))
	assert len(fake.sent_cookies) == 2, '最多重试一次'
	assert anyrouter.block_reason(resp)[0] == 'challenge'


def test_请求走本地代理(sessions, monkeypatch):
	"""anyrouter.top 需经 mihomo 访问，且要浏览器级 TLS 指纹。"""
	seen = {}
	fake = sessions([FakeResponse(200, '{}')])
	monkeypatch.setattr(
		anyrouter, 'get_session', lambda key, proxies=None: (seen.update(key=key, proxies=proxies), fake)[1]
	)
	run(anyrouter.request('GET', 'https://anyrouter.top/api/status', {}, cookies={}))
	assert seen['key'] == 'anyrouter'
	assert seen['proxies']['https'] == anyrouter.LOCAL_PROXY
