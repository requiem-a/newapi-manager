"""账号引用的**联网上下文描述**（PY-04）。

`backend.repositories.ref`（PY-02）只做网络无关的**定位**：解析 ref 形状、算下标、
取出账号记录与 provider 标签，**不发任何请求、不构造请求闭包**。

本模块承接下一步：把定位结果整理成「这个账号该用什么认证头、该往哪个域名发」的
**纯描述**，供 `backend.services.keys.resolve_key_ctx` 构造请求闭包。这里**同样不发请求**
——WAF 预热、上游会话换取等真正的联网副作用仍由服务层显式触发。

这样 `resolve_key_ctx` 里剩下的联网部分就只有三处显式动作（WAF 预热、agentrouter 登录、
请求闭包），定位与描述都可离线单测。

## 认证头不互串

`token:<i>`（PAT）→ `Authorization: Bearer <PAT>` + 站点用户头取 `user_id`，**不带**账号 cookie；
`cookie:<i>` → **不带** Authorization，用户头取 `api_user`，账号 cookie 与 WAF cookie 合并。
两类凭据各有唯一来源，本模块不做任何「字段名相同就当同一凭据」的推断
（术语边界见 `CONTEXT.md` §2）。
"""

from backend import config as cfg
from backend.repositories import ref as ref_repo

# 请求通用头：与查询/签到共用同一套（Referer/Origin 指向上游站点，避免被判为跨站脚本调用）。
_COMMON_ACCEPT = 'application/json, text/plain, */*'
_COMMON_LANG = 'zh-CN,zh;q=0.9,en;q=0.8'


def api_url(path: str, config=None) -> str:
	"""拼接 anyrouter 的完整地址（域名来自配置，不写死）。"""
	config = config or cfg.ANYROUTER_CONFIG
	return config['domain'] + path


def anyrouter_key_headers(kind: str, account, site, waf: dict, deps) -> tuple[dict | None, dict]:
	"""anyrouter 两类账号的密钥请求头与 cookie。

	返回 `(headers, cookies)`；`kind` 不是 token/cookie 时返回 `(None, {})`。
	- PAT 账号：`Bearer` + 用户头 `user_id`；cookies 只有 WAF cookie。
	- cookie 账号：无 `Authorization`；用户头 `api_user`；cookies = WAF cookie + 账号自己的 cookie。
	"""
	config = cfg.ANYROUTER_CONFIG
	base = {
		'User-Agent': cfg.USER_AGENT,
		'Accept': _COMMON_ACCEPT,
		'Accept-Language': _COMMON_LANG,
		'Referer': config['domain'],
		'Origin': config['domain'],
	}
	if kind == ref_repo.KIND_TOKEN:
		headers = dict(base)
		headers['Authorization'] = f'Bearer {account.access_token}'
		headers[config['api_user_key']] = account.user_id
		return headers, dict(waf)
	if kind == ref_repo.KIND_COOKIE:
		headers = dict(base)
		headers[config['api_user_key']] = account.api_user
		return headers, {**waf, **account.cookies}
	return None, {}


def prepare_agentrouter_account(account, deps):
	"""把 agentrouter 账号补上端点信息（域名/登录路径/代理），不改模型定义。

	`LoginAccountItem` 只有 username/password；域名与登录路径来自 `AGENTROUTER_ORG_CONFIG`，
	代理来自 `AGENTROUTER_PROXY`。这里返回一个携带这些字段的轻量视图，避免把站点配置
	塞进账号模型（那会污染持久化契约）。
	"""
	config = cfg.AGENTROUTER_ORG_CONFIG
	return _AgentrouterEndpoint(
		name=account.name,
		username=account.username,
		password=account.password,
		domain=config['domain'],
		login_path=config['login_path'],
		proxies={'https': cfg.AGENTROUTER_PROXY},
	)


class _AgentrouterEndpoint:
	"""agentrouter 登录/请求所需的端点视图（不是持久化模型）。"""

	__slots__ = ('name', 'username', 'password', 'domain', 'login_path', 'proxies')

	def __init__(self, name, username, password, domain, login_path, proxies):
		self.name = name
		self.username = username
		self.password = password
		self.domain = domain
		self.login_path = login_path
		self.proxies = proxies


def agentrouter_key_headers(account, user_id: str) -> dict:
	"""agentrouter 密钥请求头：靠 session cookie 认证，用户标识用登录拿到的 user id。"""
	config = cfg.AGENTROUTER_ORG_CONFIG
	return {
		'User-Agent': cfg.USER_AGENT,
		'Accept': _COMMON_ACCEPT,
		'Referer': config['domain'],
		'new-api-user': user_id,
	}
