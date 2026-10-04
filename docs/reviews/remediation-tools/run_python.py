"""R01 隔离运行器：在安装守卫、设定虚构环境之后才导入 pytest / 产品代码。

CLI（沿用旧 harness，见执行手册 §R01.2）：

    run_python.py --source <源码副本> --data <本例根> --guard-log <日志> [--hostile] pytest <参数...>
    run_python.py --source <源码副本> --data <本例根> --guard-log <日志> [--hostile] script <脚本> <参数...>

行为要点
--------

1. **只用标准库**；在导入 pytest/产品之前完成：清环境 → 显式赋虚构环境 → 写守卫配置 →
   安装守卫 → 记录安装结果；
2. 显式**赋值**（不是 `setdefault`）`AUTH_USERNAME` / 非空 `AUTH_PASSWORD` /
   绝对 `NEWAPI_DATA_DIR` / 虚构 `MIHOMO_CONFIG`；继承来的代理、邮件等变量被清除。
   日志只记变量名/来源/条件，不打印秘密值；
3. `--hostile` 用于「故意破坏」的负例：**不替它补值**（不提供虚构认证），
   但守卫仍然先装好 —— 破坏点必须被守卫记录成拒绝，而不是静默执行；
4. `--env/--unset/--cwd/--prepare-dotenv` 用于「先装守卫，再设待测环境，最后导入」的
   配置边界用例；这些是**待测环境**，不是补值；
5. 结束核对：日志必须存在、本 PID 必须有 install 与 finish、无解析错误、
   每个 Python 子进程都必须有 install+finish 且继承了注入环境；任一不满足则总退出码非零
   （即使 pytest 通过）；
6. 保留旧运行器的可复现设置：显式 `-p pytest_mock`、禁用插件自动发现、
   默认 `--ignore=tests/test_waf.py`。
"""

from __future__ import annotations

import argparse
import json
import os
import runpy
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS_DIR = str(HERE)
LOG_ENV = 'REVIEW_GUARD_LOG'
CONFIG_ENV = 'REVIEW_GUARD_CONFIG'

PROXY_KEYS = {
	'HTTP_PROXY',
	'HTTPS_PROXY',
	'ALL_PROXY',
	'NO_PROXY',
	'FTP_PROXY',
	'LOCAL_PROXY',
	'AGENTROUTER_PROXY',
	'ANYROUTER_PROXY',
}
MAIL_PREFIXES = ('SMTP_', 'MAIL_', 'EMAIL_')
CREDENTIAL_KEYS = {
	'AUTH_USERNAME',
	'AUTH_PASSWORD',
	'NEWAPI_DATA_DIR',
	'MIHOMO_CONFIG',
	'MIHOMO_CONFIG_FILE',
	'MIHOMO_GROUP',
	'ANTHROPIC_API_KEY',
	'OPENAI_API_KEY',
}
KEEP_KEYS = {
	'SYSTEMROOT',
	'WINDIR',
	'PATH',
	'PATHEXT',
	'COMSPEC',
	'SYSTEMDRIVE',
	'NUMBER_OF_PROCESSORS',
	'PROCESSOR_ARCHITECTURE',
	'USERPROFILE',
	'HOMEDRIVE',
	'HOMEPATH',
	'APPDATA',
	'LOCALAPPDATA',
	'PROGRAMDATA',
	'PROGRAMFILES',
	'PROGRAMFILES(X86)',
	'COMMONPROGRAMFILES',
	'LANG',
	'LC_ALL',
	'PYTHONIOENCODING',
	'PYTHONUTF8',
	'VIRTUAL_ENV',
	'UV_PROJECT_ENVIRONMENT',
	'USERNAME',
	'USERDOMAIN',
	'COMPUTERNAME',
	'OS',
	'TERM',
	'TERM_PROGRAM',
	'COLORTERM',
	'NO_COLOR',
	'FORCE_COLOR',
	'GIT_TERMINAL_PROMPT',
	'PROMPT',
	'PSMODULEPATH',
	'PYTEST_ADDOPTS',
}

FICTIONAL_USERNAME = 'r01-fictional-user'
FICTIONAL_PASSWORD = 'r01-fictional-password'
FICTIONAL_MIHOMO_SECRET_MARKER = 'r01-fictional-mihomo'


# ── 环境策略 ────────────────────────────────────────────────────────────────

def _keepable(key: str) -> bool:
	upper = key.upper()
	return upper in KEEP_KEYS or upper.startswith('ZLINK_')


