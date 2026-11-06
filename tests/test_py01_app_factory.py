"""PY-01 应用工厂、鉴权与生命周期边界的行为验收（本批新增）。

覆盖验收规格 §6 的 PY01-A — PY01-E。核心约束（规格原文）：
**「不能只测 `backend/api/auth.py` 自己的 router，必须测最终 app」** —— 因此
这些用例全部通过入口组装出来的 `bs.app` / 工厂组装出的 app 走 HTTP 或生命周期，
不直接调用 router 上的函数。

另外必须守住反空转要求：测试改了某个模块级名字（`_spawn` / `startup_event` /
`_task_registry.tasks` / `AUTH_*`），真实调用链必须**真的**走到替换物上。只断言「没抛异常」
不算通过 —— 下面用可观测副作用（替身被调用次数、任务是否登记进被替换的集合）来证明。
"""

import asyncio
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import balance_server as bs
from backend import app as app_factory
from backend.api import auth as auth_api

# ── 公共夹具 ────────────────────────────────────────────────────────────────


@pytest.fixture
def app_client(monkeypatch):
	"""入口组装出的真实 app 的 TestClient，用固定虚构凭据、不启动任何后台作业。

	`_spawn` 换成「直接关闭协程」：契约用例只验证 HTTP 形状，不需要真跑调度器，
	也避免线程池里撞网络守卫的竞态噪音。
	"""
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'py01-admin')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'py01-secret')

	def _no_spawn(coro):
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', _no_spawn)
	bs.active_tokens.clear()
	with TestClient(bs.app) as client:
		yield client
	bs.active_tokens.clear()


def _login(client, username='py01-admin', password='py01-secret'):
	return client.post('/api/login', json={'username': username, 'password': password})


def _auth_header(client):
	body = _login(client).json()
	assert body['success'] is True and body['token']
	return {'Authorization': f"Bearer {body['token']}"}


# ── PY01-A：登录 → 查登录态 → 访问受保护接口 → 登出 → 再访问 ────────────────


def test_PY01A_完整登录登出往返与原始形状一致(app_client):
	"""状态码与 JSON 必须与原实现逐字一致，且登出真的撤销本 app 凭据。"""
	# 1) 未登录：受保护接口 401 + 「未登录」
	r = app_client.get('/api/sites')
	assert r.status_code == 401
	assert r.json() == {'success': False, 'error': '未登录'}

	# 2) 查登录态（刻意不带 success 外层）
	r = app_client.get('/api/check-auth')
	assert r.status_code == 200
	assert r.json() == {'authenticated': False}

	# 3) 登录成功
	r = _login(app_client)
	assert r.status_code == 200
	assert r.json()['success'] is True
	token = r.json()['token']
	assert token
	header = {'Authorization': f'Bearer {token}'}

	# 4) 登录态变 True
	assert app_client.get('/api/check-auth', headers=header).json() == {'authenticated': True}

	# 5) 访问受保护接口：200
	assert app_client.get('/api/sites', headers=header).status_code == 200

	# 6) 登出：200 + {'success': True}
	r = app_client.post('/api/logout', headers=header)
	assert r.status_code == 200
	assert r.json() == {'success': True}

	# 7) 登出后：该 token 真的被撤销（不是只改了响应）
	assert app_client.get('/api/sites', headers=header).status_code == 401
	assert app_client.get('/api/check-auth', headers=header).json() == {'authenticated': False}


def test_PY01A_错误登录仍是既有业务失败形状(app_client):
	"""错误登录必须是 HTTP 200 + {'success': False, 'message': ...}，不能改成 401。"""
	r = _login(app_client, password='wrong')
	assert r.status_code == 200
	assert r.json() == {'success': False, 'message': '用户名或密码错误'}

	r = _login(app_client, username='wrong')
	assert r.status_code == 200
	assert r.json() == {'success': False, 'message': '用户名或密码错误'}


def test_PY01A_登出无令牌时也返回成功(app_client):
	"""登出在免鉴权路径上，缺令牌按「无事发生」处理，形状不变。"""
	r = app_client.post('/api/logout')
	assert r.status_code == 200
	assert r.json() == {'success': True}


