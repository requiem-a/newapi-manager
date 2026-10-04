"""账号、站点与请求模型。

字段名与默认值是外部契约的一部分（JSON 文件、前端请求体、响应字段），
迁出时逐字保持原样，只把「路径解析」从站点模型搬到存储层。
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from backend import config as cfg


class AccountItem(BaseModel):
	"""传统 session cookie 方式"""

	name: str
	cookies: dict
	api_user: str


class TokenAccountItem(BaseModel):
	"""Access Token 方式（来自 new_accounts_config.json）"""

	name: str
	access_token: str
	user_id: str
	provider: str = 'anyrouter'


class LoginAccountItem(BaseModel):
	"""agentrouter.org 账号密码登录方式"""

	name: str
	username: str
	password: str


class NewapiAccountItem(BaseModel):
	"""通用 new-api 站点账号，旧记录缺省使用 Token 认证。"""

	name: str
	auth: Literal['token', 'cookie'] = 'token'
	access_token: str = ''
	user_id: str = ''
	cookies: dict[str, str] | None = None
	api_user: str | None = None
	# 禁用（账号失效/被封）：完全不参与余额查询、签到、健康检查与总览统计
	disabled: bool = False

	@model_validator(mode='after')
	def validate_credentials(self):
		if self.auth == 'cookie':
			if not self.cookies or not any(self.cookies.values()) or not self.api_user:
				raise ValueError('Cookie 账号需要 cookies 和 api_user')
		elif not self.access_token or not self.user_id:
			raise ValueError('Token 账号需要 access_token 和 user_id')
		return self

	@property
	def identity(self) -> str:
		return (self.api_user or '') if self.auth == 'cookie' else self.user_id


class NewapiSite(BaseModel):
	"""一个 new-api 同构站点的配置。前端「站点管理」写入站点注册表，后端据此工作。

	`id` 决定接口路径（/api/site/{id}/...）与数据文件名，创建后不应再改；
	`accounts_file` / `state_file` 允许显式指定，用于兼容 gorouter 的历史文件名。
	"""

	id: str
	label: str
	domain: str
	accent: str = 'orange'
	# 站点分区：public = 公益站（免费发额度），paid = 付费站（自己充钱）。
	# 只影响前端把额度拆成两条曲线统计，不改变任何抓取/签到行为——
	# 混在一个总数里看不出这钱是白来的还是充的。
	tier: Literal['public', 'paid'] = 'public'
	user_info_path: str = cfg.NEWAPI_DEFAULTS['user_info_path']
	sign_in_path: str = cfg.NEWAPI_DEFAULTS['sign_in_path']
	status_path: str = cfg.NEWAPI_DEFAULTS['status_path']
	api_user_key: str = cfg.NEWAPI_DEFAULTS['api_user_key']
	quota_per_unit: int = cfg.NEWAPI_DEFAULTS['quota_per_unit']
	concurrency: int = cfg.NEWAPI_CONCURRENCY
	auto_checkin: bool = True
	use_proxy: bool = True  # False = 直连；站点在 Cloudflare 后直连 403 时应保持 True
	# 禁用整站（站点跑路/长期 502）：其下账号随之全部跳过，与逐账号禁用等价
	disabled: bool = False
	accounts_file: str = ''
	state_file: str = ''

	def accounts_path(self, *, data_dir):
		"""账号文件路径。数据根由调用方**显式传入**（组合层按 app 绑定），
		模型不读任何全局默认根；路径解析归存储层，`__file__` 不参与。"""
		from backend.storage.paths import site_accounts_path

		return site_accounts_path(self, data_dir=data_dir)

	def state_path(self, *, data_dir):
		"""签到状态文件路径。`data_dir` 语义同 `accounts_path`。"""
		from backend.storage.paths import site_state_path

		return site_state_path(self, data_dir=data_dir)


class QueryRequest(BaseModel):
	accounts: list[AccountItem]


class TokenQueryRequest(BaseModel):
	accounts: list[TokenAccountItem]


class SiteCheckinConfirmation(BaseModel):
	"""前端浏览器签到成功后逐个上报的确认。"""

	name: str
	auth: Literal['token', 'cookie'] = 'token'
	user_id: str
	status: Literal['signed', 'already']
	checked_at: float


class SiteCheckinSyncRequest(BaseModel):
	"""浏览器同步请求体；sync 允许整体省略，confirmed 允许为空。"""

	confirmed: list[SiteCheckinConfirmation] = Field(default_factory=list)


class SiteCookieCheckinRequest(BaseModel):
	"""浏览器解出 Turnstile 后，用服务器保存的 Cookie 提交签到。"""

	name: str
	turnstile: str


class EmailConfig(BaseModel):
	smtp_server: str
	smtp_port: int = 465
	email_user: str
	email_pass: str
	email_to: str


class MonitorStartRequest(BaseModel):
	accounts: list[AccountItem]
	email: EmailConfig
	interval_hours: float = 6
	threshold: float = 10.0


class LoginRequest(BaseModel):
	username: str
	password: str
