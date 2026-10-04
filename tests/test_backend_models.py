"""阶段2：模型抽取的离线用例。

模型是外部契约的一部分（JSON 字段名、默认值、校验行为），抽取时必须逐字保持不变。
"""

from pathlib import Path

import pytest

from backend import config as cfg
from backend.models import (
	AccountItem,
	EmailConfig,
	LoginAccountItem,
	MonitorStartRequest,
	NewapiAccountItem,
	NewapiSite,
	TokenAccountItem,
)

# ===== AnyRouter 三类账号 =====


def test_传统cookie账号字段():
	a = AccountItem(name='号1', cookies={'session': 'x'}, api_user='1')
	assert a.name == '号1' and a.api_user == '1'


def test_token账号默认provider为anyrouter():
	a = TokenAccountItem(name='号1', access_token='t', user_id='1')
	assert a.provider == 'anyrouter'


def test_login账号需要用户名密码():
	a = LoginAccountItem(name='号1', username='u', password='p')
	assert (a.username, a.password) == ('u', 'p')


def test_newapi账号字段():
	a = NewapiAccountItem(name='号1', access_token='t', user_id='1')
	assert a.name == '号1'


# ===== NewapiSite 默认值与路径 =====


def test_站点默认值沿用现行契约():
	s = NewapiSite(id='x', label='X', domain='https://x.com')
	assert s.accent == 'orange'
	assert s.tier == 'public'
	assert s.sign_in_path == '/api/user/checkin'
	assert s.status_path == '/api/status'
	assert s.api_user_key == 'new-api-user'
	assert s.quota_per_unit == 500000
	assert s.concurrency == cfg.NEWAPI_CONCURRENCY
	assert s.auto_checkin is True
	assert s.use_proxy is True
	assert s.accounts_file == '' and s.state_file == ''


def test_站点分区只允许public或paid():
	with pytest.raises(Exception):
		NewapiSite(id='x', label='X', domain='https://x.com', tier='freebie')


def test_账号路径默认按站点id生成(tmp_path):
	"""R04-b：数据根由调用方显式传入（模型不读全局默认根）。"""
	s = NewapiSite(id='tabitoken', label='T', domain='https://t.com')
	assert s.accounts_path(data_dir=tmp_path) == tmp_path / 'tabitoken_accounts.json'
	assert s.state_path(data_dir=tmp_path) == tmp_path / 'tabitoken_checkin_state.json'
	# 缺 data_dir 必须直接报错，不允许静默回退
	with pytest.raises(TypeError):
		s.accounts_path()


def test_账号路径可用历史文件名覆盖(tmp_path):
	"""gorouter 的历史文件名必须能显式指定，否则升级后读不到旧账号。"""
	s = NewapiSite(
		id='gorouter',
		label='G',
		domain='https://g.com',
		accounts_file='gorouter_accounts.json',
		state_file='gorouter_checkin_state.json',
	)
	assert s.accounts_path(data_dir=tmp_path) == tmp_path / 'gorouter_accounts.json'
	assert s.state_path(data_dir=tmp_path) == tmp_path / 'gorouter_checkin_state.json'


def test_站点路径跟随数据根():
	s = NewapiSite(id='x', label='X', domain='https://x.com')
	root = Path('C:/fictional/data-root')
	assert s.accounts_path(data_dir=root).parent == root
	other = Path('C:/fictional/other-root')
	assert s.accounts_path(data_dir=other).parent == other, '不同数据根必须给出不同路径'


# ===== 请求模型 =====


def test_查询请求要求账号列表():
	r = MonitorStartRequest(
		accounts=[AccountItem(name='a', cookies={}, api_user='1')],
		email=EmailConfig(smtp_server='s', email_user='u', email_pass='p', email_to='t'),
	)
	assert r.interval_hours == 6 and r.threshold == 10.0
	assert r.email.smtp_port == 465