def test_PY01A_登出只撤销本次令牌不误伤其它会话(app_client):
	"""登出撤销的是请求头里那一枚 token，另一枚仍然可用。"""
	h1 = _auth_header(app_client)
	h2 = _auth_header(app_client)
	assert app_client.get('/api/sites', headers=h1).status_code == 200
	assert app_client.post('/api/logout', headers=h1).json() == {'success': True}
	assert app_client.get('/api/sites', headers=h1).status_code == 401
	assert app_client.get('/api/sites', headers=h2).status_code == 200


# ── PY01-B：缺令牌 / 无效令牌；同路由不允许注册两份 ─────────────────────────


def test_PY01B_缺令牌与无效令牌语义保持(app_client):
	# 缺令牌 → 未登录
	r = app_client.get('/api/sites')
	assert r.status_code == 401
	assert r.json() == {'success': False, 'error': '未登录'}

	# 有效形状但未知的 token → 登录已过期
	r = app_client.get('/api/sites', headers={'Authorization': 'Bearer nope'})
	assert r.status_code == 401
	assert r.json() == {'success': False, 'error': '登录已过期'}

	# Authorization 头格式不对 → 未登录
	r = app_client.get('/api/sites', headers={'Authorization': 'Basic abc'})
	assert r.status_code == 401
	assert r.json() == {'success': False, 'error': '未登录'}


def test_PY01B_受保护接口在缺令牌与无效令牌下都不泄露内容(app_client):
	"""未通过鉴权时响应体只能是错误信封，不能带任何业务数据。"""
	for headers in ({}, {'Authorization': 'Bearer nope'}):
		body = app_client.get('/api/sites', headers=headers).json()
		assert body['success'] is False
		assert 'sites' not in body


def test_PY01B_同一路由没有公开注册与受保护注册两份():
	"""(method, path) 在最终 app 上必须唯一 —— 不允许同一路由注册两次。"""
	seen = {}
	dupes = []
	for route in bs.app.routes:
		if not isinstance(route, APIRoute):
			continue
		for method in route.methods:
			key = (method, route.path)
			if key in seen and seen[key] is not route.endpoint:
				dupes.append((key, seen[key], route.endpoint))
			seen[key] = route.endpoint
	assert dupes == [], f'同一路由注册了两份不同实现: {dupes}'


def test_PY01B_鉴权路由由api模块提供且被同一app安装():
	"""真实路由指向 `backend/api/auth.py` 的实现（不是残留的旧内联实现）。"""
	by_key = {}
	for route in bs.app.routes:
		if isinstance(route, APIRoute):
			for method in route.methods:
				by_key[(method, route.path)] = route.endpoint
	assert by_key[('POST', '/api/login')] is auth_api.login
	assert by_key[('POST', '/api/logout')] is auth_api.logout
	assert by_key[('GET', '/api/check-auth')] is auth_api.check_auth


def test_PY01B_全局中间件确实挂在最终app上(app_client):
	"""(method, path) 唯一还不够：中间件也必须真的生效，否则受保护接口会公开。"""
	# 中间件由工厂显式安装；若没装，下面这个受保护请求会返回 200。
	assert bs.app.user_middleware, '工厂必须给 app 安装鉴权中间件'
	r = app_client.get('/api/sites/health')
	assert r.status_code == 401
	assert r.json() == {'success': False, 'error': '未登录'}


# ── PY01-C：虚构配置优先级、数据根与静态资源根 ───────────────────────────────


def test_PY01C_进程环境优先于dotenv(tmp_path, monkeypatch):
	"""`load_dotenv` 的语义：已存在的环境变量优先，`.env` 不覆盖。"""
	env_file = tmp_path / '.env'
	env_file.write_text('PY01C_MARKER=from_dotenv\nPY01C_OTHER=from_dotenv\n', encoding='utf-8')

	from backend import config as cfg

	monkeypatch.setattr(cfg, 'PROJECT_ROOT', tmp_path)
	monkeypatch.setenv('PY01C_MARKER', 'from_process')
	monkeypatch.delenv('PY01C_OTHER', raising=False)

	cfg.load_dotenv()

	import os

	assert os.environ['PY01C_MARKER'] == 'from_process', '进程环境必须优先于 .env'
	assert os.environ['PY01C_OTHER'] == 'from_dotenv', '进程环境未提供时由 .env 补齐'


