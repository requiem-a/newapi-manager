"""调用密钥（sk-key）服务：列表、取全量明文、创建、删除（PY-04）。

本模块是**上游 `/api/token/` 记录的本地管理服务**，与「本管理器登录令牌」、
「账号配置里的 PAT」都不是一回事（术语见 `CONTEXT.md` §2）：

    PAT（管理访问令牌）  → 用来向上游发起 `/api/token/` 管理请求（`KeyCtx.request` 里携带）
    sk-key（调用密钥）   → 本模块管理的对象，上游 `/api/token/` 返回的记录

## 归属（每个共享对象只有一个权威持有方；R04-b 起都在 `KeysService` **实例**上）

| 对象 | 权威持有方 | 说明 |
| --- | --- | --- |
| `key_value_cache`（明文缓存） | **`KeysService` 实例** | `owner_digest:key_id` -> 明文 key；纯内存不落盘；删除时按 owner+id 精确失效 |
| `keys_cache`（列表成品缓存） | **`KeysService.keys_cache`（`KeyCacheStore.items`）** | `owner_digest` -> `{'ts','owner','result'}`；落盘 `keys_cache.json`（v2 envelope） |
| `reveal_until`（限流熔断） | **`KeysService` 实例** | 按 scope 的时间戳，就地改不重绑 |
| `reveal_lock`（取全量串行） | **`KeysService` 实例** | 取全量会切 mihomo 出口，同时只允许一轮 |
| `agentrouter_sessions`（上游会话） | **`KeysService` 实例** | 登录结果的唯一保存者；有 TTL、`login_binding`、`session_epoch`，可落盘 |
| `login_lock`（登录串行） | **`KeysService` 实例** | 上游登录按 IP 限流，串行 + 固定间隔 |
| `owner_cache_epoch`（归属代次） | **`KeysService` 实例** | 仅本进程并发控制；确认成功的写操作推进，旧代次在途结果作废 |

模块级名字（`keys_cache` / `_key_value_cache` / `_agentrouter_key_sessions` /
`_keys_reveal_until` / `_keys_reveal_lock` / `_agentrouter_login_lock`）是**默认实例**
字段的别名（同一对象，永不重绑），既有调用方与测试夹具因此不变。每个 app 用
`build_keys_service(data_dir, deps=...)` 建独立实例，状态互不串。

`KeyCtx`（账号引用解析结果 + 请求闭包）也在本模块：`resolve_key_ctx` 的
**网络无关定位**在 `backend.repositories.ref.locate()`（PY-02），
本模块只保留**联网上下文准备**（WAF 预热、上游会话换取、请求闭包构造），
错误文案与顺序与基线逐字一致。

## 缓存归属（R02，S01 修复）

迁移前缓存键是 `f'{ref}:{token_id}'` / `f'{ref}|{name}'`，而 `ref` 是**位置下标**：
删掉/重排账号后，另一个身份会占据同一个 `ref`，于是拿到上一个账号的完整明文 sk-key
（零上游请求）。本模块改为：

- 每个 `KeyCtx` 携带不可变的 **`CacheOwner`** 归属快照（family/site_key/endpoint/
  auth_kind/principal/user_header/credential_tag[/session_epoch]/quota_per_unit），
  明文键为 `(owner_digest, key_id)`、列表按 `owner_digest`；
- `ref` 只用于**定位**；展示信息 `ref`/`name`/`provider` 与 owner 分开，命中后按当前
  上下文重建；
- 账号配置保存、账号删除、凭据变化都会改变 owner 摘要 → 旧条目自然不再命中；
  在途请求在**每个 await 后、写回前、最终输出前**按当前 `ref` 重新定位复核，
  不一致就丢弃结果并按单账号失败形状返回「账号配置已变化，请刷新后重试」。
- `credential_tag` 用 SHA-256（PAT/Cookie 的凭据值、Cookie 映射排序），
  **不使用 Python `hash`，不做歧义字符串拼接**；WAF cookie 不是用户身份，不参与。
- 归属摘要与原始凭据都不进普通日志、不进 HTTP；摘要不是加密、不是鉴权凭据。

会话缓存（`agentrouter_sessions.json`）另存 `login_binding`（对
`["agentrouter-login-binding",1,effective_domain,login_path,username,password]` 的
紧凑 JSON 数组做 SHA-256）与随机 `session_epoch`：**先校验 binding 与有效期再接受
cookies/user_id**，display name 不是唯一键。它是敏感的凭据变化检测值，**不是密码加密、
也不是上游身份验证**；它沿用现有凭据/会话文件保护（与 cookies 同文件），不进 HTTP、
日志或报告。本模块没有独立持久秘密，因此**不声称消除了该匹配值的离线猜测性质**。

## 与组合层的方向

本模块**不反向 import 入口**，依赖方向仍是「入口 → backend」。组合层（入口）通过
`KeyDeps` 显式注入：路径常量、账号桶读取函数、请求发送函数、WAF 取用函数。
因为这些注入项在入口侧就是**被 monkeypatch 的替换点**，`KeyDeps` 的每个字段都是
**可调用对象**而不是值快照（例如 `load_token_accounts=lambda: bs.load_token_accounts()`），
这样测试替换入口名字仍然拦得住真实调用链，不会出现「测试改了名字、服务读旧快照」的空转。

## 缓存身份的修复（recon §9-1，验收规格 §3）

迁移前 `load_keys_list_cache()` 做 `global _keys_list_cache` 后**整体重绑定**成新 dict，
且它在 `startup_event` 里执行 —— 任何在导入期/启动前拿到的旧 dict 引用全部失效。
本模块把它改成**永不重绑**：

- `KeyCacheStore.load()` / `reset()` 始终**就地** `clear()` + `update()`，对象恒为同一个；
- `KeyCacheStore.items` 恒等于持有它的服务实例字段，模块级 `keys_cache` 只是同一对象的
  兼容别名（R04-b 后状态在 `KeysService` 实例上，别名在导入期赋值一次、永不重绑）；
- 一致性证据不只在初始化时比较，还覆盖**加载后 / 重置后**两个时点（规格原文：
  「只在初始化时比较对象相等，无法发现重新赋值造成的新旧模块状态分裂」）。

## 本模块不做的事

不引入「缓存先返回」的新协议、不扩分页、不新增上游写操作重试、不改编辑令牌/高级限制，
也不改变补取全量的等待策略（撞限流换出口的节奏与熔断窗口逐字保留）。
"""

import asyncio
import contextvars
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from urllib.parse import quote

from backend import config as cfg
from backend.infra import http as http_infra
from backend.infra import lease as lease_infra
from backend.models import LoginAccountItem, NewapiSite
from backend.providers import newapi as newapi_provider
from backend.repositories import accounts as accounts_repo
from backend.repositories import locations as locations_repo
from backend.repositories import ref as ref_repo
from backend.repositories import sites as sites_repo

# 上游列出调用密钥的路径与单页容量。当前实现只取第一页（不扩分页、不悄悄拉全量）。
TOKEN_LIST_PATH = '/api/token/'
TOKEN_PAGE_SIZE = 100

# 账号配置变化时统一返回的单账号失败文案（R02.4.4）。
IDENTITY_CHANGED_MESSAGE = '账号配置已变化，请刷新后重试'

# 失效落盘失败时的明确诊断（写进该账号的 warning；不宣称已保证重启安全）。
INVALIDATION_PERSIST_FAILED_MESSAGE = '缓存失效未能落盘（本进程已拒绝缓存命中），重启后可能仍读到旧条目'

# 归属快照与两份缓存的格式版本（固定值；未知版本一律未命中，见 R02.6）。
CACHE_OWNER_SCHEMA_VERSION = 1
KEYS_CACHE_FORMAT_VERSION = 2
AGENTROUTER_SESSION_FORMAT_VERSION = 2

# login_binding 的标签与版本（参与 SHA-256 输入，固定）。
AGENTROUTER_LOGIN_BINDING_TAG = 'agentrouter-login-binding'
AGENTROUTER_LOGIN_BINDING_VERSION = 1

# agentrouter 密钥请求的用户标识头（与 `locations_repo.agentrouter_key_headers` 一致）。
AGENTROUTER_USER_HEADER = 'new-api-user'

# 三类旧专用账号的额度换算单位（KeyCtx 默认值，与基线一致）。
DEFAULT_QUOTA_PER_UNIT = 500000

# ── 服务实例与状态归属（R04-b）───────────────────────────────────────────────
# 列表缓存 / 明文缓存 / agentrouter 会话缓存 / 限流熔断 / 归属代次 / 配置 revision
# 这些**状态**都归 `KeysService` 实例（见下方类定义）；模块级同名名字是
# 「默认实例」字段的**别名**（同一对象，永不重绑），既有调用方与测试夹具因此不变。
#
# 迁移前它们是散落的模块级全局：两个 app 会互相覆盖、测试只能靠「清同一份全局」防串。
# 现在每个实例自带一份，`load/reset/flush` 只碰自己的文件与自己的 dict
# （见 `tests/test_remediation_per_app_state.py`）；组合层在 R04-d 为每个 app 建实例。

# 明文缓存容量的兼容名（迁移前是入口的 30 天）
KEYS_CACHE_MAX_AGE = 30 * 24 * 3600


class AccountIdentityChanged(RuntimeError):
	"""账号配置在请求等待期间发生了变化（删除/换身份/改凭据）。"""


def _compact_json(payload) -> str:
	"""紧凑 JSON（UTF-8 编码前的文本），固定分隔符，无歧义。"""
	return json.dumps(payload, separators=(',', ':'), ensure_ascii=False)


def _sha256_hex(payload) -> str:
	"""对固定结构的 JSON 数组做 SHA-256（不使用 Python `hash`，不做字符串拼接）。"""
	return hashlib.sha256(_compact_json(payload).encode('utf-8')).hexdigest()


def _credential_tag(kind: str, credential) -> str:
	"""当前生效认证分支的凭据标记（SHA-256）。

	`kind` 是声明出来的认证方式，`credential` 只包含该分支自己的字段：
	其他分支残留字段（例如 token 账号里残留的 cookies）不参与。
	"""
	return _sha256_hex(['keys-credential', CACHE_OWNER_SCHEMA_VERSION, kind, credential])


def _sorted_cookie_pairs(cookies) -> list:
	"""Cookie 映射排序后的 `[[name, value], ...]`（WAF cookie 不在账号 cookie 里）。"""
	if not isinstance(cookies, dict):
		return []
	return [[str(k), str(v)] for k, v in sorted(cookies.items(), key=lambda kv: str(kv[0]))]


def _deep_copy_json(obj):
	"""按 JSON 语义深拷贝（与迁移前的 `json.loads(json.dumps(...))` 一致）。"""
	return json.loads(json.dumps(obj))


# 归属摘要的固定字段顺序（键序固定，参与 digest 与磁盘 envelope）。
_OWNER_FIELD_ORDER = (
	'schema_version',
	'family',
	'site_key',
	'endpoint',
	'auth_kind',
	'principal',
	'user_header',
	'credential_tag',
	'quota_per_unit',
	'session_epoch',
)


@dataclass(frozen=True)
class CacheOwner:
	"""一个账号在缓存里的**不可变归属快照**（内部实现细节，不是 HTTP 字段）。

	只有「当前本地解析出的身份 + 请求上下文」与快照完全一致时才允许复用缓存；
	本类不声称每次另行验证了上游身份，也不触发 PAT 登录/探测。

	字段来源（R02.2）：

	- `family` / `site_key`：`anyrouter` / `agentrouter` / `newapi` + 明确桶或 `site.id`；
	- `endpoint`：实际服务根（沿用 `normalize_site_domain` 规范化，保留 scheme/host/port/路径前缀）；
	- `auth_kind`：账号**声明**的认证方式（pat/cookie/password），不凭 `Bearer`/`sk-` 推断；
	- `principal`：PAT 的配置 `user_id`、Cookie 的 `api_user`、账密会话返回的 `user_id`；
	- `user_header`：实际用户标识请求头名称，变化即上下文变化；
	- `credential_tag`：当前生效分支的凭据标记（SHA-256）；账密仅引用 `session_epoch`；
	- `session_epoch`：账密账号每次重新建立登录会话时生成的随机内部版本；
	- `quota_per_unit`：列表额度换算单位，变化时列表缓存按不同 owner 自然失效。
	"""

	schema_version: int
	family: str
	site_key: str
	endpoint: str
	auth_kind: str
	principal: str
	user_header: str
	credential_tag: str
	quota_per_unit: int = DEFAULT_QUOTA_PER_UNIT
	session_epoch: str | None = None

	def as_json(self) -> dict:
		"""固定键序的 JSON 对象（磁盘 envelope 用）。"""
		return {
			'schema_version': int(self.schema_version),
			'family': str(self.family),
			'site_key': str(self.site_key),
			'endpoint': str(self.endpoint),
			'auth_kind': str(self.auth_kind),
			'principal': str(self.principal),
			'user_header': str(self.user_header),
			'credential_tag': str(self.credential_tag),
			'quota_per_unit': int(self.quota_per_unit or 0),
			'session_epoch': self.session_epoch,
		}

	def digest(self) -> str:
		"""归属摘要（SHA-256，固定数组序）。不是加密、不是鉴权凭据。"""
		fields = self.as_json()
		return _sha256_hex([fields[name] for name in _OWNER_FIELD_ORDER])

	@classmethod
	def from_json(cls, obj) -> 'CacheOwner | None':
		"""从磁盘 envelope 还原；结构/版本不合法返回 None（视为未命中）。"""
		if not isinstance(obj, dict):
			return None
		if obj.get('schema_version') != CACHE_OWNER_SCHEMA_VERSION:
			return None
		try:
			epoch = obj.get('session_epoch')
			return cls(
				schema_version=int(obj['schema_version']),
				family=str(obj['family']),
				site_key=str(obj['site_key']),
				endpoint=str(obj['endpoint']),
				auth_kind=str(obj['auth_kind']),
				principal=str(obj['principal']),
				user_header=str(obj['user_header']),
				credential_tag=str(obj['credential_tag']),
				quota_per_unit=int(obj.get('quota_per_unit') or 0),
				session_epoch=str(epoch) if epoch else None,
			)
		except (KeyError, TypeError, ValueError):
			return None


