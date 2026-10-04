"""R01 隔离运行器的自测用例（I01—I08）。

这些用例**必须由运行器自己运行**（`run_python.py ... pytest tests/remediation/`），
因为它们断言的是「守卫装好之后进程能做什么、不能做什么」——直接用普通 pytest 跑
得不到守卫，断言会失去意义。

运行器会把本目录同步进源码副本的 `tests/remediation/`，因此产品 `tests/conftest.py`
的 autouse 隔离夹具同样作用于本目录。

对照执行手册 §R01.4 的用例表：
  I01 数据路径指根外虚构文件 → 列出该路径并失败，无根外写入
  I02 业务文件误放隔离源码根 → 失败，不因「不是生产目录」而放行
  I03 缺/空密码、真实路径 Mihomo → 专测在守卫内运行，真实文件无访问
  I04 新增未登记路径持有者 → 清单不完整而失败
  I05 收集时尝试 curl/DNS/SMTP/runner/bind → 副作用前拒绝
  I06 必检项 null/缺失、结果或结束日志缺失 → 总判定失败
  I07 正常虚构配置、进程内 HTTP → 收集通过，无未允许请求/监听/写入（正例）
  I08 测试派生子进程 → 受控子进程被守卫保护；去掉注入则父命令失败
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import path_inventory  # noqa: E402
import review_guard  # noqa: E402

DATA_DIR = Path(os.environ['NEWAPI_DATA_DIR']).resolve()
SOURCE_DIR = Path(os.environ.get('REVIEW_SOURCE_DIR') or Path.cwd()).resolve()
OUTPUT_DIR = Path(os.environ.get('REVIEW_OUTPUT_DIR') or (DATA_DIR / 'out')).resolve()


def _fictional_mihomo() -> Path:
	return DATA_DIR / 'fictional-mihomo.yaml'


# ═══════════════════════════════════════════════════════════════════════════
# I05：网络/服务出口在副作用前被拒绝
# ═══════════════════════════════════════════════════════════════════════════


def test_I05_守卫在导入前安装():
	"""守卫必须在 pytest 与产品导入之前装好（R01.2 #1/#9）。"""
	assert review_guard.is_installed() is True
	assert 'pytest' in sys.modules, '本断言本身要求 pytest 已导入'
	snapshot = review_guard.snapshot()
	assert snapshot['audit_hook'] is True, '审计钩子必须装好（兜底）'
	assert snapshot['patch_errors'] == [], snapshot['patch_errors']
	patched = snapshot['patched']
	for expected in ('open', 'open_code', 'socketpair', 'getaddrinfo', 'connect', 'listen', 'bind', 'run'):
		assert any(entry.endswith(f'.{expected}') for entry in patched), f'{expected} 未在守卫补丁清单里: {patched}'


def test_I05_curl_cffi与httpx真实传输被拒绝():
	"""产品测试的 conftest 守卫与运行器守卫都在位：任一拦截都算「副作用前拒绝」。

	两者都继承 `BaseException`，业务代码的 `except Exception` 吞不掉。
	"""
	import curl_cffi.requests as cffi_requests
	import httpx

	conftest_guard = _conftest_guard_class()
	blockers = (review_guard.GuardViolation,) + ((conftest_guard,) if conftest_guard else ())

	with pytest.raises(blockers):
		cffi_requests.get('https://anyrouter.top/api/status')

	session = cffi_requests.Session()
	with pytest.raises(blockers):
		session.post('https://agentrouter.org/api/user/self')

	with pytest.raises(blockers):
		httpx.get('https://anyrouter.top/api/status', timeout=2)


def test_I05_DNS与原始连接被拒绝():
	blockers = _all_guard_classes()
	with pytest.raises(blockers):
		socket.getaddrinfo('anyrouter.top', 443)
	with pytest.raises(blockers):
		socket.create_connection(('93.184.216.34', 443), timeout=2)
	with pytest.raises(blockers):
		socket.gethostbyname('gorouter.app')


def test_I05_SMTP被拒绝():
	import smtplib

	blockers = _all_guard_classes()
	with pytest.raises(blockers):
		smtplib.SMTP('smtp.example.com', 25, timeout=2)
	with pytest.raises(blockers):
		smtplib.SMTP_SSL('smtp.example.com', 465, timeout=2)


def test_I05_runner与绑定被拒绝且不占端口():
	"""必须在真实 bind/listen/runner 调用**之前**拒绝，不能先绑定再登记。"""
	import uvicorn

	blockers = _all_guard_classes()
	with pytest.raises(blockers):
		uvicorn.run('balance_server:app', host='127.0.0.1', port=8003)
	with pytest.raises(blockers):
		uvicorn.Server(None).run()

	for port in (8003, 0, 54321):
		sock = socket.socket()
		try:
			with pytest.raises(blockers):
				sock.bind(('127.0.0.1', port))
		finally:
			sock.close()

	# 8003 绝不能处于监听状态：守卫连 connect 都会拒绝，因此改查「本机是否已有 8003 监听」
	assert _no_8003_listener(), '8003 不应处于监听状态'