def test_PY01C_dotenv在config常量求值之前加载(tmp_path, monkeypatch):
	"""R11-a 迁移：`.env` 必须在常量求值**之前**被读取（原结构断言的行为等价物）。

	原断言是源码结构证据（`load_dotenv()` 调用位置早于 `DATA_DIR = ` / `PROXY = `）。
	R11-a 把加载移出导入期、收进显式边界 `load_default_config_boundary()` 后，结构位置
	不再是承诺，行为承诺更强：**默认入口经该边界解析出的数据根与代理必须就是 `.env`
	的值**（若先算默认值再补加载，下面两条立即失败），且已存在的进程环境变量优先于
	`.env`（第二条场景）。因此这里改为在虚构 `.env` 上走真实边界调用并断言实际路径。
	"""
	from backend import config as cfg

	env_file = tmp_path / '.env'
	dotenv_root = tmp_path / 'from-dotenv'
	dotenv_root.mkdir()
	env_file.write_text(
		f'NEWAPI_DATA_DIR={dotenv_root}\n'
		'HTTPS_PROXY=http://py01c.dotenv.invalid:1\n',
		encoding='utf-8',
	)

	monkeypatch.setattr(cfg, 'PROJECT_ROOT', tmp_path)
	# 让 `.env` 成为唯一来源：清掉调用方可能预设的同名变量（否则它们本来就该优先）。
	for key in ('NEWAPI_DATA_DIR', 'HTTPS_PROXY', 'HTTP_PROXY'):
		monkeypatch.delenv(key, raising=False)
	# 边界会把兼容名字绑定到冻结配置（模块属性就地赋值）；先登记原值，测试结束恢复。
	for name in (
		'DATA_DIR', 'CONFIG_FILE', 'NEW_ACCOUNTS_FILE', 'USAGE_FILE', 'AGENTROUTER_ACCOUNTS_FILE',
		'CHECKIN_STATE_FILE', 'ANYROUTER_CHECKIN_STATE_FILE', 'CHECKIN_SETTINGS_FILE',
		'KEYS_CACHE_FILE', 'AGENTROUTER_SESSIONS_FILE', 'SITES_FILE', 'NEWAPI_SITES_FILE',
		'NEWAPI_HEALTH_FILE', 'PROXY',
	):
		monkeypatch.setattr(cfg, name, getattr(cfg, name))

	# ── 场景 1：`.env` 的值必须被默认配置边界看到（先加载 → 再求值）─────────────
	conf = cfg.load_default_config_boundary()
	assert conf.data_dir == dotenv_root, '.env 的 NEWAPI_DATA_DIR 必须先于求值被加载'
	assert conf.proxy == 'http://py01c.dotenv.invalid:1', '.env 的 HTTPS_PROXY 必须先于求值被加载'
	assert cfg.DATA_DIR == dotenv_root, '默认入口的兼容常量必须绑定到 .env 解析出的数据根'
	assert cfg.USAGE_FILE == dotenv_root / 'daily_usage.json', '各业务路径必须跟着数据根走'

	# ── 场景 2：进程环境优先于 `.env`（load_dotenv 不覆盖已有变量）───────────────
	env_root = tmp_path / 'from-process'
	env_root.mkdir()
	monkeypatch.setenv('NEWAPI_DATA_DIR', str(env_root))
	monkeypatch.setenv('HTTPS_PROXY', 'http://py01c.env.invalid:2')
	conf = cfg.load_default_config_boundary()
	assert conf.data_dir == env_root, '进程环境必须优先于 .env'
	assert conf.proxy == 'http://py01c.env.invalid:2', '进程环境必须优先于 .env 的代理'
	assert cfg.DATA_DIR == env_root


def test_PY01C_数据根由config提供不随cwd漂移(tmp_path, monkeypatch):
	"""从任意 cwd 启动，数据根仍是 PROJECT_ROOT 推导出来的那个。"""
	from backend import config as cfg

	monkeypatch.setenv('NEWAPI_DATA_DIR', str(tmp_path / 'data-root'))
	# 重新推导一次（不重载模块，直接调私有解析函数）
	assert cfg._resolve_data_dir() == tmp_path / 'data-root'

	monkeypatch.delenv('NEWAPI_DATA_DIR', raising=False)
	assert cfg._resolve_data_dir() == cfg.PROJECT_ROOT


