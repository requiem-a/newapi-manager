"""Independent provider isolation probe.

Run under R01 using either:
  run_python.py --source PURE_COPY --data CASE --guard-log CASE/guard.jsonl script THIS_FILE
  run_python.py --source PURE_COPY --data CASE --guard-log CASE/guard.jsonl
      --extra-read SCRIPT_DIRECTORY pytest -q THIS_FILE

Script options: --source-root PURE_COPY --data-root NEW_EMPTY_DIRECTORY.
The default data root is tempfile.mkdtemp inside R01's declared temporary root.
Plain Python/pytest without the pre-import R01 guard is deliberately refused.
"""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def prepare_probe(prefix, source_root=None, data_root=None):
    """Require the pre-import R01 guard and a clean source copy before importing products."""
    try:
        import review_guard
    except ImportError as exc:
        raise RuntimeError('Run through the R01 run_python.py runner; plain Python is refused') from exc
    if not review_guard.is_installed():
        raise RuntimeError('R01 guard must be installed before any product import')
    config = review_guard.snapshot()['config']
    declared_source = Path(config['source']).resolve()
    source = Path(source_root or os.environ.get('R11_SOURCE_ROOT') or declared_source).resolve()
    if source != declared_source:
        raise RuntimeError('Probe source must exactly match the source declared to the R01 guard')
    if (source / '.env').exists() or (source / '.git').exists():
        raise RuntimeError('Probe requires a source copy without .env or .git')
    if data_root is None:
        root = Path(tempfile.mkdtemp(prefix=prefix, dir=config['temp']))
    else:
        root = Path(data_root).resolve()
        root.mkdir(parents=True, exist_ok=False)
    sys.path.insert(0, str(source))
    os.environ['R11_SOURCE_ROOT'] = str(source)
    os.environ['NEWAPI_DATA_DIR'] = str(root / 'default')
    os.environ['AUTH_USERNAME'] = 'audit-fictional'
    os.environ['AUTH_PASSWORD'] = 'audit-fictional-password'
    return root, source


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', help='Must match the pure source copy declared to R01')
    parser.add_argument('--data-root', help='New empty data directory; defaults to guarded tempfile.mkdtemp')
    return parser.parse_args()


def run_probe(source_root=None, data_root=None):
    ROOT, SOURCE = prepare_probe('provider-probe-', source_root, data_root)
    import httpx
    import balance_server as bs
    assert Path(bs.__file__).resolve() == SOURCE / 'balance_server.py', 'Wrong source imported'
    assert bs._cfg.PROJECT_ROOT.resolve() == SOURCE, 'Wrong default configuration source'
    from backend import app as app_factory, runtime as runtime_mod
    from backend.infra import http, lease
    from backend.providers import newapi

    requests = []
    sessions = []


    class FakeSession:
        def __init__(self, **kwargs):
            self.cookies = {}
            self.closed = False
            sessions.append(self)

        def request(self, method, url, **kwargs):
            runtime = runtime_mod.require_runtime()
            assert url == 'https://audit-provider.invalid/api/status'
            assert method == 'GET'
            assert lease.current_session_scope()
            requests.append((runtime.data_dir.name, id(self), lease.current_session_scope()))
            return SimpleNamespace(status_code=200, json=lambda: {'data': {
                'turnstile_check': runtime.data_dir.name == 'a',
                'turnstile_site_key': runtime.data_dir.name,
            }})

        def close(self):
            self.closed = True


    apps = []
    for name in ('a', 'b'):
        root = ROOT / name
        root.mkdir(exist_ok=True)
        (root / 'newapi_sites.json').write_text(json.dumps([{
            'id': 'same-site', 'label': 'Audit', 'domain': 'https://audit-provider.invalid',
            'use_proxy': False,
        }]), encoding='utf-8')
        deps = app_factory.AppDeps(
            data_dir=root, app_id='same-id', auth_username='audit', auth_password='fake',
            frontend_dist=root / 'dist', legacy_index=root / 'index.html',
            service_wiring=bs._wire_runtime_services,
        )
        apps.append(app_factory.create_app(deps, register_routes=bs._register_routes))


    async def check(app, marker):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                login = await client.post('/api/login', json={'username': 'audit', 'password': 'fake'})
                client.headers['Authorization'] = 'Bearer ' + login.json()['token']
                for _ in range(2):
                    response = await client.get('/api/site/same-site/turnstile')
                    assert response.status_code == 200, response.text
                    assert response.json()['turnstile']['site_key'] == marker, response.text
                assert newapi.context.status_cache is app.state.runtime.provider_status_cache


    async def main():
        await asyncio.gather(check(apps[0], 'a'), check(apps[1], 'b'))
        assert len(requests) == 2, requests
        assert {row[0] for row in requests} == {'a', 'b'}, requests
        assert len({row[1] for row in requests}) == 2, requests
        assert len({row[2] for row in requests}) == 2, requests
        assert apps[0].state.runtime.provider_status_cache is not apps[1].state.runtime.provider_status_cache
        assert all(session.closed for session in sessions)
        assert runtime_mod.current_runtime() is None
        print('PASS: formal route + production composition + lease worker; two apps, two isolated caches and sessions, one upstream probe per app, resources closed.')


    with patch.object(http, 'new_session', FakeSession):
        asyncio.run(main())


def test_provider_runtime_isolation():
    run_probe()


if __name__ == '__main__':
    options = parse_args()
    run_probe(options.source_root, options.data_root)