def build_env(data: Path, source: Path, mihomo_config: Path, *, hostile: bool, temp_dir: Path, output_dir: Path) -> tuple[dict, dict]:
	"""返回 (环境, 策略记录)。策略记录只写名字/来源/条件，不含秘密值。"""
	env: dict[str, str] = {}
	policy: dict = {'cleared': [], 'kept': [], 'assigned': {}, 'hostile': hostile}
	for key, value in os.environ.items():
		upper = key.upper()
		if upper in PROXY_KEYS or 'PROXY' in upper:
			policy['cleared'].append(key)
			continue
		if any(upper.startswith(prefix) for prefix in MAIL_PREFIXES):
			policy['cleared'].append(key)
			continue
		if upper in CREDENTIAL_KEYS:
			policy['cleared'].append(key)
			continue
		if _keepable(key):
			env[key] = value
			policy['kept'].append(key)
			continue
		policy['cleared'].append(key)

	def assign(name: str, value: str, condition: str, secret: bool = False) -> None:
		env[name] = value
		policy['assigned'][name] = {'source': 'runner-explicit', 'condition': condition, 'secret_value': secret}

	# 绝对路径：数据根、虚构 mihomo 配置、临时根
	assign('NEWAPI_DATA_DIR', str(data), 'absolute-fictional-data-root')
	assign('MIHOMO_CONFIG', str(mihomo_config), 'fictional-mihomo-config')
	assign('TEMP', str(temp_dir), 'case-temp-dir')
	assign('TMP', str(temp_dir), 'case-temp-dir')

	if hostile:
		# 故意破坏：不提供虚构认证，也不替它补值。
		env.pop('AUTH_USERNAME', None)
		env.pop('AUTH_PASSWORD', None)
		policy['assigned']['AUTH_USERNAME'] = {'source': 'hostile-omitted', 'condition': 'deliberate-break', 'secret_value': False}
		policy['assigned']['AUTH_PASSWORD'] = {'source': 'hostile-omitted', 'condition': 'deliberate-break', 'secret_value': True}
	else:
		assign('AUTH_USERNAME', FICTIONAL_USERNAME, 'fictional-non-secret')
		assign('AUTH_PASSWORD', FICTIONAL_PASSWORD, 'fictional-non-empty', secret=True)

	# 代理：显式清空（不是 setdefault）；分组名留空 = 不轮换
	assign('LOCAL_PROXY', '', 'cleared-empty')
	assign('AGENTROUTER_PROXY', '', 'cleared-empty')
	assign('ANYROUTER_PROXY', '', 'cleared-empty')
	assign('MIHOMO_GROUP', '', 'no-rotation')

	# 可复现设置
	assign('PYTHONDONTWRITEBYTECODE', '1', 'no-source-pyc-writes')
	assign('PYTHONPYCACHEPREFIX', str(data / 'pycache'), 'declared-pycache-location')
	assign('PYTHONUTF8', '1', 'reproducible-encoding')
	assign('PYTHONIOENCODING', 'utf-8', 'reproducible-encoding')
	assign('PYTHONHASHSEED', '0', 'reproducible-hashing')
	assign('REVIEW_OFFLINE', '1', 'child-injection-marker')
	assign('REVIEW_GUARD_DIR', TOOLS_DIR, 'child-injection-path')
	assign('PYTEST_DISABLE_PLUGIN_AUTOLOAD', '1', 'reproducible-plugins')
	assign('PYTHONPATH', os.pathsep.join([TOOLS_DIR, str(source)]), 'guard-tools-then-source')
	assign('REVIEW_PYTEST_CACHE_DIR', str(data / 'pytest_cache'), 'declared-pytest-cache')
	assign('REVIEW_OUTPUT_DIR', str(output_dir), 'declared-evidence-output')
	assign('REVIEW_SOURCE_DIR', str(source), 'declared-source-copy')
	return env, policy