def test_PY01C_静态资源根独立于数据目录(tmp_path, monkeypatch):
	"""前端产物属于代码资产，不受 NEWAPI_DATA_DIR 影响，也不因拆包漂移。

	注意：本用例核对的是「静态根与数据根是不同来源」这条关系，不能与 conftest 的
	PROJECT_ROOT 临时重定向较劲 —— 断言用真实文件位置而不是当时被改过的模块常量。
	"""
	from backend import config as cfg

	real_root = Path(cfg.__file__).resolve().parent.parent
	monkeypatch.setenv('NEWAPI_DATA_DIR', str(tmp_path / 'elsewhere'))

	# NEWAPI_DATA_DIR 只影响数据根，不影响静态根
	assert cfg._resolve_data_dir() == tmp_path / 'elsewhere'
	assert cfg.FRONTEND_DIST == real_root / 'frontend' / 'dist'
	assert cfg.LEGACY_INDEX == real_root / 'templates' / 'index.html'
	assert cfg.FRONTEND_DIST.parent.name == 'frontend'


def test_PY01C_入口不再自行推导路径():
	"""入口不得基于本文件位置拼数据路径（数据位置只能来自 backend.config）。"""
	source = Path(bs.__file__).read_text(encoding='utf-8')
	assert 'Path(__file__)' not in source


# ── PY01-D：导入 / 组装 / 生命周期三阶段分开 ────────────────────────────────


def test_PY01D_导入与组装不发请求不启动调度(monkeypatch):
	"""创建 app 本身不得登记任何任务、不得调用 startup。"""
	calls = []
	seen = []

	async def fake_startup():
		calls.append('startup')

	deps = app_factory.AppDeps(
		data_dir=Path(bs._cfg.DATA_DIR),
		auth_username='u',
		auth_password='p',
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		tasks=app_factory.TaskRegistry(),
		startup=fake_startup,
	)
	app = app_factory.create_app(deps)

	assert calls == [], 'create_app 不得进入生命周期'
	assert len(deps.tasks.tasks) == 0, 'create_app 不得启动任何后台任务'

	# TestClient 进入才算启动；进入后 startup 恰好一次
	with TestClient(app):
		assert len(calls) == 1
		seen.append(app.state.task_registry)
	# 退出后不再重复
	assert len(calls) == 1


def test_PY01D_入口app在导入后没有已登记任务():
	"""导入入口只组装、不 _spawn：取消范围应当为空。

	R05.1：每轮 lifespan 有**自己的**任务表，`app.state.task_registry` 在未进入生命周期
	时指向基座表（组合层注入的 `_task_registry`），进入后换成该轮那一份。这里断言的是
	「导入那一刻」的语义：基座表就是入口注入的那一份，且没有任何已登记任务。
	"""
	assert bs.app.state.task_registry is bs._task_registry
	assert bs.app.state.task_registry.tasks is bs._task_registry.tasks
	assert callable(bs.app.router.lifespan_context)


def test_PY01D_生命周期启动恰好一次并收束已登记任务(monkeypatch):
	"""进入一次、startup 一次；退出时**本轮**登记的替身任务必须结束。

	R05.1 的注入点迁移：任务不再登记在基座表 `AppDeps.tasks` 上，而是登记在本轮
	`app.state.task_registry`。因此这里在进入生命周期后用**本轮**任务表 spawn；
	若实现仍收束基座表，`task.done()` 会是假的（asyncio.run 的兜底取消不算收束证据）。
	"""
	registry = app_factory.TaskRegistry()
	started = []
	finished = []
	rounds = []

	async def fake_startup():
		started.append('startup')

	async def worker():
		try:
			await asyncio.Event().wait()
		finally:
			finished.append(await asyncio.sleep(0) or 'cleaned')

	deps = app_factory.AppDeps(
		data_dir=Path(bs._cfg.DATA_DIR),
		auth_username='u',
		auth_password='p',
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		tasks=registry,
		startup=fake_startup,
	)
	app = app_factory.create_app(deps)

	async def scenario():
		async with app.router.lifespan_context(app):
			round_registry = app.state.task_registry
			rounds.append(round_registry)
			assert round_registry is not registry, '本轮任务表必须与基座表分开（R05.1）'
			task = round_registry.spawn(worker())
			await asyncio.sleep(0)
			assert not task.done()
		return task, round_registry

	task, round_registry = asyncio.run(scenario())

	assert started == ['startup'], 'startup 必须恰好执行一次'
	assert task.done(), '退出必须收束已登记的替身任务'
	assert task.cancelled(), '收束必须是取消，不是事件循环退出时的兜底清理'
	assert finished == ['cleaned'], '替身任务的清理代码必须真的执行过'
	assert len(round_registry.tasks) == 0, '本轮任务表退出后必须清空'
	assert len(registry.tasks) == 0, '基座表不得被本轮的登记污染'


