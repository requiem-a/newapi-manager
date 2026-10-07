"""Provider 装配完整性与真实调用链中的 app 缓存隔离；全程使用虚构响应。"""

import ast
import asyncio
import threading
from importlib.util import resolve_name
from pathlib import Path
from types import ModuleType, SimpleNamespace

import httpx
import pytest

from backend import app as app_factory
from backend import runtime as runtime_mod
from backend import upstream
from backend.infra import lease as lease_infra
from backend.models import NewapiSite
from backend.providers import anyrouter, newapi
from backend.providers.context import ProviderContext


@pytest.fixture(autouse=True)
def _restore_default_contexts():
	contexts = list(upstream.provider_contexts().values())
	states = [_context_state(ctx) for ctx in contexts]
	cache = dict(upstream.waf_cache)
	yield
	for ctx, state in zip(contexts, states):
		ctx.session_getter, ctx.request_sender, ctx.status_cache = state
	upstream.waf_cache.clear()
	upstream.waf_cache.update(cache)


def _make_app(tmp_path, **kwargs):
	return app_factory.create_app(app_factory.AppDeps(
		data_dir=tmp_path,
		auth_username='fictional-user',
		auth_password='fictional-password',
		frontend_dist=tmp_path / 'dist',
		legacy_index=tmp_path / 'index.html',
		**kwargs,
	))


def _context_state(context):
	return context.session_getter, context.request_sender, context.status_cache


def test_providers_do_not_import_application_layers():
	for path in Path(newapi.__file__).parent.glob('*.py'):
		for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
			if isinstance(node, ast.Import):
				imports = [alias.name for alias in node.names]
			elif isinstance(node, ast.ImportFrom):
				module = node.module or ''
				if node.level:
					module = resolve_name('.' * node.level + module, 'backend.providers')
				imports = [f'{module}.{alias.name}' for alias in node.names]
			else:
				continue
			for name in imports:
				assert not any(name == blocked or name.startswith(blocked + '.') for blocked in (
					'backend.runtime', 'backend.app', 'backend.services', 'backend.api', 'balance_server',
				)), f'{path.name}:{node.lineno} provider imports application layer {name}'


def test_nested_app_binding_restores_cache_and_propagates_to_real_workers(tmp_path):
	app_a = _make_app(tmp_path / 'a')
	app_b = _make_app(tmp_path / 'b')
	default_cache = newapi.context.status_cache
	main_thread = threading.get_ident()

	def worker(marker):
		cache = newapi.context.status_cache
		cache['worker-marker'] = marker
		return cache, threading.get_ident()

	async def check_worker(app, marker):
		cache, worker_thread = await lease_infra.run_operation(
			f'provider-cache:{marker}', worker, marker, uses_egress=False,
		)
		assert worker_thread != main_thread
		assert cache is app.state.runtime.provider_status_cache
		assert cache['worker-marker'] == marker

	async def scenario():
		async with app_a.router.lifespan_context(app_a):
			await check_worker(app_a, 'a-before')
			with pytest.raises(RuntimeError, match='nested failure'):
				async with app_b.router.lifespan_context(app_b):
					await check_worker(app_b, 'b')
					raise RuntimeError('nested failure')
			assert newapi.context.status_cache is app_a.state.runtime.provider_status_cache
			assert newapi.context.status_cache['worker-marker'] == 'a-before'
			await check_worker(app_a, 'a-after')
			assert app_b.state.runtime.provider_status_cache['worker-marker'] == 'b'

	asyncio.run(scenario())
	assert newapi.context.status_cache is default_cache
	assert 'worker-marker' not in default_cache


def test_missing_provider_fails_before_any_injection(monkeypatch):
	contexts = upstream.provider_contexts()
	before = {name: _context_state(ctx) for name, ctx in contexts.items()}
	monkeypatch.setattr(upstream, 'provider_contexts', lambda: {
		name: ctx for name, ctx in contexts.items() if name != 'newapi'
	})
	with pytest.raises(RuntimeError, match='newapi'):
		upstream.configure(session_getter=lambda *_: None, status_cache={})
	assert {name: _context_state(ctx) for name, ctx in contexts.items()} == before