def agentrouter_login_binding(domain, login_path, username, password) -> str:
	"""登录配置的凭据变化检测值（SHA-256）。

	输入是 `["agentrouter-login-binding",1,effective_domain,login_path,username,password]`
	的 UTF-8 紧凑 JSON 数组；端点来自**实际登录配置**，username/password **不做
	trim、不做大小写折叠**。

	这是敏感值，但它**不是密码加密、也不是上游身份验证**，只能用于判断「候选密码
	是否与当前会话建立时一致」。本模块没有独立持久秘密，因此不声称消除了它的
	离线猜测性质；它沿用现有凭据/会话文件保护，不进 HTTP、日志或报告。
	"""
	return _sha256_hex([
		AGENTROUTER_LOGIN_BINDING_TAG,
		AGENTROUTER_LOGIN_BINDING_VERSION,
		str(domain),
		str(login_path),
		str(username),
		str(password),
	])


def _normalized_endpoint(domain) -> str | None:
	"""服务根规范化（沿用站点仓储的实现）；非法域名返回 None（拒绝造默认 owner）。"""
	try:
		return sites_repo.normalize_site_domain(str(domain or ''))
	except Exception:
		return None


def _owner_for_located(located, *, session_epoch=None, principal=None, service=None) -> CacheOwner | None:
	"""按一次**网络无关定位**结果构造归属快照；身份来源不足时返回 None（拒绝复用）。"""
	owner = _build_owner_for_located(located, session_epoch=session_epoch, principal=principal)
	_register_owner(owner, service)
	return owner


def _build_owner_for_located(located, *, session_epoch=None, principal=None) -> CacheOwner | None:
	kind = located.kind
	account = located.account

	if kind in (ref_repo.KIND_TOKEN, ref_repo.KIND_COOKIE):
		anyrouter_cfg = cfg.ANYROUTER_CONFIG
		endpoint = _normalized_endpoint(anyrouter_cfg.get('domain'))
		user_header = str(anyrouter_cfg.get('api_user_key') or '')
		if endpoint is None or not user_header:
			return None
		if kind == ref_repo.KIND_TOKEN:
			return CacheOwner(
				CACHE_OWNER_SCHEMA_VERSION, 'anyrouter', 'anyrouter', endpoint, 'pat',
				str(account.user_id or ''), user_header,
				_credential_tag('pat', str(account.access_token or '')), DEFAULT_QUOTA_PER_UNIT,
			)
		return CacheOwner(
			CACHE_OWNER_SCHEMA_VERSION, 'anyrouter', 'anyrouter', endpoint, 'cookie',
			str(account.api_user or ''), user_header,
			_credential_tag('cookie', _sorted_cookie_pairs(account.cookies)), DEFAULT_QUOTA_PER_UNIT,
		)

	if kind == ref_repo.KIND_LOGIN:
		if not session_epoch or not principal:
			# 会话来源校验没通过：不拿密码/用户名去造 owner，只引用已绑定 session_epoch。
			return None
		endpoint = _normalized_endpoint(cfg.AGENTROUTER_ORG_CONFIG.get('domain'))
		if endpoint is None:
			return None
		return CacheOwner(
			CACHE_OWNER_SCHEMA_VERSION, 'agentrouter', 'agentrouter', endpoint, 'password',
			str(principal), AGENTROUTER_USER_HEADER,
			f'session-epoch:{session_epoch}', DEFAULT_QUOTA_PER_UNIT, str(session_epoch),
		)

	if kind == ref_repo.KIND_SITE:
		site: NewapiSite = located.site
		endpoint = _normalized_endpoint(site.domain)
		user_header = str(site.api_user_key or '')
		if endpoint is None or not user_header:
			return None
		auth_kind = 'cookie' if account.auth == 'cookie' else 'pat'
		if auth_kind == 'cookie':
			tag = _credential_tag('cookie', _sorted_cookie_pairs(account.cookies))
		else:
			tag = _credential_tag('pat', str(account.access_token or ''))
		return CacheOwner(
			CACHE_OWNER_SCHEMA_VERSION, 'newapi', str(site.id), endpoint, auth_kind,
			str(account.identity or ''), user_header, tag,
			int(site.quota_per_unit or DEFAULT_QUOTA_PER_UNIT),
		)

	return None


def _locate_ref(ref: str, deps=None, service=None):
	"""只做网络无关定位（复核与解析共用，不登录、不 WAF 准备）。"""
	deps = deps or get_deps(service)
	return ref_repo.locate(
		ref,
		load_token=deps.load_token_accounts,
		load_cookie=deps.load_cookie_accounts,
		load_login=deps.load_login_accounts,
		get_site=deps.get_newapi_site,
		load_site_accounts=deps.load_site_accounts,
	)


def owner_for_ref(ref: str, *, session_epoch=None, principal=None, deps=None, service=None) -> CacheOwner | None:
	"""只做定位 + 构造归属快照（**不联网、不登记、不发请求**）。

	供诊断与测试计算「这个 ref 在当前配置下应有的缓存归属」；身份来源不足返回 None。
	"""
	located, error = _locate_ref(ref, deps, service)
	if error is not None or located is None:
		return None
	return _build_owner_for_located(located, session_epoch=session_epoch, principal=principal)


def owner_digest_for_ref(ref: str, *, session_epoch=None, principal=None, deps=None, service=None) -> str | None:
	"""`owner_for_ref` 的摘要便捷形式（诊断用）。"""
	owner = owner_for_ref(ref, session_epoch=session_epoch, principal=principal, deps=deps, service=service)
	return owner.digest() if owner is not None else None


def _config_snapshot(located) -> tuple:
	"""账号配置的不可变身份快照（内存比较用；展示名不参与，改名不算身份变化）。

	只有**身份与请求上下文相关**的字段进入快照：换身份、改凭据、改端点、改用户头、
	改额度单位、改登录用户名/密码都会让快照不同。密码只用于内存比较，不进 owner。
	"""
	kind = located.kind
	account = located.account
	if kind == ref_repo.KIND_TOKEN:
		anyrouter_cfg = cfg.ANYROUTER_CONFIG
		return (kind, str(account.access_token or ''), str(account.user_id or ''),
			str(anyrouter_cfg.get('domain') or ''), str(anyrouter_cfg.get('api_user_key') or ''))
	if kind == ref_repo.KIND_COOKIE:
		anyrouter_cfg = cfg.ANYROUTER_CONFIG
		return (kind, str(account.api_user or ''), tuple(map(tuple, _sorted_cookie_pairs(account.cookies))),
			str(anyrouter_cfg.get('domain') or ''), str(anyrouter_cfg.get('api_user_key') or ''))
	if kind == ref_repo.KIND_LOGIN:
		org = cfg.AGENTROUTER_ORG_CONFIG
		return (kind, str(account.username), str(account.password),
			str(org.get('domain') or ''), str(org.get('login_path') or ''))
	if kind == ref_repo.KIND_SITE:
		site: NewapiSite = located.site
		return (kind, str(site.id), str(site.domain), str(site.api_user_key),
			int(site.quota_per_unit or 0), str(account.auth),
			str(account.access_token or ''), str(account.identity or ''),
			tuple(map(tuple, _sorted_cookie_pairs(account.cookies))))
	return (kind,)


def _recheck_located(ref: str, snapshot: tuple, deps=None, service=None):
	"""按当前 `ref` 重新定位并比较配置快照；变化/消失返回错误文案。

	只允许用 `ref.locate`（账号桶读取）做这件事：不再调用 `resolve_key_ctx`、
	不再登录、不再做 WAF 准备。
	"""
	located, error = _locate_ref(ref, deps, service)
	if error is not None or located is None:
		return None, IDENTITY_CHANGED_MESSAGE
	if _config_snapshot(located) != snapshot:
		return None, IDENTITY_CHANGED_MESSAGE
	return located, None


# 登录等待期间的身份守卫：`resolve_key_ctx` 设置，`_agentrouter_session` 在**保存会话前**
# 复查账号配置（ContextVar 让并发登录各看各的守卫，不用改注入函数签名）。
_identity_guard: contextvars.ContextVar = contextvars.ContextVar('keys_identity_guard', default=None)


def _make_identity_guard(ref: str, snapshot: tuple, deps, service=None):
	def _guard() -> bool:
		located, error = _locate_ref(ref, deps, service)
		if error is not None or located is None:
			return False
		return _config_snapshot(located) == snapshot

	return _guard


def _revision_of(owner, service=None) -> int | None:
	"""该 owner 当前的配置 revision（owner 缺失时 None → 不做 revision 复核）。"""
	return config_revision(_owner_scope(owner), service) if owner is not None else None


def _owner_digest(owner) -> str | None:
	return owner.digest() if owner is not None else None


def _service_of(service=None) -> 'KeysService':
	"""解析服务实例：显式传入优先，否则用模块默认实例。

	R04-d：所有状态访问都必须落到**具体服务实例**上；模块级函数是默认实例的薄转发，
	每个 app 用 `build_keys_service(...)` 建自己的实例后，HTTP 路由直接调实例方法。
	"""
	return service if service is not None else _default


def _cache_epoch(owner, service=None) -> int:
	"""owner 当前的内存代次（owner 为 None 时恒为 0）。"""
	return _service_of(service).cache_epoch(owner)


def advance_cache_epoch(owner, service=None) -> int:
	"""确认成功的 create/delete 推进该 owner 的代次，使旧代次在途结果全部作废。"""
	return _service_of(service).advance_cache_epoch(owner)


def _register_owner(owner, service=None) -> None:
	"""登记 owner 摘要与 scope，供配置保存后定向失效旧 owner（不覆盖已知信息）。"""
	_service_of(service).register_owner(owner)


def _owner_scope(owner: CacheOwner) -> str:
	"""配置 revision 的维度：站点按 `newapi:<site_id>`，其余按 family+auth_kind。"""
	if owner.family == 'newapi':
		return f'newapi:{owner.site_key}'
	return f'{owner.family}:{owner.auth_kind}'


def _revision_key(scope: str) -> str:
	"""配置 revision 的存储键（`newapi` 无 site 维度时归并到站点默认 scope）。"""
	return f'newapi:{scope}' if scope == 'newapi' else scope


def bump_config_revision(scope: str, service=None) -> int:
	"""配置**保存成功**时推进相关 revision（失败不调用 → 不当变更）。"""
	return _service_of(service).bump_config_revision(scope)


def config_revision(scope: str, service=None) -> int:
	return _service_of(service).config_revision(scope)


def invalidate_scope(scope: str, service=None) -> None:
	"""定向失效该 scope 下的全部已知 owner（账号删除/换身份/凭据变化时调用）。

	只影响本 scope：其他 owner 的有效缓存不受身份失配的连带影响。
	"""
	_service_of(service).invalidate_scope(scope)


def reset_owner_registry(service=None) -> None:
	"""清空 owner 登记与配置 revision（测试隔离用；缓存对象本身不动）。"""
	_service_of(service).reset_owner_registry()


def invalidate_sites(sites, service=None) -> None:
	"""保存站点成功后按站点定向失效（站点 id 列表来自保存结果，循环留在本模块）。"""
	_service_of(service).invalidate_sites(sites)


# ── 缓存访问的唯一一组方法（R02.4：所有路径共用，不保留 ref:id / ref|name 旁路）──


def _value_cache_key(owner, key_id) -> str:
	return f'{owner.digest()}:{key_id}'


def get_value(owner, key_id, service=None) -> str | None:
	"""取某个 owner 的已知明文；脱敏值（含 `*`）绝不当作完整值。"""
	return _service_of(service).get_value(owner, key_id)


def put_value(owner, key_id, value, service=None) -> bool:
	"""写入明文（owner 缺失或值是脱敏值时不写）。"""
	return _service_of(service).put_value(owner, key_id, value)


def get_list(owner, service=None) -> dict | None:
	"""按 owner 取列表缓存条目；未知/损坏/过期/归属矛盾/写盘失败后一律未命中。"""
	return _service_of(service).get_list(owner)


def put_list(owner, result: dict, service=None) -> bool:
	"""把成品列表写进缓存并落盘；返回落盘是否成功（失败会在本进程拒绝后续命中）。"""
	return _service_of(service).put_list(owner, result)


def invalidate_list(owner, service=None) -> bool:
	"""失效某个 owner 的列表缓存并落盘（create/delete 确认成功后先做这一步）。"""
	return _service_of(service).invalidate_list(owner)


def invalidate_key(owner, key_id, service=None) -> None:
	"""精确失效某个 owner 的某条明文。"""
	_service_of(service).invalidate_key(owner, key_id)


