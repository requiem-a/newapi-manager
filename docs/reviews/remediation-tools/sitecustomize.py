"""启动注入：任何 Python 子进程一启动就装上隔离守卫（沿用并强化旧 harness 的做法）。

`site` 模块在解释器启动早期自动导入 `sitecustomize`，因此本文件早于 `-c` / `-m` /
脚本主体执行，也早于 pytest 与产品代码导入 —— 这正是 R01.2 #9 要求的
「守卫必须继承到测试自己创建的 Python 子进程」。

只在 `REVIEW_OFFLINE=1` 时动作，因此不影响宿主上的其它 Python 使用。

失败策略：声明了 `REVIEW_OFFLINE=1` 却装不上守卫时**硬失败**（非零退出），
绝不静默降级成「没有守卫的进程」。
"""

import os
import sys

_EXIT_INJECT_FAILED = 97


def _hard_fail(reason):
	sys.stderr.write(f'[review-guard] startup injection failed: {reason}\n')
	sys.stderr.flush()
	# 用 os._exit 而非 raise：sitecustomize 抛异常时 CPython 可能只打印警告后继续。
	os._exit(_EXIT_INJECT_FAILED)


def _inject():
	if os.environ.get('REVIEW_OFFLINE') != '1':
		return
	guard_dir = os.environ.get('REVIEW_GUARD_DIR')
	if guard_dir and guard_dir not in sys.path:
		sys.path.insert(0, guard_dir)
	try:
		from review_guard import GuardConfigError, GuardViolation, install, is_installed
	except ImportError as exc:
		_hard_fail(f'无法导入 review_guard（PYTHONPATH 是否含守卫目录？）: {exc}')
		return
	if is_installed():
		return
	try:
		install()
	except GuardConfigError as exc:
		_hard_fail(f'守卫配置不可用: {exc}')
	except GuardViolation as exc:  # pragma: no cover - 安装期一般不会触发
		_hard_fail(f'安装期被守卫拒绝: {exc}')
	except BaseException as exc:  # pragma: no cover - 防御性
		_hard_fail(f'安装守卫失败: {type(exc).__name__}: {exc}')


_inject()
