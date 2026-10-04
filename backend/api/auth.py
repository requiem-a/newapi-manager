"""鉴权路由：登录、登出、检查登录状态，以及全局鉴权中间件。

路由只负责「读请求 → 调服务 → 返回响应」，业务判断都在 backend.services.auth。

鉴权中间件刻意保留现行的例外形状，不要为了「统一」而改：
- 免鉴权路径（首页、login/logout/check-auth）与非 /api 路径直接放行；
- 失败返回 401 + `{'success': False, 'error': ...}`，且「未登录」与「登录已过期」文案不同；
- `check-auth` 返回 `{'authenticated': bool}`，**不带** success 外层。
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from backend.models import LoginRequest
from backend.services import auth as auth_service

router = APIRouter()


def current_credentials(state) -> tuple[str, str]:
	"""取当前生效的登录账号密码。

	优先走组合层注入的 `credential_source`（每次登录都重新求值），这样
	`monkeypatch.setattr(balance_server, 'AUTH_PASSWORD', ...)` 立即生效，
	不会拿到导入时的旧快照；没有注入源时退回 `app.state` 里的快照。
	**不读磁盘、不读 .env**：值在组装期就由组合层解析好并注入。
	"""
	source = getattr(state, 'credential_source', None)
	if source is not None:
		return source()
	return state.auth_username, state.auth_password


@router.post('/api/login')
async def login(req: LoginRequest, request: Request):
	state = request.app.state
	expected_user, expected_password = current_credentials(state)
	if not auth_service.verify(req.username, req.password, expected_user, expected_password):
		return {'success': False, 'message': '用户名或密码错误'}
	return {'success': True, 'token': auth_service.issue_token(state.active_tokens)}


@router.post('/api/logout')
async def logout(request: Request):
	auth_service.revoke_token(request.app.state.active_tokens, request.headers.get('Authorization', ''))
	return {'success': True}


@router.get('/api/check-auth')
async def check_auth(request: Request):
	# 刻意不带统一 success 外层：前端直接读 authenticated
	authenticated = auth_service.is_authenticated(request.app.state.active_tokens, request.headers.get('Authorization', ''))
	return {'authenticated': authenticated}


async def auth_middleware(request: Request, call_next):
	"""全局鉴权中间件。"""
	if auth_service.is_public_path(request.url.path):
		return await call_next(request)

	ok, reason = auth_service.require_authentication(
		request.app.state.active_tokens, request.headers.get('Authorization', '')
	)
	if not ok:
		return JSONResponse(status_code=401, content={'success': False, 'error': reason})
	return await call_next(request)
