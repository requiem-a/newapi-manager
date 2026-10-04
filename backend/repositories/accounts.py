"""账号桶仓储：三类旧专用账号 + 旧 cookie 配置（`saved_config.json` 的 accounts）。

覆盖入口原函数：`load_token_accounts`、`load_login_accounts`、`load_cookie_accounts`、
`load_newapi_sites`/`load_newapi_accounts` 也归仓储包（见 `sites.py`），
`save_renewed_sessions`（续期读改写）与 `get_config`/`save_config` 归 `settings.py`。

**认证字段不互串**：每个桶只解析自己的模型，PAT（`TokenAccountItem.access_token` /
`NewapiAccountItem.access_token`）不会写进 sk-key 相关字段——本层不碰 sk-key。

**不给旧专用账号自动补 `disabled`/健控能力**：`AccountItem`、`TokenAccountItem`、
`LoginAccountItem` 是历史模型，没有 `disabled` 字段，仓储不会替它们补上。
只有通用站点模型 `NewapiAccountItem` 才有 `disabled`（由模型自身定义）。

模块级路径常量与 `backend.config` 指向同一 `Path` 值，供测试夹具自动隔离。
"""

import json

from backend import config as cfg
from backend.models import AccountItem, LoginAccountItem, TokenAccountItem
from backend.storage import json_store

# 模块级路径常量：与 backend.config 同值。保留名字供 conftest 自动重定向。
NEW_ACCOUNTS_FILE = cfg.NEW_ACCOUNTS_FILE
AGENTROUTER_ACCOUNTS_FILE = cfg.AGENTROUTER_ACCOUNTS_FILE
CONFIG_FILE = cfg.CONFIG_FILE


def load_token_accounts(path=None) -> list[TokenAccountItem]:
	"""从 new_accounts_config.json 加载 access_token（PAT）账号列表。

	`path` 缺省用本模块名字；入口转发时显式传入自己的模块级名字，
	使 `monkeypatch.setattr(bs, 'NEW_ACCOUNTS_FILE', ...)` 仍能拦截真实调用链。
	"""
	path = path if path is not None else NEW_ACCOUNTS_FILE
	return json_store.read_json_models(path, TokenAccountItem, 'TOKEN')


def load_login_accounts(path=None) -> list[LoginAccountItem]:
	"""从 agentrouter_accounts.json 加载登录（账密）方式账号列表。"""
	path = path if path is not None else AGENTROUTER_ACCOUNTS_FILE
	return json_store.read_json_models(path, LoginAccountItem, 'LOGIN')


def load_cookie_accounts(path=None) -> list[AccountItem]:
	"""从 saved_config.json 加载旧 cookie/session 方式账号列表。

	文件形态兼容两种：`{'accounts': [...]}` 与裸数组。文件缺失或损坏都返回 `[]`
	并打印日志（与 `_read_json_models` 的口径一致），不抛异常。
	"""
	path = path if path is not None else CONFIG_FILE
	if not path.exists():
		return []
	try:
		data = json.loads(path.read_text(encoding='utf-8'))
		accounts = data.get('accounts', []) if isinstance(data, dict) else data
		return [AccountItem(**a) for a in accounts]
	except Exception as e:
		print(f'[ANYROUTER] 加载 cookie 账号失败: {e}')
		return []


class AccountsRepository:
	"""按 app 绑定的账号桶仓储（三个文件路径在构造时绑定，取用时现读）。

	`data_dir` / 各路径都可以是可调用对象（组合层用现读 provider，既有按名 patch 仍生效）。
	生产**必须**显式传入路径；不读模块级默认根。
	"""

	def __init__(self, *, new_accounts_file, agentrouter_accounts_file, config_file):
		self._new_accounts_file = new_accounts_file
		self._agentrouter_accounts_file = agentrouter_accounts_file
		self._config_file = config_file

	def _resolve(self, value):
		return value() if callable(value) else value

	@property
	def new_accounts_file(self):
		return self._resolve(self._new_accounts_file)

	@property
	def agentrouter_accounts_file(self):
		return self._resolve(self._agentrouter_accounts_file)

	@property
	def config_file(self):
		return self._resolve(self._config_file)

	def load_token_accounts(self) -> list[TokenAccountItem]:
		return load_token_accounts(self.new_accounts_file)

	def load_login_accounts(self) -> list[LoginAccountItem]:
		return load_login_accounts(self.agentrouter_accounts_file)

	def load_cookie_accounts(self) -> list[AccountItem]:
		return load_cookie_accounts(self.config_file)
