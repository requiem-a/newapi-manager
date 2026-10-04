"""全局测试隔离。

两件事，缺一都会让「离线单测」变成会打真实站点的测试：

1. 阻断真实出网。curl_cffi 的 Session 方法、socket 连接、DNS 解析都被挡住，
   漏配的替身会立刻炸出来，而不是静默去打 anyrouter.top。
2. 隔离数据目录。balance_server 的 JSON 路径默认指向仓库根目录，
   测试必须落到 tmp_path，否则会读写真实凭据。

注意：阻断发生在 Session 的方法上（实例级 monkeypatch 的假 session 不受影响）。
"""

import os
import socket
import sys
import tempfile
from pathlib import Path

import pytest

# ── 导入期防护（必须在本文件被 import 时立即生效，早于任何 fixture）──────────────
# `balance_server` 在模块导入时就调用 `auth_service.load_credentials()`；未设置
# AUTH_PASSWORD 时它会生成随机密码并**追加写入 `PROJECT_ROOT/.env`**。pytest 收集阶段
# 会 import 测试模块（进而 import balance_server），此时 autouse fixture 还没跑，
# 结果是在仓库根目录凭空造出一份真实 `.env`。这是隔离漏洞：修 fixture，不改业务行为。
#
# 在收集import前就把虚构认证注入进程环境，使导入走「已设置 AUTH_PASSWORD」分支，
# 既不生成密码也不写盘。setdefault 保留调用方/CI 已显式提供的值。
FICTIONAL_AUTH_USERNAME = 'py00-test-user'
FICTIONAL_AUTH_PASSWORD = 'py00-test-pass'
os.environ.setdefault('AUTH_USERNAME', FICTIONAL_AUTH_USERNAME)
os.environ.setdefault('AUTH_PASSWORD', FICTIONAL_AUTH_PASSWORD)

# 双保险：即使某模块拿到 PROJECT_ROOT，也只指向一次性临时目录，绝不落到仓库根。
_DOTENV_SANDBOX = tempfile.mkdtemp(prefix='py00-dotenv-sandbox-')
if not os.environ.get('NEWAPI_DATA_DIR', '').strip():
	os.environ['NEWAPI_DATA_DIR'] = _DOTENV_SANDBOX

# 真实上游域名：一旦有请求漏到网络上，报错信息里直接点名，方便定位
_REAL_HOSTS = ('anyrouter.top', 'agentrouter.org', 'gorouter.app', 'tabitoken.com')

# 本机回环：asyncio 事件循环自建 self-pipe 会走 127.0.0.1 的 socketpair，必须放行；
# 但回环上的 mihomo 代理端口要单独拦，否则测试会偷偷把本机代理切来切去。
_LOOPBACK = ('127.0.0.1', '::1', 'localhost')
_PROXY_PORTS = {7890, 7891, 1080, 10808}

# 保存真身，回环放行时要用
_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect


class NetworkAccessInTest(BaseException):
	"""测试触发了真实网络访问。

	刻意继承 BaseException 而非 Exception：被测代码里大量 `except Exception` 会把普通异常
	吞掉降级或重试（例如 query_balance_login 的重试循环），漏网请求就变成一个慢循环，
	而不是一条清晰的失败。
	"""


def _is_proxy_endpoint(addr: object) -> bool:
	"""回环地址且端口是代理端口 → 判定为「真的想去连本机代理」。"""
	if isinstance(addr, (tuple, list)) and len(addr) > 1:
		return str(addr[0]) in _LOOPBACK and addr[1] in _PROXY_PORTS
	text = str(addr)
	return any(h in text for h in _LOOPBACK) and any(str(p) in text for p in _PROXY_PORTS)


def _is_allowed_target(target: object) -> bool:
	"""纯回环目标放行（事件循环 self-pipe 等本机基础设施）。"""
	if isinstance(target, (tuple, list)) and target:
		return str(target[0]) in _LOOPBACK
	text = str(target)
	return any(h in text for h in _LOOPBACK)