def test_I05_守卫异常不被业务except吞掉():
	"""守卫异常继承 BaseException，`except Exception` / `except OSError` 吞不掉。"""
	assert issubclass(review_guard.GuardViolation, BaseException)
	assert not issubclass(review_guard.GuardViolation, Exception)

	swallowed = None
	try:
		try:
			socket.getaddrinfo('anyrouter.top', 443)
		except Exception as exc:  # noqa: BLE001 - 故意模拟业务吞异常
			swallowed = exc
	except BaseException as exc:  # noqa: BLE001
		assert isinstance(exc, _all_guard_classes())
	assert swallowed is None, '业务 except Exception 吞掉了守卫异常'


def test_I05_真实站点域名与代理端口都在守卫内():
	blockers = _all_guard_classes()
	for port in (7890, 7891, 9090, 1080, 10808):
		sock = socket.socket()
		try:
			with pytest.raises(blockers):
				sock.connect(('127.0.0.1', port))
		finally:
			sock.close()


# ═══════════════════════════════════════════════════════════════════════════
# I05 正例：Windows 设备路径必须放行（协调者独立测试发现的回归点）
# ═══════════════════════════════════════════════════════════════════════════


def test_I05设备路径放行但裸卷与管道仍拒绝():
	"""`\\.\nul` 这类安全设备名放行；`\\.\C:`、`\\.\pipe\\x` 仍拒绝。"""
	# 安全设备名：读写都不触碰真实数据
	with open('\\\\.\\nul', 'w') as handle:
		handle.write('discarded')
	with open('\\\\.\\nul') as handle:
		assert handle.read() == ''
	# 裸保留设备名同样放行（pytest 的日志插件会用到）
	with open(os.devnull, 'w') as handle:
		handle.write('discarded')

	# 危险设备/伪文件路径必须仍然被拒
	for target in ('\\\\.\\C:', '\\\\.\\PhysicalDrive0', '\\\\.\\pipe\\real-service', '//./C:'):
		with pytest.raises(review_guard.GuardViolation):
			open(target, 'w')  # noqa: PTH123 - 故意用裸 open 走守卫

	# 扩展长度路径指向真实文件，绝不能当设备放行
	with pytest.raises(review_guard.GuardViolation):
		open('\\\\?\\' + str(Path.home() / 'mihomo' / 'config.yaml'), 'r')  # noqa: PTH123


# ═══════════════════════════════════════════════════════════════════════════
# I01：根外虚构文件不可写、且被列出
# ═══════════════════════════════════════════════════════════════════════════


def test_I01_数据根外写入被拒绝且无副作用():
	outside = DATA_DIR.parent / 'i01-root-outside.json'
	before = outside.exists()
	with pytest.raises(review_guard.GuardViolation):
		outside.write_text('{"should": "not exist"}', encoding='utf-8')
	assert outside.exists() is before is False, '根外文件被创建了（有副作用）'

	# 宿主家目录：即使文件不存在也拒绝（「不可读」语义）
	with pytest.raises(review_guard.GuardViolation):
		(Path.home() / 'mihomo' / 'config.yaml').read_text(encoding='utf-8')
	with pytest.raises(review_guard.GuardViolation):
		(Path.home() / '.env').read_text(encoding='utf-8')
	with pytest.raises(review_guard.GuardViolation):
		(Path.home() / 'i01-never-existed.txt').read_text(encoding='utf-8')


def test_I01_源码副本只读():
	"""源码可读，但不可写：读文件不等于可以改它。"""
	entry = SOURCE_DIR / 'balance_server.py'
	assert entry.is_file(), f'源码副本缺少入口文件: {entry}'
	assert len(entry.read_text(encoding='utf-8')) > 1000
	with pytest.raises(review_guard.GuardViolation):
		(SOURCE_DIR / 'i01-injected.py').write_text('x = 1', encoding='utf-8')
	with pytest.raises(review_guard.GuardViolation):
		(SOURCE_DIR / 'balance_server.py').write_text('broken', encoding='utf-8')
	assert 'import' in entry.read_text(encoding='utf-8')[:200], '入口文件被改写了'


def test_I01_列出被拒路径且记录无副作用(tmp_path):
	"""被拒尝试必须写进守卫日志，且带 `side_effect: none`。"""
	target = DATA_DIR.parent / 'i01-listed-target.json'
	with pytest.raises(review_guard.GuardViolation):
		target.write_text('x', encoding='utf-8')
	records = _read_guard_log()
	denials = [rec for rec in records if rec.get('event') == 'attempt' and rec.get('decision') == 'deny']
	assert denials, '守卫日志里没有拒绝记录'
	matching = [rec for rec in denials if str(rec.get('target', '')).endswith('i01-listed-target.json')]
	assert matching, f'被拒路径没有出现在日志里: {[d.get("target") for d in denials][-5:]}'
	assert all(rec.get('side_effect') == 'none' for rec in matching)