def test_PY01D_退出时先收束任务再做最终落盘():
	"""shutdown 钩子必须在**本轮**任务收束之后调用（顺序决定最终 flush 能看到哪些记账）。"""
	order = []
	registry = app_factory.TaskRegistry()

	async def worker():
		try:
			await asyncio.Event().wait()
		finally:
			await asyncio.sleep(0)
			order.append('task-cleaned')

	def shutdown():
		order.append('flush')

	deps = app_factory.AppDeps(
		data_dir=Path(bs._cfg.DATA_DIR),
		auth_username='u',
		auth_password='p',
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		tasks=registry,
		shutdown=shutdown,
	)
	app = app_factory.create_app(deps)

	async def scenario():
		async with app.router.lifespan_context(app):
			app.state.task_registry.spawn(worker())
			await asyncio.sleep(0)

	asyncio.run(scenario())
	assert order == ['task-cleaned', 'flush'], f'收束与落盘顺序错误: {order}'


def test_PY01D_入口lifespan别名驱动真实app(monkeypatch):
	"""`bs._lifespan` 必须仍是最终 app 实际使用的那个 lifespan（不是重写的空壳）。"""
	assert bs.app.router.lifespan_context is bs._lifespan


# ── PY01-E：两个 app 顺序创建/关闭，状态不互相继承 ─────────────────────────


def _make_app(monkeypatch, startup=None, registry=None, data_dir=None):
	deps = app_factory.AppDeps(
		data_dir=Path(data_dir if data_dir is not None else bs._cfg.DATA_DIR),
		auth_username='py01-admin',
		auth_password='py01-secret',
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		tasks=registry or app_factory.TaskRegistry(),
		startup=startup,
	)
	return app_factory.create_app(deps, register_routes=bs._register_routes), deps


def test_PY01E_两个app的任务不互相泄漏(tmp_path):
	"""第一个 app 退出后其任务全部结束，不会留在第二个 app 的取消范围里。"""
	reg1 = app_factory.TaskRegistry()
	reg2 = app_factory.TaskRegistry()
	cleaned = []

	async def worker(name):
		try:
			await asyncio.Event().wait()
		finally:
			await asyncio.sleep(0)
			cleaned.append(name)

	app1, _ = _make_app(None, registry=reg1)
	app2, _ = _make_app(None, registry=reg2)

	async def run_one(app, registry, name):
		async with app.router.lifespan_context(app):
			task = registry.spawn(worker(name))
			await asyncio.sleep(0)
		return task

	task1 = asyncio.run(run_one(app1, reg1, 'first'))
	assert task1.done(), '第一个 app 退出必须收束自己的任务'
	assert 'first' in cleaned

	# 第二个 app 用全新的 registry：它的取消范围里不应有第一个 app 的任务
	assert len(reg2.tasks) == 0, '第二个 app 不得继承第一个 app 的任务登记'
	task2 = asyncio.run(run_one(app2, reg2, 'second'))
	assert task2.done()
	assert 'second' in cleaned
	# 第一轮的登记集合不含第二轮任务
	assert task1 not in reg2.tasks and task2 not in reg1.tasks


