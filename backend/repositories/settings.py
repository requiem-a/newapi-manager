"""设置仓储：`saved_config.json`（accounts + email/monitor）与 `checkin_settings.json`。

覆盖入口原函数：`get_config`、`save_config`、`save_renewed_sessions`、
`load_checkin_settings`、`save_checkin_settings`。

## `/api/config` 的覆盖语义（PY02-B 关键契约）

`POST /api/config` 现行就是**整份覆盖写**（`atomic_write_json(CONFIG_FILE, req)`）。
前端账号页保存 cookie 账号时走 `GET /api/config` → 合并（只替换 `accounts`）→ 整份 `POST`，
设置页拥有 `email`/`monitor` 字段；续期走 `save_renewed_sessions` 的读改写。
本轮**不把服务端改成部分更新协议**——那会改变外部契约。仓储只忠实转发覆盖写，
由调用方（前端合并 / 续期读改写）保证其它字段不丢。

## 签到设置迁移（一次性）

`checkin_settings.json` 里历史上的站点开关键（`<site_id>_auto`）会在读取时迁移到
`newapi_sites.json` 的 `auto_checkin`，随后把旧键从设置文件里去掉。读取只覆盖骨架里
已存在的键（bool 或非 bool 的 int），不引入未知键。

模块级路径常量与 `backend.config` 指向同一 `Path` 值，供测试夹具自动隔离。
"""

import json

from backend import config as cfg
from backend.storage import json_store

# 模块级路径常量：与 backend.config 同值。保留名字供 conftest 自动重定向。
CONFIG_FILE = cfg.CONFIG_FILE
CHECKIN_SETTINGS_FILE = cfg.CHECKIN_SETTINGS_FILE


def _load_config_raw(path):
	"""读 saved_config.json 的原始 JSON；文件不存在返回 None。损坏时抛异常由调用方决定。"""
	if not path.exists():
		return None
	return json.loads(path.read_text(encoding='utf-8'))


def read_config(path=None) -> dict:
	"""GET /api/config 的读取原语：返回 `{'success', 'data'}` 形状。

	文件存在但损坏时返回业务失败体（与基线一致）；文件不存在时 `data` 为 None。
	`path` 由入口显式传入自己的模块级 `CONFIG_FILE`，以便 patch 仍生效。
	"""
	path = path if path is not None else CONFIG_FILE
	if path.exists():
		try:
			data = json.loads(path.read_text(encoding='utf-8'))
			return {'success': True, 'data': data}
		except Exception as e:
			return {'success': False, 'error': str(e)}
	return {'success': True, 'data': None}


def write_config(path, payload) -> dict:
	"""POST /api/config 的**整份覆盖写**原语（不改成部分更新协议）。"""
	try:
		json_store.atomic_write_json(path, payload, indent=2)
		return {'success': True}
	except Exception as e:
		return {'success': False, 'error': str(e)}


def save_renewed_sessions(path, updates: dict) -> None:
	"""把续期得到的新 session 批量写回 saved_config.json（按账号名匹配）。

	读改写路径：先读整份配置，只改命中账号的 `cookies.session`，再整份写回。
	这是 `/api/config` 覆盖写语义下保住 email/monitor 等其它字段的既有做法。
	`path` 由调用方显式传入（入口传自己的模块级 `CONFIG_FILE`），以便 patch 仍生效。
	"""
	if not updates or not path.exists():
		return
	try:
		data = json.loads(path.read_text(encoding='utf-8'))
		accounts = data.get('accounts', []) if isinstance(data, dict) else data
		for a in accounts:
			if a.get('name') in updates:
				a.setdefault('cookies', {})['session'] = updates[a['name']]
		json_store.atomic_write_json(path, data, indent=2)
	except Exception as e:
		print(f'[ANYROUTER] 写回续期 session 失败: {e}')