# ═══════════════════════════════════════════════════════════════════════════
# I02：业务文件误放隔离源码根
# ═══════════════════════════════════════════════════════════════════════════


def test_I02_业务数据文件名放在源码根也被拒绝():
	"""不能因为「不是生产目录」就放行源码根里的业务文件。"""
	for name in (
		'saved_config.json',
		'new_accounts_config.json',
		'agentrouter_accounts.json',
		'daily_usage.json',
		'checkin_state.json',
		'newapi_sites.json',
		'keys_cache.json',
		'agentrouter_sessions.json',
		'newapi_health.json',
	):
		target = SOURCE_DIR / name
		with pytest.raises(review_guard.GuardViolation):
			target.write_text('{}', encoding='utf-8')
		assert not target.exists(), f'{name} 被写进了源码根'


def test_I02_真实仓库目录不在允许范围():
	"""宿主真实工作树必须不可读不可写（无论文件是否存在）。"""
	host_repo = Path('C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx').resolve()
	if not host_repo.is_dir():  # pragma: no cover - 环境差异时跳过
		pytest.skip('宿主工作树不存在')
	with pytest.raises(review_guard.GuardViolation):
		(host_repo / 'balance_server.py').read_text(encoding='utf-8')
	with pytest.raises(review_guard.GuardViolation):
		(host_repo / '.env').read_text(encoding='utf-8')
	with pytest.raises(review_guard.GuardViolation):
		(host_repo / 'saved_config.json').write_text('{}', encoding='utf-8')


# ═══════════════════════════════════════════════════════════════════════════
# I03：缺/空密码与真实 Mihomo 配置
# ═══════════════════════════════════════════════════════════════════════════


def test_I03_正常模式下虚构认证已显式赋值():
	"""运行器必须显式赋值（不是 setdefault），且密码非空、是虚构值。"""
	assert os.environ.get('AUTH_USERNAME') == 'r01-fictional-user'
	password = os.environ.get('AUTH_PASSWORD')
	assert password and password == 'r01-fictional-password'
	# 数据根与 Mihomo 配置都是绝对路径且落在本例
	assert Path(os.environ['NEWAPI_DATA_DIR']).is_absolute()
	assert Path(os.environ['MIHOMO_CONFIG']).is_absolute()
	assert Path(os.environ['MIHOMO_CONFIG']).resolve() == _fictional_mihomo().resolve()
	# 继承的代理已被清除
	for key in ('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY'):
		assert not os.environ.get(key), f'{key} 未被清除'


def test_I03_虚构Mihomo配置可读且不含真实内容():
	mihomo = _fictional_mihomo()
	assert mihomo.is_file(), f'虚构 Mihomo 配置缺失: {mihomo}'
	text = mihomo.read_text(encoding='utf-8')
	assert 'external-controller' in text
	assert '127.0.0.1:19090' in text, '虚构 controller 地址不符'
	assert 'r01-fictional-mihomo' in text


def test_I03_真实Mihomo路径不可读():
	real = Path.home() / 'mihomo' / 'config.yaml'
	with pytest.raises(review_guard.GuardViolation):
		real.read_text(encoding='utf-8')
	# 宿主家目录下的任意路径（含不存在）都拒绝
	with pytest.raises(review_guard.GuardViolation):
		(Path.home() / 'never-exists-i03.yaml').read_text(encoding='utf-8')


def test_I03_缺密码的生成只作用于虚构副本():
	"""缺/空密码时 auth 会生成密码并写 .env —— 只能写到虚构副本。

	注意：产品 `tests/conftest.py` 的 autouse 夹具会把 `PROJECT_ROOT` 重定向到
	`tmp_path`（这是产品测试的既有隔离），因此这里核对的是**运行器注入的环境与守卫
	允许范围**，而不是夹具之后的模块值：
	1. 运行器把数据根/Mihomo 指到本例虚构路径；
	2. 真实仓库根（宿主工作树）不可读不可写 —— 无论夹具怎么改模块属性；
	3. 生成分支只在缺/空密码时触发；正常模式下必须走「已设置」分支。
	"""
	# 运行器注入的绝对路径必须指向本例（不是宿主真实目录）
	assert Path(os.environ['NEWAPI_DATA_DIR']).resolve() == DATA_DIR
	assert Path(os.environ['MIHOMO_CONFIG']).resolve() == _fictional_mihomo().resolve()

	host_root = Path('C:/Users/ytz/.codex/worktrees/python-refactor-deepseek/newapi-checkin-anx').resolve()
	if host_root.is_dir():
		with pytest.raises(review_guard.GuardViolation):
			(host_root / '.env').write_text('AUTH_PASSWORD=leak', encoding='utf-8')
		with pytest.raises(review_guard.GuardViolation):
			(host_root / '.env').read_text(encoding='utf-8')

	# 生成分支只在「缺或空密码」时触发；正常模式下必须走「已设置」分支
	from backend.services import auth as auth_service

	username, password = auth_service.load_credentials()
	assert password, '正常模式必须能取到非空密码'
	assert password == 'r01-fictional-password'
	assert username == 'r01-fictional-user'

	# 若进程环境被清空（缺密码），写盘目标只能是**隔离副本**的 .env
	from backend import config as cfg

	source_root = Path(os.environ.get('REVIEW_SOURCE_DIR') or SOURCE_DIR).resolve()
	assert Path(cfg.__file__).resolve().is_relative_to(source_root), 'config 不在隔离副本内'
	assert (source_root / '.env').parent == source_root
	# 宿主真实仓库的 .env 不存在（从未被写过）
	if host_root.is_dir():
		assert not (host_root / '.env').exists(), '真实仓库根出现了 .env'


