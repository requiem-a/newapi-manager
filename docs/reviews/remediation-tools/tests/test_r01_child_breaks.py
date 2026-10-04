"""R01 故意破坏的负例（I08 子进程守卫）：这些用例**必须**让父命令失败。

与 `test_r01_isolation.py` 分开跑：本文件里的破坏点会留下「未注入环境的 Python
子进程」或「跳过 site 注入的子进程」记录，父运行器据此判定失败。运行器用
`--expect-denials` 要求破坏点确实产生了拒绝。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import review_guard  # noqa: E402

DATA_DIR = Path(os.environ['NEWAPI_DATA_DIR']).resolve()


def _run_child(source: str, env: dict | None = None) -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, '-X', 'utf8', '-c', source],
		capture_output=True,
		text=True,
		env=dict(os.environ) if env is None else env,
		timeout=180,
	)


def _read_guard_log() -> list[dict]:
	path = Path(os.environ['REVIEW_GUARD_LOG'])
	if not path.is_file():
		return []
	records = []
	for line in path.read_text(encoding='utf-8').splitlines():
		line = line.strip()
		if not line:
			continue
		try:
			records.append(json.loads(line))
		except ValueError:
			continue
	return records


def test_I08_丢失注入环境的子进程被登记为违规():
	"""去掉守卫注入 → 父运行器必须能判定失败（本用例核对「违规被登记」）。"""
	env = {key: value for key, value in os.environ.items() if key not in ('REVIEW_GUARD_CONFIG', 'REVIEW_OFFLINE')}
	proc = _run_child('print("unguarded")', env=env)
	assert proc.returncode == 0
	records = _read_guard_log()
	spawns = [
		rec
		for rec in records
		if rec.get('event') == 'spawn' and rec.get('is_python') and rec.get('guard_env_present') is False and rec.get('decision') == 'recorded-violation'
	]
	assert spawns, '未注入环境的 Python 子进程没有被登记为违规'
	assert any(rec.get('child_pid') for rec in spawns)


def test_I08_跳过site处理的子进程被登记(monkeypatch):
	"""`-I` / `-S` 会跳过 sitecustomize：父运行器必须能判定「缺记录」。"""
	for flags in (['-I'], ['-S']):
		proc = subprocess.run(
			[sys.executable, *flags, '-X', 'utf8', '-c', 'print("skipped")'],
			capture_output=True,
			text=True,
			env=dict(os.environ),
			timeout=180,
		)
		assert proc.returncode == 0, proc.stderr[-500:]
	records = _read_guard_log()
	python_spawns = [rec for rec in records if rec.get('event') == 'spawn' and rec.get('is_python') and rec.get('guard_env_present')]
	assert python_spawns, '继承环境的 Python 子进程没有被登记'
	# 被跳过注入的子进程其 PID 不应出现在 install 记录里
	install_pids = {rec.get('pid') for rec in records if rec.get('event') == 'install'}
	skipped = [rec for rec in python_spawns if rec.get('child_pid') not in install_pids]
	assert skipped, '没有观察到「继承环境但未装守卫」的子进程（-I/-S 未被登记）'

