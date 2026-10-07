"""Independent checkin synchronization probe.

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
    ROOT, SOURCE = prepare_probe('sync-probe-', source_root, data_root)
    import httpx
    import balance_server as bs
    assert Path(bs.__file__).resolve() == SOURCE / 'balance_server.py', 'Wrong source imported'
    assert bs._cfg.PROJECT_ROOT.resolve() == SOURCE, 'Wrong default configuration source'
    from backend import app as app_factory
    from backend.infra import http
    from backend.models import NewapiSite

    root = ROOT / 'app'
    root.mkdir(exist_ok=True)
    site = NewapiSite(id='audit-sync', label='Audit', domain='https://audit-provider.invalid', use_proxy=False)
    (root / 'newapi_sites.json').write_text(json.dumps([site.model_dump()]), encoding='utf-8')
    cases = {
        'malformed': (200, 'false', True),
        'explicit-false': (200, False, True),
        'confirmed': (200, True, True),
        'unchecked': (200, True, False),
        'http-error': (503, True, True),
        'nonboolean-checked': (200, True, 'true'),
    }
    accounts = [{'name': name, 'user_id': name, 'access_token': 'fake-pat-' + name} for name in cases]
    site.accounts_path(data_dir=root).write_text(json.dumps(accounts), encoding='utf-8')
    calls = []


    class FakeSession:
        def __init__(self, **kwargs):
            self.cookies = {}

        def request(self, method, url, **kwargs):
            assert method == 'GET', 'Read-only sync must not submit checkin'
            identity = kwargs['headers'][site.api_user_key]
            calls.append((method, url, identity))
            if url == site.domain + site.user_info_path:
                return SimpleNamespace(status_code=200, json=lambda: {
                    'success': True, 'data': {'quota': 0, 'used_quota': 0},
                })
            assert url == site.domain + site.sign_in_path
            status, success, checked = cases[identity]
            return SimpleNamespace(status_code=status, json=lambda: {
                'success': success, 'data': {'stats': {'checked_in_today': checked}},
            })

        def close(self):
            pass


    deps = app_factory.AppDeps(
        data_dir=root, app_id='audit-sync', auth_username='audit', auth_password='fake',
        frontend_dist=root / 'dist', legacy_index=root / 'index.html',
        service_wiring=bs._wire_runtime_services,
    )
    app = app_factory.create_app(deps, register_routes=bs._register_routes)


    async def main():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
                login = await client.post('/api/login', json={'username': 'audit', 'password': 'fake'})
                client.headers['Authorization'] = 'Bearer ' + login.json()['token']
                response = await client.post('/api/site/audit-sync/checkin/sync')
                assert response.status_code == 200, response.text
                result = response.json()
                assert result['checked_in'] == 1, result
                states = {item['name']: item['status'] for item in result['results']}
                expected = {name: 'already' if name == 'confirmed' else 'pending' for name in cases}
                assert states == expected, states
                persisted = json.loads(site.state_path(data_dir=root).read_text(encoding='utf-8'))
                assert {name: item['status'] for name, item in persisted['accounts'].items()} == expected, persisted
                cases['confirmed'] = (200, 'false', True)
                second = await client.post('/api/site/audit-sync/checkin/sync')
                assert second.json()['checked_in'] == 1, second.text
                confirmed = next(item for item in second.json()['results'] if item['name'] == 'confirmed')
                assert confirmed['status'] == 'already', confirmed
                assert len(calls) == 24, calls
                print('PASS: formal sync route + production composition + lease worker; malformed/false/HTTP-error/nonboolean evidence stays pending in response and persisted JSON; valid structured success alone confirms; same-day confirmed success is preserved; GET only.')


    with patch.object(http, 'new_session', FakeSession):
        asyncio.run(main())


def test_checkin_sync_confirmation():
    run_probe()


if __name__ == '__main__':
    options = parse_args()
    run_probe(options.source_root, options.data_root)