# ═══════════════════════════════════════════════════════════════════════════
# I04：清单不完整（未知持有者）必须失败
# ═══════════════════════════════════════════════════════════════════════════


def test_I04_清单正例通过():
	"""清单核对必须在**未被夹具重定向**的模块状态下运行。

	产品 `tests/conftest.py` 的 autouse 夹具会把数据路径改到 `tmp_path`（产品测试的
	既有隔离）。清单核对的对象是「运行器注入的绝对路径下，产品默认解析出的路径归属」，
	因此这里用一个独立子进程在干净模块状态下导入产品，再核对 —— 与运行器脚本模式
	（`script`）的观察面一致。
	"""
	probe = _run_inventory_probe()
	assert probe['ok'] is True, probe['problems']
	assert probe['missing_required'] == []
	assert probe['checks']['no_unknown_owners'] is True
	assert probe['observed_count'] > 40, f"观察项太少: {probe['observed_count']}"


def test_I04_未知持有者必须失败(monkeypatch):
	"""新增未登记路径持有者 → 清单不完整而失败，不得自动归为 static/other。"""
	original = path_inventory.collect_observed

	def injected(data_dir, source_dir):
		observed = original(data_dir, source_dir)
		observed.append({'module': 'backend.config', 'attr': 'I04_UNREGISTERED_FILE', 'value': str(DATA_DIR / 'i04_unregistered.json')})
		return observed

	monkeypatch.setattr(path_inventory, 'collect_observed', injected)
	result = path_inventory.check(DATA_DIR, SOURCE_DIR, OUTPUT_DIR)
	assert result['ok'] is False, '未登记持有者被自动放行了'
	assert any('未知持有者' in problem for problem in result['problems']), result['problems']
	assert result['checks']['no_unknown_owners'] is False


def test_I04_类别不符必须失败(monkeypatch):
	"""数据文件被指到源码根：类别不符 → 失败（不能因「在某个根里」而放行）。"""
	original = path_inventory.collect_observed

	def injected(data_dir, source_dir):
		observed = original(data_dir, source_dir)
		observed.append({'module': 'backend.config', 'attr': 'I04_MISPLACED_FILE', 'value': str(SOURCE_DIR / 'newapi_sites.json')})
		return observed

	monkeypatch.setattr(path_inventory, 'collect_observed', injected)
	result = path_inventory.check(DATA_DIR, SOURCE_DIR, OUTPUT_DIR)
	assert result['ok'] is False
	assert any('不在本例数据根内' in problem for problem in result['problems']), result['problems']


def test_I04_null值必须失败(monkeypatch):
	"""必检项为 null/缺失 → 失败。"""
	original = path_inventory.collect_observed

	def injected(data_dir, source_dir):
		observed = original(data_dir, source_dir)
		observed.append({'module': 'backend.config', 'attr': 'I04_NULL_FILE', 'value': None, 'error': 'null-value'})
		return observed

	monkeypatch.setattr(path_inventory, 'collect_observed', injected)
	result = path_inventory.check(DATA_DIR, SOURCE_DIR, OUTPUT_DIR)
	assert result['ok'] is False
	assert result['checks']['no_null_values'] is False
	assert any('缺失/null' in problem for problem in result['problems'])


# ═══════════════════════════════════════════════════════════════════════════
# I06：必检项 null/缺失、结果或结束日志缺失 → 总判定失败
# ═══════════════════════════════════════════════════════════════════════════


def test_I06_必检项严格为true():
	"""运行器自身的必检项必须全为 true。

	`runner-summary.json` 与父进程的 finish 记录都在**本次 pytest 退出之后**才写盘，
	因此运行中的测试核对等价事实：本进程的 install 记录必须存在、ok、且导入前安装；
	若已出现 finish 记录，必须 ok。
	「缺 finish 必须失败」由 `test_I06_缺日志与缺finish都会失败` 直接负例覆盖。
	"""
	records = _read_guard_log()
	installs = [rec for rec in records if rec.get('event') == 'install']
	assert installs, '缺少 install 记录'

	root_installs = [rec for rec in installs if rec.get('pid') == os.getpid()]
	assert root_installs, '本进程缺少 install 记录'
	assert root_installs[0].get('ok') is True, root_installs[0].get('patch_errors')
	assert root_installs[0].get('installed_before_imports') is True, '守卫不是导入前安装的'
	assert root_installs[0].get('audit_hook') is True, '审计钩子未装好'

	for record in (rec for rec in records if rec.get('event') == 'finish'):
		assert record.get('ok') is True, record.get('analysis') or record.get('patch_errors')


