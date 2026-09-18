"""阶段2：JSON 存储层的离线用例。

`_atomic_write_json` / `_read_json_models` 是现行 balance_server 里的两个基础函数，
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


def test_站点路径走数据目录(tmp_path, monkeypatch):
	from backend import config as cfg
	from backend.storage import paths

	monkeypatch.setattr(cfg, 'DATA_DIR', tmp_path)
	s = NewapiSite(id='x', label='X', domain='https://x.com')
	assert paths.site_accounts_path(s) == tmp_path / 'x_accounts.json'
	assert paths.site_state_path(s) == tmp_path / 'x_checkin_state.json'
