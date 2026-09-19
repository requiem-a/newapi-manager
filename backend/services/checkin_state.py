"""签到状态的通用操作。

三套签到状态机（AgentRouter / AnyRouter / 各 new-api 站点）的日志、持久化、恢复逻辑
完全同构，差异只有「状态字典、文件路径、日志前缀」三元组，因此统一在这里实现，
各站点的同名函数只是薄封装。

恢复语义值得强调：重启后不可能仍在运行，所以必须强制复位 `running`/`task` 以及进度指针
（`current`/`next_at`）。不复位会让前端永远显示「签到中」，用户再也点不动签到按钮。
历史进度（signed/failed/accounts/logs）要保留，否则前端看不到上一轮结果。
"""

import json
from datetime import datetime
from pathlib import Path

from backend.storage import json_store

LOG_LIMIT = 100


def blank_state() -> dict:
	"""一个空的签到状态骨架（通用 new-api 站点用）"""
	return {
		'running': False,
		'task': None,
		'date': None,
		'started_at': None,
		'finished_at': None,
		'trigger': None,
		'total': 0,
		'signed': 0,
		'already': 0,
		'failed': 0,
		# 需浏览器验证（Turnstile 拦截不是账号问题，不能标 failed）。旧状态文件没有
		# 这个键：骨架里给默认 0，恢复时只覆盖骨架已有的键，历史值若在则原样读回。
		'manual': 0,
		'accounts': {},  # name -> {status: pending|signed|already|failed|manual, message, time}
		'logs': [],
	}


def add_log(st: dict, tag: str, msg: str) -> None:
	"""添加签到日志到状态字典，最多保留 100 条"""
	ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
	st['logs'].append({'time': ts, 'message': msg})
	if len(st['logs']) > LOG_LIMIT:
		st['logs'] = st['logs'][-LOG_LIMIT:]
	print(f'[{tag} {ts}] {msg}')


def save(st: dict, path: Path, tag: str) -> None:
	"""持久化签到状态到文件（排除不可序列化的 task）"""
	try:
		data = {k: v for k, v in st.items() if k != 'task'}
		json_store.atomic_write_json(path, data, indent=2)
	except Exception as e:
		print(f'[{tag}] 状态保存失败: {e}')


def load(st: dict, path: Path, tag: str) -> None:
	"""服务启动时从文件恢复签到状态（仅用于前端展示历史进度），并强制复位运行标记。

	只覆盖骨架里已有的键：`st` 有而文件没有的键（如 AnyRouter 没有 current/next_at）
	保持原样，不凭空塞入文件里的未知字段。
	"""
	if not path.exists():
		return
	try:
		data = json.loads(path.read_text(encoding='utf-8'))
		for k, v in data.items():
			if k in st and k != 'task':
				st[k] = v
		# 重启后不可能仍在运行，强制复位运行标记与进度指针
		st['running'] = False
		st['task'] = None
		if 'current' in st:
			st['current'] = None
		if 'next_at' in st:
			st['next_at'] = None
	except Exception as e:
		print(f'[{tag}] 状态恢复失败: {e}')