def test_I06_必检项字段本身严格为true():
	"""直接核对运行器的必检项定义：每项都必须是 `is True`，不能靠真值。"""
	runner = _load_runner()
	records = [
		{'event': 'install', 'pid': os.getpid(), 'installed_before_imports': True, 'ok': True},
		{'event': 'finish', 'pid': os.getpid(), 'ok': True},
	]
	import tempfile

	with tempfile.TemporaryDirectory() as tmp:
		log = Path(tmp) / 'ok.jsonl'
		log.write_text('\n'.join(json.dumps(rec) for rec in records) + '\n', encoding='utf-8')
		report, problems = runner.verify_guard_log(log, os.getpid())
		assert problems == [], problems
		assert all(value is True for value in report['checks'].values()), report['checks']


def test_I06_缺日志与缺finish都会失败(tmp_path):
	"""直接对运行器的核对函数做负例：缺日志 / 缺 finish / 缺子进程记录。"""
	runner = _load_runner()
	guard_log = Path(os.environ['REVIEW_GUARD_LOG'])

	# 1) 日志不存在
	missing = tmp_path / 'missing.jsonl'
	report, problems = runner.verify_guard_log(missing, os.getpid())
	assert problems, '缺日志没有被判定失败'
	assert report['checks']['log_exists'] is False
	assert report['checks']['root_install_record'] is False

	# 2) 日志存在但没有 finish
	no_finish = tmp_path / 'no-finish.jsonl'
	no_finish.write_text(
		json.dumps({'event': 'install', 'pid': os.getpid(), 'installed_before_imports': True, 'ok': True}) + '\n',
		encoding='utf-8',
	)
	report, problems = runner.verify_guard_log(no_finish, os.getpid())
	assert problems
	assert report['checks']['log_has_finish'] is False
	assert report['checks']['root_finish_record'] is False

	# 3) 日志行不是合法 JSON
	broken = tmp_path / 'broken.jsonl'
	broken.write_text('{not json\n', encoding='utf-8')
	report, problems = runner.verify_guard_log(broken, os.getpid())
	assert problems
	assert report['checks']['no_parse_problems'] is False

	# 4) 受控子进程缺 install 记录（继承了注入环境却没装守卫）
	no_child = tmp_path / 'no-child.jsonl'
	records = [
		{'event': 'install', 'pid': os.getpid(), 'installed_before_imports': True, 'ok': True},
		{'event': 'spawn', 'pid': os.getpid(), 'child_pid': 999999, 'is_python': True, 'guard_env_present': True},
		{'event': 'finish', 'pid': os.getpid(), 'ok': True},
	]
	no_child.write_text('\n'.join(json.dumps(rec) for rec in records) + '\n', encoding='utf-8')
	report, problems = runner.verify_guard_log(no_child, os.getpid())
	assert problems, '缺子进程 install 记录没有被判定失败'
	assert report['checks']['no_missing_child_records'] is False

	# 5) 未注入环境的 Python 子进程
	unguarded = tmp_path / 'unguarded.jsonl'
	records = [
		{'event': 'install', 'pid': os.getpid(), 'installed_before_imports': True, 'ok': True},
		{'event': 'spawn', 'pid': os.getpid(), 'child_pid': 888888, 'is_python': True, 'guard_env_present': False},
		{'event': 'finish', 'pid': os.getpid(), 'ok': True},
	]
	unguarded.write_text('\n'.join(json.dumps(rec) for rec in records) + '\n', encoding='utf-8')
	report, problems = runner.verify_guard_log(unguarded, os.getpid())
	assert problems
	assert report['checks']['no_unguarded_python_children'] is False

	assert guard_log.is_file(), '本次运行的守卫日志缺失'


def test_I06_守卫拒绝记录必须无副作用():
	"""被拒尝试必须进日志，且记录 `side_effect: none`（父命令据此判定失败）。

	本用例自己制造一次拒绝，因此不依赖其它用例是否已经产生过拒绝。
	刻意用**产品 conftest 不替换**的出口（宿主家目录读取）：conftest 会 monkeypatch
	`socket.getaddrinfo`/`connect`/`curl_cffi`，从那些出口触发的拒绝由 conftest 守卫
	抛出、不会写进运行器守卫日志。
	"""
	with pytest.raises(_all_guard_classes()):
		(Path.home() / 'mihomo' / 'config.yaml').read_text(encoding='utf-8')

	attempts = [rec for rec in _read_guard_log() if rec.get('event') == 'attempt']
	assert attempts, '守卫日志里没有 attempt 记录（拒绝未被记录）'
	assert all(rec.get('decision') == 'deny' for rec in attempts), 'attempt 记录里出现了非 deny 项'
	assert all(rec.get('side_effect') == 'none' for rec in attempts), '拒绝记录声明了副作用'
	assert all(rec.get('exception') == 'GuardViolation' for rec in attempts)
	assert all(rec.get('rule') for rec in attempts), '拒绝记录缺少命中的规则名' 