def invalidate_owner(owner, service=None) -> None:
	"""失效某个 owner 的列表与全部已知明文（身份/凭据变化时定向清理旧 owner）。"""
	_service_of(service).invalidate_owner(owner)


# ── 列表缓存条目校验 ────────────────────────────────────────────────────────


def _list_entry_usable(digest: str, entry, max_age, now: float) -> bool:
	"""条目是否可命中：版本/结构/TTL/归属（索引与 owner 摘要不得矛盾）。"""
	if not isinstance(entry, dict):
		return False
	owner = CacheOwner.from_json(entry.get('owner'))
	if owner is None or owner.digest() != digest:
		return False
	try:
		ts = float(entry.get('ts'))
	except (TypeError, ValueError):
		return False
	if max_age is not None and now - ts > max_age:
		return False
	result = entry.get('result')
	return isinstance(result, dict) and result.get('success') is True


class KeyCacheStore:
	"""密钥**列表**缓存的唯一持有方（`owner_digest` -> `{'ts','owner','result'}`）。

	密钥很少变（本界面的建/删会带 refresh 重列并回写），所以成功结果一直缓存，
	打开弹窗零上游请求；额度/最近使用这类会漂的字段想看新的就点刷新（refresh=True）。
	键是**归属摘要**（不是 `ref|账号名`）：ref 只是位置索引，账号增删后同一个 ref 会
	指向别的账号，摘要不同就当未命中。缓存里直接存**全量成品**；限流取不到全量时
	退化为脱敏列表，下次命中缓存会自动补取一次再回写。

	磁盘格式（R02.6）：`{"version":2,"entries":{owner_digest:{'ts','owner','result'}}}`。
	旧 `ref|name` 条目整条忽略（不按同名猜归属）；未知版本、缺元数据、损坏、
	索引与 owner 矛盾都算未命中。

	`persist_failed`：失效/写入落盘失败后置位，本进程拒绝命中（留明确诊断，
	不宣称已保证重启安全）。

	## 对象同一性（本类存在的理由）

	`items` 是**同一个 dict 对象**，从构造到进程结束都不替换：
	`load()` / `reset()` 一律就地 `clear()` + `update()`，绝不 `= {}`；
	`save()` 也是就地清理过期条目。这样「持有 `store.items` 的人」与「服务实际读写的
	缓存」不会分裂。迁移前的 `load_keys_list_cache()` 直接重绑模块全局，是 recon §9-1
	记录的最危险共享状态风险；本类把一个 app 的缓存所有权收敛成可证明的单份。

	`path` / `max_age` 通过组合层注入的属性现读（组合层传 lambda），
	因此测试改 `bs.KEYS_CACHE_FILE` 后服务立刻写到新路径，不需要重建 store。
	"""

	__slots__ = ('_path', '_max_age', 'items', 'persist_failed')

	def __init__(self, path, max_age: float):
		self._path = path
		self._max_age = max_age
		self.items: dict = {}
		self.persist_failed = False

	def path(self):
		"""缓存文件路径（现读注入项）。"""
		return self._path() if callable(self._path) else self._path

	def max_age(self) -> float:
		"""条目最大保留时长（秒）。"""
		return self._max_age() if callable(self._max_age) else self._max_age

	def load(self) -> None:
		"""启动时恢复列表缓存（与其它数据文件一样，读写都容错）。

		**就地**写入 `self.items`，不重新赋值 —— 这是修复的核心：迁移前这里
		`_keys_list_cache = data` 会把所有既有引用变成陈旧副本。
		只接受 v2 envelope；旧格式整条忽略（无法校验归属，不猜）。
		"""
		data = None
		try:
			data = json.loads(self.path().read_text(encoding='utf-8'))
		except Exception:
			data = None
		self.items.clear()
		self.persist_failed = False
		if data is None:
			return
		entries = data.get('entries') if isinstance(data, dict) else None
		if not isinstance(data, dict) or data.get('version') != KEYS_CACHE_FORMAT_VERSION or not isinstance(entries, dict):
			if data:
				print('[KEYS] keys_cache.json 为旧格式或未知版本，已整体失效（不按名字猜归属）')
			return
		now = time.time()
		for digest, entry in entries.items():
			if _list_entry_usable(str(digest), entry, self.max_age(), now):
				self.items[str(digest)] = entry

	def reset(self) -> None:
		"""清空缓存（测试与显式重置用）。就地 clear，对象同一性不变。"""
		self.items.clear()
		self.persist_failed = False

	def save(self) -> bool:
		"""落盘（v2 envelope）；先按 ts 清掉过期条目，防无限增长。

		返回是否写成功。失败时留诊断并置 `persist_failed`，本进程拒绝命中。
		继续使用原子 JSON 写入工具。
		"""
		try:
			now = time.time()
			max_age = self.max_age()
			for k in [k for k, v in self.items.items() if now - (v.get('ts') or 0) > max_age]:
				self.items.pop(k, None)
			from backend.storage import json_store

			json_store.atomic_write_json(
				self.path(), {'version': KEYS_CACHE_FORMAT_VERSION, 'entries': self.items}, indent=2
			)
			self.persist_failed = False
			return True
		except Exception as e:
			self.persist_failed = True
			print(f'[KEYS] 列表缓存写盘失败（本次失效未落盘，本进程将拒绝缓存命中）: {e}')
			return False

	def discard(self, digest: str) -> None:
		"""按归属摘要精确失效。"""
		self.items.pop(digest, None)


# 列表缓存的权威对象：所有者是**服务实例**，`items` 从创建到进程结束都不替换。
# 路径与容量用 lambda 现读（未 configure 时读 backend.config，未装为属性上的现读点）。
def _default_cache_path():
	from backend import config as cfg_mod

	return cfg_mod.KEYS_CACHE_FILE


class KeysService:
	"""一个 app 的密钥服务：列表/明文/会话/限流/归属状态的唯一持有方（R04-b）。

	**状态全在实例字段上**，不再散落成模块级全局：两个实例交错 `load/reset/flush`
	只碰自己的文件与自己的 dict（证据见 `tests/test_remediation_per_app_state.py`）。
	模块级同名名字（`keys_cache` / `_key_value_cache` / `_agentrouter_key_sessions` /
	`_keys_reveal_until` / `_keys_reveal_lock` / `_agentrouter_login_lock`）是
	**默认实例**字段的别名 —— 赋值，不是拷贝，永不重绑，因此既有调用方与测试夹具不变。

	`deps` 是组合层依赖集合（`configure(deps)` 在组装时写它）；未配置时为 None，
	取用点走模块默认实现。`cache_path` 可以是 `Path`，也可以是返回 `Path` 的可调用对象。
	"""

	def __init__(self, *, deps=None, cache_path=None, cache_max_age=KEYS_CACHE_MAX_AGE):
		self.deps = deps
		self.keys_cache = KeyCacheStore(cache_path if cache_path is not None else _default_cache_path, cache_max_age)
		# 明文 key 缓存：`{owner_digest}:{token_id}` -> key（纯内存，删除时按 owner+id 精确失效）
		self.key_value_cache: dict[str, str] = {}
		# agentrouter 会话缓存（登录结果的唯一保存者；TTL + login_binding + session_epoch）
		self.agentrouter_sessions: dict[str, dict] = {}
		# 限流熔断：按 scope 的时间戳（限流按 IP 计，不同站点独立）
		self.reveal_until: dict[str, float] = {}
		# 取全量串行锁：取全量会切 mihomo 出口，同时只允许一轮
		self.reveal_lock = asyncio.Lock()
		# 上游登录串行锁：登录接口按 IP 限流，串行 + 固定间隔
		self.login_lock = asyncio.Lock()
		# 每个 owner 的内存代次：确认成功的 create/delete 推进它，旧代次在途结果作废
		self.owner_cache_epoch: dict[str, int] = {}
		# 配置 revision：按 scope 计数（只有保存成功的配置写入才推进）
		self.config_revisions: dict[str, int] = {}
		# 已构造 owner 摘要 -> {'scope', 'owner'}（定向失效时按 scope 找旧 owner）
		self.known_owners: dict[str, dict] = {}
		# 共享资源租约（R04-c）：本实例借用的进程级资源句柄。None 时用进程默认租约。
		# **不保存 executor/池实例**（U-5）：每次提交由租约现读进程唯一池。
		self.lease = None
		# 出口轮换器工厂（R04-d）：**实例字段**而非模块函数覆盖。测试/组合层可注入替身；
		# 默认构造真实 `_KeysExitRotator`（绑定本实例的依赖）。
		self.exit_rotator_factory = None
		# 账号解析实现（R04-d）：**实例方法引用**而非模块函数覆盖。测试可注入替身；
		# None 时用本模块的 `resolve_key_ctx`（带本实例的 service 绑定）。
		self.resolve_key_ctx_impl = None

	# ── 共享资源租约（R04-c）───────────────────────────────────────────────

	def current_lease(self):
		"""当前共享资源租约（每次现读；不保存池/executor 实例）。"""
		if lease_infra.has_binding():
			return lease_infra.current_lease()
		if self.lease is not None:
			return self.lease
		return lease_infra.current_lease()

	# ── R04-d：可注入的两处（不再是入口对模块函数的覆盖）─────────────────────

	def make_exit_rotator(self):
		"""构造出口轮换器：注入的工厂优先，否则用真实 `_KeysExitRotator`（绑定本实例）。"""
		factory = self.exit_rotator_factory
		if factory is not None:
			return factory()
		return _KeysExitRotator(get_deps(self))

	def resolve(self, ref: str):
		"""解析账号引用（实例方法）：注入的实现优先，否则走本模块 `resolve_key_ctx`。"""
		impl = self.resolve_key_ctx_impl
		if impl is not None:
			return impl(ref)
		return resolve_key_ctx(ref, self)

	async def keys_list(self, req: dict) -> dict:
		"""`POST /api/keys/list` 的实例实现（路由直接调它）。"""
		return await _keys_list_impl(self, req)

	async def keys_create(self, req: dict) -> dict:
		"""`POST /api/keys/create` 的实例实现。"""
		return await _keys_create_impl(self, req)

	async def keys_delete(self, req: dict) -> dict:
		"""`POST /api/keys/delete` 的实例实现。"""
		return await _keys_delete_impl(self, req)

	# ── 归属代次与配置 revision ────────────────────────────────────────────

	def cache_epoch(self, owner) -> int:
		"""owner 当前的内存代次（owner 为 None 时恒为 0）。"""
		if owner is None:
			return 0
		return self.owner_cache_epoch.get(owner.digest(), 0)

	def advance_cache_epoch(self, owner) -> int:
		"""确认成功的 create/delete 推进该 owner 的代次，使旧代次在途结果全部作废。"""
		if owner is None:
			return 0
		digest = owner.digest()
		self.owner_cache_epoch[digest] = self.owner_cache_epoch.get(digest, 0) + 1
		return self.owner_cache_epoch[digest]

	def register_owner(self, owner) -> None:
		"""登记 owner 摘要与 scope，供配置保存后定向失效旧 owner（不覆盖已知信息）。"""
		if owner is None:
			return
		digest = owner.digest()
		entry = self.known_owners.get(digest)
		scope = _owner_scope(owner)
		if entry is None:
			self.known_owners[digest] = {'scope': scope, 'owner': owner}
		elif entry.get('scope') != scope:
			entry['scope'] = scope

	def bump_config_revision(self, scope: str) -> int:
		"""配置**保存成功**时推进相关 revision（失败不调用 → 不当变更）。"""
		key = _revision_key(scope)
		self.config_revisions[key] = self.config_revisions.get(key, 0) + 1
		return self.config_revisions[key]

	def config_revision(self, scope: str) -> int:
		return self.config_revisions.get(_revision_key(scope), 0)

	def invalidate_scope(self, scope: str) -> None:
		"""定向失效该 scope 下的全部已知 owner（账号删除/换身份/凭据变化时调用）。

		只影响本 scope：其他 owner 的有效缓存不受身份失配的连带影响。
		"""
		target = _revision_key(scope)
		for digest, entry in list(self.known_owners.items()):
			if entry.get('scope') != target:
				continue
			self.owner_cache_epoch[digest] = self.owner_cache_epoch.get(digest, 0) + 1
			self.keys_cache.items.pop(digest, None)
			for key in [k for k in self.key_value_cache if k.startswith(f'{digest}:')]:
				self.key_value_cache.pop(key, None)
			self.known_owners.pop(digest, None)
		self.keys_cache.save()

	def reset_owner_registry(self) -> None:
		"""清空 owner 登记与配置 revision（测试隔离用；缓存对象本身不动）。"""
		self.known_owners.clear()
		self.config_revisions.clear()
		self.owner_cache_epoch.clear()

	def invalidate_sites(self, sites) -> None:
		"""保存站点成功后按站点定向失效（站点 id 列表来自保存结果，循环留在本模块）。"""
		for site in sites or []:
			site_id = site.get('id') if isinstance(site, dict) else getattr(site, 'id', None)
			if not site_id:
				continue
			self.bump_config_revision(f'newapi:{site_id}')
			self.invalidate_scope(f'newapi:{site_id}')

	# ── 缓存访问的唯一一组方法（R02.4：所有路径共用，不保留 ref:id / ref|name 旁路）──

	def get_value(self, owner, key_id) -> str | None:
		"""取某个 owner 的已知明文；脱敏值（含 `*`）绝不当作完整值。"""
		if owner is None or key_id is None:
			return None
		value = self.key_value_cache.get(_value_cache_key(owner, key_id))
		if not value or '*' in value:
			return None
		return value

	def put_value(self, owner, key_id, value) -> bool:
		"""写入明文（owner 缺失或值是脱敏值时不写）。"""
		if owner is None or key_id is None or not value or '*' in value:
			return False
		self.key_value_cache[_value_cache_key(owner, key_id)] = value
		return True

	def get_list(self, owner) -> dict | None:
		"""按 owner 取列表缓存条目；未知/损坏/过期/归属矛盾/写盘失败后一律未命中。"""
		if owner is None or self.keys_cache.persist_failed:
			return None
		digest = owner.digest()
		entry = self.keys_cache.items.get(digest)
		if not _list_entry_usable(digest, entry, self.keys_cache.max_age(), time.time()):
			return None
		return entry

	def put_list(self, owner, result: dict) -> bool:
		"""把成品列表写进缓存并落盘；返回落盘是否成功（失败会在本进程拒绝后续命中）。"""
		if owner is None or not isinstance(result, dict) or not result.get('success'):
			return False
		stored = _deep_copy_json(result)
		for transient in ('warning', 'cached', 'cached_at'):
			stored.pop(transient, None)
		self.keys_cache.items[owner.digest()] = {
			'ts': time.time(),
			'owner': owner.as_json(),
			'result': stored,
		}
		return self.keys_cache.save()

	def invalidate_list(self, owner) -> bool:
		"""失效某个 owner 的列表缓存并落盘（create/delete 确认成功后先做这一步）。"""
		if owner is None:
			return True
		self.keys_cache.items.pop(owner.digest(), None)
		return self.keys_cache.save()

	def invalidate_key(self, owner, key_id) -> None:
		"""精确失效某个 owner 的某条明文。"""
		if owner is None or key_id is None:
			return
		self.key_value_cache.pop(_value_cache_key(owner, key_id), None)

	def invalidate_owner(self, owner) -> None:
		"""失效某个 owner 的列表与全部已知明文（身份/凭据变化时定向清理旧 owner）。"""
		if owner is None:
			return
		digest = owner.digest()
		self.keys_cache.items.pop(digest, None)
		for key in [k for k in self.key_value_cache if k.startswith(f'{digest}:')]:
			self.key_value_cache.pop(key, None)
		self.keys_cache.save()

	# ── 列表缓存 load / reset / flush ──────────────────────────────────────

	def load_keys_list_cache(self) -> None:
		"""恢复列表缓存（就地写入，绝不重绑定）。"""
		self.keys_cache.load()

	def save_keys_list_cache(self) -> None:
		"""列表缓存落盘（就地清理过期条目后原子写）。"""
		self.keys_cache.save()

	def reset_keys_list_cache(self) -> None:
		"""清空列表缓存（就地 clear，对象同一性不变）。"""
		self.keys_cache.reset()

	# ── agentrouter 会话缓存 ───────────────────────────────────────────────

	def current_session_epoch(self, name: str) -> str | None:
		"""当前缓存会话的 `session_epoch`（未建立/旧格式时 None → 不造 owner）。"""
		entry = self.agentrouter_sessions.get(name)
		if isinstance(entry, dict) and entry.get('version') == AGENTROUTER_SESSION_FORMAT_VERSION:
			epoch = entry.get('session_epoch')
			if isinstance(epoch, str) and epoch:
				return epoch
		return None

	def session_cache_payload(self) -> dict:
		"""会话缓存的落盘 envelope（v2：`{version, entries}`）。"""
		return {'version': AGENTROUTER_SESSION_FORMAT_VERSION, 'entries': dict(self.agentrouter_sessions)}

	def load_agentrouter_sessions(self, path=None) -> None:
		"""启动时恢复缓存的 agentrouter session，避免重启后的第一次查询打满登录限流。

		与列表缓存同样是**就地** `update()`，不重绑会话字典。
		路径由组合层注入（入口传自己的 `AGENTROUTER_SESSION_FILE`，使路径 patch 继续生效）。

		只接受 v2 envelope；旧格式（无 `login_binding`）**一次性整体失效**，不猜归属。
		这里只校验结构与有效期 —— `login_binding` 与实际配置的比对在**取用会话时**
		（`_agentrouter_session`）做，因为那才是真正接受 cookies/user_id 的地方。
		"""
		if path is None:
			return
		try:
			if not path.exists():
				return
			data = json.loads(path.read_text(encoding='utf-8'))
		except Exception as e:
			print(f'[AGENTROUTER] 读取 session 缓存失败: {e}')
			return
		entries = data.get('entries') if isinstance(data, dict) else None
		if not isinstance(data, dict) or data.get('version') != AGENTROUTER_SESSION_FORMAT_VERSION or not isinstance(entries, dict):
			if data:
				print('[AGENTROUTER] 旧格式 session 缓存缺少 login_binding，已整体失效（下次使用会重建）')
			return
		now = time.time()
		kept = {}
		for name, entry in entries.items():
			# 结构 + TTL：binding 只在这里做「存在且是字符串」的检查，取用时才与配置比对。
			if _session_entry_usable(entry, entry.get('login_binding') if isinstance(entry, dict) else None, now):
				kept[str(name)] = entry
		self.agentrouter_sessions.update(kept)
		if kept:
			print(f'[AGENTROUTER] 恢复了 {len(kept)} 个 session 缓存')


