"""PY-00 隔离验收用例（本批新增）。

只验证隔离本身，不改变任何业务行为：
1. 测试进程内不会因导入 balance_server 而在仓库根目录生成真实 `.env`；
2. 网络守卫对漏配替身清晰失败（异常继承 BaseException，不被业务代码 except Exception 吞掉）。
"""

from pathlib import Path

import pytest
from conftest import NetworkAccessInTest

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_导入balance_server不生成真实env():
	"""导入期防护：PROJECT_ROOT/.env 必须保持不存在。"""
	import balance_server  # noqa: F401  （导入本身就是被测动作）

	assert not (REPO_ROOT / '.env').exists(), '测试导入 balance_server 时在仓库根生成了真实 .env'


def test_网络守卫异常是BaseException():
	"""守卫异常必须绕过 except Exception，漏配替身不被吞成慢循环。"""
	import socket

	from conftest import _assert_offline

	assert issubclass(NetworkAccessInTest, BaseException)
	assert not issubclass(NetworkAccessInTest, Exception)

	with pytest.raises(NetworkAccessInTest):
		_assert_offline('https://anyrouter.top/api/user/self')

	with pytest.raises(NetworkAccessInTest):
		_assert_offline(('127.0.0.1', 7890))

	# 回环必须放行，否则 asyncio self-pipe 挂死
	_assert_offline(('127.0.0.1', 54321))

	# socket.create_connection / getaddrinfo / connect 全部在守卫下
	with pytest.raises(NetworkAccessInTest):
		socket.create_connection(('93.184.216.34', 443))
	with pytest.raises(NetworkAccessInTest):
		socket.getaddrinfo('gorouter.app', 443)


def test_curl_cffi模块级函数出口也在守卫内():
	"""providers 走 curl_cffi.requests.request(...) 的一次性请求也不能漏网。"""
	import curl_cffi.requests as cr

	with pytest.raises(NetworkAccessInTest):
		cr.request('GET', 'https://agentrouter.org/api/user/self')


def test_虚构认证已注入进程环境():
	"""导入业务模块前 AUTH_* 一定已有非空值，隔离不依赖调用方先设好变量。

	这里不能写死 conftest 的默认值：验收命令清单本身会显式提供
	AUTH_USERNAME/AUTH_PASSWORD，此时 setdefault 不覆盖，写死就变成对调用方
	环境的断言，而不是对隔离的断言。
	"""
	import os

	from conftest import FICTIONAL_AUTH_PASSWORD, FICTIONAL_AUTH_USERNAME

	username = os.environ.get('AUTH_USERNAME')
	password = os.environ.get('AUTH_PASSWORD')

	assert username, '导入 balance_server 前 AUTH_USERNAME 必须已有值，否则会生成密码并写入真实 .env'
	assert password, '导入 balance_server 前 AUTH_PASSWORD 必须已有值，否则会生成密码并写入真实 .env'

	# 仓库根不允许存在真实 .env：它是 PROJECT_ROOT 推导的，NEWAPI_DATA_DIR 覆盖不到
	assert not (REPO_ROOT / '.env').exists(), '验收期间仓库根不允许存在真实 .env'

	# 未显式提供时必须是虚构值；显式提供时只要求非空（调用方自负责不借真实账号）
	if username == FICTIONAL_AUTH_USERNAME:
		assert password == FICTIONAL_AUTH_PASSWORD