def _assert_offline(target: object, extra: str = '') -> None:
	"""放行纯回环（事件循环 self-pipe），其余一律失败。"""
	text = f'{target} {extra}'

	if _is_proxy_endpoint(target) or _is_proxy_endpoint(text):
		raise NetworkAccessInTest(f'测试试图连接本机代理端口（{text[:200]}）。请 monkeypatch 掉上游调用。')

	for host in _REAL_HOSTS:
		if host in text:
			raise NetworkAccessInTest(
				f'测试试图访问真实站点 {host}（{text[:200]}）。'
				'离线单测必须 monkeypatch 掉该调用；确需真实网络请改用 e2e 标记手动运行。'
			)

	if _is_allowed_target(target) or _is_allowed_target(text):
		return

	raise NetworkAccessInTest(f'测试试图发起真实网络请求（{text[:200]}）。请 monkeypatch 掉上游调用。')


def _block_cffi_request(self, *a, **kw):
	"""curl_cffi Session 是上游请求的唯一出口，这里一律拦住（不区分回环）。

	签名用 *a/**kw：`request(method, url)` 与 `get(url)` / `post(url)` 的位置参数个数不同，
	写死参数会让 get/post 直接 TypeError，而不是报出「漏配替身」这个真正的原因。
	"""
	target = kw.get('url') or next((x for x in a if isinstance(x, str)), '?')
	raise NetworkAccessInTest(f'测试试图用 curl_cffi 发真实请求：{target}。请 monkeypatch 掉上游调用。')


def _block_getaddrinfo(host, *a, **kw):
	"""拦 DNS 解析，回环放行。

	回环必须放行：Windows 上 asyncio 的 ProactorEventLoop 用 socket.socketpair() 建
	self-pipe，其回退实现要 listen 一个回环端口，过程中会解析地址；拦掉就让每个
	asyncio.run() 永久挂死（这类挂死表现为测试整体卡住、没有报错，极难排查）。
	上层还有 curl_cffi Session 与 socket.connect 两道拦截，漏配替身仍会立刻失败。
	"""
	if str(host) in _LOOPBACK:
		return _real_getaddrinfo(host, *a, **kw)
	raise NetworkAccessInTest(f'测试试图解析域名 {host}。请 monkeypatch 掉上游调用。')


def _block_connect(self, addr, *a, **kw):
	"""拦主动外连，回环放行。

	回环必须真正放行（转发给真身），不能只「检查后返回 None」：Windows 上 asyncio 的
	ProactorEventLoop 用 socket.socketpair() 建 self-pipe，其回退实现会先
	csock.connect(回环地址) 再 lsock.accept()。若不真正建连，accept 会永久阻塞，
	表现为每个 asyncio.run() 挂死、没有任何报错。上层还有 curl_cffi Session 拦截兜底。
	"""
	if _is_proxy_endpoint(addr):
		raise NetworkAccessInTest(f'测试试图连接本机代理端口（{addr}）。请 monkeypatch 掉上游调用。')
	if _is_allowed_target(addr):
		return _real_connect(self, addr, *a, **kw)
	raise NetworkAccessInTest(f'测试试图连接外部地址（{addr}）。请 monkeypatch 掉上游调用。')


@pytest.fixture(autouse=True)
def _block_real_network(monkeypatch):
	"""禁止测试发真实网络请求。"""
	try:
		from curl_cffi import requests as _cffi_requests
	except ImportError:  # pragma: no cover - curl_cffi 是硬依赖
		_cffi_requests = None

	if _cffi_requests is not None:
		# 实例方法出口：Session 复用池里的请求
		monkeypatch.setattr(_cffi_requests.Session, 'request', _block_cffi_request)
		monkeypatch.setattr(_cffi_requests.Session, 'get', _block_cffi_request)
		monkeypatch.setattr(_cffi_requests.Session, 'post', _block_cffi_request)
		# 模块级函数出口：providers.newapi.proxied_request 这类一次性请求
		# 走 curl_cffi.requests.request(...)，不拦会绕过 Session 拦截直接出网。
		monkeypatch.setattr(_cffi_requests, 'request', _block_cffi_request)
		monkeypatch.setattr(_cffi_requests, 'get', _block_cffi_request)
		monkeypatch.setattr(_cffi_requests, 'post', _block_cffi_request)

	monkeypatch.setattr(socket, 'create_connection', lambda *a, **kw: _assert_offline(a))
	monkeypatch.setattr(socket.socket, 'connect', _block_connect)
	monkeypatch.setattr(socket, 'getaddrinfo', _block_getaddrinfo)