# ── 默认实例（当前组合层使用的 app 服务）────────────────────────────────────
# 模块级名字是默认实例字段的**别名**（同一对象，永不重绑），既有调用方/夹具不变。
_default = KeysService(cache_path=_default_cache_path)

keys_cache = _default.keys_cache
_key_value_cache: dict[str, str] = _default.key_value_cache
# 明文缓存的权威持有方就是服务实例；组合层只保留同名**别名**便于既有测试读写。
key_value_cache = _key_value_cache
_agentrouter_key_sessions: dict[str, dict] = _default.agentrouter_sessions
_keys_reveal_until: dict[str, float] = _default.reveal_until
_keys_reveal_lock = _default.reveal_lock
_agentrouter_login_lock = _default.login_lock


def load_keys_list_cache() -> None:
	"""恢复列表缓存（就地写入，绝不重绑定）。"""
	_default.load_keys_list_cache()


def save_keys_list_cache() -> None:
	"""列表缓存落盘（就地清理过期条目后原子写）。"""
	_default.save_keys_list_cache()


def reset_keys_list_cache() -> None:
	"""清空列表缓存（就地 clear，对象同一性不变）。"""
	_default.reset_keys_list_cache()


def build_keys_service(data_dir, *, deps=None, lease=None) -> KeysService:
	"""按 app 数据根构造独立的密钥服务实例（状态与默认实例完全隔离）。

	`deps` 不传时用模块默认实现（纯服务单测场景）；组合层组装时传 `KeyDeps`。
	`lease` 是该 app 借用的共享资源租约（R04-c）；不传时用进程默认租约。
	"""
	from pathlib import Path

	service = KeysService(deps=deps, cache_path=Path(data_dir) / 'keys_cache.json')
	service.lease = lease
	return service


# ── 组合层注入（PY-04）───────────────────────────────────────────────────────
# 入口在组装阶段调用 `configure(deps)` 一次。所有取用点都是**可调用对象**，
# 逐次求值，不做值快照。未配置时（本模块单测、纯 provider 场景）用模块默认兜底。
# 依赖本身是**默认实例**的字段（`_default.deps`），不是模块级全局。
# R04-a U-1：迁移前的 `owner` 参数与 `_owner_attr`/`keys_list_cache_items` 回读链
# 在生产路径上恒为空转（唯一调用点传 `_owner` 自身），已按证据删除。


class KeyDeps:
	"""密钥服务的外部依赖集合（组合层注入，测试可独立构造）。

	字段全部是**可调用对象**（取用时现读），不是导入期快照：

	- `keys_cache_path`        列表缓存文件路径
	- `load_token_accounts`    `new_accounts_config.json`（PAT 桶）
	- `load_cookie_accounts`   `saved_config.json` 的 accounts（cookie 桶）
	- `load_login_accounts`    `agentrouter_accounts.json`（账密桶）
	- `get_newapi_site`        站点注册表
	- `load_site_accounts`     某站点的账号文件
	- `waf_cookies_if_needed`  WAF 预热（联网）
	- `anyrouter_request`      anyrouter 请求发送点
	- `anyrouter_block_reason` anyrouter 拦截判定
	- `newapi_request`         通用站点请求发送点
	- `proxied_newapi_request` 通用站点一次性代理请求
	- `newapi_headers`         通用站点认证头
	- `lease` / `run` / `submit` 共享资源租约（§R06.3）：不缓存 executor，
	  每次提交由租约现读进程唯一上游池
	- `mihomo_controller` / `mihomo_call` / `query_egress_ip` / `select_node` /
	  `mihomo_node_skip` / `mihomo_group`  出口轮换所需的本机控制器读取与探测
	- `in_rotation`            另一个轮换流程是否正在跑（跑着就不能切节点）
	- `agentrouter_session_io` 登录所需的 Session 取用 / 线程池 / 落盘
	"""

	__slots__ = (
		'keys_cache_path',
		'load_token_accounts',
		'load_cookie_accounts',
		'load_login_accounts',
		'get_newapi_site',
		'load_site_accounts',
		'waf_cookies_if_needed',
		'anyrouter_request',
		'anyrouter_block_reason',
		'newapi_request',
		'proxied_newapi_request',
		'newapi_headers',
		'lease',
		'_run_override',
		'_submit_override',
		'mihomo_controller',
		'mihomo_call',
		'query_egress_ip',
		'select_node',
		'mihomo_node_skip',
		'mihomo_group',
		'in_rotation',
		'agentrouter_session_io',
		'login_session',
	)

	def __init__(
		self,
		keys_cache_path=None,
		load_token_accounts=None,
		load_cookie_accounts=None,
		load_login_accounts=None,
		get_newapi_site=None,
		load_site_accounts=None,
		waf_cookies_if_needed=None,
		anyrouter_request=None,
		anyrouter_block_reason=None,
		newapi_request=None,
		proxied_newapi_request=None,
		newapi_headers=None,
		lease=None,
		run=None,
		submit=None,
		mihomo_controller=None,
		mihomo_call=None,
		query_egress_ip=None,
		select_node=None,
		mihomo_node_skip=None,
		mihomo_group=None,
		in_rotation=None,
		agentrouter_session_io=None,
		login_session=None,
	):
		self.keys_cache_path = keys_cache_path or _default_cache_path
		self.load_token_accounts = load_token_accounts or accounts_repo.load_token_accounts
		self.load_cookie_accounts = load_cookie_accounts or accounts_repo.load_cookie_accounts
		self.load_login_accounts = load_login_accounts or accounts_repo.load_login_accounts
		self.get_newapi_site = get_newapi_site or sites_repo.get_newapi_site
		self.load_site_accounts = load_site_accounts or sites_repo.load_newapi_accounts
		# 以下默认 None：未注入时对应功能走「不可用」分支（读取函数保持基线的显式报错）。
		self.waf_cookies_if_needed = waf_cookies_if_needed
		self.anyrouter_request = anyrouter_request
		self.anyrouter_block_reason = anyrouter_block_reason
		self.newapi_request = newapi_request
		self.proxied_newapi_request = proxied_newapi_request
		self.newapi_headers = newapi_headers or newapi_provider.headers_for
		# **不再缓存 executor 值**（R04-c，U-5）：本服务只持「共享资源租约句柄」，
		# 每次提交都由租约现读进程唯一上游池（`backend.infra.lease`），池关停/重建后
		# 不会继续用旧池（`RuntimeError: cannot schedule new futures after shutdown`）。
		# `lease` 为 None 时用进程默认租约（`backend.infra.lease.default_lease()`）。
		self.lease = lease
		self._run_override = run
		self._submit_override = submit
		self.mihomo_controller = mihomo_controller
		self.mihomo_call = mihomo_call
		self.query_egress_ip = query_egress_ip
		self.select_node = select_node
		self.mihomo_node_skip = mihomo_node_skip
		self.mihomo_group = mihomo_group
		self.in_rotation = in_rotation
		self.agentrouter_session_io = agentrouter_session_io
		# 组合层的 agentrouter 登录实现（入口 `_agentrouter_session`，测试替换点）。
		# None 时用本模块实现。
		self.login_session = login_session

	def current_lease(self):
		"""当前共享资源租约（每次现读；不保存池/executor 实例）。"""
		if self.lease is not None:
			return self.lease
		return lease_infra.current_lease()

	def run(self, operation_id: str, fn, *args):
		"""经租约在共享池上跑一次同步工作（async；等待者取消不代表 worker 完成）。"""
		if self._run_override is not None:
			return self._run_override(operation_id, fn, *args)
		return lease_infra.run(self.current_lease(), operation_id, fn, *args)

	def submit(self, operation_id: str, fn, *args):
		"""经租约提交一次同步工作，返回**原始** Future（登记在租约上）。"""
		if self._submit_override is not None:
			return self._submit_override(operation_id, fn, *args)
		return lease_infra.submit(self.current_lease(), operation_id, fn, *args)


