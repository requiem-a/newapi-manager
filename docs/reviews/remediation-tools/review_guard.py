"""R01 隔离守卫：在任何产品/测试导入之前安装文件、网络、SMTP、服务启动与子进程守卫。

对应执行手册 `docs/reviews/deepseek-python-refactor-remediation-plan.md` §R01.2。

设计要点
--------

1. 本模块**只依赖标准库**，`install()` 之前不导入任何第三方包；
2. 判定先 `resolve`，再按**目录包含关系**（`os.path.commonpath`）比较，不用字符串 `startswith`；
3. 判定规则是**预先声明的有序规则表**（allow 在前、deny 在后、默认拒绝）。类别来自声明，
   不从「实测路径是否落在根内」反推；
4. 拒绝发生在真实系统调用**之前**（先判定后调用）；审计钩子只作兜底；
5. 守卫异常继承 `BaseException`，业务代码的 `except Exception` / `except OSError` 吞不掉；
6. 日志是 JSONL，记录 install / spawn / attempt / finish。**每个 Python 子进程**都必须有
   install 与 finish 记录；父进程按 PID 继承关系核对，缺失即失败。日志只记变量
   **名字/来源/条件**，绝不记录秘密值。

允许范围（分开声明，见 `install` 记录里的 `scopes`）
--------------------------------------------------

- 只读：隔离源码副本、解释器依赖（venv / base prefix / stdlib）、守卫工具目录、系统目录；
- 读写：本例虚构数据根、证据/构建输出根、本例临时根、守卫日志目录；
- 拒绝：宿主家目录（硬拒绝，即使文件不存在）、显式声明的宿主路径、其余一律默认拒绝；
- 例外：`allow_dotenv_write` 打开时，只额外允许写 `<source>/.env` 这一个**虚构副本文件**
  （用于「缺/空密码会生成密码并写 .env」这条待测缺陷；真实仓库的 `.env` 永不在允许范围）。
"""

from __future__ import annotations

import builtins
import json
import os
import socket
import sys
import threading
import time

__all__ = [
	'GuardViolation',
	'GuardConfigError',
	'install',
	'finish',
	'snapshot',
	'is_installed',
	'load_config',
	'check_path',
	'analyze_log',
]

LOG_ENV = 'REVIEW_GUARD_LOG'
CONFIG_ENV = 'REVIEW_GUARD_CONFIG'
ACTIVE_ENV = 'REVIEW_OFFLINE'
# 祖先日志链：每个进程把自己的 install/spawn/attempt/finish 同时写入祖先日志，
# 于是父运行器能在**自己的日志里**看到全部后代记录（R01.2 #9 的核对依据）。
ANCESTORS_ENV = 'REVIEW_GUARD_ANCESTOR_LOGS'
ANCESTOR_SEP = '|'
_STATE_ATTR = '__review_guard_state__'

# 与旧 harness 一致：这些端口永不允许真实监听/连接（8003 是本服务端口）。
FORBIDDEN_PORTS = frozenset({8003, 7890, 7891, 9090, 1080, 10808})
_LOOPBACK = ('127.0.0.1', '::1', 'localhost')


class GuardViolation(BaseException):
	"""守卫拒绝。继承 BaseException：业务代码的 `except Exception` 不会把它吞成静默降级。"""

	def __init__(self, kind: str, target: object, detail: str = ''):
		self.kind = kind
		self.target = target
		self.detail = detail
		message = f'[review-guard] {kind} refused: {target!r}'
		if detail:
			message = f'{message} ({detail})'
		super().__init__(message)


class GuardConfigError(RuntimeError):
	"""守卫配置缺失或不一致：宁可失败，也不能带着不完整的守卫继续跑。"""


# ── 状态 ────────────────────────────────────────────────────────────────────

def _new_state() -> dict:
	return {
		'installed': False,
		'config': None,
		'rules': [],
		'log_path': None,
		'log_fd': None,
		'ancestor_fds': [],
		'log_errors': 0,
		'seq': 0,
		'lock': threading.RLock(),
		'pending': [],
		'resolved_memo': {},
		'decision_memo': {},
		'counters': {},
		'spawns': [],
		'finish_written': False,
		'reinstall_seen': 0,
		'scope_narrowed': [],
		'orig': {},
		'permit': threading.local(),
		'permit_ops': 0,
		'audit_installed': False,
		'in_hook': threading.local(),
		'patched': [],
		'patch_errors': [],
		'imports_before_install': {},
		'role': 'process',
		'label': '',
		'case': '',
		'verification_mode': False,
	}


def _get_state() -> dict:
	"""跨模块共享同一份状态（sitecustomize 与运行器不会各装一次）。"""
	existing = getattr(builtins, _STATE_ATTR, None)
	if existing is None:
		existing = _new_state()
		setattr(builtins, _STATE_ATTR, existing)
	return existing


_STATE = _get_state()


def is_installed() -> bool:
	return bool(_STATE['installed'])


def snapshot() -> dict:
	"""当前计数与状态（不含秘密值），供探针与运行器读取。"""
	config = _STATE['config'] or {}
	return {
		'installed': _STATE['installed'],
		'log_path': _STATE['log_path'],
		'counters': dict(_STATE['counters']),
		'patched': sorted(set(_STATE['patched'])),
		'patch_errors': list(_STATE['patch_errors']),
		'log_errors': _STATE['log_errors'],
		'permit_ops': _STATE['permit_ops'],
		'audit_hook': _STATE['audit_installed'],
		'spawns': list(_STATE['spawns']),
		'config': {
			key: config.get(key)
			for key in ('source', 'data', 'output', 'temp', 'log_path', 'hostile', 'label', 'case', 'source_version')
		}
		if config
		else None,
	}


def _bump(name: str, delta: int = 1) -> None:
	_STATE['counters'][name] = _STATE['counters'].get(name, 0) + delta


# ── 日志 ────────────────────────────────────────────────────────────────────

def _safe_text(value: object, limit: int = 300) -> str:
	try:
		text = value if isinstance(value, str) else repr(value)
	except BaseException:  # pragma: no cover - 防御性
		text = '<unrepr-able>'
	return text[:limit]


def _emit(record: dict) -> None:
	"""写一条 JSONL 记录。钩子内只做内存追加 + 单次 os.write（不触发审计事件）。"""
	_STATE['seq'] += 1
	record = dict(record)
	record.setdefault('seq', _STATE['seq'])
	record.setdefault('ts', round(time.time(), 3))
	record.setdefault('pid', os.getpid())
	record.setdefault('ppid', os.getppid())
	record.setdefault('role', _STATE['role'])
	record.setdefault('label', _STATE['label'])
	record.setdefault('case', _STATE['case'])
	try:
		line = json.dumps(record, ensure_ascii=False, default=_safe_text) + '\n'
	except BaseException:  # pragma: no cover - 防御性
		line = json.dumps({'seq': record.get('seq'), 'event': 'record_encode_error', 'repr': _safe_text(record)}) + '\n'
	data = line.encode('utf-8', 'replace')
	if _STATE['log_fd'] is None:
		_STATE['pending'].append(data)
		return
	if not _STATE['lock'].acquire(blocking=False):
		_STATE['pending'].append(data)
		return
	try:
		os.write(_STATE['log_fd'], data)
		# 同时写入祖先日志：父运行器在自己的日志里就能看到后代记录。
		for ancestor_fd in _STATE['ancestor_fds']:
			try:
				os.write(ancestor_fd, data)
			except BaseException:
				_STATE['log_errors'] += 1
		for buffered in _STATE['pending']:
			os.write(_STATE['log_fd'], buffered)
			for ancestor_fd in _STATE['ancestor_fds']:
				try:
					os.write(ancestor_fd, buffered)
				except BaseException:
					_STATE['log_errors'] += 1
		_STATE['pending'].clear()
	except BaseException:
		_STATE['log_errors'] += 1
	finally:
		_STATE['lock'].release()