# 模块级数据文件路径：导入时就固定，测试必须重新指向 tmp_path。
# 名单要覆盖「真实被读写的那个名字」而非只是配置里的名字：
#   - 入口用单数 AGENTROUTER_SESSION_FILE（导入时绑定 config 的复数常量），
#     只重定向 config 的复数名动不到入口实际读写的绑定；
#   - 健康记录 NEWAPI_HEALTH_FILE 由 backend.services.health 持有，入口同名别名。
_DATA_FILE_NAMES = (
	'CONFIG_FILE',
	'NEW_ACCOUNTS_FILE',
	'USAGE_FILE',
	'AGENTROUTER_ACCOUNTS_FILE',
	'CHECKIN_STATE_FILE',
	'ANYROUTER_CHECKIN_STATE_FILE',
	'CHECKIN_SETTINGS_FILE',
	'NEWAPI_SITES_FILE',
	'SITES_FILE',
	'KEYS_CACHE_FILE',
	'AGENTROUTER_SESSIONS_FILE',
	'AGENTROUTER_SESSION_FILE',
	'NEWAPI_HEALTH_FILE',
)


def _redirect(module, tmp_path, monkeypatch) -> None:
	"""把模块里指向仓库根目录的数据路径改到 tmp_path。

	同时改 DATA_DIR：站点账号/状态文件的路径是按 DATA_DIR 现算的，只改文件常量不够。
	"""
	data_dir = getattr(module, 'DATA_DIR', None)
	if isinstance(data_dir, type(tmp_path)):
		monkeypatch.setattr(module, 'DATA_DIR', tmp_path)

	for name in _DATA_FILE_NAMES:
		current = getattr(module, name, None)
		if isinstance(current, type(tmp_path)):
			monkeypatch.setattr(module, name, tmp_path / current.name)


# R04-b：路径所有权从「模块级同名 Path 属性」迁到「服务/仓储实例的绑定根」后，
# 上面这个按名字重定向的机制最容易**静默失效**（改了名字，真实读写却还在原处）。
# 这里对**生产实际读写的绑定**做一次硬断言：解析结果必须落在 tmp_path 内，
# 否则隔离不成立，测试会立刻失败而不是偷偷读写真实数据目录。
_REDIRECT_PROBE_SITE = None


def _production_path_holders(tmp_path):
	"""返回生产路径持有者的 [(名字, 当前解析出的 Path)]；未导入的模块跳过。"""
	holders = []
	if 'balance_server' in sys.modules:
		import balance_server as bs

		holders.append(('balance_server._sites_repo.data_dir', Path(bs._sites_repo.data_dir)))
		holders.append(('balance_server._sites_repo.sites_file', Path(bs._sites_repo.sites_file)))
		holders.append(('balance_server._accounts_repo.new_accounts_file', Path(bs._accounts_repo.new_accounts_file)))
		holders.append(('balance_server._accounts_repo.config_file', Path(bs._accounts_repo.config_file)))
		holders.append(('balance_server._settings_repo.checkin_settings_file', Path(bs._settings_repo.checkin_settings_file)))
		global _REDIRECT_PROBE_SITE
		if _REDIRECT_PROBE_SITE is None:
			from backend.models import NewapiSite

			_REDIRECT_PROBE_SITE = NewapiSite(id='redirect-probe', label='P', domain='https://probe.invalid')
		holders.append((
			'balance_server 站点账号文件',
			Path(_REDIRECT_PROBE_SITE.accounts_path(data_dir=bs._sites_repo.data_dir)),
		))
		holders.append((
			'balance_server 站点状态文件',
			Path(_REDIRECT_PROBE_SITE.state_path(data_dir=bs._sites_repo.data_dir)),
		))
	if 'backend.services.usage' in sys.modules:
		import backend.services.usage as usage_service

		holders.append(('usage 默认实例路径', Path(usage_service._default.path())))
	if 'backend.services.health' in sys.modules:
		import backend.services.health as health_service

		holders.append(('health 默认实例路径', Path(health_service._default.path())))
	if 'backend.services.keys' in sys.modules:
		import backend.services.keys as keys_service

		holders.append(('keys 默认实例缓存路径', Path(keys_service.keys_cache.path())))
	return holders


