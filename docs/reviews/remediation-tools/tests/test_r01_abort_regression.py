"""回归用例：守卫中断子命令时，总判定必须失败。

对应协调者独立测试发现的 Bug 2：守卫让 pytest 以 INTERNALERROR 中断（退出码非零）时，
运行器**不能**打印 `VERDICT=pass`。

本文件由运行器以 `--break-mode deny-pytest-essential` 执行：守卫会拒绝 pytest 自己
必需的路径（pytest cache 目录），使 pytest 在启动阶段就被守卫中断。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def test_本用例在守卫中断场景下不应被判定为通过():
	"""守卫中断 pytest 时，本用例可能根本没执行到；执行到了也要显式失败。

	真正的判定在运行器侧：`guard_verdict` 与 `VERDICT` 都必须是 fail。
	本用例只负责「如果意外跑到了，就明确报出来」，避免出现「全绿但实际被中断」。
	"""
	marker = Path(os.environ['NEWAPI_DATA_DIR']) / 'deny-pytest-essential-executed.txt'
	marker.write_text('pytest reached test body', encoding='utf-8')
	pytest.fail(
		'守卫未能中断 pytest（破坏点未生效）；本用例的期望是 pytest 在启动阶段就被中断，'
		'由运行器判定 guard_verdict=fail 且 VERDICT=fail。',
		pytrace=False,
	)
