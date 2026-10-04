"""AnyRouter（anyrouter.top）上游协议：请求、WAF 挑战求解、拦截识别、单账号余额与签到。

站点在阿里云 ESA 后面：需要浏览器级 TLS 指纹 + 走代理，并解 acw_sc__v2 挑战。
请求数直接决定会不会撞上按出口 IP 的限流，所以能就地重试的绝不额外再发一次请求。

## 单账号余额 / 签到（PY-07 从入口迁入）

`query_balance` / `query_balance_with_token` / `sign_in` / `sign_in_with_token` 是旧桶
（cookie 与 PAT 两种认证）单账号操作的实现：构造认证头 → 调入口的 `anyrouter_request`
（`anyrouter_provider.request` 的兼容访问器）→ 用 `anyrouter_block_reason` 判拦截 →
解析成功/失败体。**入口的这两个名字是既有测试的替换点**，所以它们经
`AccountCallDeps` 由调用方（入口薄包装）显式传入，本模块不自己调 `request()`，
否则 `monkeypatch.setattr(bs, 'anyrouter_request', ...)` 会被绕过。

重试节奏（最多 3 次、`1.5 * (尝试次数)` 秒退避、失败文案截断长度）逐字保留。
"""

import asyncio
import re
from dataclasses import dataclass
from typing import Awaitable, Callable

from backend import config as cfg
from backend.infra import lease as lease_infra
from backend.providers import context as provider_context

ANYROUTER_CONFIG = cfg.ANYROUTER_CONFIG
LOCAL_PROXY = cfg.LOCAL_PROXY

# 阿里云挑战页会把待求解的参数写成 var arg1='...'；ESA 拦截页会写明命中的规则名
_WAF_CHALLENGE_RE = re.compile(r"arg1='([0-9A-Fa-f]+)'")
_ESA_DENY_RE = re.compile(r'Denied by (\w+)')

# WAF cookies 缓存: {provider: {'cookies': dict, 'expires': float}}
# 与 provider 上下文的共享缓存是**同一个对象**（WAF cookies 与 Turnstile 探测结果必须
# 落在同一份 dict 上；R04-c 起权威持有方是 `backend.providers.context.shared_status_cache`）。
waf_cache: dict = provider_context.shared_status_cache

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


# provider 上下文（R04-c）：Session 取用归这个**实例**（不再是模块级 set_session_getter
# 全局槽位；后创建的 app 不会覆盖前一个）。
context = provider_context.ProviderContext(app_id='anyrouter')


def get_session(key: str, proxies: dict | None = None):
	return context.get_session(key, proxies)


async def request(method: str, url: str, headers: dict, cookies: dict | None = None, json_body=None):
	"""向 anyrouter.top 发请求：curl_cffi 模拟 Chrome TLS 指纹 + 走代理。

	若响应是 WAF 挑战页，就用响应体里新的 arg1 就地重算 acw_sc__v2 再打一次（实测有效）。
	这比重新走一遍 WAF 预热少一个请求 —— 请求数直接决定会不会撞上 ESA 的 IP 限流。
	对 POST（签到）重试也是安全的：挑战页由阿里云边缘返回，请求没到过源站，不会重复签到。

	提交经共享资源租约（§R06.3）：取消等待者不改变原始 Future 的登记。
	"""
	proxies = {'https': LOCAL_PROXY, 'http': LOCAL_PROXY}
	send = dict(cookies or {})

	def _do(ck: dict):
		sess = get_session('anyrouter', proxies)
		return sess.request(method.upper(), url, headers=headers, cookies=ck, json=json_body)

	resp = await lease_infra.run_operation('anyrouter:request', _do, send)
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
	return await lease_infra.run_operation('anyrouter:request-retry', _do, send)


# ── 单账号余额 / 签到（PY-07 从入口迁入；认证头构造 + 拦截判断 + 重试节奏）────


@dataclass(frozen=True)
class AccountCallDeps:
	"""单账号调用需要、且**必须由组合层提供**的依赖。

	- `request` / `block_reason`：入口的 `anyrouter_request` / `anyrouter_block_reason`
	  兼容名 —— 既有测试直接 monkeypatch 这两个名字，所以调用时现取（入口薄包装每次
	  重新构造本对象），不在本模块里换成 `request()`/`block_reason()` 自身实现；
	- `config` / `user_agent`：入口的 `ANYROUTER_CONFIG` / `USER_AGENT`（同一份配置，
	  测试可整体替换入口名字）。
	"""

	request: Callable[..., Awaitable]
	block_reason: Callable
	config: dict
	user_agent: str


def api_url(config: dict, path: str) -> str:
	"""按站点配置拼出 API 地址（config['domain'] 无尾斜杠，path 以 / 开头）。"""
	return config['domain'] + path