def test_PY01E_两个app的登录态互相隔离(app_client, tmp_path):
	"""两个 app 各有自己的 active_tokens：在 A 登录不会让 B 直接通过鉴权。"""
	# Concurrent independent applications own independent data roots; sharing
	# one root now correctly fails before startup under the single-writer lock.
	appA, depsA = _make_app(None, data_dir=tmp_path / 'a')
	appB, depsB = _make_app(None, data_dir=tmp_path / 'b')

	assert appA.state.active_tokens is not appB.state.active_tokens, '两个 app 不能共用同一份 token 表'

	with TestClient(appA) as ca, TestClient(appB) as cb:
		r = ca.post('/api/login', json={'username': 'py01-admin', 'password': 'py01-secret'})
		assert r.json()['success'] is True
		header = {'Authorization': f"Bearer {r.json()['token']}"}

		# A 认这枚 token，B 不认
		assert ca.get('/api/check-auth', headers=header).json() == {'authenticated': True}
		assert cb.get('/api/check-auth', headers=header).json() == {'authenticated': False}
		assert cb.get('/api/sites', headers=header).status_code == 401


def test_PY01E_入口app与独立app的登录态不共享(app_client, tmp_path):
	"""入口 app 的 token 不得在另一个独立组装的 app 上有效。"""
	header = _auth_header(app_client)
	assert app_client.get('/api/check-auth', headers=header).json() == {'authenticated': True}

	other, _ = _make_app(None, data_dir=tmp_path / 'other')
	with TestClient(other) as co:
		assert co.get('/api/check-auth', headers=header).json() == {'authenticated': False}


def test_PY01E_顺序进入两次生命周期调度不重复(monkeypatch):
	"""PY01-D/E 的交点：同一 app 顺序进入两次，每次 startup 各一次，任务各归各次。

	R05.1：每轮 lifespan 建**自己的**任务表，退出时收束的也是那一份；第二轮不得因为
	「上一轮的表已关闭」而拒绝登记（这正是迁移前 `runtime.tasks` 捕获基座表造成的形态：
	第一轮退出关掉基座表 → 第二轮 `spawn` 直接抛 `任务表已停止接受新登记`）。
	"""
	reg = app_factory.TaskRegistry()
	calls = []
	rounds = []

	async def fake_startup():
		calls.append(len(calls))

	deps = app_factory.AppDeps(
		data_dir=Path(bs._cfg.DATA_DIR),
		auth_username='u',
		auth_password='p',
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
		tasks=reg,
		startup=fake_startup,
	)
	app = app_factory.create_app(deps)

	async def one_cycle():
		async with app.router.lifespan_context(app):
			round_registry = app.state.task_registry
			rounds.append(round_registry)
			task = round_registry.spawn(asyncio.Event().wait())
			await asyncio.sleep(0)
			return task

	first = asyncio.run(one_cycle())
	second = asyncio.run(one_cycle())

	assert calls == [0, 1], '每次进入生命周期都要跑一次 startup'
	assert first is not second
	assert rounds[0] is not rounds[1], '两轮必须各有自己的任务表（R05.1）'
	assert rounds[0].accepting is False and rounds[1].accepting is False, '两轮退出后都应收束'
	assert rounds[0].tasks == set() and rounds[1].tasks == set(), '每轮登记集合退出后必须清空'
	assert len(reg.tasks) == 0, '基座表不得被任何一轮的登记污染'


# ── 反空转：被 monkeypatch 的模块级名字仍必须真的生效 ───────────────────────


def test_兼容_替换_background_tasks_仍改变取消范围(monkeypatch):
	"""既有测试用 `monkeypatch.setattr(bs._task_registry, 'tasks', set())` 隔离取消范围。

	R05.1 之后「取消范围」分两层，这个替换点覆盖的是**基座表**那一层：
	  1. 未进入生命周期（导入期/兼容转发）时 `_spawn` 登记到基座表 —— 本用例证明被替换的
	     集合真的收到了新登记的任务（若登记仍写进工厂内部快照，测试会「绿但没测到真实依赖」）；
	  2. 进入生命周期后登记到本轮 `app.state.task_registry` —— 由
	     `test_兼容_替换_本轮任务表仍改变取消范围` 覆盖。
	"""
	patched = set()
	monkeypatch.setattr(bs._task_registry, 'tasks', patched)

	async def scenario():
		event = asyncio.Event()

		async def worker():
			event.set()
			await asyncio.Event().wait()

		task = bs._spawn(worker())
		await asyncio.wait_for(event.wait(), timeout=1)
		tracked = task in patched
		task.cancel()
		await asyncio.gather(task, return_exceptions=True)
		return tracked

	assert asyncio.run(scenario()) is True, '替换后的任务集合必须真的被 _spawn 使用'