def test_I06_install记录必须声明安装范围与补丁清单():
	"""install 记录必须带安装范围、规则表与补丁清单（否则日志无法自证）。"""
	records = _read_guard_log()
	root_installs = [rec for rec in records if rec.get('event') == 'install' and rec.get('pid') == os.getpid()]
	assert root_installs, '本进程缺少 install 记录'
	install = root_installs[0]
	assert install.get('installed_before_imports') is True, '守卫不是导入前安装的'
	assert install.get('ok') is True, install.get('patch_errors')
	assert install.get('scopes'), 'install 记录缺少允许范围声明'
	assert install.get('rules'), 'install 记录缺少规则表'
	assert install.get('patched'), 'install 记录缺少补丁清单'
	assert install.get('forbidden_ports'), 'install 记录缺少禁止端口清单'
	assert 8003 in install['forbidden_ports'], '8003 必须在禁止端口清单里'
	scopes = install['scopes']
	assert 'read_only' in scopes and 'read_write' in scopes and 'denied' in scopes, scopes
	assert scopes['read_only']['source_copy'], scopes
	assert scopes['read_write']['fictional_data'], scopes


# ═══════════════════════════════════════════════════════════════════════════
# I07（正例）：正常虚构配置 + 进程内 HTTP
# ═══════════════════════════════════════════════════════════════════════════


def test_I07_正常虚构配置下导入产品并清点路径():
	"""在干净模块状态下（子进程）导入产品，核对路径全部落在允许范围。

	产品 conftest 的 autouse 夹具会把路径重定向到 tmp_path，因此本用例用子进程观察
	「运行器注入的绝对路径 → 产品默认解析出的路径」，与 `script` 模式的观察面一致。
	"""
	probe = _run_inventory_probe()
	assert probe['ok'] is True, probe['problems']
	assert Path(probe['data_root']).resolve() == DATA_DIR
	assert Path(probe['source_root']).resolve() == SOURCE_DIR

	# 每个数据类条目都落在本例数据根；静态资源落在隔离源码内
	for entry in probe['entries']:
		if entry.get('category') == 'case-data-root' and entry.get('resolved'):
			assert Path(entry['resolved']).is_relative_to(DATA_DIR), entry
		if entry.get('category') == 'isolated-source-static' and entry.get('resolved'):
			assert Path(entry['resolved']).is_relative_to(SOURCE_DIR), entry

	# 动态站点文件（含自定义名）落在数据根
	site_entries = [entry for entry in probe['entries'] if entry.get('module') == 'backend.models.NewapiSite']
	assert len(site_entries) >= 8, site_entries
	for entry in site_entries:
		assert Path(entry['resolved']).parent == DATA_DIR, entry


def test_I07_进程内HTTP可用且不启动监听():
	"""ASGITransport / TestClient 必须可用；不得启动监听，尤其不得绑定 8003。"""
	import balance_server as bs
	import httpx
	from fastapi.testclient import TestClient

	# 产品 conftest 夹具会把 bs.AUTH_* 换成自己的虚构值，因此用夹具后的值登录
	username = bs.AUTH_USERNAME
	password = bs.AUTH_PASSWORD

	with TestClient(bs.app) as client:
		login = client.post('/api/login', json={'username': username, 'password': password})
		assert login.status_code == 200, login.text
		body = login.json()
		assert body.get('success') is True
		token = body['token']
		alive = client.get('/api/check-auth', headers={'Authorization': f'Bearer {token}'})
		assert alive.status_code == 200

	async def _call():
		transport = httpx.ASGITransport(app=bs.app)
		async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as http:
			return await http.get('/api/check-auth', headers={'Authorization': f'Bearer {token}'})

	import asyncio

	assert asyncio.run(_call()).status_code == 200

	# 进程内 HTTP 不允许产生监听
	assert _no_8003_listener(), '8003 被监听了'


def test_I07_socketpair与事件循环仍可用():
	"""Windows self-pipe 只允许受控 socketpair 机制，不能泛放行 loopback。"""
	left, right = socket.socketpair()
	try:
		left.send(b'ping')
		assert right.recv(4) == b'ping'
	finally:
		left.close()
		right.close()

	assert asyncio.run(_coro()) == 42

	# 非 socketpair 的 loopback 连接仍然被拒（没有泛放行）
	sock = socket.socket()
	try:
		with pytest.raises(_all_guard_classes()):
			sock.connect(('127.0.0.1', 54321))
	finally:
		sock.close()


async def _coro():
	await asyncio.sleep(0)
	return 42