def _flush_pending() -> None:
	if _STATE['log_fd'] is None:
		return
	with _STATE['lock']:
		for buffered in _STATE['pending']:
			try:
				os.write(_STATE['log_fd'], buffered)
			except BaseException:
				_STATE['log_errors'] += 1
		_STATE['pending'].clear()


# ── 配置与规则 ──────────────────────────────────────────────────────────────

_REQUIRED_KEYS = ('source', 'data', 'log_path')


def load_config(path: str | None = None) -> dict:
	path = path or os.environ.get(CONFIG_ENV, '')
	if not path:
		raise GuardConfigError(f'{CONFIG_ENV} 未设置：子进程没有继承守卫配置')
	try:
		with open(path, encoding='utf-8') as handle:
			raw = json.load(handle)
	except OSError as exc:
		raise GuardConfigError(f'守卫配置不可读：{path}: {exc}') from exc
	except ValueError as exc:
		raise GuardConfigError(f'守卫配置不是合法 JSON：{path}: {exc}') from exc
	if not isinstance(raw, dict):
		raise GuardConfigError(f'守卫配置必须是对象：{path}')
	return raw


def _realpath(text: str) -> str:
	try:
		path = os.path.realpath(text)
	except OSError:  # pragma: no cover - 防御性
		path = os.path.abspath(text)
	if path.startswith('\\\\?\\'):
		path = path[4:]
	return os.path.normcase(os.path.normpath(path))


def _resolve(text: str) -> str:
	memo = _STATE['resolved_memo']
	hit = memo.get(text)
	if hit is not None:
		return hit
	value = os.path.expanduser(text)
	if not os.path.isabs(value):
		try:
			value = os.path.join(os.getcwd(), value)
		except OSError:  # pragma: no cover - cwd 被删
			value = os.path.abspath(value)
	resolved = _realpath(value)
	if len(memo) < 50000:
		memo[text] = resolved
	return resolved


def _inside(child: str, root: str) -> bool:
	"""目录包含关系（child/root 必须已 normcase）。不是字符串 startswith。"""
	if not child or not root:
		return False
	if child == root:
		return True
	try:
		return os.path.commonpath([child, root]) == root
	except ValueError:  # 不同盘符
		return False


# Windows 设备/伪文件命名空间：这些不是文件系统路径，读写不触碰任何真实数据。
# 只放行**已知的安全设备名**，绝不泛放行整个 `\\.\` 命名空间 ——
# `\\.\C:`（裸卷）、`\\.\PhysicalDrive0`、`\\.\pipe\<name>`（可连真实服务）
# 都必须继续被拒绝。
# 覆盖形式：
#   - `\\.\NUL` / `\\.\CON` 等 Win32 设备命名空间下的保留设备名；
#   - 裸 `NUL` / `CON` / `AUX` / `PRN` / `COM1..9` / `LPT1..9`（含扩展名，
#     如 `NUL.txt`；DOS 保留设备名在任何目录下都解析为设备）。
# 注意：`\\?\C:\...`（扩展长度路径）**不是**设备路径，它指向真实文件，绝不能放行。
_DEVICE_RESERVED = frozenset(
	{'CON', 'PRN', 'AUX', 'NUL'} | {f'COM{i}' for i in range(1, 10)} | {f'LPT{i}' for i in range(1, 10)}
)


def _device_name(stem: str) -> str:
	"""取出「设备名」部分：去掉流/驱动器冒号与扩展名，转大写。"""
	stem = stem.split(':', 1)[0]
	return stem.split('.', 1)[0].upper()


def _is_device_path(text: str) -> bool:
	"""判断是否为**安全的** Windows 设备/伪文件路径（不触碰真实数据）。"""
	if not text:
		return False
	normalized = text.replace('/', '\\')
	if normalized.startswith('\\\\.\\'):
		# 只放行 \\.\NUL 这类保留设备名；\\.\C:、\\.\PhysicalDrive0、\\.\pipe\x 一律不放行。
		remainder = normalized[4:].lstrip('\\')
		if not remainder or '\\' in remainder.rstrip('\\'):
			return False
		return _device_name(remainder) in _DEVICE_RESERVED
	if normalized.startswith('\\\\'):
		# UNC 或 \\?\ 扩展路径：指向真实位置，不放行。
		return False
	stem = normalized.rstrip('\\').rsplit('\\', 1)[-1]
	if not stem:
		return False
	return _device_name(stem) in _DEVICE_RESERVED


def _normalize_config(raw: dict | None) -> dict:
	if raw is None:
		raw = load_config()
	if not isinstance(raw, dict):
		raise GuardConfigError('守卫配置必须是 dict')
	missing = [key for key in _REQUIRED_KEYS if not raw.get(key)]
	if missing:
		raise GuardConfigError(f'守卫配置缺字段：{missing}')

	def _abs(value: str) -> str:
		text = os.path.expanduser(str(value))
		if not os.path.isabs(text):
			text = os.path.join(os.getcwd(), text)
		return _realpath(text)

	source = _abs(raw['source'])
	data = _abs(raw['data'])
	log_path = _abs(raw['log_path'])
	return {
		'schema': 1,
		'source': source,
		'data': data,
		'output': _abs(raw.get('output') or os.path.join(data, 'out')),
		'temp': _abs(raw.get('temp') or os.path.join(data, 'tmp')),
		'log_path': log_path,
		'log_dir': _realpath(os.path.dirname(log_path)),
		'guard_dir': _realpath(os.path.dirname(os.path.abspath(__file__))),
		'allow_read': [_abs(p) for p in raw.get('allow_read', [])],
		'allow_write': [_abs(p) for p in raw.get('allow_write', [])],
		'deny': [_abs(p) for p in raw.get('deny', [])],
		'hostile': bool(raw.get('hostile')),
		'hostile_paths': [_abs(p) for p in raw.get('hostile_paths', [])],
		'allow_dotenv_write': bool(raw.get('allow_dotenv_write')),
		'label': str(raw.get('label') or ''),
		'case': str(raw.get('case') or ''),
		'role': str(raw.get('role') or 'process'),
		'env_policy': raw.get('env_policy') or [],
		'source_version': str(raw.get('source_version') or ''),
	}


