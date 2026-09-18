"""AnyRouter（anyrouter.top）上游协议：请求、WAF 挑战求解、拦截识别。

站点在阿里云 ESA 后面：需要浏览器级 TLS 指纹 + 走代理，并解 acw_sc__v2 挑战。
请求数直接决定会不会撞上按出口 IP 的限流，所以能就地重试的绝不额外再发一次请求。
"""

import asyncio
import re

from backend import config as cfg
from backend.infra import http

ANYROUTER_CONFIG = cfg.ANYROUTER_CONFIG
LOCAL_PROXY = cfg.LOCAL_PROXY

# 阿里云挑战页会把待求解的参数写成 var arg1='...'；ESA 拦截页会写明命中的规则名
_WAF_CHALLENGE_RE = re.compile(r"arg1='([0-9A-Fa-f]+)'")
_ESA_DENY_RE = re.compile(r'Denied by (\w+)')

# WAF cookies 缓存: {provider: {'cookies': dict, 'expires': float}}
waf_cache: dict = {}

# 阿里云 WAF acw_sc__v2 挑战求解常量（从挑战页混淆脚本反混淆得到，长期稳定）
_WAF_POS = [
	0xF, 0x23, 0x1D, 0x18, 0x21, 0x10, 0x1, 0x26, 0xA, 0x9, 0x13, 0x1F, 0x28, 0x1B, 0x16, 0x17, 0x19, 0xD,
	0x6, 0xB, 0x27, 0x12, 0x14, 0x8, 0xE, 0x15, 0x20, 0x1A, 0x2, 0x1E, 0x7, 0x4, 0x11, 0x5, 0x3, 0x1C, 0x22,
	0x25, 0xC, 0x24,
]
_WAF_MASK = '3000176000856006061501533003690027800375'


def reset_waf_cache() -> None:
	"""清空 WAF cookie 缓存（测试用）。"""
	waf_cache.clear()


def solve_acw_sc_v2(arg1: str) -> str:
	"""根据挑战页的 arg1 计算阿里云 WAF 的 acw_sc__v2 cookie。

	等价于挑战页混淆脚本：先按 q[i]=arg1[pos[i]-1] 重排，再与 mask 逐字节十六进制异或。
	"""
	q = ''.join(arg1[_WAF_POS[i] - 1] for i in range(len(_WAF_POS)))
	v = ''
	for i in range(0, min(len(q), len(_WAF_MASK)), 2):
		v += format(int(q[i : i + 2], 16) ^ int(_WAF_MASK[i : i + 2], 16), '02x')
	return v


def block_reason(resp) -> tuple[str, str] | None:
	"""判断响应是否被拦截，返回 (kind, 人话原因)；正常返回 None。

	kind 有三种：
	  ratelimit — 阿里云 ESA 按出口 IP 限流：403 + 正文写着「Denied by http_ratelimit」。
	              实测与账号、路径、并发度都无关，且探测本身也算请求、很可能在给窗口续命。
	              所以对策是**彻底停手等**，别写死"多久恢复"，也别循环重试。
	  challenge — 仍是 WAF 挑战页（正文带 arg1），说明 acw_sc__v2 没带上或算错了。
	  http      — 其它非 200。
	"""
	try:
		body = resp.text or ''
	except Exception:
		body = ''
	if resp.status_code != 200:
		m = _ESA_DENY_RE.search(body)
		if m:
			rule = m.group(1)
			if 'ratelimit' in rule.lower():
				return ('ratelimit', '站点限流：出口 IP 被 ESA 临时封禁，请过一段时间再试，期间不要反复重试')
			return ('http', f'被站点安全策略拦截（ESA {rule}）')
		return ('http', f'HTTP {resp.status_code}')
	if _WAF_CHALLENGE_RE.search(body):
		return ('challenge', 'WAF 挑战未通过：返回的是验证页而非数据')
	return None


# Session 获取钩子：默认直接走 infra。balance_server 会把自己那份
# （测试普遍 monkeypatch 的 `_get_cffi_session`）注入进来，保证只有一个替换点。
_session_getter = http.get_session


def set_session_getter(getter) -> None:
	"""注入 Session 获取函数。"""
	global _session_getter
	_session_getter = getter


def get_session(key: str, proxies: dict | None = None):
	return _session_getter(key, proxies)


def upstream_pool():
	"""上游线程池。由 balance_server 注入，避免这里反向依赖入口模块。"""
	from backend.infra import pool

	return pool.upstream_pool()


async def request(method: str, url: str, headers: dict, cookies: dict | None = None, json_body=None):
	"""向 anyrouter.top 发请求：curl_cffi 模拟 Chrome TLS 指纹 + 走代理。

	若响应是 WAF 挑战页，就用响应体里新的 arg1 就地重算 acw_sc__v2 再打一次（实测有效）。
	这比重新走一遍 WAF 预热少一个请求 —— 请求数直接决定会不会撞上 ESA 的 IP 限流。
	对 POST（签到）重试也是安全的：挑战页由阿里云边缘返回，请求没到过源站，不会重复签到。
	"""
	proxies = {'https': LOCAL_PROXY, 'http': LOCAL_PROXY}
	send = dict(cookies or {})

	def _do(ck: dict):
		sess = get_session('anyrouter', proxies)
		return sess.request(method.upper(), url, headers=headers, cookies=ck, json=json_body)

	loop = asyncio.get_running_loop()
	resp = await loop.run_in_executor(upstream_pool(), _do, send)
	if resp.status_code != 200:
		return resp
	try:
		m = _WAF_CHALLENGE_RE.search(resp.text or '')
	except Exception:
		return resp
	if not m:
		return resp
	try:
		fresh = solve_acw_sc_v2(m.group(1))
	except Exception:
		return resp

	# 挑战页可能顺带下发新的 acw_tc/cdn_sec_tc（Max-Age 只有 1 小时，缓存里的可能已过期），
	# 而 acw_sc__v2 是配着它们校验的，所以重试要用挑战页给的新值。只取 WAF 那几个名字，
	# 避免把响应里其它 cookie（如 session）混进来。
	try:
		issued = dict(resp.cookies)
	except Exception:
		issued = {}
	for name in ANYROUTER_CONFIG['waf_cookie_names']:
		if issued.get(name):
			send[name] = issued[name]
	send['acw_sc__v2'] = fresh
	cached = waf_cache.get('anyrouter')
	if cached:
		# 让同一轮里后续账号直接用新值，别再各撞一次挑战页
		for name in ANYROUTER_CONFIG['waf_cookie_names']:
			if send.get(name):
				cached['cookies'][name] = send[name]
	return await loop.run_in_executor(upstream_pool(), _do, send)
