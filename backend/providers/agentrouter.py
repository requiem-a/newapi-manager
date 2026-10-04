"""AgentRouter（agentrouter.org）上游协议：账号密码登录、余额读取、登录即签到。

两条约束必须守住：

1. **余额只能取自 /api/user/self**。登录响应里 quota/used_quota 字段存在但实测恒为 0
   （2026-08-17 用 4 个账号验证：登录响应都是 $0，/api/user/self 是 $1725~$2415）。
   若照着登录响应记账，该站点的余额与用量会全部变成 0，90 天历史里一次非零都没有。
2. **登录接口按 IP 限流**，所以有 429/拦截时必须立刻停手，不做无意义重试。

连接池 key 必须带出口代数（session_key），否则 mihomo 轮换后旧 Session 会继续从旧出口出去。
"""

import asyncio

from backend import config as cfg
from backend.infra import http
from backend.infra import lease as lease_infra
from backend.providers import context as provider_context

AGENTROUTER_ORG_CONFIG = cfg.AGENTROUTER_ORG_CONFIG
AGENTROUTER_PROXY = cfg.AGENTROUTER_PROXY
USER_AGENT = cfg.USER_AGENT

_LOGIN_TIMEOUT = 15
_MAX_RETRIES = 3

# 余额换算：站点以 500000 为 1 单位
_QUOTA_PER_UNIT = 500000

# provider 上下文（R04-c）：Session 取用归这个**实例**（不再是模块级 set_session_getter
# 全局槽位；后创建的 app 不会覆盖前一个）。
context = provider_context.ProviderContext(app_id='agentrouter')


def get_session(key: str, proxies: dict | None = None):
	return context.get_session(key, proxies)


def block_reason(resp) -> str | None:
	"""判断响应是否被拦截，返回人话原因；正常返回 None。

	429 的响应体是空的，滑块页是 200 + HTML —— 不先认出来，后面 resp.json() 抛的
	JSONDecodeError 完全看不出是被拦。
	"""
	try:
		body = resp.text or ''
	except Exception:
		return None
	if resp.status_code == 429:
		return '被站点限流（429），请等几分钟再试'
	if 'aliyun_waf' in body or ('slide' in body and 'captcha' in body):
		return '被阿里云 WAF 拦截（滑块验证），出口 IP 请求过多，需等一段时间自行恢复'
	return None


async def real_balance(cookies: dict, user_id: str) -> tuple[dict | None, str | None]:
	"""登录之后再读一次 `/api/user/self` 取真实余额，返回 (余额, 失败原因)。

	登录响应体里的 quota/used_quota 不能用，原因见模块开头。
	"""
	if not user_id:
		return None, '没有 user id'
	config = AGENTROUTER_ORG_CONFIG
	proxies = {'https': AGENTROUTER_PROXY}

	def _do():
		sess = get_session(http.session_key('agentrouter-self'), proxies)
		return sess.get(
			f'{config["domain"]}{config["user_info_path"]}',
			headers={'User-Agent': USER_AGENT, 'Accept': 'application/json', 'new-api-user': str(user_id)},
			cookies=cookies,
			timeout=_LOGIN_TIMEOUT,
		)

	try:
		resp = await lease_infra.run_operation('agentrouter:real-balance', _do)
		blocked = block_reason(resp)
		if blocked:
			return None, blocked
		if resp.status_code != 200:
			return None, f'HTTP {resp.status_code}'
		try:
			data = resp.json()
		except Exception:
			return None, '响应不是 JSON（可能被拦截）'
		if not data.get('success'):
			return None, data.get('message') or 'Unknown'
		d = data.get('data') or {}
		return {
			'quota': round((d.get('quota') or 0) / _QUOTA_PER_UNIT, 2),
			'used': round((d.get('used_quota') or 0) / _QUOTA_PER_UNIT, 2),
			'username': d.get('username', ''),
		}, None
	except Exception as e:
		reason = f'{type(e).__name__}: {e}'[:120]
		print(f'[AGENTROUTER] 读取真实余额失败: {reason}')
		return None, reason