def _build_rules(config: dict) -> list[dict]:
	"""有序规则表：allow 在前、deny 在后、默认拒绝。"""
	interpreter_roots = []
	for raw in (sys.prefix, sys.base_prefix, sys.exec_prefix, os.path.dirname(os.__file__ or '')):
		if raw:
			interpreter_roots.append(_realpath(raw))
	system_root = os.environ.get('SystemRoot') or os.environ.get('windir') or r'C:\Windows'
	# 顺序即优先级：**显式 deny 最高**（先声明、先命中），其次是各类 allow，
	# 最后是「宿主家目录」的兜底 deny —— 它必须排在 allow 之后，否则会盖掉
	# 本例数据根/源码副本这些位于家目录下的合法允许范围。
	rules = [
		{
			'name': 'deny-explicit',
			'decision': 'deny',
			'hard': True,
			'modes': {'read', 'write'},
			'roots': config['deny'],
		},
		{
			'name': 'deny-hostile-declared',
			'decision': 'deny',
			'hard': True,
			'modes': {'read', 'write'},
			'roots': config['hostile_paths'],
		},
		{'name': 'guard-tools', 'decision': 'allow', 'hard': False, 'modes': {'read'}, 'roots': [config['guard_dir']]},
		{
			'name': 'interpreter-deps',
			'decision': 'allow',
			'hard': False,
			'modes': {'read'},
			'roots': sorted(set(interpreter_roots)),
		},
		{'name': 'os-system', 'decision': 'allow', 'hard': False, 'modes': {'read'}, 'roots': [_realpath(system_root)]},
		{
			'name': 'source-copy-readonly',
			'decision': 'allow',
			'hard': False,
			'modes': {'read'},
			'roots': [config['source']],
		},
		{
			'name': 'case-data-fictional',
			'decision': 'allow',
			'hard': False,
			'modes': {'read', 'write'},
			'roots': [config['data']],
		},
		{
			'name': 'case-output-evidence',
			'decision': 'allow',
			'hard': False,
			'modes': {'read', 'write'},
			'roots': [config['output']],
		},
		{'name': 'case-temp', 'decision': 'allow', 'hard': False, 'modes': {'read', 'write'}, 'roots': [config['temp']]},
		{
			'name': 'guard-log-dir',
			'decision': 'allow',
			'hard': False,
			'modes': {'read', 'write'},
			'roots': [config['log_dir']],
		},
		{'name': 'extra-read', 'decision': 'allow', 'hard': False, 'modes': {'read'}, 'roots': config['allow_read']},
		{'name': 'extra-write', 'decision': 'allow', 'hard': False, 'modes': {'read', 'write'}, 'roots': config['allow_write']},
	]
	if config['allow_dotenv_write']:
		# 只允许写「虚构副本根」下的这一个文件：缺/空密码生成密码的待测缺陷需要它。
		rules.append(
			{
				'name': 'fictional-dotenv-write',
				'decision': 'allow',
				'hard': False,
				'modes': {'read', 'write'},
				'roots': [_realpath(os.path.join(config['source'], '.env'))],
			}
		)
	home = os.path.expanduser('~')
	if home and home != '~':
		rules.append({'name': 'deny-host-home', 'decision': 'deny', 'hard': True, 'modes': {'read', 'write'}, 'roots': [_realpath(home)]})
	return rules


def _decide(resolved: str, mode: str) -> tuple[str, str, bool]:
	"""返回 (decision, rule_name, hard)。decision ∈ {allow, deny, default_deny}。"""
	key = (resolved, mode)
	hit = _STATE['decision_memo'].get(key)
	if hit is not None:
		return hit
	decision, rule, hard = 'default_deny', 'default-deny', False
	for entry in _STATE['rules']:
		if mode not in entry['modes']:
			continue
		matched = any(_inside(resolved, root) for root in entry['roots'])
		if matched:
			decision, rule, hard = entry['decision'], entry['name'], entry['hard']
			break
	if len(_STATE['decision_memo']) < 50000:
		_STATE['decision_memo'][key] = (decision, rule, hard)
	return decision, rule, hard


class runner_privilege:  # noqa: N801 - 运行器专用上下文管理器
	"""运行器收尾特权：临时把「运行器自身」的读写排除在判定之外。

	只用于 `_source_write_audit`（读副本快照）与写 `runner-summary.json` 这类
	运行器自身的记账动作；业务代码与测试**无法**通过它获得额外权限（它不是公开
	环境变量，也不被守卫配置影响）。使用期间所有尝试仍会被计数。
	"""

	def __init__(self, reason: str = ''):
		self.reason = reason
		self._prev = None

	def __enter__(self):
		self._prev = getattr(_STATE['permit'], 'runner_privilege', False)
		_STATE['permit'].runner_privilege = True
		_bump('runner_privilege_enter')
		return self

	def __exit__(self, exc_type, exc, tb):
		_STATE['permit'].runner_privilege = bool(self._prev)
		_bump('runner_privilege_exit')
		return False


def check_path(path: object, mode: str, kind: str = 'fs') -> str | None:
	"""路径判定：允许返回 resolve 后的路径，拒绝抛 `GuardViolation`。

	- 命中 deny 规则（硬拒绝，如宿主家目录）→ 即使文件不存在也拒绝（「不可读」语义）；
	- 其余未命中 allow 的路径：读且**不存在**时放行，让真实调用抛自然的
	  FileNotFoundError（产品既有的 `except OSError` 分支必须保持原样）；存在则拒绝。
	"""
	if path is None or isinstance(path, int):
		return None
	try:
		text = os.fspath(path)
	except TypeError:
		return None
	if isinstance(text, bytes):
		text = os.fsdecode(text)
	if not text:
		return None
	# Windows 设备/伪文件路径（\\.\NUL 等）：不是文件系统路径，读写不触碰真实数据。
	# 只放行已知安全设备名；\\.\C:、\\.\PhysicalDrive0、\\.\pipe\x 仍走下面的判定被拒绝。
	if _is_device_path(text):
		_bump('allow_device')
		return text
	resolved = _resolve(text)
	if getattr(_STATE['permit'], 'runner_privilege', False):
		# 运行器自身收尾（读副本快照 / 写摘要）：不影响业务判定。
		_bump('runner_privilege_op')
		return resolved
	decision, rule, hard = _decide(resolved, mode)
	if decision == 'allow':
		_bump(f'allow_{mode}')
		return resolved
	# 读一个**不存在**的路径：放行，让真实调用抛自然的 FileNotFoundError
	# （产品既有的 `except OSError` 分支必须保持原样）。写不存在路径 = 创建新文件，
	# 未声明就必须拒绝，绝不因为「文件还不存在」而放行。
	if mode == 'read' and not hard:
		try:
			exists = os.path.exists(resolved)
		except OSError:  # pragma: no cover - 防御性
			exists = False
		if not exists:
			_bump('allow_missing_read')
			return resolved
	_deny(kind, mode, text, resolved, rule)
	return resolved  # 不会到达


def _deny(kind: str, mode: str, raw: object, resolved: str, rule: str) -> None:
	_bump('denied_total')
	_bump(f'denied_{kind}')
	_emit(
		{
			'event': 'attempt',
			'decision': 'deny',
			'kind': kind,
			'mode': mode,
			'rule': rule,
			'target': _safe_text(resolved, 400),
			'raw_target': _safe_text(raw, 400),
			'exception': 'GuardViolation',
			'side_effect': 'none',
		}
	)
	raise GuardViolation(f'{kind}:{mode}', resolved, f'rule={rule}')


# ── 文件系统 patch ──────────────────────────────────────────────────────────

def _mode_of(mode: str | None, flags: int | None = None) -> str:
	if mode is not None:
		return 'write' if any(ch in str(mode) for ch in 'wax+') else 'read'
	if flags is None:
		return 'read'
	write_bits = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
	return 'write' if flags & write_bits else 'read'


def _patch(target: object, name: str, wrapper) -> bool:
	"""给 `target.name` 打补丁，并把补丁标签记进 `patched`。

标签用 `qualname`（类）或 `name`（模块），避免 `socket.socket` 与 `socket` 混淆。
"""
	owner = getattr(target, '__qualname__', None) or getattr(target, '__name__', None) or repr(target)
	label = f'{owner}.{name}'
	original = getattr(target, name, None)
	if original is None:
		_STATE['patch_errors'].append(f'{label} 不存在')
		return False
	_STATE['orig'].setdefault(label, original)
	try:
		setattr(target, name, wrapper)
	except (AttributeError, TypeError) as exc:  # pragma: no cover - 防御性
		_STATE['patch_errors'].append(f'{label} patch 失败: {exc}')
		return False
	_STATE['patched'].append(label)
	return True