class AgentrouterSessionIO:
	"""agentrouter 登录所需的三件事（都要联网/落盘，故显式注入）。

	- `get_session(key, proxies)`：取 curl_cffi Session（组合层兼容访问器，测试替换点）
	- `run_in_pool(fn)`：经共享资源租约在上游线程池执行同步请求
	- `save_sessions()`：把会话缓存落盘
	- `session_scope`：Session 缓存键的租约/认证上下文（R06.3：防残留 cookie 串 app/账号）
	"""

	__slots__ = ('get_session', 'run_in_pool', 'save_sessions', 'session_scope')

	def __init__(self, get_session=None, run_in_pool=None, save_sessions=None, session_scope=''):
		self.get_session = get_session
		self.run_in_pool = run_in_pool
		self.save_sessions = save_sessions
		self.session_scope = session_scope


def configure(deps: KeyDeps | None = None, *, service: KeysService | None = None) -> KeysService:
	"""组装时显式注入依赖到**指定的服务实例**（默认实例）。

	`deps` 交给服务实例（组合层当前使用的 app 服务）：路径现读点换成
	`deps.keys_cache_path`，改路径立刻生效。R04-a U-1 已证明迁移前的 `owner`
	参数在生产中恒为 `None`（唯一调用点传的是 `keys_service._owner` 自身），
	`_owner_attr` / `keys_list_cache_items` 的回读分支从未执行 —— 已按证据删除
	该参数与回读链，不再保留「按入口模块名回读缓存」的空转机制。
	"""
	target = service if service is not None else _default
	target.deps = deps if deps is not None else KeyDeps()
	# 注入路径后重新绑定 cache 的现读点：路径与容量都从 deps 取，改路径立刻生效。
	target.keys_cache._path = target.deps.keys_cache_path
	return target


def get_deps(service: KeysService | None = None) -> KeyDeps:
	"""当前生效的依赖；未配置时返回一份模块默认实现。"""
	target = service if service is not None else _default
	if target.deps is not None:
		return target.deps
	return KeyDeps()


# agentrouter 只能账号密码登录，而**登录接口按出口 IP 限流，打满会连续返回 429（空响应体）**
# ——2026-08-17 实测：半小时内约 60 次登录就被限住了。所以 session 必须缓存复用，
# 并落盘到 AGENTROUTER_SESSION_FILE：不落盘的话每次重启服务后的第一次查询就是 18 次登录，
# 稳定把自己打进限流。TTL 给足（session 本身有效期远长于此），过期或失效时自动重登。
# 状态本身在 `KeysService.agentrouter_sessions` / `.login_lock`（模块级别名在下方）。
AGENTROUTER_SESSION_TTL = 6 * 3600


def _session_entry_usable(entry, binding, now: float) -> bool:
	"""会话条目是否可用：版本/结构/有效期，且 `login_binding` 与当前配置一致。

	旧条目（缺 `login_binding` / `session_epoch`）一律不可用 —— 一次性失效后重登。
	"""
	if not isinstance(entry, dict):
		return False
	if entry.get('version') != AGENTROUTER_SESSION_FORMAT_VERSION:
		return False
	if not isinstance(entry.get('login_binding'), str) or entry['login_binding'] != binding:
		return False
	if not isinstance(entry.get('session_epoch'), str) or not entry['session_epoch']:
		return False
	if not isinstance(entry.get('cookies'), dict):
		return False
	if not entry.get('user_id'):
		return False
	try:
		expires = float(entry.get('expires') or 0)
	except (TypeError, ValueError):
		return False
	return expires > now


def current_session_epoch(name: str, service=None) -> str | None:
	"""当前缓存会话的 `session_epoch`（未建立/旧格式时 None → 不造 owner）。"""
	return _service_of(service).current_session_epoch(name)


def session_cache_payload(service=None) -> dict:
	"""会话缓存的落盘 envelope（v2：`{version, entries}`）。"""
	return _service_of(service).session_cache_payload()


def load_agentrouter_sessions(path=None, service=None) -> None:
	"""启动时恢复缓存的 agentrouter session（见 `KeysService.load_agentrouter_sessions`）。"""
	_service_of(service).load_agentrouter_sessions(path)


def save_agentrouter_sessions(path=None, service=None) -> None:
	"""把会话缓存落盘（写盘动作与路径由组合层注入）。"""
	io = get_deps(service).agentrouter_session_io
	if io is not None and io.save_sessions is not None:
		io.save_sessions()
		return
	if path is None:
		return
	try:
		from backend.storage import json_store

		json_store.atomic_write_json(path, session_cache_payload(), indent=2)
	except Exception as e:
		print(f'[AGENTROUTER] 保存 session 缓存失败: {e}')


class KeyCtx:
	"""一个账号的密钥操作上下文：request 闭包封装了该账号怎么发请求，上层不用关心类型。

	`owner` 是**内部归属快照**（`CacheOwner`，R02）：只授权复用「当前本地解析与请求
	上下文一致」的缓存，不是新的 HTTP 字段。`config_snapshot` / `identity_recheck`
	只由 `resolve_key_ctx` 设置，用于在途复核（每个 await 后按当前 ref 重新定位比较）。
	"""

	def __init__(
		self,
		ref: str,
		name: str,
		provider: str,
		request,
		quota_per_unit: int = 500000,
		proxied_request=None,
		owner: CacheOwner | None = None,
		config_snapshot: tuple | None = None,
		identity_recheck: bool = False,
		revision: int | None = None,
		service=None,
	):
		self.ref = ref
		self.name = name
		self.provider = provider
		self.request = request
		self.quota_per_unit = quota_per_unit or 500000
		# 走 mihomo 出口的备用请求（签名同 request）。取全量 key 撞「按出口 IP 限流」时
		# 靠它换出口重试；None 表示该类账号没有可轮换的通道。
		self.proxied_request = proxied_request
		self.owner = owner
		self.config_snapshot = config_snapshot
		self.identity_recheck = bool(identity_recheck)
		self.revision = revision
		# R04-d：本上下文绑定的密钥服务实例（缓存/代次/revision 都归它）。
		# None 时退回模块默认实例（纯单测/旧调用方）。
		self.service = service


# 在途复核的三种状态（R02.4.3）。
FLOW_OK = 'ok'
FLOW_STALE_EPOCH = 'stale_epoch'
FLOW_IDENTITY_CHANGED = 'identity_changed'


def _flow_state(ctx: KeyCtx, start_epoch: int) -> str:
	"""按当前 `ref` 复核这次流程是否还能输出/写回。

	只使用 `ref.locate`、当前配置快照和已绑定的 `session_epoch`：
	**不**再调用 `resolve_key_ctx`、不再登录、不再做 WAF 准备。
	"""
	owner = getattr(ctx, 'owner', None)
	service = getattr(ctx, 'service', None)
	if owner is None:
		return FLOW_OK
	if _cache_epoch(owner, service) != start_epoch:
		return FLOW_STALE_EPOCH
	# 本地配置 revision（保存成功才推进；保存失败不当变更）。
	start_revision = getattr(ctx, 'revision', None)
	if start_revision is not None and config_revision(_owner_scope(owner), service) != start_revision:
		return FLOW_IDENTITY_CHANGED
	if getattr(ctx, 'identity_recheck', False):
		located, error = _locate_ref(ctx.ref, service=service)
		if error is not None or located is None:
			return FLOW_IDENTITY_CHANGED
		if _config_snapshot(located) != getattr(ctx, 'config_snapshot', None):
			return FLOW_IDENTITY_CHANGED
		if owner.session_epoch is not None and current_session_epoch(ctx.name, service) != owner.session_epoch:
			return FLOW_IDENTITY_CHANGED
	return FLOW_OK


def _identity_changed_result(ctx: KeyCtx) -> dict:
	"""账号配置变化时的单账号失败形状：不含任何密钥。

	展示信息按**当前上下文**重建（ref 仍能定位时用当前账号的 name/provider）；
	ref 已无法定位（账号被删）时退回请求发起时的展示值。
	"""
	name, provider = ctx.name, ctx.provider
	located, error = _locate_ref(ctx.ref, service=getattr(ctx, 'service', None))
	if error is None and located is not None:
		name, provider = located.name, located.provider
	return {
		'ref': ctx.ref,
		'name': name,
		'provider': provider,
		'success': False,
		'error': IDENTITY_CHANGED_MESSAGE,
	}


def _replace_with_identity_error(acc: dict, ctx: KeyCtx) -> None:
	"""就地把一条已产出的账号结果替换成「配置已变化」失败形状（不保留旧 keys）。"""
	acc.clear()
	acc.update(_identity_changed_result(ctx))


def _append_warning(existing, message: str) -> str:
	"""把一条诊断追加进 warning（保持既有 warning 语义：单个字符串）。"""
	return f'{existing}；{message}' if existing else message


async def _agentrouter_session(account: LoginAccountItem, force: bool = False, service=None) -> tuple[dict, str]:
	"""登录 agentrouter 换 session cookie，带缓存。返回 (cookies, user_id)

	缓存的意义不只是快：登录接口按 IP 限流，而 agentrouter「登录即签到」——
	复用 session 既少打限流，也避免查余额时顺带触发签到。

	**先校验归属再接受 cookies/user_id**（R02.3）：持久条目必须版本正确、带
	`login_binding`、与当前 domain/login_path/username/password 一致且未过期；
	display name 不是唯一键。`force=True` 同样遵守绑定：绑定不一致/过期/旧格式
	一律先失效，绝不把旧会话的 user_id 交给新身份。

	联网动作（Session 取用 / 线程池 / 落盘）由组合层注入，因此测试替换入口的
	`_get_cffi_session`、`AGENTROUTER_SESSION_FILE` 依然拦得住真实调用链；线程提交经共享资源
	租约（`KeyDeps.run`），不再有池/executor 快照。
	"""
	svc = _service_of(service)
	binding = agentrouter_login_binding(account.domain, account.login_path, account.username, account.password)
	sessions = svc.agentrouter_sessions
	cached = sessions.get(account.name)
	if not _session_entry_usable(cached, binding, time.time()):
		if cached is not None:
			# 缺绑定/过期/未知版本/不匹配：一次性失效，走既有会话获取流程。
			sessions.pop(account.name, None)
		cached = None
	if not force and cached is not None:
		return cached['cookies'], cached['user_id']

	deps = get_deps(svc)
	io = deps.agentrouter_session_io or AgentrouterSessionIO()

	async def _request_login():
		def _do():
			# 登录的连接池 key 必须带出口代数（入口 `_ar_session_key` 的语义，代数归
			# `backend.infra.http` 唯一持有）：mihomo 换节点不会断掉已建好的 keep-alive
			# 隧道，不带代数就会继续从旧出口登录，而登录接口正是**按出口 IP 限流**的
			# —— 轮换形同虚设、WAF 预算集中打在一个 IP 上（迁移前此处就是带代数的 key）。
			# R06.3：键还带租约/账号上下文（scope），残留 cookie 不会跨 app/账号复用。
			get_session = io.get_session or http_infra.get_session
			scope = f'{io.session_scope}|{account.username}' if io.session_scope else ''
			sess = get_session(http_infra.session_key('agentrouter-keys', scope), account.proxies)
			resp = sess.post(
				f'{account.domain}{account.login_path}',
				json={'username': account.username, 'password': account.password},
				timeout=15,
			)
			return resp, dict(sess.cookies)

		if io.run_in_pool is not None:
			return await io.run_in_pool(_do)
		return _do()

	# 登录接口按 IP 限流，串行 + 间隔，别让批量操作把窗口打满
	async with svc.login_lock:
		resp, jar = await _request_login()
		await asyncio.sleep(1.5)
	# 429 的响应体是空的，直接 resp.json() 会抛 JSONDecodeError，
	# 报出来是「Expecting value: line 1 column 1」这种看不懂的错 —— 必须先认出限流。
	if resp.status_code == 429:
		raise RuntimeError('登录被站点限流（429），请等几分钟再试')
	if resp.status_code != 200:
		raise RuntimeError(f'登录失败: HTTP {resp.status_code}')
	try:
		data = resp.json()
	except Exception:
		raise RuntimeError(f'登录响应不是 JSON（HTTP {resp.status_code}）') from None
	if not data.get('success'):
		raise RuntimeError(f'登录失败: {data.get("message", "Unknown")}')
	user_id = str((data.get('data') or {}).get('id') or '')
	if not user_id:
		raise RuntimeError('登录成功但没拿到 user id')
	# 保存会话前复查账号配置（登录等待期间可能被删/换身份/改凭据）。
	guard = _identity_guard.get()
	if guard is not None and not guard():
		raise AccountIdentityChanged(IDENTITY_CHANGED_MESSAGE)
	svc.agentrouter_sessions[account.name] = {
		'version': AGENTROUTER_SESSION_FORMAT_VERSION,
		'cookies': jar,
		'user_id': user_id,
		'expires': time.time() + AGENTROUTER_SESSION_TTL,
		'login_binding': binding,
		'session_epoch': secrets.token_hex(16),
	}
	_save_session_cache(svc)
	return jar, user_id


def _save_session_cache(service=None) -> None:
	"""落盘会话缓存。

	组合层注入的 `save_sessions` 回调优先（入口的回调会按自己的模块级路径写，patch 生效）；
	未注入时退回本模块的 `save_agentrouter_sessions`（用 backend.config 的默认路径）。
	"""
	svc = _service_of(service)
	io = get_deps(svc).agentrouter_session_io
	if io is not None and io.save_sessions is not None:
		io.save_sessions()
		return
	save_agentrouter_sessions(service=svc)