def apply_checkin_settings(data: dict, checkin_settings: dict) -> None:
	"""把设置文件里的已知键写进调用方持有的 `checkin_settings` 字典（就地更新）。

	只覆盖骨架里已存在的键，值类型限 bool 或 int（且 bool 不当作 int）；骨架没有的键
	一律忽略，避免设置文件被外部塞进未知开关。
	"""
	for k in checkin_settings:
		if isinstance(data.get(k), bool):
			checkin_settings[k] = data[k]
		elif isinstance(data.get(k), int) and not isinstance(data.get(k), bool):
			checkin_settings[k] = data[k]


def migrate_legacy_site_auto(data: dict, checkin_settings: dict, load_sites, save_sites) -> dict:
	"""把旧 `<site_id>_auto` 键迁移到站点注册表；返回迁走的旧键映射。

	`load_sites` / `save_sites` 由调用方注入（入口传自己的模块级函数对象），
	这样测试对站点读写的 monkeypatch 仍能拦截真实调用链。
	"""
	legacy = {k[: -len('_auto')]: v for k, v in data.items() if k.endswith('_auto') and k not in checkin_settings}
	if not legacy:
		return {}
	sites = load_sites()
	changed = False
	for s in sites:
		if s.id in legacy and isinstance(legacy[s.id], bool) and s.auto_checkin != legacy[s.id]:
			s.auto_checkin = legacy[s.id]
			changed = True
	if changed:
		save_sites(sites)
		print(f'[CHECKIN] 已把旧的自动签到开关迁移到 newapi_sites.json: {legacy}')
	return legacy


def load_checkin_settings_into(checkin_settings: dict, load_sites, save_sites, *, path=None) -> None:
	"""从 checkin_settings.json 恢复开关到调用方持有的字典。

	文件不存在则保持默认；读取/迁移后回写一次，把已迁移的旧键去掉，避免每次启动
	都覆盖站点里的新值。任何异常都只记日志，不打断启动。

	`path` 由调用方显式传入（组合层按 app 绑定）；缺省退回本模块名字只为兼容既有夹具。
	"""
	settings_file = path if path is not None else CHECKIN_SETTINGS_FILE
	if not settings_file.exists():
		return
	try:
		data = json.loads(settings_file.read_text(encoding='utf-8'))
		apply_checkin_settings(data, checkin_settings)
		migrate_legacy_site_auto(data, checkin_settings, load_sites, save_sites)
		json_store.atomic_write_json(settings_file, checkin_settings, indent=2)
	except Exception as e:
		print(f'[CHECKIN] 自动签到设置读取失败: {e}')


def save_checkin_settings_data(checkin_settings: dict, *, path=None) -> None:
	"""持久化调用方持有的签到设置字典（`path` 由组合层显式传入）。"""
	settings_file = path if path is not None else CHECKIN_SETTINGS_FILE
	try:
		json_store.atomic_write_json(settings_file, checkin_settings, indent=2)
	except Exception as e:
		print(f'[CHECKIN] 自动签到设置保存失败: {e}')


class SettingsRepository:
	"""按 app 绑定的设置仓储（`saved_config.json` + `checkin_settings.json`）。

	路径在构造时绑定；可以是 `Path` 或返回 `Path` 的可调用对象（组合层现读 provider，
	既有按名 patch 仍生效）。生产**必须**显式传入，不读模块级默认根。
	"""

	def __init__(self, *, config_file, checkin_settings_file):
		self._config_file = config_file
		self._checkin_settings_file = checkin_settings_file

	def _resolve(self, value):
		return value() if callable(value) else value

	@property
	def config_file(self):
		return self._resolve(self._config_file)

	@property
	def checkin_settings_file(self):
		return self._resolve(self._checkin_settings_file)

	def read_config(self) -> dict:
		return read_config(self.config_file)

	def write_config(self, payload) -> dict:
		return write_config(self.config_file, payload)

	def save_renewed_sessions(self, updates: dict) -> None:
		save_renewed_sessions(self.config_file, updates)

	def load_checkin_settings_into(self, checkin_settings: dict, load_sites, save_sites) -> None:
		load_checkin_settings_into(checkin_settings, load_sites, save_sites, path=self.checkin_settings_file)

	def save_checkin_settings_data(self, checkin_settings: dict) -> None:
		save_checkin_settings_data(checkin_settings, path=self.checkin_settings_file)
