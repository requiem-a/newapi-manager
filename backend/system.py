"""系统诊断路由：`GET /api/system/proxy-info`（PY-07）。

只读展示代理相关配置，供前端「设置」页做诊断。迁移前实现在入口，本模块接手实现，
入口保留同名薄 handler 并把**按入口模块名现读**到的代理地址、mihomo 组名与配置路径
显式传进来 —— 既有 `monkeypatch.setattr(bs, '_PROXY' / 'MIHOMO_GROUP' /
'MIHOMO_CONFIG_FILE', ...)` 因此仍决定真实行为。

契约（逐字保留）：

- 默认只读：`reachable` 为 `None`，**不发任何探测请求**；
- `?probe=true` 时才连一次代理端口（`probe_tcp`，2 秒超时），结果填 `reachable`；
- **不泄露凭据**：`url` 经 `mask_proxy_url()` 打码（`user:pass@` → `***:***@`），主机和
  端口保留；`has_credentials` 只回布尔，不回用户名或密码；
- 响应字段与迁移前一致：`success` + `proxy{url, source, has_credentials, reachable}` +
  `mihomo{group, rotation_enabled, config_path, config_exists}`。

## 本地文件探测的 executor（R04-c）

`config_exists` 原来走 `asyncio.to_thread(mihomo_config.is_file)`（等价于
`run_in_executor(None, ...)`，即 asyncio **默认 executor**）。R04-c 把它改到
**明确登记的独立同步设施**（`backend.infra.pool.submit_independent`）：容量固定、
关停时序可核对，且不占上游 HTTP 并发预算。
"""

import asyncio
import contextlib
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from backend.infra import pool as pool_infra


def mask_proxy_url(url: str) -> str:
	"""把代理 URL 里的认证凭据打码。

	代理可能写成 http://user:pass@host:port，原样吐给前端会经由 devtools、
	截图或录屏泄露出去。主机和端口保留 —— 那才是排障要看的东西。

	只在 authority 段（`://` 之后、第一个 `/` 之前）动手，并且按**最后一个** `@`
	切分：密码本身可能含 `@`（`user:p@ssw0rd@host`），按第一个 `@` 切会把
	`ssw0rd` 原样留下 —— 半截密码照样是泄露。host 段不允许出现 `@`，
	所以最后一个 `@` 之前的一律是 userinfo。
	"""
	if not url:
		return ''
	m = re.match(r'^([A-Za-z0-9+.\-]+://)([^/]*)(.*)$', url)
	if not m:
		return url
	scheme, authority, rest = m.groups()
	if '@' in authority:
		authority = '***:***@' + authority.rsplit('@', 1)[1]
	return scheme + authority + rest


async def probe_tcp(host: str, port: int, timeout: float = 2.0) -> bool:
	"""探测 TCP 端口是否可连。用于判断本地代理有没有真的在跑。"""
	try:
		_, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
		writer.close()
		with contextlib.suppress(Exception):
			await writer.wait_closed()
		return True
	except Exception:
		return False


async def proxy_info(
	probe: bool,
	*,
	proxy: str,
	mihomo_group: str,
	mihomo_config: Path,
	probe_tcp_fn=None,
) -> dict:
	"""组装 `/api/system/proxy-info` 的响应体。

	`probe=False`（默认）**不建立任何连接**：只有显式 `?probe=true` 才解析代理地址并调用
	`probe_tcp_fn`（默认本模块的 `probe_tcp`）连一次。入口按名现读自己的 `probe_tcp`
	传进来，使既有 monkeypatch 仍决定真实行为。解析不出 host/port 时 `reachable` 保持
	`None`（迁移前同）。
	"""
	probe_tcp_fn = probe_tcp_fn or probe_tcp

	source = 'default'
	if os.environ.get('HTTPS_PROXY'):
		source = 'HTTPS_PROXY'
	elif os.environ.get('HTTP_PROXY'):
		source = 'HTTP_PROXY'

	reachable = None
	if probe:
		parsed = urlparse(proxy)
		if parsed.hostname and parsed.port:
			reachable = await probe_tcp_fn(parsed.hostname, parsed.port)

	return {
		'success': True,
		'proxy': {
			'url': mask_proxy_url(proxy),
			'source': source,
			'has_credentials': '@' in proxy.split('://', 1)[-1].split('/', 1)[0],
			'reachable': reachable,
		},
		'mihomo': {
			'group': mihomo_group,
			# 组名为空时不做出口轮换，是有意的安全降级而非故障
			'rotation_enabled': bool(mihomo_group),
			'config_path': str(mihomo_config),
			# R04-c：本地文件探测提交到明确登记的独立同步设施（不再用 asyncio 默认 executor）
			'config_exists': await asyncio.shield(asyncio.wrap_future(
				pool_infra.submit_independent(mihomo_config.is_file)
			)),
		},
	}