def _drop_session_for_changed_identity(account, deps, service=None) -> None:
	"""身份已变时丢弃刚保存的、属于**旧身份**的会话条目（更新的条目不动）。"""
	svc = _service_of(service)
	sessions = svc.agentrouter_sessions
	entry = sessions.get(account.name)
	if not isinstance(entry, dict):
		return
	endpoint = locations_repo.prepare_agentrouter_account(account, deps)
	binding = agentrouter_login_binding(endpoint.domain, endpoint.login_path, endpoint.username, endpoint.password)
	if entry.get('login_binding') == binding:
		sessions.pop(account.name, None)
		_save_session_cache(svc)


async def resolve_key_ctx(ref: str, service=None) -> tuple[KeyCtx | None, str | None]:
	"""把前端的账号引用（token:3 / cookie:0 / login:2 / site:tabitoken:0）解析成 KeyCtx。

	R04-d：`service` 是当前 app 的密钥服务实例（缓存/代次/session 都归它）；
	不传时用模块默认实例（纯单测与旧调用方）。HTTP 路由经 `app.state` 上的服务实例调用。

	格式与前端账号卡的 `_ref` 完全一致，这样前端不用再维护第二套寻址方式。

	网络无关的**定位**在 `backend.repositories.ref.locate()`（PY-02）：解析形状、算下标、
	取出账号记录与 provider 标签。这里只保留**联网上下文准备**（WAF 预热、上游会话换取、
	请求闭包构造），错误文案与顺序与基线逐字一致。各桶读取函数经 `KeyDeps` 传入入口的
	模块级名字，使既有的 monkeypatch 仍能拦截真实调用链。

	同时构造 `CacheOwner` 归属快照（R02.2）：身份来源不足时 owner 为 None，
	调用方按「不复用缓存」处理，绝不造默认 owner。
	"""
	svc = _service_of(service)
	deps = get_deps(svc)
	located, error = _locate_ref(ref, deps, svc)
	if error is not None:
		return None, error
	kind = located.kind
	account = located.account

	if kind in (ref_repo.KIND_TOKEN, ref_repo.KIND_COOKIE):
		snapshot = _config_snapshot(located)
		waf = await deps.waf_cookies_if_needed() if deps.waf_cookies_if_needed is not None else {}
		# WAF 预热 await 之后按当前 ref 重查账号配置，再用**当前**记录构造上下文。
		located, changed = _recheck_located(ref, snapshot, deps, svc)
		if changed is not None:
			return None, changed
		account = located.account
		headers, cookies = locations_repo.anyrouter_key_headers(kind, account, located.site, waf, deps)
		if headers is None:
			return None, f'未知的账号类型：{ref}'

		async def _req(method, path, json_body=None, _h=headers, _c=cookies):
			resp = await deps.anyrouter_request(method, locations_repo.api_url(path), _h, cookies=_c, json_body=json_body)
			blocked = deps.anyrouter_block_reason(resp) if deps.anyrouter_block_reason is not None else None
			if blocked:
				raise RuntimeError(blocked[1])
			return resp

		owner = _owner_for_located(located, service=svc)
		return KeyCtx(
			ref, account.name, ref_repo.PROVIDER_ANYROUTER, _req,
			owner=owner, config_snapshot=snapshot, identity_recheck=True,
			revision=_revision_of(owner, svc), service=svc,
		), None

	if kind == ref_repo.KIND_LOGIN:
		snapshot = _config_snapshot(located)
		guard_token = _identity_guard.set(_make_identity_guard(ref, snapshot, deps, svc))
		try:
			if deps.login_session is not None:
				# 组合层注入的登录实现（入口的 `_agentrouter_session` 名字，测试替换点）。
				cookies, user_id = await deps.login_session(account)
			else:
				cookies, user_id = await _agentrouter_session(
					locations_repo.prepare_agentrouter_account(account, deps), service=svc,
				)
		except AccountIdentityChanged:
			return None, IDENTITY_CHANGED_MESSAGE
		except Exception as e:
			return None, f'{account.name}: {e}'
		finally:
			_identity_guard.reset(guard_token)
		# 登录 await 返回后重查账号配置，再创建 KeyCtx（不能拿旧身份的会话给新身份造 owner）。
		located, changed = _recheck_located(ref, snapshot, deps, svc)
		if changed is not None:
			_drop_session_for_changed_identity(account, deps, svc)
			return None, changed
		account = locations_repo.prepare_agentrouter_account(located.account, deps)
		epoch = current_session_epoch(account.name, svc)
		headers = locations_repo.agentrouter_key_headers(account, user_id)

		async def _agentrouter_do(method, path, json_body=None, _h=headers, _c=cookies):
			def _do():
				io = deps.agentrouter_session_io or AgentrouterSessionIO()
				# R06.3：请求 Session 的 key 带租约/账号上下文（防残留 cookie 跨账号复用）
				scope = f'{io.session_scope}|{account.username}' if io.session_scope else ''
				key = http_infra.session_key('agentrouter-keys-req', scope) if scope else 'agentrouter-keys-req'
				sess = io.get_session(key, account.proxies)
				return sess.request(
					method.upper(), f'{account.domain}{path}', headers=_h, cookies=_c, json=json_body, timeout=20
				)

			# 经租约提交（R04-c，U-5）：不再缓存 executor 值；租约每次现读进程唯一池，
			# 池关停/重建后不会继续用旧池。
			return await deps.run(f'keys:agentrouter:{account.name}', _do)

		owner = _owner_for_located(located, session_epoch=epoch, principal=user_id, service=svc)
		return KeyCtx(
			ref, account.name, ref_repo.PROVIDER_AGENTROUTER, _agentrouter_do,
			owner=owner, config_snapshot=snapshot, identity_recheck=True,
			revision=_revision_of(owner, svc), service=svc,
		), None

	if kind == ref_repo.KIND_SITE:
		site: NewapiSite = located.site
		snapshot = _config_snapshot(located)
		headers = deps.newapi_headers(site, account)

		async def _req(method, path, json_body=None, _s=site, _h=headers):
			return await deps.newapi_request(_s, method, path, _h, json_body=json_body)

		async def _proxied(method, path, json_body=None, _s=site, _h=headers):
			return await deps.proxied_newapi_request(_s, method, path, _h, json_body=json_body)

		owner = _owner_for_located(located, service=svc)
		return KeyCtx(
			ref, account.name, site.label, _req, site.quota_per_unit, proxied_request=_proxied,
			owner=owner, config_snapshot=snapshot, identity_recheck=True,
			revision=_revision_of(owner, svc), service=svc,
		), None

	# `locate()` 已对所有未知类型返回错误，这里保留兜底分支以维持与基线一致的错误文案。
	return None, f'未知的账号类型：{ref}'


def _parse_token_items(data) -> list[dict]:
	"""列表响应有两种形态：旧版 data 直接是数组，新版是 {page,page_size,total,items}"""
	if isinstance(data, dict):
		return data.get('items') or []
	if isinstance(data, list):
		return data
	return []


def _token_row(t: dict, unit: int) -> dict:
	"""把上游的令牌对象整理成前端要展示的字段。额度按站点的 quota_per_unit 换算成美元。"""
	key = t.get('key') or ''
	return {
		'id': t.get('id'),
		'name': t.get('name') or '',
		'key': key,
		'masked': '*' in key,
		'status': t.get('status'),
		'unlimited_quota': bool(t.get('unlimited_quota')),
		'remain_quota': round((t.get('remain_quota') or 0) / unit, 2),
		'used_quota': round((t.get('used_quota') or 0) / unit, 2),
		'expired_time': t.get('expired_time'),
		'created_time': t.get('created_time'),
		'accessed_time': t.get('accessed_time'),
		'group': t.get('group') or '',
		'model_limits_enabled': bool(t.get('model_limits_enabled')),
		'model_limits': t.get('model_limits') or '',
		'allow_ips': t.get('allow_ips') or '',
	}


async def reveal_key_values(ctx: KeyCtx, rows: list[dict], request=None, guard=None) -> str | None:
	"""把脱敏的 key 换成全量值（就地改 rows）。返回警告文案，None 表示全部拿到。

	默认走 ctx.request（与该账号平时一致的通道）；`request=` 可注入别的出口 ——
	撞限流轮换时传 ctx.proxied_request，让这次请求经 mihomo 的新出口出去。
	优先用 `POST /api/token/batch/keys` —— 一次请求拿一个账号的全部 key，
	而它和逐个取的 `POST /api/token/{id}/key` 共享同一个 20 次/20 分钟/IP 的配额，
	所以账号多的时候「批量」是唯一可行的方式。

	**不会导出脱敏值**：拿不到全量时保持 `masked=True` 与原脱敏字符串，只给 warning。
	写入的明文只进**当前 owner** 的缓存；`guard()` 返回 False（代次/身份已变）时不再写回。
	上游写操作（create/delete）在本模块内没有任何重试，本阶段也不新增。
	"""
	req = request or ctx.request
	owner = getattr(ctx, 'owner', None)
	svc = getattr(ctx, 'service', None)
	need = []
	for r in rows:
		if not r['masked']:
			continue
		cached = get_value(owner, r['id'], svc)
		if cached:
			r['key'], r['masked'] = cached, False
		else:
			need.append(r)
	if not need:
		return None

	ids = [r['id'] for r in need if r['id'] is not None]

	def _cache_ok() -> bool:
		return guard is None or guard()

	try:
		resp = await req('POST', '/api/token/batch/keys', {'ids': ids})
	except Exception as e:
		return f'取完整密钥失败：{e}'
	if resp.status_code == 429:
		return '站点限流（取密钥 20 次/20 分钟），请稍后再试'
	if resp.status_code in (401, 403):
		# 认证问题重试也没用，别掉进下面「没有 batch 端点」的逐个取兜底（tb0 实测：
		# access_token 失效时 batch 与逐个全 401，最后报成「N 个密钥未取到完整值」，看不出根因）
		try:
			msg = resp.json().get('message') or f'HTTP {resp.status_code}'
		except Exception:
			msg = f'HTTP {resp.status_code}'
		return f'取完整密钥失败：{msg}（该账号的 access_token 可能已失效，请更新后重试）'
	if resp.status_code == 200:
		try:
			data = resp.json()
		except Exception:
			data = {}
		if data.get('success'):
			keys = (data.get('data') or {}).get('keys') or {}
			missing = 0
			for r in need:
				full = keys.get(str(r['id'])) or keys.get(r['id'])
				if full:
					r['key'], r['masked'] = full, False
					if _cache_ok():
						put_value(owner, r['id'], full, svc)
				else:
					missing += 1
			return f'{missing} 个密钥未取到完整值' if missing else None
		return f'取完整密钥失败：{data.get("message") or "Unknown"}'

	# 旧版本可能没有 batch 端点，退回逐个取。同样吃 20 次/20 分钟的配额，
	# 所以只在密钥不多时才走，免得一个账号就把配额耗光。
	if len(need) > 5:
		return f'该站点不支持批量取密钥，且待取 {len(need)} 个超过单账号上限，请逐个查看'
	failed = 0
	for r in need:
		try:
			one = await req('POST', f'/api/token/{r["id"]}/key')
			full = ((one.json() or {}).get('data') or {}).get('key') if one.status_code == 200 else None
		except Exception:
			full = None
		if full:
			r['key'], r['masked'] = full, False
			if _cache_ok():
				put_value(owner, r['id'], full, svc)
		else:
			failed += 1
	return f'{failed} 个密钥未取到完整值' if failed else None


def _stored_list_copy(result: dict) -> dict:
	"""缓存里存的形状：深拷贝并去掉瞬态字段（warning/cached/cached_at 不落盘）。"""
	stored = _deep_copy_json(result)
	for transient in ('warning', 'cached', 'cached_at'):
		stored.pop(transient, None)
	return stored