async def _login(account) -> tuple[object, dict] | None:
	"""发一次登录请求，返回 (响应, cookie jar)。"""
	config = AGENTROUTER_ORG_CONFIG
	login_url = f"{config['domain']}{config['login_path']}"
	body = {'username': account.username, 'password': account.password}
	proxies = {'https': AGENTROUTER_PROXY}

	def _do():
		# key 必须带出口代数：出口轮换后复用旧代数的 Session 会继续从旧 IP 出去
		sess = get_session(http.session_key('agentrouter'), proxies)
		resp = sess.post(login_url, json=body, timeout=_LOGIN_TIMEOUT)
		return resp, dict(sess.cookies)

	loop = asyncio.get_running_loop()
	return await lease_infra.run_operation('agentrouter:login', _do)


async def query_balance(account) -> dict:
	"""通过账号密码登录查询余额（走代理绕过 WAF）"""
	for attempt in range(_MAX_RETRIES):
		try:
			resp, jar = await _login(account)
			# 429 的响应体是空的，先认出来，否则 resp.json() 抛的 JSONDecodeError 完全看不出是限流
			if resp.status_code == 429:
				return {'name': account.name, 'success': False, 'error': '登录被站点限流（429），请等几分钟再试'}
			if resp.status_code == 200:
				data = resp.json()
				if data.get('success'):
					user_data = data.get('data', {})
					# 余额只认 /api/user/self，登录响应里的 quota 恒为 0
					real, why = await real_balance(jar, str(user_data.get('id') or ''))
					if real is None:
						return {'name': account.name, 'success': False, 'error': f'读取余额失败：{why}'}
					return {
						'name': account.name,
						'success': True,
						'quota': real['quota'],
						'used': real['used'],
						'username': real['username'] or user_data.get('username', ''),
					}
				return {
					'name': account.name,
					'success': False,
					'error': f"登录失败: {data.get('message', 'Unknown')}",
				}
			return {'name': account.name, 'success': False, 'error': f'HTTP {resp.status_code}'}
		except Exception as e:
			if attempt < _MAX_RETRIES - 1:
				await asyncio.sleep(1.5 * (attempt + 1))
				continue
			return {
				'name': account.name,
				'success': False,
				'error': f'{type(e).__name__}: {e}'[:150] or f'{type(e).__name__}',
			}


async def sign_in(account, on_log=None) -> dict:
	"""账号密码登录即签到。

	`on_log(msg)` 用于把「签到成功但读余额失败」这类信息写进调用方的日志。
	"""
	for attempt in range(_MAX_RETRIES):
		try:
			resp, jar = await _login(account)
			if resp.status_code == 429:
				return {'name': account.name, 'success': False, 'message': '登录被站点限流（429），请等几分钟再试'}
			blocked = block_reason(resp)
			if blocked:
				# 滑块页是 200 + HTML，不先认出来 resp.json() 会抛 JSONDecodeError，看不出是被拦
				return {'name': account.name, 'success': False, 'message': f'登录被拦: {blocked}'}
			if resp.status_code != 200:
				return {'name': account.name, 'success': False, 'message': f'登录失败: HTTP {resp.status_code}'}
			login_data = resp.json()
			if not login_data.get('success'):
				return {
					'name': account.name,
					'success': False,
					'message': f"登录失败: {login_data.get('message', 'Unknown')}",
				}
			user_data = login_data.get('data', {})
			checked_in = user_data.get('checked_in', False)
			# checked_in 取自登录响应（这个字段是准的）；余额必须另取，
			# 登录响应里的 quota 恒为 0。取不到就把 quota 留成 None —— 调用方据此跳过记账，
			# 免得把 0 写进今日基线，那会让这个账号当天的用量永远算不出来。
			real, why = await real_balance(jar, str(user_data.get('id') or ''))
			if real is None and on_log:
				on_log(f'{account.name}: 签到成功但读取余额失败（{why}），本次不记用量')
			return {
				'name': account.name,
				'success': True,
				'message': '今日已签到' if checked_in else '签到成功',
				'already_signed': checked_in,
				'quota': real['quota'] if real else None,
				'used': real['used'] if real else None,
			}
		except Exception as e:
			if attempt < _MAX_RETRIES - 1:
				await asyncio.sleep(1.5 * (attempt + 1))
				continue
			return {'name': account.name, 'success': False, 'message': f'{type(e).__name__}: {e}'[:100]}