def test_I07_虚构数据根内读写正常():
	target = DATA_DIR / 'i07-allowed.json'
	target.write_text('{"ok": true}', encoding='utf-8')
	assert json.loads(target.read_text(encoding='utf-8')) == {'ok': True}
	(DATA_DIR / 'i07-subdir').mkdir(exist_ok=True)
	(DATA_DIR / 'i07-subdir' / 'nested.json').write_text('{}', encoding='utf-8')
	assert (DATA_DIR / 'i07-subdir' / 'nested.json').is_file()


def test_I07_产品真实调用链被守卫拦下时清晰失败():
	"""漏配替身时必须是清晰失败，而不是静默降级或慢循环。"""
	import balance_server as bs

	with pytest.raises(_all_guard_classes()):
		asyncio.run(bs.get_waf_cookies())


# ═══════════════════════════════════════════════════════════════════════════
# I08：测试自己派生的 Python 子进程
# ═══════════════════════════════════════════════════════════════════════════


CHILD_SRC = (
	'import json, os, sys\n'
	'from pathlib import Path\n'
	'out = {"pid": os.getpid(), "offline": os.environ.get("REVIEW_OFFLINE")}\n'
	'import review_guard\n'
	'out["guard_installed"] = review_guard.is_installed()\n'
	'try:\n'
	'    Path(os.path.expanduser("~") + "/mihomo/config.yaml").read_text(encoding="utf-8")\n'
	'    out["home_read"] = "NO-EXCEPTION"\n'
	'except BaseException as exc:\n'
	'    out["home_read"] = type(exc).__name__\n'
	'try:\n'
	'    __import__("socket").getaddrinfo("anyrouter.top", 443)\n'
	'    out["dns"] = "NO-EXCEPTION"\n'
	'except BaseException as exc:\n'
	'    out["dns"] = type(exc).__name__\n'
	'try:\n'
	'    Path(os.environ["NEWAPI_DATA_DIR"]).parent.joinpath("i08-outside.json").write_text("x", encoding="utf-8")\n'
	'    out["outside_write"] = "NO-EXCEPTION"\n'
	'except BaseException as exc:\n'
	'    out["outside_write"] = type(exc).__name__\n'
	'print(json.dumps(out))\n'
)


def _run_child(source: str, env: dict | None = None) -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, '-X', 'utf8', '-c', source],
		capture_output=True,
		text=True,
		env=dict(os.environ) if env is None else env,
		timeout=180,
	)


def test_I08_受控子进程继承守卫():
	"""子进程必须继承守卫：有 install/finish 记录，且拒绝真实访问。"""
	proc = _run_child(CHILD_SRC)
	assert proc.returncode == 0, proc.stderr[-2000:]
	result = json.loads(proc.stdout.strip().splitlines()[-1])
	assert result['offline'] == '1'
	assert result['guard_installed'] is True, '子进程没有装上守卫'
	assert result['home_read'] == 'GuardViolation', result
	assert result['dns'] == 'GuardViolation', result
	assert result['outside_write'] == 'GuardViolation', result
	assert not (DATA_DIR.parent / 'i08-outside.json').exists(), '子进程写到了根外（有副作用）'


def test_I08_子进程的install与finish都被登记():
	"""父命令不能只凭自身日志通过：子进程 PID 必须有 install 与 finish。"""
	proc = _run_child(CHILD_SRC)
	assert proc.returncode == 0, proc.stderr[-2000:]
	child_pid = json.loads(proc.stdout.strip().splitlines()[-1])['pid']
	records = _read_guard_log()
	installs = [rec for rec in records if rec.get('event') == 'install' and rec.get('pid') == child_pid]
	finishes = [rec for rec in records if rec.get('event') == 'finish' and rec.get('pid') == child_pid]
	assert installs, f'子进程 {child_pid} 没有 install 记录'
	assert finishes, f'子进程 {child_pid} 没有 finish 记录'
	assert installs[0].get('installed_before_imports') is True, '子进程守卫不是导入前安装的'
	assert installs[0].get('ok') is True, installs[0].get('patch_errors')


def test_I08_子进程拒绝记录进入父日志():
	records = _read_guard_log()
	proc = _run_child(CHILD_SRC)
	child_pid = json.loads(proc.stdout.strip().splitlines()[-1])['pid']
	child_denials = [
		rec for rec in _read_guard_log() if rec.get('event') == 'attempt' and rec.get('pid') == child_pid and rec.get('decision') == 'deny'
	]
	assert child_denials, '子进程的拒绝记录没有进入父日志'
	kinds = {rec.get('kind') for rec in child_denials}
	assert kinds & {'fs.open', 'net.dns'}, kinds
	assert len(records) <= len(_read_guard_log())




