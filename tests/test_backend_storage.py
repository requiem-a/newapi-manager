"""阶段2：JSON 存储层的离线用例。

原实现是入口 `balance_server` 里的 `_atomic_write_json` / `_read_json_models`，
已抽出到 `backend.storage.json_store`（R04-f 删除了入口那份零调用者的 `_read_json_models`）。
行为必须逐条保留：损坏文件返回空列表而不是抛异常、写入先落临时文件再替换。
"""

import json

import pytest

from backend.models import NewapiSite, TokenAccountItem
from backend.storage import json_store

# ===== 原子写 =====


def test_写入后内容可读(tmp_path):
	path = tmp_path / 'a.json'
	json_store.atomic_write_json(path, {'k': 'v'})
	assert json.loads(path.read_text(encoding='utf-8')) == {'k': 'v'}


def test_中文不被转义(tmp_path):
	path = tmp_path / 'a.json'
	json_store.atomic_write_json(path, {'名字': '测试'})
	assert '测试' in path.read_text(encoding='utf-8'), 'ensure_ascii 会让文件名/账号名变成乱码'


def test_indent按需生效(tmp_path):
	path = tmp_path / 'a.json'
	json_store.atomic_write_json(path, [1], indent=2)
	assert path.read_text(encoding='utf-8') == '[\n  1\n]'


def test_临时文件不残留(tmp_path):
	path = tmp_path / 'a.json'
	json_store.atomic_write_json(path, {'k': 'v'})
	assert list(tmp_path.iterdir()) == [path], '临时文件必须被 replace 掉'


def test_写入失败不破坏旧文件(tmp_path, monkeypatch):
	"""核心保证：断电/崩溃时旧文件必须完好，最坏是不能序列化。"""
	path = tmp_path / 'a.json'
	json_store.atomic_write_json(path, {'旧': True})

	class 坏的:
		def __repr__(self):
			raise RuntimeError('不能序列化')

	with pytest.raises(Exception):
		json_store.atomic_write_json(path, {'新': 坏的()})

	assert json.loads(path.read_text(encoding='utf-8')) == {'旧': True}


# ===== 读模型列表 =====


def test_文件不存在返回空列表(tmp_path):
	assert json_store.read_json_models(tmp_path / 'none.json', TokenAccountItem, 'T') == []


def test_损坏文件返回空列表而不是抛异常(tmp_path, capsys):
	path = tmp_path / 'bad.json'
	path.write_text('{ 这不是 json', encoding='utf-8')
	assert json_store.read_json_models(path, TokenAccountItem, 'T') == []
	assert 'T' in capsys.readouterr().out, '损坏文件必须留下日志，否则排查时毫无线索'


def test_逐项构造模型(tmp_path):
	path = tmp_path / 'a.json'
	path.write_text(json.dumps([{'name': 'n', 'access_token': 't', 'user_id': '1'}]), encoding='utf-8')
	items = json_store.read_json_models(path, TokenAccountItem, 'T')
	assert len(items) == 1 and items[0].name == 'n'


def test_字段缺失视为损坏而不是静默跳过(tmp_path, capsys):
	"""缺字段说明文件被改坏了，静默跳过会让账号凭空消失。"""
	path = tmp_path / 'a.json'
	path.write_text(json.dumps([{'name': 'n'}]), encoding='utf-8')
	assert json_store.read_json_models(path, TokenAccountItem, 'T') == []
	assert 'T' in capsys.readouterr().out


# ===== 站点路径 =====


def test_站点路径走数据目录(tmp_path):
	"""R04-b：站点路径必须**显式传数据根**，不读隐式全局默认根。"""
	from backend.storage import paths

	s = NewapiSite(id='x', label='X', domain='https://x.com')
	assert paths.site_accounts_path(s, data_dir=tmp_path) == tmp_path / 'x_accounts.json'
	assert paths.site_state_path(s, data_dir=tmp_path) == tmp_path / 'x_checkin_state.json'
	# 两个不同的根给出不同路径（两实例不串的前提）
	other = tmp_path / 'other'
	assert paths.site_accounts_path(s, data_dir=other) == other / 'x_accounts.json'
	# 缺 data_dir 必须直接报错，不允许静默回退模块默认根
	with pytest.raises(TypeError):
		paths.site_accounts_path(s)
	with pytest.raises(TypeError):
		paths.site_state_path(s)


def test_DataPaths按根绑定站点路径(tmp_path):
	from backend.storage.paths import DataPaths

	paths_a = DataPaths.from_root(tmp_path / 'a')
	paths_b = DataPaths.from_root(tmp_path / 'b')
	s = NewapiSite(id='x', label='X', domain='https://x.com')
	assert paths_a.site_accounts(s) == tmp_path / 'a' / 'x_accounts.json'
	assert paths_b.site_state(s) == tmp_path / 'b' / 'x_checkin_state.json'
	assert paths_a.site_accounts(s) != paths_b.site_accounts(s)
	# 固定文件名契约（R01 清单）
	assert paths_a.config_file == tmp_path / 'a' / 'saved_config.json'
	assert paths_a.usage_file == tmp_path / 'a' / 'daily_usage.json'
	assert paths_a.sites_file == tmp_path / 'a' / 'newapi_sites.json'
	assert paths_a.health_file == tmp_path / 'a' / 'newapi_health.json'
	assert paths_a.keys_cache_file == tmp_path / 'a' / 'keys_cache.json'
