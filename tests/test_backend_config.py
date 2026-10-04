"""阶段2：配置与路径抽取的离线用例。

这些常量目前写死在 balance_server.py 里，且全部依赖 `Path(__file__).parent`。
抽取后必须满足两点：
  1. 数据目录由环境变量固定，搬文件不会改变数据位置（否则升级即丢数据）；
  2. balance_server 上原有的名字仍然可用（老测试与旧入口都直接引用）。
"""

import importlib
import sys
from pathlib import Path

import pytest


@pytest.fixture
def fresh_config(tmp_path, monkeypatch):
	"""在干净模块状态下重新加载 config，用于验证环境变量读取。"""

	def _load(**env):
		for key in ('NEWAPI_DATA_DIR',):
			monkeypatch.delenv(key, raising=False)
		for key, value in env.items():
			monkeypatch.setenv(key, value)
		for name in ('backend', 'backend.config'):
			sys.modules.pop(name, None)
		return importlib.import_module('backend.config')

	return _load


def test_数据目录可用环境变量固定(fresh_config, tmp_path, monkeypatch):
	cfg = fresh_config(NEWAPI_DATA_DIR=str(tmp_path / 'data'))
	assert cfg.DATA_DIR == (tmp_path / 'data')
	assert cfg.SITES_FILE.parent == (tmp_path / 'data')


def test_数据目录默认为项目根目录(fresh_config):
	cfg = fresh_config()
	assert cfg.DATA_DIR == cfg.PROJECT_ROOT
	assert cfg.SITES_FILE.name == 'newapi_sites.json'


def test_数据目录跟随包位置而不是调用方工作目录(fresh_config):
	"""搬动 balance_server.py 或从别处启动，数据目录都不能变。"""
	cfg = fresh_config()
	assert cfg.PROJECT_ROOT == Path(cfg.__file__).resolve().parent.parent


def test_前端根目录独立于数据目录(fresh_config, tmp_path):
	cfg = fresh_config(NEWAPI_DATA_DIR=str(tmp_path / 'data'))
	assert cfg.FRONTEND_DIST == cfg.PROJECT_ROOT / 'frontend' / 'dist'
	assert cfg.LEGACY_INDEX == cfg.PROJECT_ROOT / 'templates' / 'index.html'


def test_站点默认值沿用现行契约(fresh_config):
	cfg = fresh_config()
	assert cfg.NEWAPI_DEFAULTS['sign_in_path'] == '/api/user/checkin', '签到走 checkin，不是旧的 sign_in'
	assert cfg.NEWAPI_DEFAULTS['api_user_key'] == 'new-api-user'
	assert cfg.NEWAPI_DEFAULTS['quota_per_unit'] == 500000
	assert cfg.NEWAPI_DEFAULTS['concurrency'] == 10


def test_种子站点保留历史文件名(fresh_config):
	"""gorouter 的历史数据文件名不能改，否则升级后旧账号读不到。"""
	cfg = fresh_config()
	by_id = {s['id']: s for s in cfg.NEWAPI_SEED_SITES}
	assert by_id['gorouter']['accounts_file'] == 'gorouter_accounts.json'
	assert by_id['gorouter']['state_file'] == 'gorouter_checkin_state.json'
	assert {s['tier'] for s in cfg.NEWAPI_SEED_SITES} == {'public'}


def test_并发与线程池默认值不变(fresh_config):
	cfg = fresh_config()
	assert cfg.ANYROUTER_CONCURRENCY == 12
	assert cfg.NEWAPI_CONCURRENCY == 10
	assert cfg.UPSTREAM_POOL_SIZE == 32


def test_站点文件路径跟着数据根走():
	"""站点账号/状态文件按**调用方传入的数据根**现算，而不是导入时写死。

	R04-b：模型不再读隐式全局 `DATA_DIR`；组合层把本 app 的根显式传给仓储/服务。
	"""
	from backend import config as live_cfg
	from backend.models import NewapiSite

	s = NewapiSite(id='x', label='X', domain='https://x.com')
	assert s.accounts_path(data_dir=live_cfg.DATA_DIR).parent == live_cfg.DATA_DIR
	assert s.state_path(data_dir=live_cfg.DATA_DIR).parent == live_cfg.DATA_DIR
	# 传别的根必须得到别的路径（不静默回退）
	other = Path('C:/fictional/other-root')
	assert s.accounts_path(data_dir=other).parent == other


def test_入口显式绑定数据根给仓储():
	"""入口的仓储实例绑定本 app 数据根；站点账号路径落在这个根下。"""
	import balance_server as bs
	from backend.models import NewapiSite

	s = NewapiSite(id='x', label='X', domain='https://x.com')
	assert bs.load_newapi_accounts.__module__ == 'balance_server'
	# 仓储实例的 data_dir 现读入口 `DATA_DIR`（patch 名字即改根）
	import pytest as _pytest

	with _pytest.MonkeyPatch.context() as mp:
		mp.setattr(bs, 'DATA_DIR', Path('C:/fictional/bound-root'))
		assert bs._sites_repo.data_dir == Path('C:/fictional/bound-root')
		assert bs._sites_repo.load_accounts(s) == []  # 不存在的文件返回空列表
		assert str(bs._sites_repo.data_dir) in str(s.accounts_path(data_dir=bs._sites_repo.data_dir))


def test_balance_server不再自行拼数据路径():
	"""源码级检查：数据路径只能来自 backend.config。"""
	import balance_server

	source = Path(balance_server.__file__).read_text(encoding='utf-8')
	assert 'Path(__file__)' not in source, 'balance_server 里不该再有基于 __file__ 的数据路径'
