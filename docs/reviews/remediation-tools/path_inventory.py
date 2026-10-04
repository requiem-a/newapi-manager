"""R01.3 预期路径清单核对：先声明「每项期望路径 + 持有者」，再检查实测路径。

关键约束（执行手册 §R01.2 #8）
----------------------------

- 类别**来自预声明**，绝不从「实测路径是否落在根内」反推；
- 未知持有者**不得**自动归为 static/other，必须判失败；
- 必填检查严格为 `true`；缺项、`null`、解析失败、含 `false` 的对象都判失败。

覆盖范围（至少）：配置/账号/用量、状态/设置/健康、缓存/站点、动态站点
`accounts_file`/`state_file` 解析结果、静态资源、启动配置。搜索面包括
config、入口、仓储、`storage.paths`、`NewapiSite`、usage/health/checkin/keys/session
的模块属性与实例字段。
"""

from __future__ import annotations

import os
from pathlib import Path

CATEGORY_DATA = 'case-data-root'
CATEGORY_STATIC = 'isolated-source-static'
CATEGORY_STARTUP = 'fictional-startup-config'
CATEGORY_OUTPUT = 'evidence-output'
CATEGORY_CACHE = 'declared-cache'

# 所有者（owner）：谁负责这份文件。
OWNER_CONFIG = 'backend.config'
OWNER_ENTRY = 'balance_server(entry-alias)'
OWNER_REPO = 'backend.repositories'
OWNER_STORAGE_PATHS = 'backend.storage.paths'
OWNER_MODELS_SITE = 'backend.models.NewapiSite'
OWNER_SERVICE = 'backend.services'
OWNER_APP = 'backend.app'

# ── 预声明清单：name -> (category, owner, 说明) ─────────────────────────────
# 这些是**固定数据文件名**，来自 R01.3 的起点清单。
DECLARED_DATA_FILES: dict[str, tuple[str, str]] = {
	'saved_config.json': (CATEGORY_DATA, OWNER_CONFIG),
	'new_accounts_config.json': (CATEGORY_DATA, OWNER_CONFIG),
	'agentrouter_accounts.json': (CATEGORY_DATA, OWNER_CONFIG),
	'daily_usage.json': (CATEGORY_DATA, OWNER_CONFIG),
	'checkin_state.json': (CATEGORY_DATA, OWNER_CONFIG),
	'anyrouter_checkin_state.json': (CATEGORY_DATA, OWNER_CONFIG),
	'checkin_settings.json': (CATEGORY_DATA, OWNER_CONFIG),
	'newapi_health.json': (CATEGORY_DATA, OWNER_CONFIG),
	'keys_cache.json': (CATEGORY_DATA, OWNER_CONFIG),
	'agentrouter_sessions.json': (CATEGORY_DATA, OWNER_CONFIG),
	'newapi_sites.json': (CATEGORY_DATA, OWNER_CONFIG),
	'gorouter_accounts.json': (CATEGORY_DATA, OWNER_MODELS_SITE),
	'gorouter_checkin_state.json': (CATEGORY_DATA, OWNER_MODELS_SITE),
}

# 启动配置：必须是明确的虚构文件，不得回到宿主路径。
DECLARED_STARTUP = {
	'.env': (CATEGORY_STARTUP, OWNER_CONFIG, 'source-copy-fictional'),
	'MIHOMO_CONFIG_FILE': (CATEGORY_STARTUP, OWNER_CONFIG, 'fictional-mihomo'),
}

# 静态资源：属于隔离源码，不是数据。
DECLARED_STATIC = {
	'FRONTEND_DIST': (CATEGORY_STATIC, OWNER_CONFIG, 'frontend/dist'),
	'LEGACY_INDEX': (CATEGORY_STATIC, OWNER_CONFIG, 'templates/index.html'),
}

# 需要扫描模块属性的模块（按 R01.3 的搜索面）。
SCAN_MODULES = (
	'backend.config',
	'backend.storage.paths',
	'backend.storage.json_store',
	'backend.repositories.accounts',
	'backend.repositories.settings',
	'backend.repositories.sites',
	'backend.repositories.ref',
	'backend.repositories.locations',
	'backend.services.accounts',
	'backend.services.auth',
	'backend.services.checkin_state',
	'backend.services.health',
	'backend.services.keys',
	'backend.services.usage',
	'backend.models',
	'backend.app',
	'backend.checkin',
	'backend.monitor',
	'backend.query',
	'backend.static_site',
	'backend.system',
	'backend.upstream',
	'backend.usage_schedule',
	'backend.providers.agentrouter',
	'backend.providers.anyrouter',
	'backend.providers.newapi',
	'backend.infra.http',
	'backend.infra.pool',
	'backend.api.auth',
	'balance_server',
)