async def _query_balance_impl(name: str, headers: dict, cookies: dict, deps: AccountCallDeps) -> dict:
	"""余额查询的公共实现（cookie 与 access_token 两方式只差 headers/cookies 的构造）"""
	url = api_url(deps.config, deps.config['user_info_path'])
	max_retries = 3

	for attempt in range(max_retries):
		try:
			resp = await deps.request('GET', url, headers, cookies=cookies)
			blocked = deps.block_reason(resp)
			if blocked:
				kind, why = blocked
				return {'name': name, 'success': False, 'error': why, 'blocked': kind}
			data = resp.json()
			if data.get('success'):
				user_data = data.get('data', {})
				return {
					'name': name,
					'success': True,
					'quota': round(user_data.get('quota', 0) / 500000, 2),
					'used': round(user_data.get('used_quota', 0) / 500000, 2),
					'username': user_data.get('username', ''),
				}
			return {
				'name': name,
				'success': False,
				'error': f'API 返回失败: {data.get("message", "Unknown")}',
			}
		except Exception as e:
			if attempt < max_retries - 1:
				await asyncio.sleep(1.5 * (attempt + 1))
				continue
			return {
				'name': name,
				'success': False,
				'error': f'{type(e).__name__}: {e}'[:150] or f'{type(e).__name__}',
			}


async def query_balance(account, waf_cookies: dict, deps: AccountCallDeps) -> dict:
	"""查询单个旧桶 cookie 账号余额（anyrouter.top）"""
	config = deps.config
	all_cookies = {**waf_cookies, **account.cookies}

	headers = {
		'User-Agent': deps.user_agent,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
		'Referer': config['domain'],
		'Origin': config['domain'],
		config['api_user_key']: account.api_user,
	}
	return await _query_balance_impl(account.name, headers, all_cookies, deps)


async def query_balance_with_token(account, waf_cookies: dict, deps: AccountCallDeps) -> dict:
	"""使用 access_token（PAT）查询单个旧桶账号余额（anyrouter.top）"""
	config = deps.config

	headers = {
		'User-Agent': deps.user_agent,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
		'Referer': config['domain'],
		'Origin': config['domain'],
		'Authorization': f'Bearer {account.access_token}',
		config['api_user_key']: account.user_id,
	}
	return await _query_balance_impl(account.name, headers, waf_cookies, deps)


async def _sign_in_impl(name: str, headers: dict, cookies: dict, deps: AccountCallDeps) -> dict:
	"""签到的公共实现（cookie 与 access_token 两方式只差 headers/cookies 的构造）"""
	url = api_url(deps.config, deps.config['sign_in_path'])
	max_retries = 3

	for attempt in range(max_retries):
		try:
			resp = await deps.request('POST', url, headers, cookies=cookies)
			blocked = deps.block_reason(resp)
			if blocked:
				kind, why = blocked
				return {'name': name, 'success': False, 'message': why, 'blocked': kind}
			data = resp.json()
			if data.get('success'):
				msg = data.get('message', '')
				# 空消息表示签到成功，有消息可能是"今日已签到"等
				return {
					'name': name,
					'success': True,
					'message': msg if msg else '签到成功 +$25',
					'already_signed': bool(msg),
				}
			return {'name': name, 'success': False, 'message': data.get('message', '签到失败')}
		except Exception as e:
			if attempt < max_retries - 1:
				await asyncio.sleep(1.5 * (attempt + 1))
				continue
			return {'name': name, 'success': False, 'message': f'{type(e).__name__}: {e}'[:100]}


async def sign_in(account, waf_cookies: dict, deps: AccountCallDeps) -> dict:
	"""为单个旧桶 cookie 账号执行签到（anyrouter.top）"""
	config = deps.config
	all_cookies = {**waf_cookies, **account.cookies}

	headers = {
		'User-Agent': deps.user_agent,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
		'Referer': f'{config["domain"]}/console',
		'Origin': config['domain'],
		config['api_user_key']: account.api_user,
		'Cache-Control': 'no-store',
	}
	return await _sign_in_impl(account.name, headers, all_cookies, deps)


async def sign_in_with_token(account, waf_cookies: dict, deps: AccountCallDeps) -> dict:
	"""使用 access_token（PAT）为单个旧桶账号执行签到（anyrouter.top）"""
	config = deps.config

	headers = {
		'User-Agent': deps.user_agent,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
		'Referer': f'{config["domain"]}/console',
		'Origin': config['domain'],
		'Authorization': f'Bearer {account.access_token}',
		config['api_user_key']: account.user_id,
		'Cache-Control': 'no-store',
	}
	return await _sign_in_impl(account.name, headers, waf_cookies, deps)
