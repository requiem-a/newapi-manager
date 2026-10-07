"""通用 new-api 站点上游协议。

gorouter.app / tabitoken.com 这类站点跑的都是较新版 new-api，接口完全同构，只有域名不同，
因此由站点注册表驱动，不为每个站点写一份代码。与 anyrouter 的差异（均已实测）：

  1. 签到接口是 POST /api/user/checkin（旧的 /api/user/sign_in 返回 404）
  2. GET /api/user/checkin 额外返回签到配置与历史（enabled / min_quota / max_quota / stats）
  3. 站点在 Cloudflare 后而非阿里云盾，无需 WAF cookies、无需 TLS 指纹
  4. access_token 可直接签到（anyrouter 的签到只认 session cookie）
  5. POST 挂了 Turnstile 中间件时服务器侧签不了；GET 没挂，随时可读状态

请求头必须同时带 `Authorization: Bearer <token>` 与 `New-Api-User: <user_id>`，缺一即 401。
"""

import asyncio
import time
from http.cookies import SimpleCookie
from urllib.parse import quote

from backend import config as cfg
from backend.infra import lease as lease_infra
from backend.providers import context as provider_context

PROXY = cfg.PROXY
LOCAL_PROXY = cfg.LOCAL_PROXY
USER_AGENT = cfg.USER_AGENT
WAF_CACHE_TTL = cfg.WAF_CACHE_TTL

_MAX_RETRIES = 3
_DEFAULT_UNIT = 500000

# provider 上下文（R04-c）：传输访问器保存在实例上，缓存经实例访问当前 app 的绑定。
# 迁移前是模块级 `set_session_getter` / `set_request_sender` / `set_status_cache`
# 全局槽位，后创建的 app 会覆盖前一个；现在只写实例属性（计划 §R04.1「WAF/协议上下文」行）。
context = provider_context.ProviderContext(app_id='newapi')


def get_session(key: str, proxies: dict | None = None):
	"""取 Session：注入的访问器优先，否则现读 infra 默认实现。"""
	return context.get_session(key, proxies)


def reset_status_cache() -> None:
	"""清空共享探测缓存（就地 clear，保持对象同一性）。"""
	context.clear_status_cache()


def headers_for(site, account) -> dict:
	"""查询、签到和密钥管理共用认证；两种凭据不能混发。

	Token 只发 `Authorization` + 站点配置的用户头；Cookie 只发编码后的 `Cookie` +
	用户头。残留的另一种凭据不得混着发（发了站点就 401 或认错人）。
	显式 `auth` 优先；旧站点账号缺 `auth` 时模型默认 token，Cookie 账号身份取 `api_user`。
	"""
	headers = {
		'User-Agent': USER_AGENT,
		'Accept': 'application/json, text/plain, */*',
		'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
		'Referer': f'{site.domain}/console',
		'Origin': site.domain,
		site.api_user_key: account.identity,
		'Cache-Control': 'no-store',
	}
	if account.auth == 'cookie':
		cookies = SimpleCookie()
		for key, value in (account.cookies or {}).items():
			cookies[key] = value
		headers['Cookie'] = cookies.output(header='', sep=';').strip()
	else:
		headers['Authorization'] = f'Bearer {account.access_token}'
	return headers


def status_cache_key(site) -> str:
	"""Turnstile 探测结果在共享缓存里的 key（站点 id + 域名 + 代理模式）。"""
	return f'turnstile:{site.id}:{site.domain}:{"proxy" if site.use_proxy else "direct"}'


async def send(site, method: str, path: str, headers: dict, json_body=None):
	"""按当前 provider 上下文的 sender 发请求（未注入时走真实实现）。"""
	sender = context.request_sender
	if sender is not None:
		return await sender(site, method, path, headers, json_body)
	return await request(site, method, path, headers, json_body)


async def request(site, method: str, path: str, headers: dict, json_body=None):
	"""向站点发请求。use_proxy=True 时走本地代理出口，否则直连；两者都带 Chrome 指纹。

	Session 按站点分开复用（key 用 site.id），避免不同域名共用连接池；key 里还要带代理模式 ——
	Session 创建时就把 proxies 固定了，切换开关后不换 Session 不生效。
	提交经共享资源租约（§R06.3）：返回前等的是**原始 Future**，取消等待者不改变它的登记。
	"""
	url = site.domain + path
	proxies = {'https': PROXY, 'http': PROXY} if site.use_proxy else None
	sess_key = f'newapi:{site.id}:{"proxy" if site.use_proxy else "direct"}'
	scope = context.app_id

	def _do():
		sess = get_session(sess_key, proxies)
		return sess.request(method.upper(), url, headers=headers, json=json_body, proxies=proxies)

	return await lease_infra.run_operation(f'newapi:request:{site.id}:{method.upper()}', _do, uses_egress=site.use_proxy)