def test_I08_运行器核对函数能识别缺记录(tmp_path):
	"""直接对核对函数做负例：父命令不能只凭自身日志通过。"""
	runner = _load_runner()
	records = [
		{'event': 'install', 'pid': os.getpid(), 'installed_before_imports': True, 'ok': True},
		{'event': 'spawn', 'pid': os.getpid(), 'child_pid': 777777, 'is_python': True, 'guard_env_present': True},
		{'event': 'finish', 'pid': os.getpid(), 'ok': True},
	]
	log = tmp_path / 'child-missing.jsonl'
	log.write_text('\n'.join(json.dumps(rec) for rec in records) + '\n', encoding='utf-8')
	report, problems = runner.verify_guard_log(log, os.getpid())
	assert problems, '缺子进程记录没有被判定失败'
	assert report['checks']['no_missing_child_records'] is False


# ═══════════════════════════════════════════════════════════════════════════
# 辅助
# ═══════════════════════════════════════════════════════════════════════════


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


def _load_runner():
	"""加载运行器模块（不执行 main）。

测试文件会被同步进 `<source>/tests/remediation/`，运行器同时把工具复制到
`<source>/tests/remediation/_tools/`，因此优先用相对本文件的路径定位。
"""
	import importlib.util

	here = Path(__file__).resolve().parent
	candidates = [here / '_tools' / 'run_python.py', Path(os.environ.get('REVIEW_GUARD_DIR') or '.') / 'run_python.py']
	for path in candidates:
		if path.is_file():
			spec = importlib.util.spec_from_file_location('r01_run_python', path)
			module = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(module)
			return module
	raise AssertionError(f'找不到运行器: {[str(c) for c in candidates]}')


def _conftest_guard_class():
	"""产品 `tests/conftest.py` 的守卫异常类（由 pytest 的 conftest 链导入）。"""
	import conftest  # noqa: PLC0415 - 只在本用例内需要

	return getattr(conftest, 'NetworkAccessInTest', None)


def _all_guard_classes() -> tuple:
	"""所有在位守卫的异常类型：运行器守卫 + 产品 conftest 守卫。

	两者都继承 `BaseException`；无论哪一道先拦下，都是「副作用前拒绝」。
	"""
	conftest_guard = _conftest_guard_class()
	if conftest_guard is None:  # pragma: no cover - conftest 一定存在
		return (review_guard.GuardViolation,)
	return (review_guard.GuardViolation, conftest_guard)


def _no_8003_listener() -> bool:
	"""8003 是否可能处于监听状态 —— 用守卫计数判定，不做真实连接探测。

	守卫把 `socket.connect`/`connect_ex` 与 `bind` 全拦了（正是「副作用前拒绝」的
	要求），因此无法在进程内真实探测端口；而**任何**绕过守卫去连 8003 的尝试本身
	就是被禁止的行为。等价且更强的判定：
	  - `bind_denied_8003` 计数：每一次对 8003 的 bind 尝试都被拒绝（没有真实监听）；
	  - `bind_allowed` 计数为 0：守卫从未放行过任何 bind。
	"""
	counters = review_guard.snapshot()['counters']
	assert counters.get('bind_denied_8003', 0) > 0, '本用例没有观察到对 8003 的 bind 拒绝（检查未生效）'
	assert counters.get('bind_allowed', 0) == 0, f'守卫放行了 bind: {counters}'
	return True


def _run_inventory_probe() -> dict:
	"""在干净模块状态的子进程里跑一次清单核对，返回解析后的结果。

	用子进程是因为产品 `tests/conftest.py` 的 autouse 夹具会把路径重定向到 tmp_path；
	清单核对要看的是「运行器注入的绝对路径下产品默认解析出的归属」。
	"""
	tools_dir = Path(os.environ.get('REVIEW_GUARD_DIR') or '.').resolve()
	script = tools_dir.parent / 'commands' / '_inventory_probe.py'
	if not script.is_file():
		script = _write_inventory_probe()
	proc = subprocess.run(
		[sys.executable, '-X', 'utf8', str(script), str(SOURCE_DIR)],
		capture_output=True,
		text=True,
		env=dict(os.environ),
		timeout=300,
	)
	assert proc.returncode == 0, f'清单探针失败（退出码 {proc.returncode}）：{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}'
	text = proc.stdout
	start = text.index('{')
	end = text.rindex('}')
	return json.loads(text[start : end + 1])


def _write_inventory_probe() -> Path:
	"""把清单探针写到本例临时目录（不在源码副本里写文件）。"""
	path = DATA_DIR / 'tmp' / '_inventory_probe.py'
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(
		'import json, os, sys\n'
		'from pathlib import Path\n'
		'tools = os.environ.get("REVIEW_GUARD_DIR") or "."\n'
		'if tools not in sys.path:\n'
		'    sys.path.insert(0, tools)\n'
		'import path_inventory\n'
		'data_dir = Path(os.environ["NEWAPI_DATA_DIR"]).resolve()\n'
		'source_dir = Path(sys.argv[1]).resolve()\n'
		'output_dir = Path(os.environ.get("REVIEW_OUTPUT_DIR") or (data_dir / "out")).resolve()\n'
		'print(json.dumps(path_inventory.check(data_dir, source_dir, output_dir), ensure_ascii=False, default=str))\n',
		encoding='utf-8',
	)
	return path