async def list_account_keys(ctx: KeyCtx, refresh: bool = False, reveal: bool = True) -> dict:
	"""列出一个账号的密钥；reveal=True（默认）顺手把脱敏的 key 换成全量（前端要直接展示完整密钥）。

	取全量走 `reveal_key_values`（值另进明文缓存），拿到后把**全量成品**写进列表缓存，
	之后打开弹窗、复制都零上游请求；限流拿不到时保持脱敏并带 `warning`，
	下次命中缓存还会自动补取一次再回写。
	keys_list 端点传 reveal=False —— 取全量是 20 次/20 分钟/IP 的限流资源且**跨账号共享**，
	由端点层的 `_reveal_accounts` 统一协调（小批推进 + 撞限流自动换出口）；
	单账号调用方（建/删后重列）保持默认 True。
	refresh=False 且有缓存时直接回缓存，结果带 `cached_at` 供前端标注时间。

	缓存命中/写回都按 `ctx.owner` 归属：**每个 await 之后、写回之前、最终输出之前**
	按当前 `ref` 复核（`_flow_state`），不一致就丢弃结果并返回单账号失败形状。

	**分页保持现状**：只请求 `p=1&page_size=100`，不因为拆分阶段而悄悄拉全量或扩页。
	"""
	base = {'ref': ctx.ref, 'name': ctx.name, 'provider': ctx.provider}
	owner = getattr(ctx, 'owner', None)
	svc = getattr(ctx, 'service', None)
	start_epoch = _cache_epoch(owner, svc)
	if not refresh:
		hit = get_list(owner, svc)
		if hit:
			out = _deep_copy_json(hit['result'])
			# 展示信息与 owner 分开：命中后按当前上下文重建。
			out['ref'], out['name'], out['provider'] = base['ref'], base['name'], base['provider']
			if reveal and any(k.get('masked') for k in out.get('keys', [])):
				out['warning'] = await reveal_key_values(
					ctx, out['keys'], guard=lambda: _flow_state(ctx, start_epoch) == FLOW_OK
				)
				state = _flow_state(ctx, start_epoch)
				if state == FLOW_IDENTITY_CHANGED:
					invalidate_owner(owner, svc)
					return _identity_changed_result(ctx)
				if state == FLOW_STALE_EPOCH:
					return _identity_changed_result(ctx)
				put_list(owner, _stored_list_copy(out), svc)
			state = _flow_state(ctx, start_epoch)
			if state == FLOW_IDENTITY_CHANGED:
				invalidate_owner(owner, svc)
				return _identity_changed_result(ctx)
			if state == FLOW_STALE_EPOCH:
				return _identity_changed_result(ctx)
			out['cached'] = True
			out['cached_at'] = hit.get('ts')
			return out
	try:
		resp = await ctx.request('GET', f'{TOKEN_LIST_PATH}?p=1&page_size={TOKEN_PAGE_SIZE}')
	except Exception as e:
		return {**base, 'success': False, 'error': f'{type(e).__name__}: {e}'[:150]}
	if resp.status_code != 200:
		return {**base, 'success': False, 'error': f'HTTP {resp.status_code}'}
	try:
		data = resp.json()
	except Exception:
		return {**base, 'success': False, 'error': '响应不是 JSON（可能被拦截）'}
	if not data.get('success'):
		return {**base, 'success': False, 'error': data.get('message') or 'Unknown'}

	payload = data.get('data')
	items = _parse_token_items(payload)
	total = payload.get('total') if isinstance(payload, dict) else len(items)
	rows = [_token_row(t, ctx.quota_per_unit) for t in items]
	warning = None
	if reveal:
		warning = await reveal_key_values(ctx, rows, guard=lambda: _flow_state(ctx, start_epoch) == FLOW_OK)
	result = {
		**base,
		'success': True,
		'keys': rows,
		'total': total if isinstance(total, int) else len(rows),
		'truncated': isinstance(total, int) and total > len(rows),
		'warning': warning,
	}
	state = _flow_state(ctx, start_epoch)
	if state == FLOW_IDENTITY_CHANGED:
		invalidate_owner(owner, svc)
		return _identity_changed_result(ctx)
	if state == FLOW_STALE_EPOCH:
		return _identity_changed_result(ctx)
	put_list(owner, _stored_list_copy(result), svc)
	return result


# ===== 取全量 key 的跨账号协调（限流是 20 次/20 分钟/出口 IP，全端点共享） =====
# tabitoken 29 个账号 > 20：直连一轮只够前 20 个，后面的必 429。而且 newapi_request 是
# **直连**（这类站点平时不需要代理），用户换 mihomo 节点对这些请求毫无作用 —— 出口 IP
# 一直是本机。所以撞限流时由后端自己切 mihomo 出口，请求走一次性新连接（见 _proxied_newapi_request）。
KEYS_REVEAL_CONCURRENCY = 4  # 列表接口可以猛并发，取全量是限流资源，小批推进
KEYS_REVEAL_MAX_SWITCHES = 6  # 最多换 6 个出口（每个出口 20 次/20 分钟，29 个账号最多用 2 个）
KEYS_REVEAL_LIMIT_WINDOW = 20 * 60
# 熔断时间戳与串行锁是**服务实例状态**（`KeysService.reveal_until` / `.reveal_lock`），
# 模块级名字是默认实例字段的别名（同一对象，永不重绑）。


class _MihomoSwitcherBase:
	"""mihomo 代理组切换的公共底座（控制器定位、API 封装、原节点记忆与恢复）。

	与入口 `ExitRotator` 共用同一套机制（入口那份仍留在入口，属 PY-06 范围）；
	本类的 `select_node` / `mihomo_call` / `mihomo_group` 全部由依赖现读，因此
	测试替换入口的 `_mihomo_call` / `MIHOMO_GROUP` 仍然生效。

	**不保存 executor 快照**（R04-c，U-5）：`__init__` 只保存**依赖集合**，每次 `_api`
	都经 `deps.run(...)` 现读租约 → 进程唯一池。池关停/重建后不会继续用旧池
	（`RuntimeError: cannot schedule new futures after shutdown`）。

	**两种返回约定必须分清**（R03）：

	- `KeyDeps.select_node` 的契约是 `Awaitable[bool]`：`True` 成功、`False` 失败；
	- `query._MihomoGroupSwitcher._api('PUT')` 的契约是 `None` 失败、`{}` 可以成功，
	  本类用自己的 `_api`（同样 `None` 失败），只在**转换为 bool 接口**时用 `is not None`。

	只有**真正切换成功**才置 `touched`：从未成功过就不发恢复 PUT；曾成功后失败也要恢复。
	"""

	def __init__(self, deps):
		self._deps = deps
		self._base, self._secret = None, None
		self._original = None
		self._nodes: list[str] = []
		self._idx = -1
		self._touched = False

	async def _api(self, method: str, path: str, body: dict | None = None):
		# 经租约提交（R04-c）：不保存 executor，租约每次现读进程唯一池。
		if self._deps.mihomo_call is None:
			return None
		resp = await self._deps.run(f'keys:mihomo:{method}', self._deps.mihomo_call, method, f'{self._base}{path}', self._secret, body)
		if resp is None or resp.status_code >= 300:
			return None
		if method == 'GET':
			try:
				return resp.json()
			except Exception:
				return None
		return {}

	def _plan_restore_call(self):
		"""托管恢复用的同步控制器调用：PUT 被接受后必须 GET 核对真的回到原节点。

		keys 的切换契约是 `select_node` 的布尔结果（R03），而 `RestorePlan.run_sync()`
		只发一次恢复 PUT、并按响应状态判定成功；PUT 2xx 只说明控制器**接受**了请求，
		不证明节点真的切回 original。恢复结果不可核对时不能清掉责任 —— 这里把计划上的
		同步调用包成「PUT 之后用同一次控制器能力做一次 GET 核对」（**仍然只发一次 PUT**）：
		只有 GET 报告 `now == original` 才把成功响应交回 `run_sync`，否则返回失败，由
		现有 `CleanupJob._mark_recovery` 留下恢复记录、门禁拦住后续依赖该出口的业务。

		只挂在**托管** `RestorePlan` 上（`_select` 在轮换 operation 内登记）；门禁的
		`ensure_recovered()` 自带 GET → PUT → GET 核对，包装不会改变它的语义。
		"""
		raw = self._deps.mihomo_call
		if raw is None:
			return None
		original = self._original

		def call(method, url, secret, body=None):
			resp = raw(method, url, secret, body)
			if method != 'PUT' or not isinstance(body, dict) or body.get('name') != original:
				return resp
			if resp is None or getattr(resp, 'status_code', 500) >= 300:
				return resp
			try:
				check = raw('GET', url, secret, None)
				now = None
				if check is not None and getattr(check, 'status_code', 500) < 300:
					now = (check.json() or {}).get('now')
			except Exception:
				now = None
			return resp if now == original else None

		return call

	async def _select(self, node: str) -> bool:
		"""切到指定节点；返回**布尔成功**（`select_node` 的注入契约就是 bool）。

		只有 `True` 才算切换成功：`False`（切换失败）既不置 `touched`，也不让调用方
		探测出口或做代理重试。为兼容可能返回 `None`/对象的旧式替身，这里做显式
		布尔归一（`None` → False），而不是把任何非 None 当成功。
		"""
		if self._deps.select_node is None:
			return False
		operation = lease_infra.rotation()
		if operation is not None:
			plan = operation.plan
			plan.controller, plan.secret = self._base or '', self._secret or ''
			plan.group, plan.original = self._deps.mihomo_group or '', self._original
			plan.controller_call = self._plan_restore_call()
		with lease_infra.selecting(operation.plan if operation is not None else None):
			ok = await self._deps.select_node(node)
		if ok is True:
			self._touched = True
			if operation is not None:
				operation.plan.touched = True
			return True
		return False

	async def restore(self) -> bool:
		"""恢复最初记住的原节点；返回是否**真的恢复成功**。

		只有曾成功切换过（`_touched`）才有恢复责任；恢复失败不假报成功、
		也不清掉 `_touched`（责任仍可追踪）。成功恢复才 bump 出口代数。

		托管轮换（`lease_infra.rotation()` 非空）下同步更新 `RestorePlan.touched`：
		成功才清掉计划责任，失败保留 —— 计划的收尾 Job 是唯一恢复所有者，责任不随请求丢失。
		"""
		if not (self._touched and self._original):
			return False
		restored = await self._select(self._original)
		operation = lease_infra.rotation()
		if restored:
			self._touched = False
			if operation is not None:
				operation.plan.touched = False
			from backend.infra import http

			http.bump_exit_generation()  # 恢复原节点后同样要重新建连
			return True
		if operation is not None:
			operation.plan.touched = True
		return False


class _KeysExitRotator(_MihomoSwitcherBase):
	"""取密钥撞限流时的轻量出口轮换。

	与 ExitRotator（agentrouter 专用，要探 WAF、能过的才进池）不同：这里撞的是站点自己的
	频控而不是 WAF，不挑节点，只要实际出口 IP 没用过就行。所有请求都走一次性新建连接，
	不存在 keep-alive 隧道钉死旧出口的问题（agentrouter 轮换踩过的坑）。
	"""

	def __init__(self, deps=None):
		super().__init__(deps or get_deps())
		self.tried_ips: set[str] = set()

	async def prepare(self) -> bool:
		"""读节点列表、记住原节点。mihomo 不可用时返回 False（调用方就不轮换）。"""
		if self._deps.mihomo_controller is None:
			return False
		ctl = self._deps.mihomo_controller()
		if not ctl:
			return False
		self._base, self._secret = ctl
		group = self._deps.mihomo_group or ''
		info = await self._api('GET', f'/proxies/{quote(group)}')
		if not info or not info.get('all'):
			return False
		self._original = info.get('now')
		skip = self._deps.mihomo_node_skip
		self._nodes = [
			n for n in info['all']
			if n != self._original and (skip is None or not skip.search(n))
		]
		return True

	async def next_exit(self) -> bool:
		"""切到下一个没用过的节点（按实际出口 IP 去重 —— 多个节点共用出口很常见）。

		切换失败的候选继续尝试下一个（既有行为保留）；只有成功切换才探测出口 IP。
		"""
		while self._idx + 1 < len(self._nodes):
			self._idx += 1
			if not await self._select(self._nodes[self._idx]):
				continue
			ip = await self._deps.query_egress_ip() if self._deps.query_egress_ip is not None else None
			if ip:
				if ip in self.tried_ips:
					continue
				self.tried_ips.add(ip)
			return True
		return False


def _reveal_scope(ctx: KeyCtx) -> str:
	"""限流熔断的维度：站点账号按站点，其余按账号类型（不同站点的限流互相独立）。"""
	return ref_repo.reveal_scope(ctx.ref)


def _keys_cache_store_if_complete(ctx: KeyCtx, acc: dict, start_epoch: int) -> bool:
	"""账号的 key 全部拿到全量后回写列表缓存（瞬态字段不落盘，深拷贝防穿透）。

	**按 owner 归属写入**：两个账号即使共用同一上游 key id，也只更新各自的条目。
	代次/身份已变（`_flow_state` 非 OK）时拒绝写回 —— 防止已删 key 被迟到的补全复活。

	`start_epoch` 是**首次列表读取之前**捕获的快照，调用方必须显式传入；
	本函数**绝不重新采样** —— 迟到流程一旦拿到新代次就会把已删 key 写回（F01）。
	"""
	if not acc.get('success') or any(k.get('masked') for k in acc.get('keys', [])):
		return False
	owner = getattr(ctx, 'owner', None)
	if owner is None:
		return False
	svc = getattr(ctx, 'service', None)
	if _flow_state(ctx, start_epoch) != FLOW_OK:
		return False
	return put_list(owner, acc, svc)


async def _reveal_accounts(pairs: list[tuple[KeyCtx | None, dict, int]], service=None) -> None:
	"""`pairs` 的每一项是 `(ctx, acc, start_epoch)`。

	`start_epoch` 在**首次列表读取之前**捕获（`_keys_list_impl` 的 `_one`），
	补取、等锁、换出口重试、缓存写回与最终输出全部复用它，绝不在 `_one` 或重试开始时重采。
	"""
	if not any(
		ctx is not None and acc.get('success') and any(k.get('masked') for k in acc.get('keys', []))
		for ctx, acc, _start in pairs
	):
		return
	svc = _service_of(service)
	async with lease_infra.rotation_scope(svc.current_lease(), 'keys:rotation', wait=False) as operation:
		await _reveal_accounts_impl(pairs, svc, rotation_allowed=operation is not None)


def _drop_stale_pending(pending):
	"""`await` 之后按各账号**自己的**代次快照复核，只丢旧代次自己的结果。

	返回仍可继续的 `(ctx, acc, start)`；被拒绝的账号就地替换成单账号失败形状（不含密钥）。
	**不失效、不清除任何缓存**：另一个请求刚写入的新代条目、以及共用同一上游 key id 的
	其他 owner，都不受这里的影响（F01 修复要求 3）。
	"""
	kept = []
	for c, a, start in pending:
		if _flow_state(c, start) != FLOW_OK:
			_replace_with_identity_error(a, c)
		else:
			kept.append((c, a, start))
	return kept