def _assert_redirect_covers_production(tmp_path) -> None:
	"""隔离自检：每个生产路径持有者都必须解析到 tmp_path 之下。"""
	escaped = [
		(name, str(value)) for name, value in _production_path_holders(tmp_path)
		if not value.resolve().is_relative_to(tmp_path.resolve())
	]
	assert escaped == [], f'数据目录隔离失效（以下持有者不在 tmp_path 内）：{escaped}'


# 未设置 AUTH_PASSWORD 时，auth.load_credentials() 会生成随机密码并**追加写入**
# `PROJECT_ROOT/.env`（见 backend/services/auth.py）。`.env` 的位置由 PROJECT_ROOT
# 决定，不受 NEWAPI_DATA_DIR 影响，因此只重定向 DATA_DIR/文件常量挡不住它：
# 任何在干净模块状态下 import balance_server 的测试（例如
# tests/test_backend_config.py 的「不再自行拼数据路径」源码检查）都会在仓库根目录
# 凭空造出一份真实 `.env`。这是隔离漏洞，不是迁移问题；修 fixture，不动业务行为。
@pytest.fixture(autouse=True)
def _isolate_dotenv_target(monkeypatch, tmp_path):
	"""把 `.env` 自动生成的目标钉在 tmp_path，绝不写仓库根目录。

	两层防护：
	1. 虚拟 AUTH_USERNAME/AUTH_PASSWORD：模块级 `load_credentials()` 直接返回，
	   不会走生成+写盘分支（与 PY-00 要求的「导入前设置虚构认证」一致）；
	2. 定向重定向 cfg.PROJECT_ROOT：若某测试清掉环境变量并重新 import，
	   生成出的 `.env` 落在 tmp_path 而不是真实仓库。
	"""
	if not os.environ.get('AUTH_USERNAME', '').strip():
		monkeypatch.setenv('AUTH_USERNAME', 'py00-test-user')
	if not os.environ.get('AUTH_PASSWORD', '').strip():
		monkeypatch.setenv('AUTH_PASSWORD', 'py00-test-pass')

	import backend.config as _cfg

	monkeypatch.setattr(_cfg, 'PROJECT_ROOT', tmp_path)

	# 已导入的模块可能持有 PROJECT_ROOT 的旧值；config 是唯一权威来源，其余模块经
	# `_cfg.PROJECT_ROOT` 间接读取，无需逐个改动。
	for name, module in list(sys.modules.items()):
		if name == 'backend.config':
			continue
		if getattr(module, 'PROJECT_ROOT', None) is not None and name.startswith(('backend', 'balance_server')):
			monkeypatch.setattr(module, 'PROJECT_ROOT', tmp_path, raising=False)


@pytest.fixture(autouse=True)
def _isolate_data_dir(tmp_path, monkeypatch):
	"""把模块级数据文件路径重定向到 tmp_path，避免测试读写仓库里的真实配置。"""
	# 先显式导入持有缓存的服务模块：它们可能在本次收集里尚未被导入，
	# 若在下面的重定向循环**之后**才惰性导入，模块级路径与默认实例会逃过重定向
	# （R04-b 的自检会把这个漏网抓出来，但顺序本身就要正确）。
	import backend.services.health as _health
	import backend.services.usage as _usage

	packages = []
	for name in ('balance_server', 'backend'):
		module = sys.modules.get(name)
		if module is not None:
			packages.append(module)
	packages.extend(m for n, m in list(sys.modules.items()) if n.startswith('backend.'))

	for module in packages:
		_redirect(module, tmp_path, monkeypatch)

	# 路径换目录后，持有内存缓存的服务必须同步失效，否则上一个测试写进的
	# 健康记录会透过唯一缓存漏进下一个测试（用量缓存有 _cache_path 校验，
	# 路径变了自然失效；健康缓存无此校验，必须显式清）。
	_usage.reset_cache()
	_health.reset_cache()

	# 隔离自检（R04-b）：路径所有权迁到服务/仓储实例后，按名字重定向可能静默失效；
	# 这里对生产实际读写的绑定做硬断言，任何持有者逃出 tmp_path 都立刻失败。
	_assert_redirect_covers_production(tmp_path)

	# 刻意不动 NEWAPI_SEED_SITES：种子只在「注册表文件不存在」时才写盘，
	# 而数据目录已被改到 tmp_path，落盘也落在临时目录里，不会污染仓库。
	# 需要空种子的用例由 tests/test_newapi_sites.py 的 sandbox 夹具自己清。

	yield tmp_path