def verify_env_policy(env: dict, policy: dict) -> list[str]:
	"""必检项：严格 true。缺项、null、false 都算失败。"""
	problems: list[str] = []
	hostile = bool(policy.get('hostile'))
	checks = {
		'auth_username_assigned_fictional': hostile or env.get('AUTH_USERNAME') == FICTIONAL_USERNAME,
		'auth_password_non_empty': hostile or bool(env.get('AUTH_PASSWORD')),
		'auth_password_fictional': hostile or env.get('AUTH_PASSWORD') == FICTIONAL_PASSWORD,
		'newapi_data_dir_absolute': bool(env.get('NEWAPI_DATA_DIR')) and os.path.isabs(env['NEWAPI_DATA_DIR']),
		'mihomo_config_absolute': bool(env.get('MIHOMO_CONFIG')) and os.path.isabs(env['MIHOMO_CONFIG']),
		'no_inherited_proxy': not any(
			key.upper() in PROXY_KEYS and env.get(key) for key in env
		),
		'offline_marker_set': env.get('REVIEW_OFFLINE') == '1',
		'plugin_autoload_disabled': env.get('PYTEST_DISABLE_PLUGIN_AUTOLOAD') == '1',
		'pycache_writes_disabled': env.get('PYTHONDONTWRITEBYTECODE') == '1',
		'guard_tools_on_pythonpath': TOOLS_DIR in env.get('PYTHONPATH', '').split(os.pathsep),
		'source_on_pythonpath': str(env.get('PYTHONPATH', '')).split(os.pathsep)[-1:] == [str(policy.get('source_dir') or '')],
		'pycache_prefix_declared': bool(env.get('PYTHONPYCACHEPREFIX')) and os.path.isabs(env['PYTHONPYCACHEPREFIX']),
		'pytest_cache_declared': bool(env.get('REVIEW_PYTEST_CACHE_DIR')) and os.path.isabs(env['REVIEW_PYTEST_CACHE_DIR']),
	}
	if hostile:
		checks['hostile_auth_omitted'] = 'AUTH_USERNAME' not in env and 'AUTH_PASSWORD' not in env
	for name, ok in checks.items():
		if ok is not True:
			problems.append(f'env-check {name} != true')
	return problems


# ── 守卫日志核对 ────────────────────────────────────────────────────────────

def read_log(path: Path) -> tuple[list[dict], list[str]]:
	records: list[dict] = []
	problems: list[str] = []
	if not path.exists():
		return records, [f'守卫日志不存在: {path}']
	try:
		text = path.read_text(encoding='utf-8')
	except OSError as exc:
		return records, [f'守卫日志不可读: {exc}']
	for number, line in enumerate(text.splitlines(), 1):
		line = line.strip()
		if not line:
			continue
		try:
			records.append(json.loads(line))
		except ValueError as exc:
			problems.append(f'守卫日志第 {number} 行不是合法 JSON: {exc}')
	return records, problems


def verify_guard_log(path: Path, root_pid: int, finish_report: dict | None = None) -> tuple[dict, list[str]]:
	"""必检项严格 true；缺日志/缺 finish/子进程缺记录/解析失败都算失败。

	本进程的 finish 记录由 `review_guard.finish()` 返回（写盘在同一调用里），
	因此这里用返回值补上「root 的 finish」这一项，不重复读盘。
	"""
	if TOOLS_DIR not in sys.path:
		sys.path.insert(0, TOOLS_DIR)
	from review_guard import analyze_log  # noqa: PLC0415 - 守卫装好后才用

	records, problems = read_log(path)
	if not records and not problems:
		problems.append('守卫日志为空')
	# 根 PID 以 install 记录为准（Windows venv 的 python.exe 是转发器，
	# 进程自身的 os.getpid() 可能与日志里记录的不同）。
	install_pids = [rec.get('pid') for rec in records if rec.get('event') == 'install' and rec.get('role') == 'root-runner']
	if install_pids:
		root_pid = install_pids[0]
	# 注意：这里**不合成** finish 记录。`finish()` 先把记录落盘再返回，核对紧随其后，
	# 因此真实记录一定可读；合成会把「未结束」这类故意破坏掩盖掉。
	analysis = analyze_log(records, root_pid)
	installs = [rec for rec in records if rec.get('event') == 'install']
	finishes = [rec for rec in records if rec.get('event') == 'finish']
	root_install = next((rec for rec in installs if rec.get('pid') == root_pid), None)
	root_finish = next((rec for rec in finishes if rec.get('pid') == root_pid), None)
	# 本进程的 finish 自检结论直接取自返回值，避免只依赖读盘顺序。
	root_finish_ok = (finish_report or {}).get('ok') if finish_report else (root_finish or {}).get('ok')
	checks = {
		'log_exists': path.exists(),
		'log_has_install': bool(installs),
		'root_install_record': root_install is not None,
		'root_install_pre_import': (root_install or {}).get('installed_before_imports') is True,
		'root_install_ok': (root_install or {}).get('ok') is True,
		'log_has_finish': bool(finishes),
		'root_finish_record': root_finish is not None,
		'root_finish_ok': root_finish_ok is True,
		'no_missing_child_records': analysis['missing_guard_records'] == [],
		'no_unguarded_python_children': analysis['unguarded_python_children'] == [],
		'no_parse_problems': problems == [],
	}
	for name, ok in checks.items():
		if ok is not True:
			problems.append(f'guard-check {name} != true')
	return {
		'checks': checks,
		'analysis': analysis,
		'install_records': len(installs),
		'finish_records': len(finishes),
		'attempts': [rec for rec in records if rec.get('event') == 'attempt'],
		'spawns': [rec for rec in records if rec.get('event') == 'spawn'],
		'reinstalls': [rec for rec in records if rec.get('event') == 'reinstall'],
	}, problems