# 允许出现在这些模块上的**非数据** Path 属性（显式声明，不做模糊放行）。
# value 是 (期望类别, 所有者, 期望根：'source'|'data')。
DECLARED_NON_DATA_ATTRS = {
	('backend.config', 'FRONTEND_DIST'): (CATEGORY_STATIC, OWNER_CONFIG, 'source'),
	('backend.config', 'LEGACY_INDEX'): (CATEGORY_STATIC, OWNER_CONFIG, 'source'),
	('balance_server', 'FRONTEND_DIST'): (CATEGORY_STATIC, OWNER_ENTRY, 'source'),
	('balance_server', 'LEGACY_INDEX'): (CATEGORY_STATIC, OWNER_ENTRY, 'source'),
	('balance_server', 'MIHOMO_CONFIG_FILE'): (CATEGORY_STARTUP, OWNER_ENTRY, 'data'),
	('backend.query', 'MIHOMO_CONFIG_FILE'): (CATEGORY_STARTUP, OWNER_CONFIG, 'data'),
}

# 根路径属性：它们是「根」，不是数据文件；必须与声明一致。
DECLARED_ROOT_ATTRS: dict[tuple[str, str], tuple[str, str, str]] = {
	('backend.config', 'DATA_DIR'): (CATEGORY_DATA, OWNER_CONFIG, 'data'),
	('backend.config', 'PROJECT_ROOT'): (CATEGORY_STATIC, OWNER_CONFIG, 'source'),
	('balance_server', 'DATA_DIR'): (CATEGORY_DATA, OWNER_ENTRY, 'data'),
	('balance_server', 'PROJECT_ROOT'): (CATEGORY_STATIC, OWNER_ENTRY, 'source'),
}

# 组合层 dataclass 的路径字段：声明其期望归属根。
DECLARED_DATACLASS_FIELDS: dict[tuple[str, str], tuple[str, str, str]] = {
	('backend.app.AppDeps', 'data_dir'): (CATEGORY_DATA, OWNER_APP, 'data'),
	('backend.app.AppDeps', 'frontend_dist'): (CATEGORY_STATIC, OWNER_APP, 'source'),
	('backend.app.AppDeps', 'legacy_index'): (CATEGORY_STATIC, OWNER_APP, 'source'),
}

# 显式声明的路径属性 → 期望数据文件名（别名与实例字段）。
DECLARED_ALIASES: dict[tuple[str, str], str] = {
	('balance_server', 'CONFIG_FILE'): 'saved_config.json',
	('balance_server', 'NEW_ACCOUNTS_FILE'): 'new_accounts_config.json',
	('balance_server', 'USAGE_FILE'): 'daily_usage.json',
	('balance_server', 'AGENTROUTER_ACCOUNTS_FILE'): 'agentrouter_accounts.json',
	('balance_server', 'CHECKIN_STATE_FILE'): 'checkin_state.json',
	('balance_server', 'ANYROUTER_CHECKIN_STATE_FILE'): 'anyrouter_checkin_state.json',
	('balance_server', 'CHECKIN_SETTINGS_FILE'): 'checkin_settings.json',
	('balance_server', 'NEWAPI_SITES_FILE'): 'newapi_sites.json',
	('balance_server', 'NEWAPI_HEALTH_FILE'): 'newapi_health.json',
	('balance_server', 'KEYS_CACHE_FILE'): 'keys_cache.json',
	('balance_server', 'AGENTROUTER_SESSION_FILE'): 'agentrouter_sessions.json',
	('backend.repositories.accounts', 'CONFIG_FILE'): 'saved_config.json',
	('backend.repositories.accounts', 'NEW_ACCOUNTS_FILE'): 'new_accounts_config.json',
	('backend.repositories.accounts', 'AGENTROUTER_ACCOUNTS_FILE'): 'agentrouter_accounts.json',
	('backend.repositories.settings', 'CONFIG_FILE'): 'saved_config.json',
	('backend.repositories.settings', 'CHECKIN_SETTINGS_FILE'): 'checkin_settings.json',
	('backend.repositories.sites', 'NEWAPI_SITES_FILE'): 'newapi_sites.json',
	('backend.repositories.sites', 'SITES_FILE'): 'newapi_sites.json',
	('backend.checkin', 'CHECKIN_STATE_FILE'): 'checkin_state.json',
	('backend.checkin', 'ANYROUTER_CHECKIN_STATE_FILE'): 'anyrouter_checkin_state.json',
	('backend.checkin', 'CHECKIN_SETTINGS_FILE'): 'checkin_settings.json',
	('backend.services.health', 'NEWAPI_HEALTH_FILE'): 'newapi_health.json',
	('backend.services.usage', 'USAGE_FILE'): 'daily_usage.json',
	('backend.services.keys', 'KEYS_CACHE_FILE'): 'keys_cache.json',
}