async def proxied_request(site, method: str, path: str, headers: dict, json_body=None):
	"""经本地 mihomo 出口发一次性请求（不复用 Session 池）。

	普通 request 遵循站点 use_proxy 配置；只有撞「按出口 IP 限流」的端点
	（如取全量 key 的 batch/keys，20 次/20 分钟/IP）才用本函数配合 mihomo 换出口。
	这里每次新建连接，不存在 keep-alive 隧道钉死旧出口的问题。

	一次性 Session 由同步 worker 自己 `try/finally` 关闭（R06.3）。
	"""
	from curl_cffi import requests as cffi_requests

	url = site.domain + path
	proxies = {'https': LOCAL_PROXY, 'http': LOCAL_PROXY}

	def _do():
		sess = cffi_requests.Session(impersonate='chrome131', proxies=proxies, timeout=20)
		try:
			return sess.request(method.upper(), url, headers=headers, json=json_body)
		finally:
			closer = getattr(sess, 'close', None)
			if closer is not None:
				try:
					closer()
				except Exception:
					pass

	return await lease_infra.run_operation(f'newapi:proxied:{site.id}:{method.upper()}', _do)


def classify_query_error(status_code: int | None, error: str) -> str:
	"""把查询失败归成用户能看懂的类别。状态码在源头是最准的，比前端按文案猜更可靠。

	token 失效 / 被封禁在 HTTP 层都是 401/403，无法进一步区分，统一报「凭证被拒」，
	让用户去检查 token；5xx 与网络异常一律是「站点不通」。
	"""
	if status_code is None:
		return 'site_down'
	if status_code in (401, 403):
		return 'auth_rejected'
	if status_code == 429:
		return 'rate_limited'
	if 500 <= status_code < 600:
		return 'site_down'
	return 'unknown'


async def query_balance(site, account) -> dict:
	"""使用账号配置的认证方式查询余额（Token / Cookie 由 headers_for 分流）。"""
	headers = headers_for(site, account)
	unit = site.quota_per_unit or _DEFAULT_UNIT
	for attempt in range(_MAX_RETRIES):
		try:
			resp = await send(site, 'GET', site.user_info_path, headers)
			if resp.status_code == 200:
				data = resp.json()
				if data.get('success'):
					user_data = data.get('data', {})
					return {
						'name': account.name,
						'success': True,
						'quota': round(user_data.get('quota', 0) / unit, 2),
						'used': round(user_data.get('used_quota', 0) / unit, 2),
						'username': user_data.get('username', ''),
					}
				return {
					'name': account.name,
					'success': False,
					'error': f'API 返回失败: {data.get("message", "Unknown")}',
					'reason': 'api_error',
				}
			return {
				'name': account.name,
				'success': False,
				'error': f'HTTP {resp.status_code}',
				'reason': classify_query_error(resp.status_code, f'HTTP {resp.status_code}'),
			}
		except Exception as e:
			if attempt < _MAX_RETRIES - 1:
				await asyncio.sleep(1.5 * (attempt + 1))
				continue
			return {
				'name': account.name,
				'success': False,
				'error': f'{type(e).__name__}: {e}'[:150],
				'reason': 'site_down',
			}


async def turnstile_status(site) -> dict:
	"""探测站点当前是否开着 Turnstile 人机校验，带 5 分钟缓存。

	`GET /api/status` 返回 `data.turnstile_check` 与 `data.turnstile_site_key`。
	站长若哪天关掉 Turnstile，这里会自动变成 enabled=False，服务器端签到随即恢复可用，
	前端也就不再需要走「浏览器脚本 + 同步」那条路 —— 无需改代码。

	sitekey 一律从这里读、不要硬编码：它有域名限制，各站点各不相同。
	探测失败时保守假定 enabled=True（宁可提示用户手动签，也别让自动签到静默失败）。
	"""
	cache_key = status_cache_key(site)
	cached = context.status_cache.get(cache_key)
	if cached and cached['expires'] > time.time():
		return cached['value']

	value = {'enabled': True, 'site_key': '', 'probed': False}
	try:
		resp = await send(site, 'GET', site.status_path, {'User-Agent': USER_AGENT})
		if resp.status_code == 200:
			data = (resp.json() or {}).get('data', {}) or {}
			value = {
				'enabled': bool(data.get('turnstile_check')),
				'site_key': data.get('turnstile_site_key') or '',
				'probed': True,
			}
	except Exception as e:
		print(f'[{site.id.upper()}] Turnstile 状态探测失败，保守假定已开启: {e}')

	context.status_cache[cache_key] = {'value': value, 'expires': time.time() + WAF_CACHE_TTL}
	return value