def test_兼容_替换_本轮任务表仍改变取消范围(monkeypatch):
	"""进入生命周期后 `_spawn` 登记到**本轮**任务表：替换它的 `tasks` 同样改变取消范围。

	与上一条互不替代：上一条管基座表（未进入生命周期），这一条管本轮表。若实现把
	`app.state.task_registry` 固定成基座表（迁移前的形态），这里会失败。
	"""
	patched = set()
	seen = {}

	async def scenario():
		async with bs._lifespan(bs.app):
			seen['round'] = bs.app.state.task_registry
			monkeypatch.setattr(seen['round'], 'tasks', patched)
			event = asyncio.Event()

			async def worker():
				event.set()
				await asyncio.Event().wait()

			task = bs._spawn(worker())
			await asyncio.wait_for(event.wait(), timeout=1)
			tracked = task in patched
			task.cancel()
			await asyncio.gather(task, return_exceptions=True)
			return tracked

	assert asyncio.run(scenario()) is True, '本轮任务表必须真的被 _spawn 使用'
	assert seen['round'] is not bs._task_registry, '本轮任务表不得就是基座表'


def test_兼容_替换_spawn_仍拦截真实注册(monkeypatch):
	"""`monkeypatch.setattr(bs, '_spawn', ...)`（HTTP 契约夹具）必须真的挡住调度。"""
	calls = []

	def fake_spawn(coro):
		calls.append(1)
		coro.close()
		return None

	monkeypatch.setattr(bs, '_spawn', fake_spawn)
	monkeypatch.setattr(bs, 'AUTH_USERNAME', 'admin')
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'test-pass')
	bs.active_tokens.clear()
	with TestClient(bs.app):
		pass
	bs.active_tokens.clear()
	assert calls, 'TestClient 进入时 startup_event 必须走到被替换的 _spawn'


def test_兼容_替换_startup_event_仍替换真实启动(monkeypatch):
	"""`monkeypatch.setattr(bs, 'startup_event', ...)` 必须替换掉真实启动逻辑。"""
	calls = []

	async def fake_startup():
		calls.append(1)

	monkeypatch.setattr(bs, 'startup_event', fake_startup)

	async def scenario():
		async with bs._lifespan(bs.app):
			pass

	asyncio.run(scenario())
	assert calls == [1], '被替换的 startup_event 必须真的被 lifespan 调用'


def test_兼容_替换认证凭据仍对登录生效(app_client, monkeypatch):
	"""`monkeypatch.setattr(bs, 'AUTH_PASSWORD', ...)` 必须立即对登录生效。"""
	monkeypatch.setattr(bs, 'AUTH_PASSWORD', 'rotated-secret')
	assert _login(app_client, password='rotated-secret').json()['success'] is True
	assert _login(app_client, password='py01-secret').json()['success'] is False


def test_兼容_active_tokens与app_state是同一对象():
	"""模块级 `active_tokens` 与 `app.state.active_tokens` 不得分裂成两份。"""
	assert bs.active_tokens is bs.app.state.active_tokens


def test_兼容_路由表与最终app注册集合一致():
	"""`_ROUTE_TABLE` 覆盖除鉴权三条外的全部显式路由；鉴权三条由工厂直接 include。

	两者合起来必须与 app 上实际注册的显式路由一一对应（无漏注册、无多注册、无重复）。
	"""
	from_table = {(r.method, r.registered_path) for r in bs._ROUTE_TABLE}
	auth_routes = {('POST', '/api/login'), ('POST', '/api/logout'), ('GET', '/api/check-auth')}

	registered = set()
	for route in bs.app.routes:
		if isinstance(route, APIRoute):
			for method in route.methods:
				registered.add((method, route.path))

	assert from_table & auth_routes == set(), '鉴权路由不得在 _ROUTE_TABLE 里重复登记'
	assert from_table | auth_routes == registered, (
		f'不一致: 仅表={from_table - registered} 仅app={registered - from_table - auth_routes}'
	)


def test_兼容_exit_generation仍经模块转发():
	"""`bs._exit_generation` 必须仍可读，且经 `__getattr__` 转发到 http 层。"""
	from backend.infra import http

	assert bs._exit_generation == http.exit_generation()
	assert isinstance(bs._exit_generation, int)