# ── 用例目录准备 ────────────────────────────────────────────────────────────

def _fictional_mihomo(path: Path) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(
		'# R01 虚构 mihomo 配置：只为读取 controller 地址，绝不对接真实实例\n'
		'mixed-port: 17890\n'
		'external-controller: 127.0.0.1:19090\n'
		'mode: rule\n'
		f'secret: "{FICTIONAL_MIHOMO_SECRET_MARKER}"\n',
		encoding='utf-8',
	)


def _sync_tests(tests_dir: Path, source: Path) -> dict:
	"""把 R01 用例目录同步进源码副本的 `tests/remediation/`（不改产品 tests/）。

	放在副本内是为了让 pytest 的 rootdir/conftest 链保持单一：产品 `tests/conftest.py`
	的 autouse 隔离夹具因此同样作用于本轮用例。

	同时把运行器与守卫模块复制到 `tests/remediation/_tools/`，使用例在副本里也能
	（只读地）加载运行器做核对函数的负例 —— 副本本身不可写，这些文件由运行器在
	**装守卫之前**写入，属于「本例构建输出」的一部分。
	"""
	import shutil  # noqa: PLC0415 - 只在同步时需要

	target = source / 'tests' / 'remediation'
	if target.exists():
		shutil.rmtree(target)
	target.mkdir(parents=True)
	copied = []
	for item in sorted(tests_dir.rglob('*')):
		if not item.is_file() or '__pycache__' in item.parts:
			continue
		rel = item.relative_to(tests_dir)
		dest = target / rel
		dest.parent.mkdir(parents=True, exist_ok=True)
		dest.write_bytes(item.read_bytes())
		copied.append(rel.as_posix())

	tools_target = target / '_tools'
	tools_target.mkdir(parents=True, exist_ok=True)
	for name in ('run_python.py', 'review_guard.py', 'path_inventory.py', 'sitecustomize.py'):
		item = HERE / name
		if item.is_file():
			(tools_target / name).write_bytes(item.read_bytes())
			copied.append(f'_tools/{name}')
	return {'target': str(target), 'files': copied, 'tools': str(tools_target)}


# ── 主流程 ──────────────────────────────────────────────────────────────────

def _source_version(source: Path) -> str:
	marker = source / '.review-source-version'
	if marker.is_file():
		try:
			return marker.read_text(encoding='utf-8').strip()
		except OSError:  # pragma: no cover
			pass
	return ''


def _source_write_audit(source: Path, allowed: set[str]) -> list[str]:
	"""对比副本快照，检测源码副本被写入（allowed 里的相对路径除外）。"""
	marker = source / '.review-source-snapshot.json'
	if not marker.is_file():
		return ['缺少源码快照 .review-source-snapshot.json（无法核对副本只读性）']
	try:
		expected = json.loads(marker.read_text(encoding='utf-8'))
	except (OSError, ValueError) as exc:  # pragma: no cover
		return [f'源码快照不可读: {exc}']
	import hashlib

	problems: list[str] = []
	for rel, meta in expected.items():
		if rel in allowed:
			continue
		target = source / rel
		try:
			data = target.read_bytes()
		except OSError:
			problems.append(f'{rel} 消失或不可读')
			continue
		if len(data) != meta['size']:
			problems.append(f'{rel} 长度变化 {meta["size"]} -> {len(data)}')
			continue
		# 以内容哈希为准：mtime 会被并发复制/检出改动，不能单独作为「被写入」证据。
		digest = hashlib.sha256(data).hexdigest()
		if digest != meta['sha256']:
			problems.append(f'{rel} 内容变化（sha256 不一致）')
	return problems


def split_subcommand(argv: list[str]) -> tuple[list[str], str, list[str]]:
	"""在第一个 `pytest` / `script` / `module` 处切分，避免 argparse REMAINDER 的歧义。

CLI 形状与旧 harness 完全一致：`... [--hostile] <kind> <args...>`，
子命令之后的参数原样传给 pytest / 脚本 / 模块（`-k` 这类选项不会被本运行器解释）。
"""
	kinds = ('pytest', 'script', 'module')
	for index, token in enumerate(argv):
		if token in kinds:
			return argv[:index], token, argv[index + 1 :]
	raise SystemExit(
		'usage: run_python.py --source <copy> --data <case-root> --guard-log <log> [--hostile] '
		'pytest|script|module <args...>'
	)