def test_new_imported_provider_cannot_be_omitted_from_wiring(monkeypatch):
	"""预期集合来自装配器已导入的 provider，不能靠残缺清单自证完整。"""
	module = ModuleType('backend.providers.fictional')
	module.context = ProviderContext(app_id='fictional')
	monkeypatch.setattr(upstream, 'fictional_provider', module, raising=False)
	with pytest.raises(RuntimeError, match='fictional'):
		upstream.configure()


@pytest.mark.parametrize('fault', ['wrong-context', 'invalid-context', 'extra-provider'])
def test_invalid_provider_wiring_is_rejected(monkeypatch, fault):
	contexts = upstream.provider_contexts()
	if fault == 'wrong-context':
		contexts['newapi'] = contexts['anyrouter']
	elif fault == 'invalid-context':
		contexts['newapi'] = object()
	else:
		contexts['unknown'] = ProviderContext()
	monkeypatch.setattr(upstream, 'provider_contexts', lambda: contexts)
	with pytest.raises(RuntimeError, match='provider'):
		upstream.configure()


@pytest.mark.parametrize('kwargs', [
	{'session_getter': object()},
	{'request_sender': False},
	{'status_cache': []},
	{'session_getter': lambda *_: None, 'status_cache': []},
])
def test_invalid_dependency_is_rejected_before_any_injection(kwargs):
	contexts = upstream.provider_contexts()
	before = {name: _context_state(ctx) for name, ctx in contexts.items()}
	with pytest.raises(TypeError):
		upstream.configure(**kwargs)
	assert {name: _context_state(ctx) for name, ctx in contexts.items()} == before


def test_create_app_validates_wiring_before_domain_assembly(tmp_path, monkeypatch):
	contexts = upstream.provider_contexts()
	monkeypatch.setattr(upstream, 'provider_contexts', lambda: {
		name: ctx for name, ctx in contexts.items() if name != 'newapi'
	})
	wired = []
	with pytest.raises(RuntimeError, match='newapi'):
		_make_app(tmp_path, service_wiring=wired.append)
	assert wired == []


def test_two_apps_with_same_id_probe_and_clear_only_their_own_cache(tmp_path, monkeypatch):
	app_a = _make_app(tmp_path / 'a', app_id='same-id')
	app_b = _make_app(tmp_path / 'b', app_id='same-id')
	runtime_a = app_a.state.runtime
	runtime_b = app_b.state.runtime
	site = NewapiSite(id='same-site', label='Fictional', domain='https://provider.invalid')
	calls = []

	async def send(*_args):
		runtime = runtime_mod.current_runtime()
		calls.append(runtime)
		await asyncio.sleep(0)
		return SimpleNamespace(status_code=200, json=lambda: {'data': {
			'turnstile_check': runtime is runtime_a,
			'turnstile_site_key': 'A' if runtime is runtime_a else 'B',
		}})

	monkeypatch.setattr(newapi, 'send', send)
	default_cache = upstream.waf_cache
	before = dict(default_cache)

	async def check(runtime, site_key):
		token = runtime_mod.activate(runtime)
		try:
			first = await newapi.turnstile_status(site)
			assert first['site_key'] == site_key
			assert await newapi.turnstile_status(site) == first
			assert all(ctx.status_cache is newapi.context.status_cache
			           for ctx in upstream.provider_contexts().values())
			assert newapi.context.status_cache is not default_cache
			return newapi.context.status_cache
		finally:
			runtime_mod.deactivate(token)

	async def scenario():
		cache_a, cache_b = await asyncio.gather(check(runtime_a, 'A'), check(runtime_b, 'B'))
		assert cache_a is not cache_b
		assert len(calls) == 2
		token = runtime_mod.activate(runtime_a)
		try:
			newapi.reset_status_cache()
			assert cache_a == {}
			assert cache_b[newapi.status_cache_key(site)]['value']['site_key'] == 'B'
		finally:
			runtime_mod.deactivate(token)

	asyncio.run(scenario())
	assert upstream.waf_cache is default_cache
	assert default_cache == before