async def sign_in(site, account, turnstile_token: str = '') -> dict:
	"""为单个账号签到（POST /api/user/checkin）。

	成功只接受布尔 success=true；已知旧协议的 200 + success=false + 完整文案
	'今日已签到' 兼容为 already，不能凭“已签”子串推断成功。

	站点若开着 Turnstile，服务器侧无 token，接口会返回「Turnstile token 为空」——
	此时把 `turnstile_blocked` 标出来，让调用方知道这不是账号问题，而是要改走浏览器签到。

	`turnstile_token` 是浏览器解出的一次性验证结果：拼到签到路径的 query 上
	（已有 query 用 &，没有用 ?，值 URL 编码），且只能兑换一次——带 token 时网络失败
	不重试、不重放；不带 token 时保留原有 3 次重试。
	"""
	headers = headers_for(site, account)
	# 人机验证 token 只能兑换一次，网络失败也不能自动重放。
	max_retries = 1 if turnstile_token else _MAX_RETRIES
	path = site.sign_in_path
	if turnstile_token:
		path += ('&' if '?' in path else '?') + 'turnstile=' + quote(turnstile_token, safe='')
	for attempt in range(max_retries):
		try:
			resp = await send(site, 'POST', path, headers)
			if resp.status_code == 200:
				data = resp.json()
				if not isinstance(data, dict):
					return {'name': account.name, 'success': False, 'message': '签到响应格式无效'}
				msg = data.get('message')
				msg = msg if isinstance(msg, str) else ''
				success = data.get('success')
				if success is True:
					return {'name': account.name, 'success': True, 'message': msg or '签到成功', 'already_signed': False}
				if 'turnstile' in msg.lower():
					return {'name': account.name, 'success': False, 'message': msg, 'turnstile_blocked': True}
				if success is False and msg.strip() == '今日已签到':
					return {'name': account.name, 'success': True, 'message': msg, 'already_signed': True}
				return {'name': account.name, 'success': False, 'message': msg or '签到失败'}
			return {'name': account.name, 'success': False, 'message': f'HTTP {resp.status_code}'}
		except Exception as e:
			if attempt < max_retries - 1:
				await asyncio.sleep(1.5 * (attempt + 1))
				continue
			return {'name': account.name, 'success': False, 'message': f'{type(e).__name__}: {e}'[:100]}


async def checkin_info(site, account) -> dict:
	"""读取单个账号的签到状态（GET /api/user/checkin），不触发签到"""
	unit = site.quota_per_unit or _DEFAULT_UNIT
	try:
		resp = await send(site, 'GET', site.sign_in_path, headers_for(site, account))
		if resp.status_code != 200:
			return {'name': account.name, 'success': False, 'error': f'HTTP {resp.status_code}'}
		data = resp.json()
		if not isinstance(data, dict):
			return {'name': account.name, 'success': False, 'error': '签到响应格式无效'}
		if data.get('success') is not True:
			msg = data.get('message')
			return {'name': account.name, 'success': False, 'error': msg if isinstance(msg, str) else '签到状态核对失败'}
		d = data.get('data', {})
		stats = d.get('stats', {}) or {}
		return {
			'name': account.name,
			'success': True,
			'enabled': d.get('enabled'),
			'min_reward': round((d.get('min_quota') or 0) / unit, 2),
			'max_reward': round((d.get('max_quota') or 0) / unit, 2),
			'checked_in_today': stats.get('checked_in_today'),
			'total_checkins': stats.get('total_checkins'),
			'total_reward': round((stats.get('total_quota') or 0) / unit, 2),
		}
	except Exception as e:
		return {'name': account.name, 'success': False, 'error': f'{type(e).__name__}: {e}'[:150]}