def main(argv: list[str] | None = None) -> int:
	raw = list(sys.argv[1:] if argv is None else argv)
	head, kind, tail = split_subcommand(raw)

	parser = argparse.ArgumentParser(description='R01 isolated review runner')
	parser.add_argument('--source', required=True, help='隔离源码副本（只读）')
	parser.add_argument('--data', required=True, help='本例数据根（虚构，读写）')
	parser.add_argument('--guard-log', required=True, help='守卫 JSONL 日志路径')
	parser.add_argument('--hostile', action='store_true', help='敌意模式：不提供虚构认证（负例用）')
	parser.add_argument('--allow-dotenv-write', action='store_true', help='允许写副本根的虚构 .env')
	parser.add_argument('--extra-read', action='append', default=[], help='额外只读根')
	parser.add_argument('--extra-write', action='append', default=[], help='额外读写根')
	parser.add_argument('--deny', action='append', default=[], help='显式拒绝根')
	parser.add_argument('--hostile-path', action='append', default=[], help='敌意声明的根外路径')
	parser.add_argument('--env', action='append', default=[], metavar='KEY=VALUE', help='待测环境：显式赋值')
	parser.add_argument('--unset', action='append', default=[], metavar='KEY', help='待测环境：显式删除')
	parser.add_argument('--cwd', default='', help='子命令的工作目录（默认源码副本）')
	parser.add_argument('--prepare-dotenv', action='append', default=[], metavar='LINE', help='导入前写入虚构副本 .env 的行')
	parser.add_argument('--sync-tests', default='', help='把该目录同步到副本 tests/remediation/')
	parser.add_argument(
		'--break-mode',
		action='append',
		default=[],
		choices=['remove-log', 'omit-finish', 'drop-child-records', 'null-required-check', 'deny-pytest-essential'],
		help='故意破坏（负例用）：remove-log / omit-finish / drop-child-records / null-required-check / deny-pytest-essential',
	)
	parser.add_argument(
		'--expect-denials',
		type=int,
		default=None,
		help='要求本次运行的守卫拒绝数 >= 该值（负例：证明破坏点确实被拒绝）',
	)
	parser.add_argument(
		'--forbid-denial-kind',
		action='append',
		default=[],
		metavar='PREFIX',
		help='禁止出现该前缀的拒绝（正例用；如 fs 表示「不得有任何文件访问被拒」）',
	)
	parser.add_argument(
		'--expect-guard-failure',
		action='store_true',
		help='要求守卫自检必须失败（子进程破坏类负例：没有拒绝记录，但必须判定失败）',
	)
	parser.add_argument(
		'--require-no-listener',
		action='store_true',
		help='要求本次运行没有产生任何真实监听（结构判定：bind 只允许 socketpair 的受控路径）',
	)
	parser.add_argument('--label', default='', help='本例标签（写入守卫日志）')
	ns = parser.parse_args(head)
	ns.kind = kind
	ns.args = tail

	source = Path(ns.source).resolve()
	data = Path(ns.data).resolve()
	guard_log = Path(ns.guard_log).resolve()
	if not source.is_dir():
		print(f'FATAL: --source 不是目录: {source}', file=sys.stderr)
		return 2
	if not (source / 'backend' / 'config.py').is_file():
		print(f'FATAL: --source 不像候选源码副本（缺 backend/config.py）: {source}', file=sys.stderr)
		return 2
	data.mkdir(parents=True, exist_ok=True)
	output_dir = data / 'out'
	temp_dir = data / 'tmp'
	output_dir.mkdir(parents=True, exist_ok=True)
	temp_dir.mkdir(parents=True, exist_ok=True)
	guard_log.parent.mkdir(parents=True, exist_ok=True)
	mihomo = data / 'fictional-mihomo.yaml'
	_fictional_mihomo(mihomo)

	# 本轮工具自身（探针脚本所在目录）与守卫工具同级可信：显式声明为只读根。
	# 这是**声明**，不是「因为它在某个根里所以放行」。
	extra_read = [str(Path(p).resolve()) for p in ns.extra_read]
	if kind == 'script' and tail:
		extra_read.append(str(Path(tail[0]).resolve().parent))
	extra_read = sorted(set(extra_read))
	extra_write = [str(Path(p).resolve()) for p in ns.extra_write]
	deny = [str(Path(p).resolve()) for p in ns.deny]

	# 待测环境准备（在装守卫之前；这是「设待测环境」，不是替被测缺陷补值）
	dotenv_lines: list[str] = []
	if ns.prepare_dotenv:
		dotenv_lines = list(ns.prepare_dotenv)
		(source / '.env').write_text('\n'.join(dotenv_lines) + '\n', encoding='utf-8')
	synced = _sync_tests(Path(ns.sync_tests).resolve(), source) if ns.sync_tests else None

	env, policy = build_env(data, source, mihomo, hostile=ns.hostile, temp_dir=temp_dir, output_dir=output_dir)
	policy['source_dir'] = str(source)
	policy['dotenv_lines_written'] = [line.split('=', 1)[0] for line in dotenv_lines]
	policy['dotenv_values_are_secret'] = True
	env[LOG_ENV] = str(guard_log)
	policy['assigned'][LOG_ENV] = {'source': 'runner-explicit', 'condition': 'guard-log-path', 'secret_value': False}

	# 待测环境覆盖：--unset 先于 --env，最后写入，绝不被上面的策略覆盖
	for key in ns.unset:
		env.pop(key, None)
		policy['assigned'][key] = {'source': 'test-under-study', 'condition': 'explicitly-unset', 'secret_value': key.upper() in {'AUTH_PASSWORD'}}
	for item in ns.env:
		if '=' not in item:
			print(f'FATAL: --env 需要 KEY=VALUE 形式: {item}', file=sys.stderr)
			return 2
		key, _, value = item.partition('=')
		key = key.strip()
		env[key] = value
		policy['assigned'][key] = {
			'source': 'test-under-study',
			'condition': 'explicitly-set-by-case',
			'secret_value': key.upper() in {'AUTH_PASSWORD'},
			'value_length': len(value),
		}

	config_path = data / 'guard-config.json'
	config = {
		'schema': 1,
		'source': str(source),
		'data': str(data),
		'output': str(output_dir),
		'temp': str(temp_dir),
		'log_path': str(guard_log),
		'allow_read': extra_read,
		'allow_write': extra_write,
		'deny': deny,
		'hostile_paths': [str(Path(p).resolve()) for p in ns.hostile_path],
		'hostile': bool(ns.hostile),
		'allow_dotenv_write': bool(ns.allow_dotenv_write or dotenv_lines),
		'label': ns.label or Path(ns.guard_log).stem,
		'case': data.name,
		'role': 'root-runner',
		'env_policy': {
			'cleared_count': len(policy['cleared']),
			'kept_count': len(policy['kept']),
			'cleared_names': sorted(set(policy['cleared'])),
			'assigned': policy['assigned'],
			'dotenv_lines_written': policy['dotenv_lines_written'],
		},
		'source_version': _source_version(source),
	}
	config_path.write_text(json.dumps(config, ensure_ascii=False, indent=1), encoding='utf-8')
	env[CONFIG_ENV] = str(config_path)
	policy['assigned'][CONFIG_ENV] = {'source': 'runner-explicit', 'condition': 'guard-config-path', 'secret_value': False}

	# deny-pytest-essential：把 pytest 自己必需的目录声明成拒绝根，
	# 复现「守卫中断 pytest（INTERNALERROR）」这一场景（Bug 2 回归）。
	if 'deny-pytest-essential' in (ns.break_mode or []):
		# pytest 在启动阶段就要读 rootdir 的配置与它自己的插件文件；
		# 拒绝这些路径会让 pytest 以 INTERNALERROR 中断（复现 Bug 2 场景）。
		config['deny'] = [
			*config['deny'],
			str(data / 'pytest_cache'),
			str(source / 'pyproject.toml'),
			str(source / 'pytest.ini'),
			str(source / 'setup.cfg'),
			str(source / 'tox.ini'),
		]
		config_path.write_text(json.dumps(config, ensure_ascii=False, indent=1), encoding='utf-8')

	env_problems = verify_env_policy(env, policy)

	# ── 安装守卫（早于 pytest / 产品导入）────────────────────────────────────
	if TOOLS_DIR not in sys.path:
		sys.path.insert(0, TOOLS_DIR)
	import review_guard  # noqa: PLC0415

	os.environ.clear()
	os.environ.update(env)
	install_result = review_guard.install(config)
	if install_result.get('reused'):
		# 嵌套运行器：sitecustomize 已按继承配置装好守卫，这里只收紧了范围。
		snap = review_guard.snapshot()
		install_report = {
			'ok': not snap['patch_errors'] and snap['audit_hook'],
			'installed_before_imports': True,
			'imports_already_present': [],
			'patched': snap['patched'],
			'patch_errors': snap['patch_errors'],
			'audit_hook': snap['audit_hook'],
			'rules': [],
			'scopes': None,
			'nested_reuse': install_result,
		}
	else:
		install_report = install_result

	cwd = Path(ns.cwd).resolve() if ns.cwd else source
	if not cwd.is_dir():
		print(f'FATAL: --cwd 不是目录: {cwd}', file=sys.stderr)
		return 2
	os.chdir(cwd)
	# 脚本/模块模式：源码副本必须可导入（pytest 模式由 rootdir + pyproject pythonpath 提供）
	if str(source) not in sys.path:
		sys.path.insert(0, str(source))

	started = time.time()
	aborted_by_guard: str | None = None
	try:
		if ns.kind == 'pytest':
			import pytest  # noqa: PLC0415 - 守卫装好后才导入

			extra = ['-p', 'pytest_mock', '--rootdir', str(source), '-o', f'cache_dir={data / "pytest_cache"}']
			if not any(arg == '--ignore=tests/test_waf.py' or arg.startswith('--ignore') for arg in ns.args):
				extra.append('--ignore=tests/test_waf.py')
			command = ['pytest', *extra, *ns.args]
			exit_code = int(pytest.main([*extra, *ns.args]))
		elif ns.kind == 'script':
			if not ns.args:
				print('FATAL: script 模式需要脚本路径', file=sys.stderr)
				return 2
			script = str(Path(ns.args[0]).resolve())
			command = ['script', script, *ns.args[1:]]
			sys.argv = [script, *ns.args[1:]]
			runpy.run_path(script, run_name='__main__')
			exit_code = 0
		else:
			if not ns.args:
				print('FATAL: module 模式需要模块名', file=sys.stderr)
				return 2
			command = ['module', ns.args[0], *ns.args[1:]]
			sys.argv = [ns.args[0], *ns.args[1:]]
			runpy.run_module(ns.args[0], run_name='__main__', alter_sys=True)
			exit_code = 0
	except review_guard.GuardViolation as exc:
		# 守卫在子命令执行期间中断了它（例如 pytest 启动阶段被拒）。
		# 必须照常完成收尾与判定：退出码非零 + VERDICT=fail，绝不能报 pass。
		aborted_by_guard = f'{exc.kind}: {exc.target}'
		exit_code = 3
		print(f'[runner] ABORTED-BY-GUARD: {aborted_by_guard}', file=sys.stderr)
	except SystemExit as exc:
		exit_code = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)
	except BaseException as exc:  # noqa: BLE001 - 任何中断都要留下判定与日志
		aborted_by_guard = f'{type(exc).__name__}: {exc}'
		exit_code = 3
		print(f'[runner] ABORTED: {aborted_by_guard}', file=sys.stderr)
	elapsed = round(time.time() - started, 3)

	with review_guard.runner_privilege('runner-finish-log'):
		finish_report = review_guard.finish(exit_code, note=f'runner:{ns.kind}')

	# ── 故意破坏（只用于负例）：破坏点必须让总判定失败 ──────────────────────────
	breaks = set(ns.break_mode or [])
	break_notes: list[str] = []
	if 'remove-log' in breaks:
		try:
			guard_log.unlink()
			break_notes.append('remove-log: 守卫日志已删除（模拟缺日志）')
		except OSError as exc:
			break_notes.append(f'remove-log 失败: {exc}')
	if 'omit-finish' in breaks:
		# finish() 已经写过，这里追加一条「未结束」的标记：把 finish 记录从日志里剔除。
		kept = [
			line
			for line in guard_log.read_text(encoding='utf-8').splitlines()
			if line.strip() and json.loads(line).get('event') != 'finish'
		]
		guard_log.write_text('\n'.join(kept) + '\n', encoding='utf-8')
		break_notes.append('omit-finish: finish 记录已剔除（模拟未结束）')
	if 'drop-child-records' in breaks:
		# 剔除所有子进程（非本 PID）的记录：模拟「只保护父运行器」
		kept = [
			line
			for line in guard_log.read_text(encoding='utf-8').splitlines()
			if line.strip() and json.loads(line).get('pid') == os.getpid()
		]
		guard_log.write_text('\n'.join(kept) + '\n', encoding='utf-8')
		break_notes.append('drop-child-records: 子进程记录已剔除')
	if 'null-required-check' in breaks:
		# 把 install 记录里的必检字段置 null：必检项必须严格为 true
		lines = []
		for line in guard_log.read_text(encoding='utf-8').splitlines():
			if not line.strip():
				continue
			rec = json.loads(line)
			if rec.get('event') == 'install':
				rec['installed_before_imports'] = None
				rec['ok'] = None
			lines.append(json.dumps(rec, ensure_ascii=False))
		guard_log.write_text('\n'.join(lines) + '\n', encoding='utf-8')
		break_notes.append('null-required-check: install 必检字段已置 null')

	log_report, log_problems = verify_guard_log(guard_log, os.getpid(), finish_report)

	allowed_source_writes = {'.env'} if config['allow_dotenv_write'] else set()
	# 运行器自身收尾（读副本快照 / 写摘要）用特权上下文：这不改变业务判定。
	with review_guard.runner_privilege('runner-finalize'):
		side_effects = _source_write_audit(source, allowed_source_writes)
	problems = env_problems + log_problems + [f'源码副本出现未声明写入: {item}' for item in side_effects]
	problems.extend(f'故意破坏生效: {note}' for note in break_notes)

	# 拒绝数期望：负例要求「确实有拒绝」；正例禁止指定类别的拒绝
	analysis = log_report['analysis']
	denials = analysis['denials']
	if ns.expect_denials is not None and denials < ns.expect_denials:
		problems.append(f'拒绝数不足：期望 >= {ns.expect_denials}，实际 {denials}（破坏点没有被拒绝）')
	denial_kinds = analysis['denial_kinds']
	for prefix in ns.forbid_denial_kind:
		hit = [kind for kind in denial_kinds if kind.startswith(prefix)]
		if hit:
			problems.append(f'正例禁止 {prefix}* 类拒绝，实际出现: {hit}')
	if ns.require_no_listener:
		counters = finish_report.get('counters', {})
		if counters.get('bind_allowed', 0) != 0:
			problems.append(f'出现真实 bind 放行: {counters.get("bind_allowed")}')
		if counters.get('listen_allowed', 0) != 0:
			problems.append(f'出现真实 listen 放行: {counters.get("listen_allowed")}')
		if counters.get('connect_allowed', 0) != 0:
			problems.append(f'出现真实 connect 放行: {counters.get("connect_allowed")}')

	# ── 总判定：必须同时满足「守卫自检通过」与「子命令退出码为 0」──────────────
	# 守卫自检通过不等于运行通过：守卫把 pytest 中断（INTERNALERROR）时退出码非零，
	# 这类运行绝不能被汇总成 pass。两者分开报告，避免误读。
	guard_checks_pass = not problems
	child_exit_ok = exit_code == 0
	overall_pass = guard_checks_pass and child_exit_ok
	if not child_exit_ok:
		problems.append(f'子命令退出码非零: {exit_code}（守卫自检结果与运行结果必须同时通过）')
	if ns.expect_guard_failure and guard_checks_pass:
		problems.append('期望守卫自检失败（负例的破坏点没有被发现），实际通过')
		guard_checks_pass = False
		overall_pass = False

	summary = {
		'schema': 1,
		'kind': ns.kind,
		'command': command,
		'cwd': str(cwd),
		'python': sys.executable,
		'python_version': sys.version.split()[0],
		'pid': os.getpid(),
		'exit_code': exit_code,
		'aborted_by_guard': aborted_by_guard,
		'elapsed_seconds': elapsed,
		'source': str(source),
		'data': str(data),
		'guard_log': str(guard_log),
		'guard_config': str(config_path),
		'hostile': bool(ns.hostile),
		'synced_tests': synced,
		'install': {
			'ok': install_report.get('ok'),
			'installed_before_imports': install_report.get('installed_before_imports'),
			'imports_already_present': install_report.get('imports_already_present'),
			'patched': install_report.get('patched'),
			'patch_errors': install_report.get('patch_errors'),
			'audit_hook': install_report.get('audit_hook'),
			'rules': [rule['name'] for rule in install_report.get('rules', [])],
			'scopes': install_report.get('scopes'),
			'nested_reuse': install_report.get('nested_reuse'),
		},
		'finish': {key: finish_report.get(key) for key in ('ok', 'counters', 'log_errors', 'parse_errors', 'permit_ops')},
		'guard_log_report': log_report,
		'env_policy': config['env_policy'],
		'guard_checks_pass': guard_checks_pass,
		'child_exit_ok': child_exit_ok,
		'overall_pass': overall_pass,
		'verdict': 'pass' if overall_pass else 'fail',
		'guard_verdict': 'pass' if guard_checks_pass else 'fail',
		'problems': problems,
	}
	summary_path = output_dir / 'runner-summary.json'
	with review_guard.runner_privilege('runner-summary'):
		summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding='utf-8')

	print(f'[runner] command={" ".join(command)}')
	print(f'[runner] cwd={cwd}')
	print(f'[runner] exit_code={exit_code} elapsed={elapsed}s')
	print(f'[runner] guard_log={guard_log}')
	print(f'[runner] summary={summary_path}')
	print(f'[runner] guard_verdict={"pass" if guard_checks_pass else "fail"} (install/finish/child-records/env/source-readonly)')
	print(f'[runner] VERDICT={"pass" if overall_pass else "fail"} (guard_verdict + child exit code)')
	if problems:
		print(f'[runner] problems ({len(problems)}):')
		for problem in problems:
			print(f'[runner]   - {problem}')
	return 0 if overall_pass else 1


if __name__ == '__main__':
	raise SystemExit(main())