def test_two_app_http_requests_bind_distinct_provider_caches(tmp_path, monkeypatch):
	apps = [_make_app(tmp_path / name) for name in ('a', 'b')]
	site = NewapiSite(id='shared', label='Shared', domain='https://provider.invalid')
	calls = []

	async def send(*_args):
		runtime = runtime_mod.current_runtime()
		calls.append(runtime)
		return SimpleNamespace(status_code=200, json=lambda: {'data': {
			'turnstile_check': False, 'turnstile_site_key': runtime.data_dir.name,
		}})

	async def probe():
		return await newapi.turnstile_status(site)

	monkeypatch.setattr(newapi, 'send', send)
	for app in apps:
		app.add_api_route('/api/provider-probe', probe)

	async def check(app, marker):
		async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
			login = await client.post('/api/login', json={
				'username': 'fictional-user', 'password': 'fictional-password',
			})
			client.headers['Authorization'] = f'Bearer {login.json()["token"]}'
			for _ in range(2):
				response = await client.get('/api/provider-probe')
				assert response.status_code == 200
				assert response.json()['site_key'] == marker

	async def scenario():
		await asyncio.gather(check(apps[0], 'a'), check(apps[1], 'b'))

	asyncio.run(scenario())
	assert len(calls) == 2
	assert calls[0] is not calls[1]
	assert runtime_mod.current_runtime() is None


def test_waf_cold_cache_singleflight_is_per_app(tmp_path, monkeypatch):
	runtimes = [_make_app(tmp_path / name).state.runtime for name in ('a', 'b')]

	async def scenario():
		both_started = asyncio.Event()
		calls = []

		async def probe(_operation_id, _fn):
			runtime = runtime_mod.current_runtime()
			calls.append(runtime)
			if len(calls) == 2:
				both_started.set()
			await both_started.wait()
			return {'acw_tc': runtime.data_dir.name}

		monkeypatch.setattr(upstream.lease, 'run_operation', probe)

		async def get(runtime):
			token = runtime_mod.activate(runtime)
			try:
				return await upstream.get_waf_cookies()
			finally:
				runtime_mod.deactivate(token)

		results = await asyncio.wait_for(asyncio.gather(
			get(runtimes[0]), get(runtimes[0]), get(runtimes[1]), get(runtimes[1]),
		), timeout=2)
		assert results == [{'acw_tc': 'a'}, {'acw_tc': 'a'}, {'acw_tc': 'b'}, {'acw_tc': 'b'}]
		assert len(calls) == 2

	asyncio.run(scenario())


def test_waf_accessors_and_challenge_updates_use_current_app_cache(tmp_path, monkeypatch):
	runtime_a = _make_app(tmp_path / 'a').state.runtime
	runtime_b = _make_app(tmp_path / 'b').state.runtime
	challenge = '1234567890ABCDEF1234567890ABCDEF1234567890'
	responses = iter([
		SimpleNamespace(status_code=200, text=f"var arg1='{challenge}'", cookies={'acw_tc': 'fresh-A'}),
		SimpleNamespace(status_code=200, text='{}', cookies={}),
	])
	monkeypatch.setattr(anyrouter, 'get_session', lambda *_: SimpleNamespace(request=lambda *_a, **_kw: next(responses)))

	async def run_inline(_operation_id, fn, *args, **_kwargs):
		return fn(*args)

	monkeypatch.setattr(anyrouter.lease_infra, 'run_operation', run_inline)

	async def scenario():
		caches = []
		for runtime, marker in ((runtime_a, 'A'), (runtime_b, 'B')):
			token = runtime_mod.activate(runtime)
			try:
				cache = anyrouter.context.status_cache
				cache['anyrouter'] = {'cookies': {'acw_tc': marker}, 'expires': 9e18}
				caches.append(cache)
			finally:
				runtime_mod.deactivate(token)
		token = runtime_mod.activate(runtime_a)
		try:
			assert await upstream.get_waf_cookies() == {'acw_tc': 'A'}
			await anyrouter.request('GET', 'https://provider.invalid/user', {})
			assert caches[0]['anyrouter']['cookies']['acw_tc'] == 'fresh-A'
			assert caches[1]['anyrouter']['cookies']['acw_tc'] == 'B'
			upstream.reset_waf_cache()
			assert caches[0] == {}
			assert caches[1]
		finally:
			runtime_mod.deactivate(token)

	asyncio.run(scenario())