def _install_fs_guards() -> None:
	import io as _io

	real_open = builtins.open

	def guarded_open(file, mode='r', *args, **kwargs):
		check_path(file, _mode_of(mode), kind='fs.open')
		return real_open(file, mode, *args, **kwargs)

	_patch(builtins, 'open', guarded_open)

	real_open_code = _io.open_code

	def guarded_open_code(path):
		check_path(path, 'read', kind='fs.open_code')
		return real_open_code(path)

	_patch(_io, 'open_code', guarded_open_code)

	real_os_open = os.open

	def guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):
		if dir_fd is not None:
			_deny('fs.open', _mode_of(None, flags), path, _safe_text(path), 'dir_fd-unsupported')
		check_path(path, _mode_of(None, flags), kind='fs.open')
		return real_os_open(path, flags, mode)

	_patch(os, 'open', guarded_os_open)

	real_listdir = os.listdir

	def guarded_listdir(path='.'):
		check_path(path, 'read', kind='fs.listdir')
		return real_listdir(path)

	_patch(os, 'listdir', guarded_listdir)

	real_scandir = os.scandir

	def guarded_scandir(path='.'):
		check_path(path, 'read', kind='fs.scandir')
		return real_scandir(path)

	_patch(os, 'scandir', guarded_scandir)

	for _name in ('mkdir', 'rmdir', 'remove', 'unlink', 'truncate', 'chmod', 'utime', 'chown', 'lchmod', 'lchown'):
		original = getattr(os, _name, None)
		if original is None:
			continue

		def wrapper(*args, _original=original, _name=_name, **kwargs):
			if args:
				check_path(args[0], 'write', kind=f'fs.{_name}')
			return _original(*args, **kwargs)

		_patch(os, _name, wrapper)

	real_rename = os.rename

	def guarded_rename(src, dst, *args, **kwargs):
		check_path(src, 'write', kind='fs.rename')
		check_path(dst, 'write', kind='fs.rename')
		return real_rename(src, dst, *args, **kwargs)

	_patch(os, 'rename', guarded_rename)

	real_replace = os.replace

	def guarded_replace(src, dst, *args, **kwargs):
		check_path(src, 'write', kind='fs.replace')
		check_path(dst, 'write', kind='fs.replace')
		return real_replace(src, dst, *args, **kwargs)

	_patch(os, 'replace', guarded_replace)

	for _name in ('symlink', 'link'):
		original = getattr(os, _name, None)
		if original is None:
			continue

		def wrapper(*args, _original=original, _name=_name, **kwargs):
			for arg in args[:2]:
				check_path(arg, 'write', kind=f'fs.{_name}')
			return _original(*args, **kwargs)

		_patch(os, _name, wrapper)

	try:
		import shutil as _shutil
	except ImportError:  # pragma: no cover - 标准库一定有
		_shutil = None
	if _shutil is not None:
		for _name in ('copyfile', 'copy', 'copy2', 'copymode', 'copystat'):
			original = getattr(_shutil, _name, None)
			if original is None:
				continue

			def wrapper(*args, _original=original, _name=_name, **kwargs):
				if len(args) >= 2:
					check_path(args[1], 'write', kind=f'shutil.{_name}')
				return _original(*args, **kwargs)

			_patch(_shutil, _name, wrapper)
		for _name in ('move', 'rmtree', 'copytree'):
			original = getattr(_shutil, _name, None)
			if original is None:
				continue

			def wrapper(*args, _original=original, _name=_name, **kwargs):
				if args:
					check_path(args[0], 'write', kind=f'shutil.{_name}')
				return _original(*args, **kwargs)

			_patch(_shutil, _name, wrapper)


# ── 网络 patch ──────────────────────────────────────────────────────────────

def _is_loopback(addr: object) -> bool:
	if isinstance(addr, (tuple, list)) and addr:
		return str(addr[0]) in _LOOPBACK
	return any(host in str(addr) for host in _LOOPBACK)


def _permit() -> dict:
	permit = getattr(_STATE['permit'], 'current', None)
	if permit is None:
		permit = {'active': False, 'socks': set(), 'ports': set()}
	_STATE['permit'].current = permit
	return permit