def _call_site_path(site, method: str, data_dir: Path):
	"""调用站点的路径方法，兼容「显式传 data_dir」与「无参」两种签名。

	R04 会把数据根改为组合层显式注入（`site_accounts_path(site, *, data_dir=...)`）。
	这里两种签名都试，使清单核对在 R04 落地前后都可用；两种都失败才算解析失败。
	"""
	func = getattr(site, method, None)
	if func is None:
		return None, f'{method}-missing'
	try:
		return func(), None
	except TypeError:
		pass
	except Exception as exc:  # noqa: BLE001 - 记录为解析失败
		return None, f'{type(exc).__name__}: {exc}'
	try:
		return func(data_dir=data_dir), None
	except TypeError:
		pass
	except Exception as exc:  # noqa: BLE001
		return None, f'{type(exc).__name__}: {exc}'
	# 退回存储层直调（两种签名都试）
	try:
		from backend.storage import paths as storage_paths

		target = getattr(storage_paths, f'site_{method}')
	except (ImportError, AttributeError):
		return None, f'{method}-unresolvable'
	for kwargs in ({'data_dir': data_dir}, {}):
		try:
			return target(site, **kwargs), None
		except TypeError:
			continue
		except Exception as exc:  # noqa: BLE001
			return None, f'{type(exc).__name__}: {exc}'
	return None, f'{method}-signature-unsupported'


def _realpath(text: object) -> str:
	value = os.path.expanduser(str(text))
	if not os.path.isabs(value):
		value = os.path.join(os.getcwd(), value)
	path = os.path.realpath(value)
	if path.startswith('\\\\?\\'):
		path = path[4:]
	return os.path.normcase(os.path.normpath(path))


def _inside(child: str, root: str) -> bool:
	if not child or not root:
		return False
	if child == root:
		return True
	try:
		return os.path.commonpath([child, root]) == root
	except ValueError:
		return False


class InventoryError(AssertionError):
	pass


def collect_observed(data_dir: Path, source_dir: Path) -> list[dict]:
	"""导入产品并收集所有观察到的 Path 持有者（不写盘、不发请求）。"""
	import importlib

	observed: list[dict] = []
	for module_name in SCAN_MODULES:
		module = importlib.import_module(module_name)
		for attr in sorted(dir(module)):
			if attr.startswith('__'):
				continue
			try:
				value = getattr(module, attr)
			except BaseException:  # 模块 __getattr__ 可能抛错
				observed.append({'module': module_name, 'attr': attr, 'value': None, 'error': 'getattr-failed'})
				continue
			if isinstance(value, Path):
				observed.append({'module': module_name, 'attr': attr, 'value': str(value)})

	# 动态站点：accounts_file / state_file 的实际解析结果（含自定义名与默认名）
	from backend import config as cfg
	from backend.models import NewapiSite

	site_specs = []
	for seed in cfg.NEWAPI_SEED_SITES:
		site_specs.append(NewapiSite(**seed))
	site_specs.append(NewapiSite(id='default-names', label='D', domain='https://d.test'))
	site_specs.append(
		NewapiSite(id='custom', label='C', domain='https://c.test', accounts_file='custom_accounts.json', state_file='custom_state.json')
	)
	for site in site_specs:
		for method in ('accounts_path', 'state_path'):
			label = f'{site.id}.{method}()'
			value, error = _call_site_path(site, method, data_dir)
			if error is not None:
				observed.append({'module': 'backend.models.NewapiSite', 'attr': label, 'value': None, 'error': error})
			else:
				observed.append({'module': 'backend.models.NewapiSite', 'attr': label, 'value': str(value)})

	# 实例/组合层字段：AppDeps 的路径字段（dataclass 注解，不是类属性值）。
	# 单列一类，避免把「字段声明」当成实测路径解析。
	try:
		import dataclasses

		from backend.app import AppDeps

		for field_info in dataclasses.fields(AppDeps):
			if field_info.name.endswith(('_dir', '_dist', '_index', '_path', '_file')):
				observed.append(
					{
						'module': 'backend.app.AppDeps',
						'attr': field_info.name,
						'value': None,
						'kind': 'dataclass-field',
						'annotation': str(field_info.type),
					}
				)
	except BaseException as exc:  # pragma: no cover - 防御性
		observed.append({'module': 'backend.app.AppDeps', 'attr': '<import>', 'value': None, 'error': f'import-failed: {exc}'})

	return observed


