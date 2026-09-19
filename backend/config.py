"""集中配置：数据目录、路径常量、站点默认值、并发与超时参数。

关键点：路径一律由 `PROJECT_ROOT` 推导，而 `PROJECT_ROOT` 由本文件位置决定，
**不依赖 `Path(__file__).parent` 出现在哪个模块里**。这样拆包时数据目录不会跟着
代码文件漂移 —— 数据文件一旦被写到别处，用户升级后就等于丢数据。

数据目录可用 `NEWAPI_DATA_DIR` 覆盖（测试与试运行用），默认仍是项目根目录，
与重构前完全一致。
"""

import os
from pathlib import Path

# ── 根目录 ──────────────────────────────────────────────────────────────────

# backend/config.py -> backend/ -> 项目根
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_data_dir() -> Path:
	"""数据目录。可用 NEWAPI_DATA_DIR 覆盖；默认项目根目录（与重构前一致）。"""
	override = os.environ.get('NEWAPI_DATA_DIR', '').strip()
	if override:
		path = Path(override).expanduser()
		if not path.is_absolute():
			path = PROJECT_ROOT / path
		return path
	return PROJECT_ROOT


DATA_DIR = _resolve_data_dir()

# ── 数据文件 ────────────────────────────────────────────────────────────────
# 文件名与位置保持重构前原样：旧数据必须原地可读，本轮不做数据搬迁。

CONFIG_FILE = DATA_DIR / 'saved_config.json'
NEW_ACCOUNTS_FILE = DATA_DIR / 'new_accounts_config.json'
USAGE_FILE = DATA_DIR / 'daily_usage.json'
AGENTROUTER_ACCOUNTS_FILE = DATA_DIR / 'agentrouter_accounts.json'
CHECKIN_STATE_FILE = DATA_DIR / 'checkin_state.json'
ANYROUTER_CHECKIN_STATE_FILE = DATA_DIR / 'anyrouter_checkin_state.json'
CHECKIN_SETTINGS_FILE = DATA_DIR / 'checkin_settings.json'
KEYS_CACHE_FILE = DATA_DIR / 'keys_cache.json'
AGENTROUTER_SESSIONS_FILE = DATA_DIR / 'agentrouter_sessions.json'
# 通用 new-api 站点注册表。gorouter.app / tabitoken.com 这类同构站点都登记在这里，
# 新增站点只需往这个文件里加一条（前端「站点管理」即可完成），后端无需改代码。
SITES_FILE = DATA_DIR / 'newapi_sites.json'
# 站点最近一次余额查询的健康结论（main 引入）。NEWAPI_DATA_DIR 覆盖必须同样生效，
# 否则测试隔离时健康文件会写进真实目录。
NEWAPI_HEALTH_FILE = DATA_DIR / 'newapi_health.json'

# 兼容旧名
NEWAPI_SITES_FILE = SITES_FILE

# ── 静态资源 ────────────────────────────────────────────────────────────────
# 前端产物属于代码资产，不受 NEWAPI_DATA_DIR 影响。

FRONTEND_DIST = PROJECT_ROOT / 'frontend' / 'dist'
LEGACY_INDEX = PROJECT_ROOT / 'templates' / 'index.html'

# ── 上游站点 ────────────────────────────────────────────────────────────────

LOCAL_PROXY = 'http://127.0.0.1:7890'
PROXY = os.environ.get('HTTPS_PROXY') or os.environ.get('HTTP_PROXY') or LOCAL_PROXY
AGENTROUTER_PROXY = LOCAL_PROXY

ANYROUTER_CONFIG = {
	'domain': 'https://anyrouter.top',
	'login_path': '/login',
	'user_info_path': '/api/user/self',
	'sign_in_path': '/api/user/sign_in',
	'api_user_key': 'new-api-user',
	'waf_cookie_names': ['acw_tc', 'cdn_sec_tc', 'acw_sc__v2'],
}

AGENTROUTER_ORG_CONFIG = {
	'domain': 'https://agentrouter.org',
	'login_path': '/api/user/login?turnstile=',
	'user_info_path': '/api/user/self',
	'sign_in_path': '/api/user/sign_in',
}

# 通用 new-api 站点默认值。gorouter.app / tabitoken.com 这类站点接口完全同构，只有域名不同，
# 因此由站点注册表驱动，不再为每个站点写一份代码。与 anyrouter 的差异（均已实测）：
#   1. 签到接口是 POST /api/user/checkin（旧的 /api/user/sign_in 返回 404）
#   2. GET /api/user/checkin 额外返回签到配置与历史（enabled / min_quota / max_quota / stats）
#   3. 站点在 Cloudflare 后而非阿里云盾，无需 WAF cookies、无需 TLS 指纹
#   4. access_token 可直接签到（anyrouter 的签到只认 session cookie）
#   5. POST 挂了 Cloudflare Turnstile 中间件时服务器侧签不了；GET 没挂，随时可读状态
NEWAPI_DEFAULTS = {
	'user_info_path': '/api/user/self',
	'sign_in_path': '/api/user/checkin',
	'status_path': '/api/status',
	'api_user_key': 'new-api-user',
	'quota_per_unit': 500000,
	'concurrency': 10,
	'accent': 'orange',
	'tier': 'public',
}

# 首次运行时写入站点注册表的内容。gorouter 的数据文件名沿用历史命名，
# 这样升级到通用实现后旧账号与签到状态原地可用，不需要迁移。
NEWAPI_SEED_SITES = [
	{
		'id': 'gorouter',
		'label': 'GoRouter',
		'domain': 'https://gorouter.app',
		'accent': 'orange',
		'tier': 'public',
		'accounts_file': 'gorouter_accounts.json',
		'state_file': 'gorouter_checkin_state.json',
	},
	{
		'id': 'tabitoken',
		'label': 'TaBiAI',
		'domain': 'https://tabitoken.com',
		'accent': 'sky',
		'tier': 'public',
	},
]

USER_AGENT = (
	'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36'
)

# ── 并发与节奏 ──────────────────────────────────────────────────────────────

# 上游请求专用线程池。curl_cffi 是同步库，靠线程池并发；此前用的 asyncio 默认线程池容量固定为
# min(32, cpu_count + 4)，本机 4 核 = 8 个 worker，成了真正的瓶颈：实测 162 个请求在
# Semaphore=15/池=8 下 14.2s，池放到 20 后 7.5s，光加 Semaphore 无效。
UPSTREAM_POOL_SIZE = 32

# 单站并发上限。总并发受线程池容量约束；AnyRouter 的 token 与 cookie 两类账号会同时查询，
# 因此 12 × 2 = 24 仍在池容量内。Login（agentrouter.org）不在此列——登录接口按 IP 限流。
ANYROUTER_CONCURRENCY = 12
# 通用 new-api 站点的默认并发，可被单个站点配置里的 concurrency 覆盖
NEWAPI_CONCURRENCY = 10

# Login 账号签到节奏：每个账号之间随机等待 30~60 分钟，避免登录接口按 IP 限流（429）
CHECKIN_MIN_DELAY = 1800  # 30 分钟（默认；实际间隔以 checkin_settings 的 agentrouter_gap_min/max 为准）
CHECKIN_MAX_DELAY = 3600  # 60 分钟

WAF_CACHE_TTL = 300  # 5 分钟
TOKEN_EXPIRE_SECONDS = 2592000  # 30 天
