"""账号与站点管理服务（PY-07 从入口迁入的 11 条 PY-02 路由实现）。

覆盖入口原函数：`get_token_accounts` / `save_token_accounts` / `get_login_accounts` /
`save_login_accounts` / `get_sites` / `save_sites` / `probe_site` / `get_site_accounts` /
`post_site_accounts`（对应 `GET|POST /api/token/accounts`、
`GET|POST /api/login-accounts/accounts`、`GET|POST /api/sites`、`POST /api/sites/probe`、
`GET|POST /api/site/{site_id}/accounts`）。

仓储（读写文件、站点注册表、域名规范化）仍在 `backend/repositories/*`；本模块只做
**HTTP 出参与的校验编排**，把「读写文件 / 保存站点 / 规范化域名 / 发请求 / 取站点」这些
入口侧 monkeypatch 替换点以**参数**形式接收（入口薄包装按名现读后传入），因此既有
`monkeypatch.setattr(bs, 'save_newapi_sites', ...)` 一类替换仍然决定真实行为。

行为逐字保留：

- 保存账号：逐条用 pydantic 模型校验，失败返回 `{'success': False, 'error': str(e)}`
  （业务失败仍是 HTTP 200）；成功后整份原子写，`indent=2`；
- 保存站点：id 查重 → id 只允许字母数字与 `-_` → 域名规范化 → 落盘；任一步失败返回业务失败；
- `probe_site` 用 `NewapiSite(id='__probe__')` 打 `status_path`，**不写任何文件**；
- 未知站点返回统一的 `{'success': False, 'error': f'站点 {site_id} 不存在'}`（由入口的
  `_site_or_error` 产出，本模块只接收结果）。
"""

from backend.models import LoginAccountItem, NewapiAccountItem, NewapiSite, TokenAccountItem


def token_accounts_payload(accounts) -> dict:
	"""`GET /api/token/accounts`：旧 PAT 桶的账号列表（含完整信息，用于管理）。"""
	return {'success': True, 'accounts': [acc.model_dump() for acc in accounts]}


def save_token_accounts(req: dict, *, path, write) -> dict:
	"""`POST /api/token/accounts`：逐条校验后整份原子写 `new_accounts_config.json`。"""
	try:
		raw_accounts = req.get('accounts', [])
		validated = [TokenAccountItem(**acc) for acc in raw_accounts]
		write(path, [acc.model_dump() for acc in validated], indent=2)
		return {'success': True}
	except Exception as e:
		return {'success': False, 'error': str(e)}


def login_accounts_payload(accounts) -> dict:
	"""`GET /api/login-accounts/accounts`：账密桶的账号列表。"""
	return {'success': True, 'accounts': [acc.model_dump() for acc in accounts]}


def save_login_accounts(req: dict, *, path, write) -> dict:
	"""`POST /api/login-accounts/accounts`：逐条校验后整份原子写。"""
	try:
		raw_accounts = req.get('accounts', [])
		validated = [LoginAccountItem(**acc) for acc in raw_accounts]
		write(path, [acc.model_dump() for acc in validated], indent=2)
		return {'success': True}
	except Exception as e:
		return {'success': False, 'error': str(e)}


def sites_payload(sites) -> dict:
	"""`GET /api/sites`：全部站点配置（前端渲染切换器与站点管理用）。"""
	return {'success': True, 'sites': [s.model_dump() for s in sites]}


def save_sites(req: dict, *, save, normalize) -> dict:
	"""`POST /api/sites`：保存站点清单。

	删除站点时保留其账号文件与签到状态文件，避免误删后账号丢失（重新添加同 id 即可恢复）。
	"""
	try:
		raw = req.get('sites', [])
		validated = [NewapiSite(**s) for s in raw]
		ids = [s.id for s in validated]
		if len(set(ids)) != len(ids):
			return {'success': False, 'error': '站点 id 重复'}
		for s in validated:
			if not s.id.replace('_', '').replace('-', '').isalnum():
				return {'success': False, 'error': f'站点 id 只能用字母数字与 -_：{s.id}'}
			s.domain = normalize(s.domain)
		save(validated)
		return {'success': True, 'sites': [s.model_dump() for s in validated]}
	except Exception as e:
		return {'success': False, 'error': str(e)}


async def probe_site(req: dict, *, normalize, request, user_agent: str, defaults: dict) -> dict:
	"""`POST /api/sites/probe`：探测一个域名是否是 new-api 站点。

	读 `GET /api/status`：能返回 `data.version` 就是 new-api，顺带把站点名、签到是否开启、
	Turnstile 状态、quota 换算单位一并回给前端做默认值。此接口不写任何文件。
	"""
	try:
		domain = normalize(req.get('domain') or '')
	except ValueError as e:
		return {'success': False, 'error': str(e)}
	probe = NewapiSite(id='__probe__', label='probe', domain=domain)
	try:
		resp = await request(probe, 'GET', probe.status_path, {'User-Agent': user_agent})
	except Exception as e:
		return {'success': False, 'error': f'{type(e).__name__}: {e}'[:150]}
	if resp.status_code != 200:
		return {'success': False, 'error': f'HTTP {resp.status_code}'}
	try:
		data = (resp.json() or {}).get('data', {}) or {}
	except Exception:
		return {'success': False, 'error': '返回的不是 JSON，可能不是 new-api 站点'}
	if not data.get('version'):
		return {'success': False, 'error': '未识别为 new-api 站点（/api/status 里没有 version）'}
	return {
		'success': True,
		'info': {
			'version': data.get('version'),
			'system_name': data.get('system_name') or '',
			'checkin_enabled': bool(data.get('checkin_enabled')),
			'turnstile_check': bool(data.get('turnstile_check')),
			'quota_per_unit': data.get('quota_per_unit') or defaults['quota_per_unit'],
		},
	}


def site_accounts_payload(accounts) -> dict:
	"""`GET /api/site/{site_id}/accounts`：某站点的账号列表。"""
	return {'success': True, 'accounts': [a.model_dump() for a in accounts]}


def save_site_accounts(req: dict, *, save) -> dict:
	"""`POST /api/site/{site_id}/accounts`：逐条校验后保存到该站点的账号文件。"""
	try:
		validated = [NewapiAccountItem(**acc) for acc in req.get('accounts', [])]
		save(validated)
		return {'success': True}
	except Exception as e:
		return {'success': False, 'error': str(e)}
