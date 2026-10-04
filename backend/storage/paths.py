"""数据文件路径解析。

集中放在这里，模块搬动或从任意工作目录启动都不会改变数据位置。
旧数据文件保持原名原位，本轮不做搬迁。

## 显式数据根（R04-b）

站点账号/状态文件必须**显式传入数据根**（`site_accounts_path(site, *, data_dir=...)`），
函数内部不再读取模块级默认根：生产由组合层按 app 绑定路径，避免两个 app 共用
`backend.config.DATA_DIR` 这一个隐式全局。缺少 `data_dir` 时直接 `TypeError`，
**不存在静默回退**。

`DataPaths.from_root(data_dir)` 是按 app 绑定的路径对象（R05.2 的目标形状）：
固定业务文件名 + `site_accounts(site)` / `site_state(site)`，仓储/服务从它取路径。

自定义文件名（`site.accounts_file` / `site.state_file`）与「按站点 id 生成默认名」的
既有规则逐字保留；本层不做路径包含性判断（与迁移前一致 —— `accounts_file` 是站点
注册表里的配置值，解析规则不变）。静态资源根（`FRONTEND_DIST` / `LEGACY_INDEX`）
不属于本对象，仍由 `backend.config` 独立提供。
"""

from dataclasses import dataclass
from pathlib import Path


def site_accounts_path(site, *, data_dir) -> Path:
	"""站点账号文件。优先用显式配置的历史文件名，否则按站点 id 生成。

	`data_dir` 必须由调用方显式给出（组合层按 app 绑定），不读模块级默认根。
	"""
	return Path(data_dir) / (site.accounts_file or f'{site.id}_accounts.json')


def site_state_path(site, *, data_dir) -> Path:
	"""站点签到状态文件。`data_dir` 语义同 `site_accounts_path`。"""
	return Path(data_dir) / (site.state_file or f'{site.id}_checkin_state.json')


@dataclass(frozen=True)
class DataPaths:
	"""一个 app 的数据根与固定业务文件名（不可变）。

	按 app 创建；不能运行时改全局常量，也不能先用全局根算 `Path` 再冒充注入。
	"""

	root: Path

	@classmethod
	def from_root(cls, data_dir) -> 'DataPaths':
		"""按数据根构造；`data_dir` 可以是 `Path` 或字符串。"""
		return cls(Path(data_dir))

	def site_accounts(self, site) -> Path:
		"""站点账号文件路径（显式传根）。"""
		return site_accounts_path(site, data_dir=self.root)

	def site_state(self, site) -> Path:
		"""站点签到状态文件路径（显式传根）。"""
		return site_state_path(site, data_dir=self.root)

	@property
	def config_file(self) -> Path:
		return self.root / 'saved_config.json'

	@property
	def new_accounts_file(self) -> Path:
		return self.root / 'new_accounts_config.json'

	@property
	def agentrouter_accounts_file(self) -> Path:
		return self.root / 'agentrouter_accounts.json'

	@property
	def usage_file(self) -> Path:
		return self.root / 'daily_usage.json'

	@property
	def checkin_state_file(self) -> Path:
		return self.root / 'checkin_state.json'

	@property
	def anyrouter_checkin_state_file(self) -> Path:
		return self.root / 'anyrouter_checkin_state.json'

	@property
	def checkin_settings_file(self) -> Path:
		return self.root / 'checkin_settings.json'

	@property
	def keys_cache_file(self) -> Path:
		return self.root / 'keys_cache.json'

	@property
	def agentrouter_sessions_file(self) -> Path:
		return self.root / 'agentrouter_sessions.json'

	@property
	def sites_file(self) -> Path:
		return self.root / 'newapi_sites.json'

	@property
	def health_file(self) -> Path:
		return self.root / 'newapi_health.json'