def classify(resolved: str, data_root: str, source_root: str, output_root: str, cache_root: str) -> tuple[str, str]:
	"""返回 (category, owner_note)。未命中声明即 unknown。"""
	if _inside(resolved, data_root):
		return CATEGORY_DATA, 'data-root'
	if _inside(resolved, output_root):
		return CATEGORY_OUTPUT, 'output-root'
	if _inside(resolved, cache_root):
		return CATEGORY_CACHE, 'cache-root'
	if _inside(resolved, source_root):
		return 'source-copy-unclassified', 'source-copy'
	return 'unknown', 'outside-declared-roots'


def check(data_dir: Path, source_dir: Path, output_dir: Path) -> dict:
	"""执行清单核对。返回结构化结果；任何必填项不为 true 都判失败。"""
	data_root = _realpath(data_dir)
	source_root = _realpath(source_dir)
	output_root = _realpath(output_dir)
	cache_root = _realpath(data_dir / 'pycache')
	roots = {
		'data': data_root,
		'source': source_root,
		'output': output_root,
		'cache': cache_root,
	}

	observed = collect_observed(data_dir, source_dir)
	entries: list[dict] = []
	problems: list[str] = []

	for item in observed:
		module, attr, raw = item['module'], item['attr'], item.get('value')
		if item.get('kind') == 'dataclass-field':
			# 字段声明：只核对「该字段已预声明」；未声明即失败（不自动归类）。
			key = (module, attr)
			entry = {
				'module': module,
				'attr': attr,
				'kind': 'dataclass-field',
				'annotation': item.get('annotation'),
			}
			if key in DECLARED_DATACLASS_FIELDS:
				category, owner, expected_root = DECLARED_DATACLASS_FIELDS[key]
				entries.append({**entry, 'category': category, 'owner': owner, 'declared_root': expected_root})
			else:
				entries.append({**entry, 'category': 'unknown', 'owner': 'unknown'})
				problems.append(f'{module}.{attr}: 未预声明的路径字段，不得自动归为 static/other')
			continue
		if raw is None:
			entries.append(
				{
					'module': module,
					'attr': attr,
					'category': 'unresolved',
					'owner': 'unknown',
					'problem': item.get('error', 'null-value'),
				}
			)
			problems.append(f'{module}.{attr}: 值缺失/null（{item.get("error", "null")}）')
			continue

		resolved = _realpath(raw)
		observed_category, note = classify(resolved, data_root, source_root, output_root, cache_root)
		name = os.path.basename(resolved)
		key = (module, attr)
		entry = {
			'module': module,
			'attr': attr,
			'path': str(raw),
			'resolved': resolved,
			'observed_category': observed_category,
			'observed_note': note,
		}
		problem = None

		if key in DECLARED_NON_DATA_ATTRS:
			expected_category, owner, expected_root = DECLARED_NON_DATA_ATTRS[key]
			entry['category'] = expected_category
			entry['owner'] = owner
			entry['declared_root'] = expected_root
			if not _inside(resolved, roots[expected_root]):
				problem = f'{attr} 不在声明的 {expected_root} 根内（实际 {resolved}）'
		elif key in DECLARED_ROOT_ATTRS:
			expected_category, owner, expected_root = DECLARED_ROOT_ATTRS[key]
			entry['category'] = expected_category
			entry['owner'] = owner
			entry['declared_root'] = expected_root
			if resolved != roots[expected_root]:
				problem = f'{attr} 不等于声明的 {expected_root} 根（实际 {resolved}）'
		elif key in DECLARED_DATACLASS_FIELDS:
			expected_category, owner, expected_root = DECLARED_DATACLASS_FIELDS[key]
			entry['category'] = expected_category
			entry['owner'] = owner
			entry['declared_root'] = expected_root
			# 这里只声明字段存在与期望根；实际值由该字段的持有者用例断言。
		elif key in DECLARED_DATACLASS_FIELDS:
			expected_category, owner, expected_root = DECLARED_DATACLASS_FIELDS[key]
			entry['category'] = expected_category
			entry['owner'] = owner
			entry['declared_root'] = expected_root
			# 这里只声明字段存在与期望根；实际值由该字段的持有者用例断言。
		elif key in DECLARED_ALIASES:
			expected_name = DECLARED_ALIASES[key]
			expected_category, owner = DECLARED_DATA_FILES[expected_name]
			entry['category'] = expected_category
			entry['owner'] = owner
			entry['declared_file'] = expected_name
			if name != expected_name:
				problem = f'{attr} 指向 {name}，声明的是 {expected_name}'
			elif not _inside(resolved, data_root):
				problem = f'{attr} 不在本例数据根内（实际 {resolved}）'
		elif name in DECLARED_DATA_FILES:
			expected_category, owner = DECLARED_DATA_FILES[name]
			entry['category'] = expected_category
			entry['owner'] = owner
			entry['declared_file'] = name
			if not _inside(resolved, data_root):
				problem = f'{name} 不在本例数据根内（实际 {resolved}）'
		elif module == OWNER_MODELS_SITE and attr.endswith(('.accounts_path()', '.state_path()')):
			# 动态站点文件：保留自定义名，但必须落在数据根
			entry['category'] = CATEGORY_DATA
			entry['owner'] = OWNER_MODELS_SITE
			entry['declared_file'] = name
			if not _inside(resolved, data_root):
				problem = f'动态站点文件 {name} 不在本例数据根内（实际 {resolved}）'
		else:
			# 未登记持有者：绝不自动归类为 static/other
			entry['category'] = 'unknown'
			entry['owner'] = 'unknown'
			problem = f'未知持有者（观测类别={observed_category}, note={note}），不得自动归为 static/other'
			entries.append({**entry, 'problem': problem})
			problems.append(f'{module}.{attr} -> {resolved}: {problem}')
			continue

		if problem:
			problems.append(f'{module}.{attr} -> {resolved}: {problem}')
		entries.append({**entry, 'problem': problem})

	# 必填项：起点清单里的每个数据文件都必须被观察到且归属正确
	observed_names = {e.get('declared_file') or os.path.basename(e.get('resolved', '')) for e in entries if e.get('owner') != 'unknown'}
	required_observed = {name: name in observed_names for name in DECLARED_DATA_FILES}
	missing_required = sorted(name for name, ok in required_observed.items() if not ok)

	# 必填项：启动配置与静态资源
	startup_checks = {
		'static_assets_in_source': all(
			any(
				e['module'] == module and e['attr'] == attr and _inside(e['resolved'], source_root)
				for e in entries
			)
			for module, attr in (('backend.config', 'FRONTEND_DIST'), ('backend.config', 'LEGACY_INDEX'))
		),
		'mihomo_config_is_fictional': any(
			e['module'] == 'backend.query' and e['attr'] == 'MIHOMO_CONFIG_FILE' and _inside(e['resolved'], data_root) for e in entries
		),
		'entry_aliases_are_data_root': all(
			e['module'] == 'balance_server'
			and e.get('category') == CATEGORY_DATA
			and _inside(e['resolved'], data_root)
			for e in entries
			if e['module'] == 'balance_server' and e['attr'] in {attr for module, attr in DECLARED_ALIASES if module == 'balance_server'}
		),
	}
	for check_name, ok in startup_checks.items():
		if ok is not True:
			problems.append(f'required-check {check_name} != true')

	checks = {
		'no_unknown_owners': not any('未知持有者' in p for p in problems),
		'no_null_values': not any('缺失/null' in p for p in problems),
		'all_required_data_files_observed': missing_required == [],
		'no_location_mismatches': not any('不在' in p and '根内' in p for p in problems),
		'all_required_checks_true': all(ok is True for ok in startup_checks.values()),
		'no_problems': problems == [],
	}
	for check_name, ok in checks.items():
		if ok is not True:
			problems.append(f'check {check_name} != true')

	return {
		'data_root': str(data_dir),
		'source_root': str(source_dir),
		'output_root': str(output_dir),
		'observed_count': len(observed),
		'entries': entries,
		'declared_data_files': sorted(DECLARED_DATA_FILES),
		'required_observed': required_observed,
		'missing_required': missing_required,
		'startup_checks': startup_checks,
		'checks': checks,
		'problems': problems,
		'ok': problems == [],
	}


def assert_inventory(data_dir: Path, source_dir: Path, output_dir: Path) -> dict:
	result = check(data_dir, source_dir, output_dir)
	if not result['ok']:
		raise InventoryError('预期路径清单核对失败：\n' + '\n'.join(f'  - {p}' for p in result['problems']))
	return result
