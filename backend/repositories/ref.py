"""账号引用（`ref`）的**纯定位解析**——网络无关部分（PY-02）。

`ref` 是当前 API 定位一条本地账号记录的兼容协议（`CONTEXT.md` §3）：

    token:<i>            AnyRouter PAT 账号（new_accounts_config.json）
    cookie:<i>           AnyRouter session cookie 账号（saved_config.json 的 accounts）
    login:<i>            AgentRouter 账密账号（agentrouter_accounts.json）
    site:<site_id>:<i>   通用 new-api 站点账号（{site_id}_accounts.json）

`i` 是**桶内数组下标，不是稳定账号 ID**。删除/重排账号后，原本合法的下标仍会按
**当前数组**解析，因此可能指向另一条记录——本模块**不新增稳定 ID，也不做陈旧引用识别**。
这是迁移前的既有语义，保持原样。

## 本模块只做「定位」，不做联网上下文准备

入口的 `resolve_key_ctx` 把定位和联网准备揉在一起：解析 `token`/`cookie` 时会先
`await _get_waf_cookies_if_needed()`，解析 `login` 时可能触发真实登录。
PY-02 只把**纯、网络无关**的定位拆出来（解析形状、算下标、取出账号记录、算 provider 标签）；
WAF/Turnstile 预热、上游会话换取等联网上下文准备仍留在入口，由 PY-04 处理。

因此本模块只返回一个 `LocateResult`（命中的账号 + provider 标签 + 站点），
不构造请求闭包、不发任何请求。
"""

from dataclasses import dataclass

from backend.models import NewapiAccountItem, NewapiSite
from backend.repositories import accounts as accounts_repo
from backend.repositories import sites as sites_repo

# ref 类型（`parts[0]`）
KIND_TOKEN = 'token'
KIND_COOKIE = 'cookie'
KIND_LOGIN = 'login'
KIND_SITE = 'site'

# 各旧专用桶在 KeyCtx 里使用的 provider 展示标签（与基线一致）。
PROVIDER_ANYROUTER = 'AnyRouter'
PROVIDER_AGENTROUTER = 'AgentRouter'


@dataclass
class LocateResult:
	"""一次成功的网络无关定位结果。

	字段对应入口 `KeyCtx` 的构造参数子集，但**不含** `request` / `proxied_request`
	闭包（那是联网上下文准备，归 PY-04）。
	"""

	ref: str
	kind: str
	name: str
	provider: str
	account: object
	site: NewapiSite | None = None

	@property
	def quota_per_unit(self) -> int:
		"""站点账号带 `quota_per_unit`；三类旧专用账号按 KeyCtx 默认值。"""
		return (self.site.quota_per_unit if self.site is not None else 500000)


def parse_ref(ref: str) -> list[str]:
	"""把 ref 拆成 `:` 分段（纯字符串操作，不做任何越界/合法性判断）。"""
	return str(ref).split(':')


def _index_at(parts: list[str], pos: int) -> int | None:
	"""解析第 `pos` 段为下标；缺失或非整数返回 None（对应入口的 `_idx()`）。"""
	try:
		return int(parts[pos])
	except (IndexError, ValueError):
		return None


def _in_range(idx: int | None, size: int) -> bool:
	"""下标是否落在 `[0, size)`。None 视为无效。"""
	return idx is not None and 0 <= idx < size


def locate(ref: str, load_token=None, load_cookie=None, load_login=None, get_site=None, load_site_accounts=None):
	"""网络无关地把 `ref` 解析成 `(LocateResult | None, error | None)`。

	成功返回 `(LocateResult, None)`；失败返回 `(None, 人话错误)`，错误文案与基线逐字一致：
	- 下标非法/越界：`账号引用 {ref} 无效`
	- 站点不存在：`站点 {site_id} 不存在`
	- 未知类型：`未知的账号类型：{ref}`
	- `site:` 段数不足：`账号引用 {ref} 无效`

	各桶读取函数默认为仓储实现；入口或测试可显式传入替换函数，使 monkeypatch
	仍能拦截真实调用链。
	"""
	parts = parse_ref(ref)
	kind = parts[0] if parts else ''

	load_token = load_token or accounts_repo.load_token_accounts
	load_cookie = load_cookie or accounts_repo.load_cookie_accounts
	load_login = load_login or accounts_repo.load_login_accounts
	get_site = get_site or sites_repo.get_newapi_site
	load_site_accounts = load_site_accounts or sites_repo.load_newapi_accounts

	if kind in (KIND_TOKEN, KIND_COOKIE):
		idx = _index_at(parts, 1)
		bucket = load_token() if kind == KIND_TOKEN else load_cookie()
		if not _in_range(idx, len(bucket)):
			return None, f'账号引用 {ref} 无效'
		account = bucket[idx]
		return LocateResult(ref, kind, account.name, PROVIDER_ANYROUTER, account), None

	if kind == KIND_LOGIN:
		idx = _index_at(parts, 1)
		bucket = load_login()
		if not _in_range(idx, len(bucket)):
			return None, f'账号引用 {ref} 无效'
		account = bucket[idx]
		return LocateResult(ref, kind, account.name, PROVIDER_AGENTROUTER, account), None

	if kind == KIND_SITE:
		if len(parts) < 3:
			return None, f'账号引用 {ref} 无效'
		site = get_site(parts[1])
		if site is None:
			return None, f'站点 {parts[1]} 不存在'
		idx = _index_at(parts, 2)
		bucket = load_site_accounts(site)
		if not _in_range(idx, len(bucket)):
			return None, f'账号引用 {ref} 无效'
		account: NewapiAccountItem = bucket[idx]
		return LocateResult(ref, kind, account.name, site.label, account, site), None

	return None, f'未知的账号类型：{ref}'


def reveal_scope(ref: str) -> str:
	"""把 ref 归并成「取全量 key」限流熔断用的 scope。

	与入口 `_reveal_scope` 一致：`site:<id>:<i>` 取前两段（`site:<id>`），其余取 `parts[0]`。
	这是**纯字符串**操作，不经过定位，故放在本模块。
	"""
	parts = parse_ref(ref)
	if parts and parts[0] == KIND_SITE:
		return ':'.join(parts[:2])
	return parts[0] if parts else ''
