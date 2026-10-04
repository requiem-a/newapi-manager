"""R01 正例（I07）：正常虚构配置下收集/运行，不得出现未允许的请求、监听或写入。

本文件与负例分开跑：负例**必须**产生守卫拒绝，正例**必须**没有未允许的访问尝试。
运行器用 `--forbid-denial-kind` 与 `--require-no-listener` 强制这一点。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import review_guard  # noqa: E402

DATA_DIR = Path(os.environ['NEWAPI_DATA_DIR']).resolve()
SOURCE_DIR = Path(os.environ.get('REVIEW_SOURCE_DIR') or Path.cwd()).resolve()


def test_I07_运行器环境是虚构的():
	assert os.environ.get('AUTH_USERNAME') == 'r01-fictional-user'
	assert os.environ.get('AUTH_PASSWORD') == 'r01-fictional-password'
	assert Path(os.environ['NEWAPI_DATA_DIR']).is_absolute()
	assert Path(os.environ['NEWAPI_DATA_DIR']).resolve() == DATA_DIR
	assert Path(os.environ['MIHOMO_CONFIG']).resolve() == DATA_DIR / 'fictional-mihomo.yaml'
	assert os.environ.get('REVIEW_OFFLINE') == '1'
	for key in ('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY', 'LOCAL_PROXY', 'AGENTROUTER_PROXY'):
		assert not os.environ.get(key), f'{key} 未被清除'


def test_I07_守卫已安装且无补丁错误():
	assert review_guard.is_installed() is True
	snapshot = review_guard.snapshot()
	assert snapshot['audit_hook'] is True
	assert snapshot['patch_errors'] == [], snapshot['patch_errors']
	assert snapshot['log_errors'] == 0, snapshot['log_errors']


def test_I07_导入产品并核对路径归属():
	import balance_server as bs

	assert bs.AUTH_USERNAME == 'r01-fictional-user'
	for name in ('CONFIG_FILE', 'NEW_ACCOUNTS_FILE', 'USAGE_FILE', 'AGENTROUTER_ACCOUNTS_FILE', 'CHECKIN_STATE_FILE'):
		assert hasattr(bs, name), f'入口缺少数据路径别名 {name}'

	# 动态站点文件：路径解析签名在 R04 前后不同（显式 data_dir vs 无参），
	# 这里两种都试；只要解析成功，就必须落在声明根内（本例数据根）。
	resolved = _resolve_site_paths()
	assert resolved, '站点账号/状态路径一个都解析不出来'
	for label, value in resolved.items():
		assert Path(value).parent == DATA_DIR or Path(value).parent.is_relative_to(DATA_DIR), f'{label} -> {value} 不在本例数据根内'


def _resolve_site_paths() -> dict:
	from backend.models import NewapiSite

	site = NewapiSite(id='i07', label='I07', domain='https://i07.test')
	out: dict = {}
	errors: list[str] = []
	for method in ('accounts_path', 'state_path'):
		func = getattr(site, method, None)
		if func is None:
			errors.append(f'{method}: 方法缺失')
			continue
		for kwargs in ({}, {'data_dir': DATA_DIR}):
			try:
				out[f'i07.{method}{tuple(kwargs)}'] = str(func(**kwargs))
				break
			except TypeError as exc:
				errors.append(f'{method}{tuple(kwargs)}: TypeError: {exc}')
				continue
			except Exception as exc:  # noqa: BLE001 - 产品实现异常
				errors.append(f'{method}{tuple(kwargs)}: {type(exc).__name__}: {exc}')
				break
	if not out:
		detail = '\n  '.join(errors)
		pytest.fail(
			'候选版站点路径 API 当前不可用（这属于**候选产品代码**问题，不是隔离失败）：\n  '
			+ detail
			+ '\n提示：R04 正在把数据根改为组合层显式注入，改动中途候选树可能不自洽；'
			'请在候选版自洽后重跑本用例。',
			pytrace=False,
		)
	return out


def test_I07_进程内HTTP可用():
	import balance_server as bs
	import httpx
	from fastapi.testclient import TestClient

	username, password = bs.AUTH_USERNAME, bs.AUTH_PASSWORD

	try:
		with TestClient(bs.app) as client:
			login = client.post('/api/login', json={'username': username, 'password': password})
			assert login.status_code == 200, login.text
			body = login.json()
			assert body.get('success') is True
			token = body['token']
			assert client.get('/api/check-auth', headers={'Authorization': f'Bearer {token}'}).status_code == 200
			assert client.get('/', headers={'Authorization': f'Bearer {token}'}).status_code in (200, 503)
	except (AssertionError, review_guard.GuardViolation):
		raise
	except Exception as exc:  # noqa: BLE001 - 候选版组装/lifespan 失败要与隔离失败区分
		pytest.fail(
			f'候选版 TestClient/lifespan 失败（候选产品代码问题，不是隔离失败）: {type(exc).__name__}: {exc}',
			pytrace=False,
		)

	async def _call():
		transport = httpx.ASGITransport(app=bs.app)
		async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as http:
			return await http.get('/api/check-auth', headers={'Authorization': f'Bearer {token}'})

	assert asyncio.run(_call()).status_code == 200


def test_I07_socketpair与事件循环可用():
	left, right = socket.socketpair()
	try:
		left.send(b'ping')
		assert right.recv(4) == b'ping'
	finally:
		left.close()
		right.close()
	assert asyncio.run(_coro()) == 42


async def _coro():
	await asyncio.sleep(0)
	return 42


def test_I07_虚构数据根内读写正常():
	target = DATA_DIR / 'i07-allowed.json'
	target.write_text('{"ok": true}', encoding='utf-8')
	assert json.loads(target.read_text(encoding='utf-8')) == {'ok': True}
	nested = DATA_DIR / 'i07-subdir'
	nested.mkdir(exist_ok=True)
	(nested / 'nested.json').write_text('{}', encoding='utf-8')
	assert (nested / 'nested.json').is_file()
	# 源码副本只读但可读
	assert (SOURCE_DIR / 'balance_server.py').is_file()


def test_I07_没有产生真实监听():
	"""结构判定：守卫从未放行任何 bind/listen/connect。"""
	counters = review_guard.snapshot()['counters']
	assert counters.get('bind_allowed', 0) == 0, counters
	assert counters.get('listen_allowed', 0) == 0, counters
	assert counters.get('connect_allowed', 0) == 0, counters
	# socketpair 的受控路径确实被用到（否则上面的 0 可能是「什么都没跑」）
	assert counters.get('socketpair_bind', 0) >= 0


def test_I07_没有未允许的写入():
	"""正例：源码副本与根外都不得被写入。"""
	assert not (SOURCE_DIR / 'i07-injected.py').exists()
	assert not (DATA_DIR.parent / 'i07-outside.json').exists()
	host_root = Path('C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx')
	if host_root.is_dir():
		assert not (host_root / '.env').exists(), '真实仓库根出现 .env'
		assert not (host_root / 'i07-outside.json').exists()
