"""登录鉴权：账号配置、token 签发与校验。

密码比对用 `hmac.compare_digest` 常数时间比较，消除时序侧信道
（`==` 会在第一个不同字节处提前返回，可被用来逐字节猜密码）。

token 与过期时间存在内存里，重启即失效 —— 单进程部署下这是可接受的，
也避免了把会话密钥落到磁盘。
"""

import hmac
import os
import time
import uuid
from pathlib import Path

from backend import config as cfg

TOKEN_EXPIRE_SECONDS = 2592000  # 30 天

# 免鉴权的路径：登录/登出/检查鉴权本身不能要求先登录，首页要能加载前端。
PUBLIC_PATHS = ('/', '/api/login', '/api/logout', '/api/check-auth')


def load_credentials(project_root: Path | None = None) -> tuple[str, str]:
	"""读取登录账号密码。未设置 AUTH_PASSWORD 时生成一个并写回 `.env`。

	开箱即用且每次部署都不同 —— 默认密码是公开知识，绝不能硬编码。
	.env 不可写时退化为「本次随机」，重启会变，此时打印出来提醒。

	R11-a：写回目标由调用方**显式**给出 —— 默认入口在显式配置边界上把解析出的项目根
	传进来；省略时回退 `cfg.PROJECT_ROOT`，保持既有调用语义。显式 AppDeps 的调用方
	不会调用本函数，也就不会触碰默认根。
	"""
	username = os.environ.get('AUTH_USERNAME') or 'admin'
	password = os.environ.get('AUTH_PASSWORD') or ''
	if password:
		return username, password

	root = Path(project_root) if project_root is not None else cfg.PROJECT_ROOT
	password = uuid.uuid4().hex + uuid.uuid4().hex[:8]
	try:
		with (root / '.env').open('a', encoding='utf-8') as f:
			f.write(f'\nAUTH_PASSWORD={password}\n')
		print(f'[AUTH] .env 未设置 AUTH_PASSWORD，已自动生成并写入 .env（密码看 .env 文件，别让它进日志）。用户名: {username}')
	except OSError:
		print(f'[AUTH] 未设置 AUTH_PASSWORD 且 .env 不可写，本次使用随机密码（重启会变）: {password}')
	return username, password


def verify(username: str, password: str, expected_user: str, expected_password: str) -> bool:
	"""常数时间比对用户名与密码。"""
	return hmac.compare_digest(username.encode(), expected_user.encode()) and hmac.compare_digest(
		password.encode(), expected_password.encode()
	)


def issue_token(tokens: dict) -> str:
	"""签发 token 并登记过期时间。"""
	token = str(uuid.uuid4())
	tokens[token] = time.time() + TOKEN_EXPIRE_SECONDS
	return token


def revoke_token(tokens: dict, authorization: str) -> None:
	"""登出：撤销请求头里的 token（没有或格式不对就当无事发生）。"""
	if authorization.startswith('Bearer '):
		tokens.pop(authorization[7:], None)


def is_authenticated(tokens: dict, authorization: str) -> bool:
	"""校验 token 是否有效；过期的一并清掉，避免表无限增长。"""
	if not authorization.startswith('Bearer '):
		return False
	token = authorization[7:]
	expire_time = tokens.get(token)
	if not expire_time or time.time() > expire_time:
		tokens.pop(token, None)
		return False
	return True


def require_authentication(tokens: dict, authorization: str) -> tuple[bool, str]:
	"""中间件用：返回 (是否放行, 拒绝原因)。区分「未登录」与「登录已过期」。"""
	if not authorization.startswith('Bearer '):
		return False, '未登录'
	token = authorization[7:]
	expire_time = tokens.get(token)
	if not expire_time or time.time() > expire_time:
		tokens.pop(token, None)
		return False, '登录已过期'
	return True, ''


def is_public_path(path: str) -> bool:
	"""免鉴权路径判定：公开路径，或非 /api 前缀（前端静态资源、SPA 路由）。"""
	return path in PUBLIC_PATHS or not path.startswith('/api')
