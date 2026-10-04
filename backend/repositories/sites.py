"""通用 new-api 站点注册表与站点账号文件的仓储。

覆盖入口原函数：`load_newapi_sites`、`save_newapi_sites`、`get_newapi_site`、
`normalize_site_domain`、`load_newapi_accounts`、`save_newapi_accounts`、
`_validate_newapi_accounts`。

行为逐条保持：
- 注册表文件不存在时用种子初始化后落盘；落盘失败则退化为「只返回种子不写盘」；
- 读出的站点域名逐个规范化，非法域名会让 `NewapiSite` 构造/赋值阶段抛错（与基线一致）；
- 站点账号文件缺失/损坏返回空列表（`json_store.read_json_models` 的既有口径）；
- 保存前只校验同站内 name 不重复，未知字段/额外字段按 pydantic 模型契约处理。

路径解析（`site_accounts_path` / `site_state_path`）仍在 `backend.storage.paths`，
本模块不自行推导数据根。
"""

import re
from urllib.parse import urlparse

from backend import config as cfg
from backend.models import NewapiAccountItem, NewapiSite
from backend.storage import json_store

# 模块级路径常量：与 `backend.config` 指向同一个 `Path` 值。保留这些名字是为了让
# `tests/conftest.py` 的自动隔离（按名字重定向 `Path` 属性）继续覆盖本模块——
# 若把它们改成函数内局部路径，隔离会静默失效，真实数据目录就可能被测试写入。
NEWAPI_SITES_FILE = cfg.SITES_FILE
SITES_FILE = cfg.SITES_FILE
NEWAPI_SEED_SITES = cfg.NEWAPI_SEED_SITES


def normalize_site_domain(domain: str) -> str:
	"""规范化站点根地址，保留显式 http/https 并兼容裸域名。

	仅把合法的 http(s) scheme 视为 scheme；判断不区分大小写，避免把
	``HTTP://host`` 拼成 ``https://HTTP://host``。路径前缀保留，供自托管
	站点使用非根路径部署。
	"""
	value = (domain or '').strip()
	if not value:
		raise ValueError('域名不能为空')
	scheme_match = re.match(r'^([a-z][a-z0-9+.-]*)://', value, re.IGNORECASE)
	if scheme_match:
		scheme = scheme_match.group(1).lower()
		if scheme not in ('http', 'https'):
			raise ValueError('站点地址只支持 http:// 或 https://')
		normalized = f'{scheme}://{value[scheme_match.end():]}'
	else:
		normalized = f'https://{value}'
	if not urlparse(normalized).hostname:
		raise ValueError(f'站点地址无效：{domain}')
	return normalized.rstrip('/')


def load_newapi_sites(path=None, seed=None) -> list[NewapiSite]:
	"""读取站点注册表；文件不存在时用种子初始化后再读。

	`path` / `seed` 缺省用本模块的 `NEWAPI_SITES_FILE` / `NEWAPI_SEED_SITES`；
	入口转发时显式传入自己的模块级名字，使既有
	`monkeypatch.setattr(bs, 'NEWAPI_SITES_FILE', ...)` / `bs.NEWAPI_SEED_SITES`
	仍能拦截真实调用链。
	"""
	path = path if path is not None else NEWAPI_SITES_FILE
	seed = seed if seed is not None else NEWAPI_SEED_SITES
	if not path.exists():
		try:
			json_store.atomic_write_json(path, seed, indent=2)
			print(f'[SITE] 已初始化 newapi_sites.json（{len(seed)} 个站点）')
		except Exception as e:
			print(f'[SITE] 初始化 newapi_sites.json 失败: {e}')
			return [NewapiSite(**s) for s in seed]
	sites = json_store.read_json_models(path, NewapiSite, 'SITE')
	# 兼容手工编辑/旧版本写入的裸域名，并统一合法 scheme 的大小写。
	for site in sites:
		if site.domain.strip():
			site.domain = normalize_site_domain(site.domain)
	return sites


