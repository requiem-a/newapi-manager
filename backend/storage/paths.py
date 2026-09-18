"""数据文件路径解析。

集中放在这里，模块搬动或从任意工作目录启动都不会改变数据位置。
旧数据文件保持原名原位，本轮不做搬迁。
"""

from pathlib import Path

from backend import config as cfg


def site_accounts_path(site) -> Path:
	"""站点账号文件。优先用显式配置的历史文件名，否则按站点 id 生成。"""
	return cfg.DATA_DIR / (site.accounts_file or f'{site.id}_accounts.json')


def site_state_path(site) -> Path:
	"""站点签到状态文件。"""
	return cfg.DATA_DIR / (site.state_file or f'{site.id}_checkin_state.json')
