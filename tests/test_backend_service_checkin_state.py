"""阶段4：签到状态机通用操作的离线用例。

三套签到（AgentRouter / AnyRouter / 各 new-api 站点）的日志、持久化、恢复完全同构，
差异只有「状态字典、文件路径、日志前缀」。抽出来后必须守住两点：
- 重启后不可能仍在运行，恢复时必须复位运行标记与进度指针；
- 日志有上限，长跑不会无限增长。
"""

import json
from datetime import datetime

from backend.services import checkin_state


def blank():
	return checkin_state.blank_state()


def test_骨架字段与现行契约一致():
	st = blank()
	for key in ('running', 'task', 'date', 'started_at', 'finished_at', 'trigger', 'total', 'signed', 'already', 'failed', 'manual'):
		assert key in st, key
	assert st['running'] is False
	assert st['accounts'] == {} and st['logs'] == []


def test_manual默认0且旧状态文件正确恢复(tmp_path):
	"""Turnstile 拦截记 manual（不是账号问题）；旧状态文件没有 manual 键时恢复成默认 0，
	历史值若在则原样读回（T08）。"""
	assert blank()['manual'] == 0
	# 旧状态文件：没有 manual 键
	old_path = tmp_path / 'old.json'
	old_path.write_text(json.dumps({'signed': 3, 'already': 1, 'failed': 2, 'accounts': {}}), encoding='utf-8')
	st = blank()
	checkin_state.load(st, old_path, 'T')
	assert st['manual'] == 0, '旧文件缺 manual 时用骨架默认值'
	assert st['signed'] == 3
	# 新状态文件：manual 有历史值
	new_path = tmp_path / 'new.json'
	new_path.write_text(json.dumps({'signed': 1, 'manual': 4, 'accounts': {}}), encoding='utf-8')
	st2 = blank()
	checkin_state.load(st2, new_path, 'T')
	assert st2['manual'] == 4, '历史 manual 值要正确恢复'


def test_加日志带时间戳(capsys):
	st = blank()
	checkin_state.add_log(st, 'CHECKIN', '签到成功')
	assert len(st['logs']) == 1
	assert st['logs'][0]['message'] == '签到成功'
	assert st['logs'][0]['time'].startswith(datetime.now().strftime('%Y-%m-%d'))


def test_日志上限100条():
	"""长跑的服务不能因为日志无限增长而吃内存。"""
	st = blank()
	for i in range(150):
		checkin_state.add_log(st, 'T', f'msg{i}')
	assert len(st['logs']) == 100
	assert st['logs'][-1]['message'] == 'msg149', '保留最近 100 条'


def test_保存时排除不可序列化的task(tmp_path):
	"""task 是 asyncio.Task，写进 JSON 会直接抛异常。"""
	path = tmp_path / 'state.json'
	st = blank()
	st['task'] = object()
	checkin_state.save(st, path, 'T')

	data = json.loads(path.read_text(encoding='utf-8'))
	assert 'task' not in data


def test_保存失败不抛异常(tmp_path, capsys):
	"""状态保存失败不该打断签到流程本身。"""
	st = blank()
	checkin_state.save(st, tmp_path / 'no' / 'such' / 'dir' / 'x.json', 'T')
	assert 'T' in capsys.readouterr().out


def test_恢复时复位运行标记与进度指针(tmp_path):
	"""重启后不可能仍在运行；不复位会让前端永远显示「签到中」。"""
	path = tmp_path / 'state.json'
	path.write_text(
		json.dumps({'running': True, 'current': '号1', 'next_at': 123, 'signed': 7, 'date': '2026-01-01'}),
		encoding='utf-8',
	)
	# AgentRouter 的骨架才有 current/next_at（进度指针）
	st = blank()
	st['current'] = None
	st['next_at'] = None
	checkin_state.load(st, path, 'T')

	assert st['running'] is False
	assert st['task'] is None
	assert st['current'] is None, '进度指针不复位会让前端永远显示「签到中」'
	assert st['next_at'] is None
	assert st['signed'] == 7, '历史进度要保留给前端展示'
	assert st['date'] == '2026-01-01'


def test_恢复忽略未知字段(tmp_path):
	path = tmp_path / 'state.json'
	path.write_text(json.dumps({'signed': 3, '未来字段': 'x'}), encoding='utf-8')
	st = blank()
	checkin_state.load(st, path, 'T')
	assert st['signed'] == 3 and '未来字段' not in st


def test_恢复不覆盖task(tmp_path):
	path = tmp_path / 'state.json'
	path.write_text(json.dumps({'task': '伪造', 'signed': 1}), encoding='utf-8')
	st = blank()
	st['task'] = 'real'
	checkin_state.load(st, path, 'T')
	assert st['task'] is None, 'task 一律复位为 None'


def test_文件不存在时静默返回(tmp_path):
	st = blank()
	checkin_state.load(st, tmp_path / 'none.json', 'T')
	assert st == blank()


def test_损坏文件不抛异常(tmp_path, capsys):
	path = tmp_path / 'bad.json'
	path.write_text('{ 坏', encoding='utf-8')
	st = blank()
	checkin_state.load(st, path, 'T')
	assert 'T' in capsys.readouterr().out


def test_没有current字段的状态不凭空添加(tmp_path):
	"""AnyRouter 的状态骨架里没有 current/next_at，恢复时不要塞进去。"""
	path = tmp_path / 'state.json'
	path.write_text(json.dumps({'running': True, 'signed': 2}), encoding='utf-8')
	st = {k: v for k, v in blank().items() if k not in ('current', 'next_at')}
	checkin_state.load(st, path, 'T')
	assert 'current' not in st and 'next_at' not in st
	assert st['running'] is False
