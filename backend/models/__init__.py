"""账号、站点与请求模型。

字段名与默认值是外部契约的一部分（JSON 文件、前端请求体、响应字段），
迁出时逐字保持原样，只把「路径解析」从站点模型搬到存储层。
"""

from typing import Literal

from pydantic import BaseModel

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
	"""通用 new-api 站点的 Access Token 账号（来自各站点自己的 accounts_file）"""

	name: str
	access_token: str
	user_id: str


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
	accounts_file: str = ''
	state_file: str = ''

	def accounts_path(self):
		"""账号文件路径。路径解析归存储层，`__file__` 不再参与。"""
		from backend.storage.paths import site_accounts_path

		return site_accounts_path(self)

	def state_path(self):
		"""签到状态文件路径。"""
		from backend.storage.paths import site_state_path

		return site_state_path(self)


class QueryRequest(BaseModel):
	accounts: list[AccountItem]


class TokenQueryRequest(BaseModel):
	accounts: list[TokenAccountItem]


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
