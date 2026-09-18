"""隔离守卫自身的测试：守卫失效比没有守卫更危险（会静默打真实站点）。"""

import asyncio
import socket

import pytest

from conftest import NetworkAccessInTest, _assert_offline


def test_真实站点域名被拦住():
	with pytest.raises(NetworkAccessInTest):
		_assert_offline('https://anyrouter.top/api/status')


def test_本机代理端口被拦住():
	with pytest.raises(NetworkAccessInTest):
		_assert_offline(('127.0.0.1', 7890))


def test_回环地址放行以保住事件循环():
	# asyncio 建 self-pipe 会连回环地址，拦掉会让所有 asyncio.run() 挂死
	_assert_offline(('127.0.0.1', 54321))


def test_任意外部地址被拦住():
	with pytest.raises(NetworkAccessInTest):
		_assert_offline(('93.184.216.34', 443))


def test_curl_cffi请求被拦住(monkeypatch):
	from curl_cffi.requests import Session

	sess = Session()
	with pytest.raises(NetworkAccessInTest):
		sess.get('https://anyrouter.top/api/status')


def test_socketpair仍可用():
	"""守卫不能把 Windows 上 asyncio 的 self-pipe 建连一起拦掉。"""
	s1, s2 = socket.socketpair()
	try:
		s1.send(b'ping')
		assert s2.recv(4) == b'ping'
	finally:
		s1.close()
		s2.close()


def test_asyncio_run不被守卫挂死():
	assert asyncio.run(_coro()) == 42


async def _coro():
	return 42