async def _reveal_accounts_impl(pairs, service=None, *, rotation_allowed=True) -> None:
	"""把各账号列表里的脱敏 key 统一取成全量（跨账号协调 + 撞限流自动换出口）。

	限流跨账号共享：各账号并发猛打必然后面全 429。这里小批推进，撞 429 先切 mihomo 出口
	重试（经一次性新连接，必然走新出口），出口用尽才熔断 KEYS_REVEAL_LIMIT_WINDOW（期间不再打上游）。
	成功一个账号就回写列表缓存，之后打开零上游。

	每项的 `start` 是**首次列表读取前**捕获的代次快照（由 `_keys_list_impl` 贯穿传入）；
	本函数与 `_one` 都**不重新采样**：等待 prepare / reveal_lock / 换出口期间发生的
	delete/create 推进代次后，旧列表拿不到新代次，await 返回即被复核拒绝（F01 修复）。

	**补取等待策略逐字保留**（规格 §9：不能借拆分阶段改变补取等待策略）：
	批大小、并发数、换出口次数上限、熔断窗口、以及「另一个轮换正在跑就退化为直连」都未变。
	"""
	svc = _service_of(service)
	pending = [
		(ctx, acc, start) for ctx, acc, start in pairs
		if ctx is not None and acc.get('success') and any(k.get('masked') for k in acc.get('keys', []))
	]
	if not pending:
		return
	scope = _reveal_scope(pending[0][0])
	until = svc.reveal_until.get(scope, 0)
	if time.time() < until:
		mins = max(1, int((until - time.time()) // 60) + 1)
		for _, acc, _start in pending:
			acc['warning'] = f'站点限流中（取密钥 20 次/20 分钟/IP），约 {mins} 分钟后自动恢复'
		return
	deps = get_deps(svc)
	in_rotation = not rotation_allowed or (deps.in_rotation is not None and deps.in_rotation())
	if in_rotation:
		rotator = None  # agentrouter 的出口轮换正在跑，切节点会互相踩 —— 退化为直连硬扛
	else:
		# 轮换器工厂是可注入的实例字段（R04-d：不再由入口 `_install_entry_hooks` 覆盖函数）。
		rotator = svc.make_exit_rotator()
		if not await rotator.prepare():
			rotator = None
	# prepare 的 await 之后按纯定位复核（不提前返回：等锁后还会复核一次，
	# 这里让等待期间出局的账号不再参与后续任何请求）。
	pending = _drop_stale_pending(pending)
	switches = 0
	via_proxy = False
	async with svc.reveal_lock:
		try:
			# 等 prepare / reveal_lock 的 await 之后按纯定位复核：等待期间发生的
			# delete/create 推进代次后，旧列表立即出局，不再向上游补取（F01）。
			pending = _drop_stale_pending(pending)
			i = 0
			while i < len(pending):
				batch = pending[i:i + KEYS_REVEAL_CONCURRENCY]

				async def _one(c: KeyCtx, a: dict, start: int):
					warn = await reveal_key_values(
						c, a['keys'], request=c.proxied_request if via_proxy else None,
						guard=lambda: _flow_state(c, start) == FLOW_OK,
					)
					return warn

				results = await asyncio.gather(*[_one(c, a, start) for c, a, start in batch])
				refused = set()
				for idx, ((c, acc, start), w) in enumerate(zip(batch, results)):
					acc['warning'] = w
					if _flow_state(c, start) != FLOW_OK:
						refused.add(idx)
						_replace_with_identity_error(acc, c)
					else:
						_keys_cache_store_if_complete(c, acc, start)
				i += len(batch)
				for idx, (c, a, _start) in enumerate(batch):
					if idx in refused:
						continue
					if a.get('warning') and '限流' in a['warning'] and not c.proxied_request:
						a['warning'] = '站点限流（取密钥 20 次/20 分钟/IP），该类账号没有可换的代理出口，请稍后再试'
				retry = [
					(c, a, start) for idx, (c, a, start) in enumerate(batch)
					if idx not in refused and a.get('warning') and '限流' in a['warning'] and c.proxied_request
				]
				while retry:
					if rotator is None or switches >= KEYS_REVEAL_MAX_SWITCHES or not await rotator.next_exit():
						svc.reveal_until[scope] = time.time() + KEYS_REVEAL_LIMIT_WINDOW
						for _, a, _start in retry + pending[i:]:
							a['warning'] = '站点限流（取密钥 20 次/20 分钟/IP）且可用出口已用尽，请 20 分钟后再试'
						return
					switches += 1
					via_proxy = True
					# 换出口的 await 之后同样复核：等待期间被删/换身份的账号不再重试。
					retry = _drop_stale_pending(retry)
					results = await asyncio.gather(*[
						_one(c, a, start) for c, a, start in retry
					])
					refused = set()
					for idx, ((c, acc, start), w) in enumerate(zip(retry, results)):
						acc['warning'] = w
						if _flow_state(c, start) != FLOW_OK:
							refused.add(idx)
							_replace_with_identity_error(acc, c)
						else:
							_keys_cache_store_if_complete(c, acc, start)
					retry = [
						(c, a, start) for idx, (c, a, start) in enumerate(retry)
						if idx not in refused and a.get('warning') and '限流' in a['warning']
					]
		finally:
			if rotator is not None and not isinstance(rotator, _MihomoSwitcherBase):
				await rotator.restore()


async def _keys_list_impl(svc: 'KeysService', req: dict) -> dict:
	"""列出若干账号的密钥（脱敏的取成全量后落缓存，之后打开/复制都零上游请求）。

	refs 用前端账号卡的 `_ref` 格式，与账号类型无关；
	refresh=True 绕过列表缓存强制重查（密钥很少变，默认走缓存，见 list_account_keys）。
	取全量由 `_reveal_accounts` 跨账号协调 —— 限流 20 次/20 分钟/IP 是全端点共享的，
	账号多的站点（tabitoken 29 个）必须撞限流换出口才能一轮拿完。

	返回形状与基线逐字一致：`{'success': True, 'accounts': [...]}`；某个账号解析失败时
	它在 accounts 里是一条 `success: False` + `error` 的占位，不影响其它账号。
	最终输出前**逐账号**复核代次与当前定位：不一致的账号按单账号失败形状返回，
	绝不把旧身份的结果标成新账号。

	**代次快照在首次列表读取前捕获一次**（`_one`），并随 triples 贯穿补取
	（`_reveal_accounts`）、等锁、换出口重试、缓存写回与最终输出；旧列表不会因为
	等待期间发生的 delete/create 而拿到新代次（F01 修复）。
	"""
	refs = req.get('refs') or []
	if not isinstance(refs, list) or not refs:
		return {'success': False, 'error': '没有指定账号'}
	refresh = bool(req.get('refresh'))

	sem = asyncio.Semaphore(6)

	async def _one(ref):
		ctx, err = await svc.resolve(ref)
		if err:
			return None, {'ref': ref, 'name': str(ref), 'provider': '', 'success': False, 'error': err}, 0
		# 不可变快照：owner/revision 在 ctx 上（resolve 时捕获），代次在此捕获 ——
		# 都在**首次列表读取之前**；此后任何 await 都不得为这批 rows 重采代次。
		start = _cache_epoch(getattr(ctx, 'owner', None), svc)
		async with sem:
			acc = await list_account_keys(ctx, refresh, reveal=False)
		return ctx, acc, start

	triples = list(await asyncio.gather(*[_one(r) for r in refs]))
	await _reveal_accounts(triples, svc)
	for ctx, acc, start in triples:
		if ctx is None:
			continue
		state = _flow_state(ctx, start)
		if state == FLOW_IDENTITY_CHANGED:
			invalidate_owner(ctx.owner, svc)
		if state != FLOW_OK:
			_replace_with_identity_error(acc, ctx)
	return {'success': True, 'accounts': [acc for _, acc, _ in triples]}


async def keys_list(req: dict, service=None) -> dict:
	"""模块级兼容入口：转发到指定（或默认）服务实例的 `keys_list`。"""
	return await _keys_list_impl(_service_of(service), req)


async def _keys_create_impl(svc: 'KeysService', req: dict) -> dict:
	"""给某个账号新建一个密钥。上游 AddToken 只回 success 不回 key，所以创建后重新列一次。

	输入形状（前端契约）：`{'ref', 'name', 'unlimited_quota', 'remain_quota', 'expired_time', 'group'}`；
	`remain_quota` 前端传**美元**，上游要**原始额度**，按该账号的 `quota_per_unit` 换算。
	出参形状：`{'success': True, 'account': <该账号的列表结果>}`，失败 `{'success': False, 'error'}`。
	上游写操作不重试（本阶段也不新增）。

	写操作已得到上游成功时**保留顶层 `success: true`**：随后只做「推进代次 → 失效并保存
	列表（其他已知明文保留）→ refresh」；配置变化、旧代次或重列失败只让嵌套
	`account.success:false`（不含旧 keys），绝不把已完成的写操作改报顶层失败。
	"""
	ref = req.get('ref') or ''
	ctx, err = await svc.resolve(ref)
	if err:
		return {'success': False, 'error': err}
	owner = getattr(ctx, 'owner', None)

	name = (req.get('name') or '').strip()
	if not name:
		return {'success': False, 'error': '密钥名称不能为空'}
	if len(name) > 50:
		return {'success': False, 'error': '密钥名称不能超过 50 个字符'}

	unlimited = req.get('unlimited_quota', True)
	# 前端传的是美元，上游要的是原始额度
	quota = req.get('remain_quota') or 0
	body = {
		'name': name,
		'remain_quota': 0 if unlimited else int(float(quota) * ctx.quota_per_unit),
		'expired_time': int(req.get('expired_time') or -1),
		'unlimited_quota': bool(unlimited),
		'model_limits_enabled': False,
		'model_limits': '',
		'allow_ips': '',
		'group': req.get('group') or '',
	}
	try:
		resp = await ctx.request('POST', TOKEN_LIST_PATH, body)
	except Exception as e:
		return {'success': False, 'error': f'{type(e).__name__}: {e}'[:150]}
	if resp.status_code != 200:
		return {'success': False, 'error': f'HTTP {resp.status_code}'}
	try:
		data = resp.json()
	except Exception:
		return {'success': False, 'error': '响应不是 JSON（可能被拦截）'}
	if not data.get('success'):
		return {'success': False, 'error': data.get('message') or 'Unknown'}

	# 上游确认成功：先推进该 owner 的代次并失效列表（落盘），再 refresh。
	advance_cache_epoch(owner, svc)
	persisted = invalidate_list(owner, svc)
	expected_epoch = _cache_epoch(owner, svc)
	account = await list_account_keys(ctx, refresh=True)
	if not persisted:
		account['warning'] = _append_warning(account.get('warning'), INVALIDATION_PERSIST_FAILED_MESSAGE)
	state = _flow_state(ctx, expected_epoch)
	if state == FLOW_IDENTITY_CHANGED:
		invalidate_owner(owner, svc)
	if state != FLOW_OK:
		return {'success': True, 'account': _identity_changed_result(ctx)}
	return {'success': True, 'account': account}


async def keys_create(req: dict, service=None) -> dict:
	"""模块级兼容入口：转发到指定（或默认）服务实例的 `keys_create`。"""
	return await _keys_create_impl(_service_of(service), req)


async def _keys_delete_impl(svc: 'KeysService', req: dict) -> dict:
	"""删除某个账号下的一个密钥。

	失败（上游非 200、非 JSON、success=false）**不碰任何缓存** —— 不能因为一个账号删失败
	就把共用同一上游 key id 的另一个账号的缓存误删。
	上游确认成功后：推进该 owner 代次 → 删除指定明文 → 失效并保存列表 → refresh；
	失效落盘失败时留诊断并让本进程拒绝命中，不宣称已保证重启安全。
	"""
	ref = req.get('ref') or ''
	key_id = req.get('id')
	if key_id is None:
		return {'success': False, 'error': '没有指定密钥 id'}
	ctx, err = await svc.resolve(ref)
	if err:
		return {'success': False, 'error': err}
	owner = getattr(ctx, 'owner', None)
	try:
		resp = await ctx.request('DELETE', f'{TOKEN_LIST_PATH}{key_id}')
	except Exception as e:
		return {'success': False, 'error': f'{type(e).__name__}: {e}'[:150]}
	if resp.status_code != 200:
		return {'success': False, 'error': f'HTTP {resp.status_code}'}
	try:
		data = resp.json()
	except Exception:
		return {'success': False, 'error': '响应不是 JSON（可能被拦截）'}
	if not data.get('success'):
		return {'success': False, 'error': data.get('message') or 'Unknown'}

	# 上游确认成功：推进代次、精确删除该明文、失效并保存列表（按 owner，不误删别的账号）。
	advance_cache_epoch(owner, svc)
	invalidate_key(owner, key_id, svc)
	persisted = invalidate_list(owner, svc)
	expected_epoch = _cache_epoch(owner, svc)
	account = await list_account_keys(ctx, refresh=True)
	if not persisted:
		account['warning'] = _append_warning(account.get('warning'), INVALIDATION_PERSIST_FAILED_MESSAGE)
	state = _flow_state(ctx, expected_epoch)
	if state == FLOW_IDENTITY_CHANGED:
		invalidate_owner(owner, svc)
	if state != FLOW_OK:
		return {'success': True, 'account': _identity_changed_result(ctx)}
	return {'success': True, 'account': account}


async def keys_delete(req: dict, service=None) -> dict:
	"""模块级兼容入口：转发到指定（或默认）服务实例的 `keys_delete`。"""
	return await _keys_delete_impl(_service_of(service), req)