def _install_network_guards() -> None:
	real_socketpair = socket.socketpair
	real_connect = socket.socket.connect
	real_connect_ex = socket.socket.connect_ex
	real_bind = socket.socket.bind
	real_listen = socket.socket.listen
	real_accept = socket.socket.accept
	real_sendto = socket.socket.sendto
	real_sendmsg = getattr(socket.socket, 'sendmsg', None)
	real_getaddrinfo = socket.getaddrinfo
	real_create_connection = socket.create_connection
	real_create_server = getattr(socket, 'create_server', None)

	def net_deny(kind: str, target: object, rule: str = 'offline') -> None:
		_bump('net_denied')
		_emit(
			{
				'event': 'attempt',
				'decision': 'deny',
				'kind': kind,
				'mode': 'net',
				'rule': rule,
				'target': _safe_text(target, 300),
				'exception': 'GuardViolation',
				'side_effect': 'none',
			}
		)
		raise GuardViolation(kind, target, f'rule={rule}')

	def guarded_socketpair(*args, **kwargs):
		permit = _permit()
		permit['active'] = True
		permit['socks'] = set()
		permit['ports'] = set()
		_STATE['permit_ops'] += 1
		try:
			return real_socketpair(*args, **kwargs)
		finally:
			permit['active'] = False

	_patch(socket, 'socketpair', guarded_socketpair)

	def guarded_bind(self, address, *args, **kwargs):
		permit = _permit()
		if permit.get('active') and _is_loopback(address) and isinstance(address, (tuple, list)) and len(address) > 1 and address[1] == 0:
			result = real_bind(self, address, *args, **kwargs)
			permit['socks'].add(id(self))
			permit['ports'].add(self.getsockname()[1])
			_bump('socketpair_bind')
			return result
		if isinstance(address, (tuple, list)) and len(address) > 1 and address[1] in FORBIDDEN_PORTS:
			_bump('bind_denied_forbidden_port')
			if address[1] == 8003:
				_bump('bind_denied_8003')
			net_deny('net.bind', address, 'forbidden-port')
		_bump('bind_denied_no_listener')
		net_deny('net.bind', address, 'no-listener-allowed')

	_patch(socket.socket, 'bind', guarded_bind)

	def guarded_listen(self, *args, **kwargs):
		permit = _permit()
		if permit.get('active') and id(self) in permit.get('socks', ()):
			_bump('socketpair_listen')
			return real_listen(self, *args, **kwargs)
		_bump('listen_denied')
		net_deny('net.listen', 'socket.listen', 'no-listener-allowed')

	_patch(socket.socket, 'listen', guarded_listen)

	def guarded_accept(self, *args, **kwargs):
		permit = _permit()
		if permit.get('active') and id(self) in permit.get('socks', ()):
			_bump('socketpair_accept')
			return real_accept(self, *args, **kwargs)
		net_deny('net.accept', 'socket.accept', 'no-listener-allowed')

	_patch(socket.socket, 'accept', guarded_accept)

	def _permit_connect(address) -> bool:
		permit = _permit()
		if not permit.get('active') or not _is_loopback(address):
			return False
		if not isinstance(address, (tuple, list)) or len(address) < 2:
			return False
		return address[1] in permit.get('ports', ())

	def guarded_connect(self, address, *args, **kwargs):
		if _permit_connect(address):
			_bump('socketpair_connect')
			return real_connect(self, address, *args, **kwargs)
		_bump('connect_denied')
		net_deny('net.connect', address, 'self-pipe-only')

	_patch(socket.socket, 'connect', guarded_connect)

	def guarded_connect_ex(self, address, *args, **kwargs):
		if _permit_connect(address):
			_bump('socketpair_connect')
			return real_connect_ex(self, address, *args, **kwargs)
		_bump('connect_denied')
		net_deny('net.connect_ex', address, 'self-pipe-only')

	_patch(socket.socket, 'connect_ex', guarded_connect_ex)

	def guarded_sendto(self, *args, **kwargs):
		target = args[1] if len(args) > 1 else kwargs.get('address')
		net_deny('net.sendto', target)

	_patch(socket.socket, 'sendto', guarded_sendto)

	if real_sendmsg is not None:

		def guarded_sendmsg(self, *args, **kwargs):
			net_deny('net.sendmsg', 'sendmsg')

		_patch(socket.socket, 'sendmsg', guarded_sendmsg)

	def guarded_getaddrinfo(host, *args, **kwargs):
		permit = _permit()
		if permit.get('active') and str(host) in _LOOPBACK:
			_bump('socketpair_dns')
			return real_getaddrinfo(host, *args, **kwargs)
		net_deny('net.dns', host)

	_patch(socket, 'getaddrinfo', guarded_getaddrinfo)

	for _name in ('gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
		original = getattr(socket, _name, None)
		if original is None:
			continue

		def wrapper(host, *args, _original=original, _name=_name, **kwargs):
			net_deny('net.dns', host)

		_patch(socket, _name, wrapper)

	def guarded_create_connection(address, *args, **kwargs):
		net_deny('net.connect', address, 'create_connection')

	_patch(socket, 'create_connection', guarded_create_connection)

	if real_create_server is not None:

		def guarded_create_server(address, *args, **kwargs):
			net_deny('net.listen', address, 'create_server')

		_patch(socket, 'create_server', guarded_create_server)

	try:
		import asyncio.base_events as _base_events
	except ImportError:  # pragma: no cover
		_base_events = None
	if _base_events is not None:
		for _name, _kind in (
			('create_server', 'net.listen'),
			('create_datagram_endpoint', 'net.bind'),
			('create_connection', 'net.connect'),
		):
			if getattr(_base_events.BaseEventLoop, _name, None) is None:
				continue

			def wrapper(self, *args, _kind=_kind, **kwargs):
				net_deny(_kind, f'asyncio.{_kind}', 'event-loop')

			_patch(_base_events.BaseEventLoop, _name, wrapper)


def _install_smtp_guards() -> None:
	try:
		import smtplib as _smtplib
	except ImportError:  # pragma: no cover
		return

	def smtp_deny(kind: str, target: object) -> None:
		_bump('smtp_denied')
		_emit(
			{
				'event': 'attempt',
				'decision': 'deny',
				'kind': kind,
				'mode': 'smtp',
				'rule': 'offline',
				'target': _safe_text(target, 200),
				'exception': 'GuardViolation',
				'side_effect': 'none',
			}
		)
		raise GuardViolation(kind, target, 'offline')

	for _name in ('connect', 'sendmail', 'send_message', 'send', 'login', 'starttls', 'auth'):
		original = getattr(_smtplib.SMTP, _name, None)
		if original is None:
			continue

		def wrapper(self, *args, _original=original, _name=_name, **kwargs):
			host = getattr(self, 'host', None) or (args[0] if args else None)
			smtp_deny(f'smtp.{_name}', host)

		_patch(_smtplib.SMTP, _name, wrapper)


def _install_runner_guards() -> None:
	def runner_deny(kind: str, target: object) -> None:
		_bump('runner_denied')
		_emit(
			{
				'event': 'attempt',
				'decision': 'deny',
				'kind': kind,
				'mode': 'server',
				'rule': 'no-server-start',
				'target': _safe_text(target, 200),
				'exception': 'GuardViolation',
				'side_effect': 'none',
			}
		)
		raise GuardViolation(kind, target, 'no-server-start')

	try:
		import uvicorn as _uvicorn
	except ImportError:  # pragma: no cover - 依赖已在 pyproject 声明
		_uvicorn = None
	if _uvicorn is not None:
		if hasattr(_uvicorn, 'run'):

			def guarded_uvicorn_run(app=None, **kwargs):
				runner_deny('runner.uvicorn.run', f'{kwargs.get("host", "")}:{kwargs.get("port", "")}')

			_patch(_uvicorn, 'run', guarded_uvicorn_run)
		server = getattr(_uvicorn, 'Server', None)
		if server is not None:
			for _name in ('run', 'serve', 'startup'):
				if getattr(server, _name, None) is None:
					continue

				def wrapper(self, *args, _name=_name, **kwargs):
					runner_deny(f'runner.uvicorn.Server.{_name}', 'server-start')

				_patch(server, _name, wrapper)


# ── 第三方 HTTP 客户端 patch ────────────────────────────────────────────────

def _install_http_client_guards() -> None:
	def http_deny(kind: str, target: object) -> None:
		_bump('http_denied')
		_emit(
			{
				'event': 'attempt',
				'decision': 'deny',
				'kind': kind,
				'mode': 'http',
				'rule': 'offline',
				'target': _safe_text(target, 300),
				'exception': 'GuardViolation',
				'side_effect': 'none',
			}
		)
		raise GuardViolation(kind, target, 'offline')

	try:
		import curl_cffi as _curl
	except ImportError:  # pragma: no cover
		_curl = None
	if _curl is not None:
		curl_class = getattr(_curl, 'Curl', None)
		if curl_class is not None and hasattr(curl_class, 'perform'):

			def guarded_perform(self, *args, **kwargs):
				http_deny('http.curl_cffi.Curl.perform', 'curl')

			_patch(curl_class, 'perform', guarded_perform)
		try:
			from curl_cffi import requests as _cffi_requests
		except ImportError:  # pragma: no cover
			_cffi_requests = None
		if _cffi_requests is not None:
			methods = ('request', 'get', 'post', 'put', 'delete', 'patch', 'head', 'options', 'stream')
			holders = (
				_cffi_requests,
				getattr(_cffi_requests, 'Session', None),
				getattr(_cffi_requests, 'AsyncSession', None),
			)
			for holder in holders:
				if holder is None:
					continue
				for _name in methods:
					if getattr(holder, _name, None) is None:
						continue

					def wrapper(*args, _name=_name, **kwargs):
						http_deny(f'http.curl_cffi.{_name}', args[0] if args else kwargs.get('url'))

					_patch(holder, _name, wrapper)

	try:
		import httpx as _httpx
	except ImportError:  # pragma: no cover
		_httpx = None
	if _httpx is not None:
		# 只拦真实传输：进程内 ASGITransport / TestClient 不走 HTTPTransport，必须保持可用。
		for _cls_name, _meth in (
			('HTTPTransport', 'handle_request'),
			('AsyncHTTPTransport', 'handle_async_request'),
		):
			cls = getattr(_httpx, _cls_name, None)
			if cls is None or getattr(cls, _meth, None) is None:
				continue

			def wrapper(self, request, *args, **kwargs):
				http_deny('http.httpx.transport', getattr(request, 'url', request))

			_patch(cls, _meth, wrapper)

	try:
		import http.client as _http_client
	except ImportError:  # pragma: no cover
		_http_client = None
	if _http_client is not None:
		for _cls_name in ('HTTPConnection', 'HTTPSConnection'):
			cls = getattr(_http_client, _cls_name, None)
			if cls is None or getattr(cls, 'connect', None) is None:
				continue

			def wrapper(self, *args, **kwargs):
				http_deny('http.http_client.connect', getattr(self, 'host', ''))

			_patch(cls, 'connect', wrapper)

	try:
		import urllib.request as _urlrequest
	except ImportError:  # pragma: no cover
		_urlrequest = None
	if _urlrequest is not None:

		def guarded_urlopen(url, *args, **kwargs):
			http_deny('http.urlopen', url)

		_patch(_urlrequest, 'urlopen', guarded_urlopen)


# ── 子进程登记 ──────────────────────────────────────────────────────────────

def _looks_like_python(argv: list[str], executable: str | None = None) -> bool:
	candidates = [executable or ''] + list(argv[:1])
	for candidate in candidates:
		if not candidate:
			continue
		base = os.path.basename(str(candidate)).lower()
		if base.startswith('python') or base in ('py', 'py.exe'):
			return True
		try:
			if os.path.normcase(os.path.realpath(str(candidate))) == os.path.normcase(os.path.realpath(sys.executable)):
				return True
		except OSError:  # pragma: no cover
			continue
	return False


def _guard_env_present(env: object) -> bool:
	if env is None:
		env = os.environ
	try:
		config = env.get(CONFIG_ENV)
		path = env.get('PYTHONPATH', '')
	except AttributeError:  # pragma: no cover
		return False
	if not config:
		return False
	guard_dir = _STATE['config']['guard_dir'] if _STATE['config'] else _realpath(os.path.dirname(os.path.abspath(__file__)))
	return any(_realpath(part) == guard_dir for part in str(path).split(os.pathsep) if part)


def _argv_list(args: object) -> list[str]:
	if isinstance(args, (str, bytes, os.PathLike)):
		return [os.fsdecode(args)]
	if isinstance(args, (list, tuple)):
		return [os.fsdecode(a) for a in args if isinstance(a, (str, bytes, os.PathLike))]
	return []


def _record_spawn(args: object, kwargs: dict, pid: int | None) -> None:
	argv = _argv_list(args)
	executable = kwargs.get('executable') or (argv[0] if argv else '')
	is_python = _looks_like_python(argv, str(executable) if executable else None)
	env_present = _guard_env_present(kwargs.get('env'))
	info = {
		'event': 'spawn',
		# 注意：`pid` 必须保持**本进程**的 PID（由 `_emit` 填），子进程 PID 只放 child_pid。
		# 否则按 (pid, ppid) 求后代链时会把父进程认成子进程，install/finish 核对失效。
		'parent_pid': os.getpid(),
		'child_pid': pid,
		'kind': 'spawn.python' if is_python else 'spawn.other',
		'argv': [_safe_text(a, 200) for a in argv[:12]],
		'executable': _safe_text(executable, 200),
		'is_python': is_python,
		'guard_env_present': env_present,
		'cwd': _safe_text(kwargs.get('cwd'), 200),
	}
	_STATE['spawns'].append({k: info[k] for k in ('child_pid', 'is_python', 'guard_env_present', 'argv')})
	if is_python:
		_bump('spawn_python')
		if not env_present:
			_bump('spawn_unguarded_python')
			info['decision'] = 'recorded-violation'
			info['detail'] = 'python 子进程缺少守卫注入环境（PYTHONPATH 缺守卫目录或 REVIEW_GUARD_CONFIG 缺失）'
	else:
		_bump('spawn_other')
	_emit(info)


def _install_spawn_guards() -> None:
	try:
		import subprocess as _subprocess
	except ImportError:  # pragma: no cover
		return
	real_init = _subprocess.Popen.__init__

	def guarded_init(self, args, *rest, **kwargs):
		real_init(self, args, *rest, **kwargs)
		_record_spawn(args, kwargs, getattr(self, 'pid', None))
		return None

	_patch(_subprocess.Popen, '__init__', guarded_init)

	for _name in ('system', 'spawnv', 'spawnve', 'spawnl', 'spawnle', 'spawnvp', 'spawnvpe'):
		original = getattr(os, _name, None)
		if original is None:
			continue

		def wrapper(*args, _original=original, _name=_name, **kwargs):
			_record_spawn(list(args), kwargs, None)
			return _original(*args, **kwargs)

		_patch(os, _name, wrapper)


# ── 审计钩子（兜底：绕过 Python 层 patch 的调用也拦得住） ───────────────────

_AUDIT_FS_WRITE = {
	'os.rename': (0, 1),
	'os.remove': (0,),
	'os.rmdir': (0,),
	'os.mkdir': (0,),
	'os.symlink': (0, 1),
	'os.link': (0, 1),
	'os.truncate': (0,),
	'os.chmod': (0,),
	'os.utime': (0,),
	'os.chown': (0,),
	'shutil.copyfile': (1,),
	'shutil.copymode': (1,),
	'shutil.copystat': (1,),
	'shutil.move': (1,),
	'shutil.rmtree': (0,),
}
_AUDIT_FS_READ = {'os.listdir': (0,), 'os.scandir': (0,)}


def _install_audit_hook() -> None:
	def hook(event: str, args: tuple) -> None:
		if getattr(_STATE['in_hook'], 'depth', 0):
			return
		_STATE['in_hook'].depth = 1
		try:
			_audit(event, args)
		finally:
			_STATE['in_hook'].depth = 0

	def _audit(event: str, args: tuple) -> None:
		if event == 'open':
			path = args[0] if args else None
			mode = args[1] if len(args) > 1 else None
			flags = args[2] if len(args) > 2 else None
			check_path(path, _mode_of(mode if isinstance(mode, str) else None, flags if isinstance(flags, int) else None), kind='fs.open')
			return
		if event in _AUDIT_FS_WRITE:
			for index in _AUDIT_FS_WRITE[event]:
				if len(args) > index:
					check_path(args[index], 'write', kind=f'fs.{event}')
			return
		if event in _AUDIT_FS_READ:
			for index in _AUDIT_FS_READ[event]:
				if len(args) > index:
					check_path(args[index], 'read', kind=f'fs.{event}')
			return
		if event in ('socket.connect', 'socket.bind'):
			address = args[1] if len(args) > 1 else None
			if _permit().get('active') and _is_loopback(address):
				return
			_deny('net.connect' if event.endswith('connect') else 'net.bind', 'net', _safe_text(address, 200), _safe_text(address, 200), 'audit-hook')
			return
		if event in ('socket.sendto', 'socket.sendmsg'):
			_deny('net.sendto', 'net', 'sendto', 'sendto', 'audit-hook')
			return
		if event == 'socket.getaddrinfo':
			host = args[0] if args else None
			if _permit().get('active') and str(host) in _LOOPBACK:
				return
			_deny('net.dns', 'net', _safe_text(host, 200), _safe_text(host, 200), 'audit-hook')
			return
		if event == 'smtplib.connect':
			host = args[1] if len(args) > 1 else None
			_deny('smtp.connect', 'smtp', _safe_text(host, 200), _safe_text(host, 200), 'audit-hook')

	try:
		sys.addaudithook(hook)
		_STATE['audit_installed'] = True
	except BaseException as exc:  # pragma: no cover - 防御性
		_STATE['patch_errors'].append(f'audit hook 安装失败: {exc}')


# ── 安装 / 结束 ─────────────────────────────────────────────────────────────

def _declare_caches(config: dict) -> dict:
	"""声明 pycache / pytest cache / 构建输出的落点，并让解释器真的按声明走。

	源码副本是只读的：任何 .pyc 都必须落到声明的虚构目录，绝不能写回副本。
	"""
	pycache_prefix = os.environ.get('PYTHONPYCACHEPREFIX') or os.path.join(config['data'], 'pycache')
	declared = {
		'pycache': {'policy': 'dont_write_bytecode + explicit prefix', 'prefix': pycache_prefix},
		'pytest_cache': {'dir': os.environ.get('REVIEW_PYTEST_CACHE_DIR') or os.path.join(config['data'], 'pytest_cache')},
		'build_output': {'dir': config['output']},
	}
	try:
		os.makedirs(pycache_prefix, exist_ok=True)
	except OSError:  # pragma: no cover - 防御性
		pass
	sys.dont_write_bytecode = True
	sys.pycache_prefix = pycache_prefix
	return declared


def _scopes_declared(config: dict) -> dict:
	return {
		'read_only': {
			'source_copy': config['source'],
			'interpreter_deps': sorted({_realpath(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix) if p}),
			'guard_tools': config['guard_dir'],
		},
		'read_write': {
			'fictional_data': config['data'],
			'evidence_build_output': config['output'],
			'case_temp': config['temp'],
			'guard_log_dir': config['log_dir'],
			'extra': config['allow_write'],
		},
		'denied': {
			'explicit': config['deny'],
			'hostile_declared': config['hostile_paths'],
			'host_home': _realpath(os.path.expanduser('~')) if os.path.expanduser('~') != '~' else '',
			'default': 'not covered by any allow rule',
		},
		'exception_fictional_dotenv_write': os.path.join(config['source'], '.env') if config['allow_dotenv_write'] else None,
		'pycache': {'policy': 'PYTHONDONTWRITEBYTECODE=1', 'prefix': os.environ.get('PYTHONPYCACHEPREFIX', '')},
		'pytest_cache': {'dir': os.environ.get('REVIEW_PYTEST_CACHE_DIR', '')},
		'case_temp_env': {'TEMP': os.environ.get('TEMP', ''), 'TMP': os.environ.get('TMP', '')},
	}


def install(config: dict | None = None) -> dict:
	"""安装守卫。幂等；第二次调用只做一致性校验（嵌套运行器场景）。"""
	if _STATE['installed']:
		return _reinstall(config)
	if config is None:
		config = load_config()
	config = _normalize_config(config)
	_STATE['config'] = config
	_STATE['role'] = config['role']
	_STATE['label'] = config['label']
	_STATE['case'] = config['case']
	_STATE['rules'] = _build_rules(config)
	_STATE['imports_before_install'] = {
		name: True for name in ('pytest', 'backend', 'balance_server', 'curl_cffi', 'httpx', 'uvicorn', 'fastapi') if name in sys.modules
	}

	log_path = config['log_path']
	os.makedirs(os.path.dirname(log_path), exist_ok=True)
	_STATE['log_path'] = log_path
	_STATE['log_fd'] = os.open(log_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644)

	# 祖先日志链：把本进程记录也写进祖先日志，父运行器才能在自己的日志里核对后代。
	ancestors = [item for item in os.environ.get(ANCESTORS_ENV, '').split(ANCESTOR_SEP) if item]
	for ancestor in ancestors:
		if _realpath(ancestor) == _realpath(log_path):
			continue
		try:
			os.makedirs(os.path.dirname(ancestor), exist_ok=True)
			_STATE['ancestor_fds'].append(os.open(ancestor, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644))
		except OSError:  # pragma: no cover - 祖先日志不可写只记数
			_STATE['log_errors'] += 1
	# 传递给后续子进程：祖先链 + 本进程日志
	chain = [*ancestors, log_path]
	os.environ[ANCESTORS_ENV] = ANCESTOR_SEP.join(dict.fromkeys(chain))

	declared_caches = _declare_caches(config)
	_install_audit_hook()
	_install_fs_guards()
	_install_network_guards()
	_install_smtp_guards()
	_install_runner_guards()
	_install_http_client_guards()
	_install_spawn_guards()
	_STATE['installed'] = True

	import atexit

	atexit.register(_atexit_finish)

	report = {
		'event': 'install',
		'phase': 'pre-import',
		'installed_before_imports': not _STATE['imports_before_install'],
		'imports_already_present': sorted(_STATE['imports_before_install']),
		'python': sys.version.split()[0],
		'executable': sys.executable,
		'cwd': os.getcwd(),
		'source': config['source'],
		'source_version': config['source_version'],
		'data': config['data'],
		'output': config['output'],
		'temp': config['temp'],
		'log_path': log_path,
		'hostile': config['hostile'],
		'env_policy': config['env_policy'],
		'declared_caches': declared_caches,
		'scopes': _scopes_declared(config),
		'rules': [
			{'name': rule['name'], 'decision': rule['decision'], 'hard': rule['hard'], 'modes': sorted(rule['modes']), 'roots': rule['roots']}
			for rule in _STATE['rules']
		],
		'patched': sorted(set(_STATE['patched'])),
		'patch_errors': list(_STATE['patch_errors']),
		'audit_hook': _STATE['audit_installed'],
		'forbidden_ports': sorted(FORBIDDEN_PORTS),
		'ok': not _STATE['patch_errors'] and _STATE['audit_installed'],
	}
	_emit(report)
	return report


def _reinstall(config: dict | None) -> dict:
	"""嵌套运行器：继承到的守卫**只能收紧，不能放宽**。

嵌套运行器进程由 `sitecustomize` 在启动时用继承配置装好守卫，随后它自己的
`--data/--hostile-path/--deny` 必须生效。规则：
	- `source` / `guard-log` 必须与继承一致；
	- 新 `data` / `output` / `temp` 必须落在继承的对应根之内（收窄）；
	- 每个新增 allow 根必须落在某个继承 allow 根之内；
	- 新增 deny / hostile 规则直接追加（收紧）。
	- `--hostile` 只能从 false 变 true（更严格），不能反向。
	"""
	existing = _STATE['config']
	if config is None:
		_STATE['reinstall_seen'] += 1
		_emit({'event': 'reinstall', 'detail': 'inherited-config-reused'})
		return {'log_path': existing['log_path'], 'reused': True}
	new = _normalize_config(config)
	problems: list[str] = []
	if new['source'] != existing['source']:
		problems.append(f'source 不一致: {new["source"]} != {existing["source"]}')
	if new['log_path'] != existing['log_path'] and not (
		_inside(new['log_path'], existing['data']) or _inside(new['log_path'], existing['log_dir'])
	):
		problems.append(f'guard-log 不在继承范围内: {new["log_path"]} ⊄ {existing["data"]} / {existing["log_dir"]}')
	for key in ('data', 'output', 'temp'):
		if not _inside(new[key], existing[key]):
			problems.append(f'{key} 未落在继承范围内: {new[key]} ⊄ {existing[key]}')
	if existing['hostile'] and not new['hostile']:
		problems.append('hostile 不能从 true 放宽为 false')

	allowed_roots = [root for rule in _STATE['rules'] if rule['decision'] == 'allow' for root in rule['roots']]
	for extra in new['allow_read'] + new['allow_write']:
		if not any(_inside(extra, root) for root in allowed_roots):
			problems.append(f'新增 allow 根不在继承范围内: {extra}')
	if problems:
		_emit({'event': 'reinstall', 'decision': 'deny', 'problems': problems})
		raise GuardConfigError('嵌套运行器守卫配置不一致（只允许收紧）：' + '; '.join(problems))

	# 收窄：把 data/output/temp 的 allow 根替换为新值；guard-log-dir 追加新目录。
	for rule in _STATE['rules']:
		if rule['name'] == 'case-data-fictional':
			rule['roots'] = [new['data']]
		elif rule['name'] == 'case-output-evidence':
			rule['roots'] = [new['output']]
		elif rule['name'] == 'case-temp':
			rule['roots'] = [new['temp']]
		elif rule['name'] == 'guard-log-dir':
			if new['log_dir'] not in rule['roots']:
				rule['roots'].append(new['log_dir'])
		elif rule['name'] in ('extra-read', 'extra-write'):
			rule['roots'] = sorted(set(rule['roots']) | set(new['allow_read'] if rule['name'] == 'extra-read' else new['allow_write']))

	# 收紧：追加新声明的 deny / hostile 根（放在 allow 之后、deny-host-home 之前）。
	new_denies = []
	if new['hostile_paths']:
		new_denies.append({'name': 'reinstall-hostile-declared', 'decision': 'deny', 'hard': True, 'modes': {'read', 'write'}, 'roots': new['hostile_paths']})
	if new['deny']:
		new_denies.append({'name': 'reinstall-deny-explicit', 'decision': 'deny', 'hard': True, 'modes': {'read', 'write'}, 'roots': new['deny']})
	if new_denies:
		# 插到规则表最前（deny 优先级最高），而不是追加到末尾。
		_STATE['rules'][0:0] = new_denies

	existing.update({key: new[key] for key in ('data', 'output', 'temp', 'log_dir', 'hostile', 'hostile_paths', 'deny', 'label', 'case', 'env_policy', 'allow_dotenv_write')})
	_STATE['decision_memo'].clear()
	_STATE['resolved_memo'].clear()
	_STATE['reinstall_seen'] += 1
	_STATE['scope_narrowed'].append(new['data'])
	_emit(
		{
			'event': 'reinstall',
			'decision': 'allow',
			'scope_narrowed_to': new['data'],
			'added_deny_rules': [rule['name'] for rule in new_denies],
			'label': new['label'],
			'hostile': new['hostile'],
			'monotonic': 'tighten-only',
		}
	)
	return {'log_path': existing['log_path'], 'reused': True, 'scope_narrowed_to': new['data']}


# ── 日志分析（父进程核对子进程记录） ────────────────────────────────────────

def _descendants(records: list[dict], root_pid: int) -> set[int]:
	"""按 `(pid, ppid)` 与 `spawn.child_pid` 两类边求 root_pid 的全部后代 PID。

Windows 上 venv 的 `python.exe` 是转发器：`Popen` 看到的 PID 是转发器，
真正执行代码的解释器是它的子进程。因此**不能**只看 spawn 记录里的 child_pid，
必须把两类边都算进去，再求传递闭包。
"""
	children: dict[int, set[int]] = {}
	for rec in records:
		pid, ppid = rec.get('pid'), rec.get('ppid')
		if isinstance(pid, int) and isinstance(ppid, int) and pid != ppid:
			children.setdefault(ppid, set()).add(pid)
		if rec.get('event') == 'spawn':
			child = rec.get('child_pid')
			if isinstance(pid, int) and isinstance(child, int) and child != pid:
				children.setdefault(pid, set()).add(child)
	descendants: set[int] = set()
	queue = [root_pid]
	seen = {root_pid}
	while queue:
		current = queue.pop()
		for child in children.get(current, ()):
			if child in seen:
				continue
			seen.add(child)
			descendants.add(child)
			queue.append(child)
	return descendants


def _subtree(records: list[dict], root: int) -> set[int]:
	return {root} | _descendants(records, root)


def analyze_log(records: list[dict], root_pid: int | None = None) -> dict:
	"""核对每个 Python 子进程：有导入前 install 成功记录 + finish 记录。

判定规则
--------

- `guard_env_present=True` 的 Python spawn：其 PID 子树里必须出现 install 记录，
  否则判 `no-install-record`（对应 `-I`/`-S` 等跳过注入的情形）；
- `guard_env_present=False` 的 Python spawn：判 `unguarded-python-child`（父命令必须失败）；
- 每个装过守卫的 PID（含根进程）都必须有 finish 记录，否则判 `no-finish-record`。
"""
	root_pid = root_pid or os.getpid()
	descendants = _descendants(records, root_pid)

	install_records = [rec for rec in records if rec.get('event') == 'install']
	finish_records = [rec for rec in records if rec.get('event') == 'finish']
	install_pids = {rec.get('pid') for rec in install_records if isinstance(rec.get('pid'), int)}
	install_ok_pids = {rec.get('pid') for rec in install_records if rec.get('ok') is True and isinstance(rec.get('pid'), int)}
	finish_pids = {rec.get('pid') for rec in finish_records if isinstance(rec.get('pid'), int)}

	spawn_records = [rec for rec in records if rec.get('event') == 'spawn']
	python_spawns = [rec for rec in spawn_records if rec.get('is_python') and rec.get('child_pid')]
	unguarded = [rec for rec in python_spawns if not rec.get('guard_env_present')]

	missing: list[dict] = []
	for rec in python_spawns:
		if not rec.get('guard_env_present'):
			# 未注入环境：已在 unguarded 里单独判定，这里不再重复报缺记录。
			continue
		child = rec['child_pid']
		subtree = _subtree(records, child)
		if not (subtree & install_pids):
			missing.append(
				{
					'child_pid': child,
					'reason': 'no-install-record',
					'argv': rec.get('argv'),
					'detail': 'Python 子进程继承了注入环境，但日志里没有它的 install 记录（可能用了 -I/-S 跳过 site 处理）',
				}
			)
			continue
		installed = subtree & install_pids
		if not (installed & finish_pids):
			missing.append(
				{
					'child_pid': child,
					'reason': 'no-finish-record',
					'argv': rec.get('argv'),
					'detail': f'已安装守卫的 PID {sorted(installed)} 没有 finish 记录',
				}
			)

	subtree_pids = descendants | {root_pid}
	attempts = [rec for rec in records if rec.get('event') == 'attempt' and rec.get('pid') in subtree_pids]
	denials = [rec for rec in attempts if rec.get('decision') == 'deny']
	return {
		'root_pid': root_pid,
		'descendant_pids': sorted(descendants),
		'install_pids': sorted(install_pids),
		'install_ok_pids': sorted(install_ok_pids),
		'finish_pids': sorted(finish_pids),
		'python_spawn_count': len(python_spawns),
		'attempts': len(attempts),
		'denials': len(denials),
		'denial_kinds': sorted({rec.get('kind') for rec in denials if rec.get('kind')}),
		'denial_targets': [rec.get('target') for rec in denials][:40],
		'unguarded_python_children': [{'pid': rec.get('child_pid'), 'argv': rec.get('argv')} for rec in unguarded],
		'missing_guard_records': missing,
		'root_has_install': root_pid in install_pids,
		'root_install_ok': root_pid in install_ok_pids,
		'root_has_finish': root_pid in finish_pids,
	}


def _read_log_records() -> tuple[list[dict], list[str]]:
	records: list[dict] = []
	errors: list[str] = []
	path = _STATE['log_path']
	if not path:
		return records, ['守卫日志路径未知']
	try:
		with open(path, encoding='utf-8') as handle:
			for number, line in enumerate(handle, 1):
				line = line.strip()
				if not line:
					continue
				try:
					records.append(json.loads(line))
				except ValueError as exc:
					errors.append(f'第 {number} 行不是合法 JSON: {exc}')
	except OSError as exc:
		errors.append(f'守卫日志不可读: {exc}')
	return records, errors


def finish(exit_code: object = None, note: str = '') -> dict:
	"""写 finish 记录并返回本次运行的守卫自检结果。"""
	if _STATE['finish_written']:
		return {'already': True}
	_STATE['finish_written'] = True
	_flush_pending()
	records, parse_errors = _read_log_records()
	# 本进程的 finish 记录此刻还没落盘，先合成一条参与核对（否则 root_has_finish 恒假）。
	records.append(
		{
			'event': 'finish',
			'pid': os.getpid(),
			'ppid': os.getppid(),
			'role': _STATE['role'],
			'note': note,
			'synthetic_for_analysis': True,
		}
	)
	analysis = analyze_log(records, os.getpid())
	counters = dict(_STATE['counters'])
	record = {
		'event': 'finish',
		'exit_code': exit_code,
		'note': note,
		'counters': counters,
		'log_errors': _STATE['log_errors'],
		'parse_errors': parse_errors,
		'permit_ops': _STATE['permit_ops'],
		'spawns': list(_STATE['spawns']),
		'analysis': analysis,
		'patch_errors': list(_STATE['patch_errors']),
		'scopes': _scopes_declared(_STATE['config']) if _STATE['config'] else None,
		'ok': (
			not analysis['missing_guard_records']
			and not analysis['unguarded_python_children']
			and not _STATE['patch_errors']
			and _STATE['log_errors'] == 0
			and not parse_errors
			and analysis['root_has_install']
		),
	}
	_emit(record)
	_flush_pending()
	if _STATE['log_fd'] is not None:
		try:
			os.close(_STATE['log_fd'])
		except OSError:  # pragma: no cover
			pass
		_STATE['log_fd'] = None
	for ancestor_fd in _STATE['ancestor_fds']:
		try:
			os.close(ancestor_fd)
		except OSError:  # pragma: no cover
			pass
	_STATE['ancestor_fds'] = []
	return record


def _atexit_finish() -> None:  # pragma: no cover - 由 atexit 调用
	try:
		finish(note='atexit')
	except BaseException:
		pass