def save_newapi_sites(sites: list[NewapiSite], path=None):
	"""写回站点清单"""
	path = path if path is not None else NEWAPI_SITES_FILE
	json_store.atomic_write_json(path, [s.model_dump() for s in sites], indent=2)


def get_newapi_site(site_id: str, path=None) -> NewapiSite | None:
	"""按 id 取站点配置，找不到返回 None"""
	for s in load_newapi_sites(path):
		if s.id == site_id:
			return s
	return None


def load_newapi_accounts(site: NewapiSite, *, data_dir) -> list[NewapiAccountItem]:
	"""从站点自己的 accounts_file 加载账号列表。

	`data_dir` 必须由调用方显式传入（组合层按 app 绑定），仓储不自行推导数据根。
	"""
	return json_store.read_json_models(
		site.accounts_path(data_dir=data_dir), NewapiAccountItem, site.id.upper()
	)


def _validate_newapi_accounts(accounts: list[NewapiAccountItem]) -> None:
	"""只校验同站内 name 唯一；identity/disabled 由模型自身契约负责。"""
	names = [account.name for account in accounts]
	if len(set(names)) != len(names):
		raise ValueError('同一站点内账号 name 不能重复，请使用唯一名称')


def save_newapi_accounts(site: NewapiSite, accounts: list[NewapiAccountItem], *, data_dir):
	"""保存账号列表到站点自己的 accounts_file（`data_dir` 显式传入）。"""
	_validate_newapi_accounts(accounts)
	json_store.atomic_write_json(site.accounts_path(data_dir=data_dir), [a.model_dump() for a in accounts], indent=2)


def active_accounts(site: NewapiSite, load=None, *, data_dir=None) -> list[NewapiAccountItem]:
	"""参与查询/签到/统计的账号：站点禁用则整站为空，否则剔除逐账号禁用的。

	所有「完全跳过禁用对象」的入口都走这里，**口径只此一处**，不会有的地方跳、有的不跳。
	读取账号的路径由调用方传入（`load` 或显式 `data_dir`），使既有 monkeypatch 仍拦截真实调用链。
	"""
	if site.disabled:
		return []
	if load is not None:
		accounts = load(site)
	else:
		if data_dir is None:
			raise TypeError('active_accounts 需要显式 data_dir 或 load 回调')
		accounts = load_newapi_accounts(site, data_dir=data_dir)
	return [a for a in accounts if not a.disabled]


class SitesRepository:
	"""按 app 绑定的站点仓储（数据根 + 注册表路径 + 种子 + 自定义文件名解析）。

	实例字段在构造时绑定；`data_dir` / `sites_file` / `seed` 都可以是可调用对象
	（组合层用现读 provider，让既有按名 patch 仍生效）。**不读任何模块级默认根**。
	"""

	def __init__(self, *, data_dir, sites_file, seed=None):
		self._data_dir = data_dir
		self._sites_file = sites_file
		self._seed = seed

	@property
	def data_dir(self):
		return self._data_dir() if callable(self._data_dir) else self._data_dir

	@property
	def sites_file(self):
		return self._sites_file() if callable(self._sites_file) else self._sites_file

	def load_sites(self) -> list[NewapiSite]:
		seed = self._seed() if callable(self._seed) else self._seed
		return load_newapi_sites(self.sites_file, seed)

	def save_sites(self, sites: list[NewapiSite]) -> None:
		save_newapi_sites(sites, self.sites_file)

	def get_site(self, site_id: str) -> NewapiSite | None:
		return get_newapi_site(site_id, self.sites_file)

	def load_accounts(self, site: NewapiSite) -> list[NewapiAccountItem]:
		return load_newapi_accounts(site, data_dir=self.data_dir)

	def save_accounts(self, site: NewapiSite, accounts: list[NewapiAccountItem]) -> None:
		save_newapi_accounts(site, accounts, data_dir=self.data_dir)

	def active_accounts(self, site: NewapiSite, load=None) -> list[NewapiAccountItem]:
		return active_accounts(site, load, data_dir=self.data_dir)
