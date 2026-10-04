"""Independent offline behavior probes; run ONLY through harness/run_python.py.

This script writes fictional account/state files under NEWAPI_DATA_DIR, never edits
product sources, never starts a server, and uses real ASGI routes/real repositories.
Network replacements are at upstream/proxy I/O boundaries, not business workers.
"""
import asyncio
import contextlib
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys

assert os.environ.get('REVIEW_OFFLINE') == '1', 'Use the shared offline runner'
DATA = Path(os.environ['NEWAPI_DATA_DIR']).resolve()
assert 'probes' in str(DATA) and 'behavior' in str(DATA), DATA

import httpx
import balance_server as bs
from backend.services import usage
from backend.storage import json_store


class Clock(datetime):
    value = datetime(2026, 9, 24, 12, 0, 0)

    @classmethod
    def now(cls, tz=None):
        return cls.value if tz is None else cls.value.astimezone(tz)


class Response:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self.payload = data if data is not None else {}
        self.text = json.dumps(self.payload)
        self.headers = {'content-type': 'application/json'}
        self.cookies = {}

    def json(self):
        return self.payload


@contextlib.contextmanager
def patched(target, **values):
    old = {name: getattr(target, name) for name in values}
    for name, value in values.items():
        setattr(target, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(target, name, value)


async def const_waf():
    return {}


async def no_turnstile(site):
    return {'enabled': False}


async def good_balance(site, account):
    return {'name': account.name, 'success': True, 'used': 10.0, 'quota': 90.0}


def site(sid, **extra):
    return bs.NewapiSite(id=sid, label=sid, domain=f'https://{sid}.invalid', **extra)


def account(name='same', uid='101', auth='token', **extra):
    if auth == 'cookie':
        return bs.NewapiAccountItem(name=name, auth='cookie', cookies={'session': f'FICTIONAL-{uid}'}, api_user=uid, **extra)
    return bs.NewapiAccountItem(name=name, access_token=f'FICTIONAL-PAT-{uid}', user_id=uid, **extra)


def install_sites(pairs):
    bs.save_newapi_sites([s for s, _ in pairs])
    for s, accounts in pairs:
        bs.save_newapi_accounts(s, accounts)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def clear_keys():
    bs._keys_list_cache.clear()
    bs._key_value_cache.clear()
    bs._keys_reveal_until.clear()


async def req(client, method, path, **kwargs):
    response = await asyncio.wait_for(client.request(method, path, **kwargs), 5)
    assert response.status_code == 200, (path, response.status_code, response.text)
    return response.json()


async def confirm(client, s, a):
    return await req(client, 'POST', f'/api/site/{s.id}/checkin/confirm', json={'confirmed': [{
        'name': a.name, 'auth': a.auth, 'user_id': a.identity,
        'status': 'signed', 'checked_at': Clock.value.timestamp(),
    }]})


async def data_and_auth(client):
    cfg = {'accounts': [{'name': 'cookie-a', 'cookies': {'session': 'FICTIONAL-OLD'}, 'api_user': '1'}],
           'email': {'smtp_server': 'fake.invalid', 'email_user': 'fake', 'email_pass': 'fake'},
           'monitor': {'threshold': 12, 'interval': 5}, 'extra': {'keep': True}}
    assert (await req(client, 'POST', '/api/config', json=cfg))['success']
    merged = (await req(client, 'GET', '/api/config'))['data']
    merged['accounts'][0]['name'] = 'updated-name'
    assert (await req(client, 'POST', '/api/config', json=merged))['success']
    bs.save_renewed_sessions({'updated-name': 'FICTIONAL-NEW'})
    disk = read_json(bs.CONFIG_FILE)
    assert all(disk[key] == cfg[key] for key in ('email', 'monitor', 'extra'))
    assert disk['accounts'][0]['cookies']['session'] == 'FICTIONAL-NEW'
    a = site('paths_a', accounts_file='custom-A-accounts.v2.json', state_file='custom-A-state.v2.json')
    b = site('paths_b', accounts_file='custom-B-accounts.v2.json', state_file='custom-B-state.v2.json')
    install_sites([(a, [account(uid='101')]), (b, [account(uid='202', auth='cookie')])])
    for s, uid in [(a, '101'), (b, '202')]:
        body = await req(client, 'GET', f'/api/site/{s.id}/accounts')
        assert body['accounts'][0]['user_id' if s is a else 'api_user'] == uid
        assert (await confirm(client, s, bs.load_newapi_accounts(s)[0]))['success']
        assert s.accounts_path().parent == DATA and s.state_path().parent == DATA
        assert read_json(s.state_path())['accounts']['same']['user_id'] == uid
        assert not (DATA / f'{s.id}_accounts.json').exists()
        assert not (DATA / f'{s.id}_checkin_state.json').exists()
    bad = await req(client, 'POST', '/api/site/paths_a/accounts', json={'accounts': [account().model_dump(), account(uid='99').model_dump()]})
    assert not bad['success']
    assert bs.load_newapi_accounts(a)[0].identity == '101'
    return {'config_other_fields_preserved': True, 'custom_nondefault_files': [a.accounts_path().name, a.state_path().name, b.accounts_path().name, b.state_path().name], 'duplicate_rejected_without_write': True, 'cwd': str(Path.cwd())}


async def key_identity_leak(client):
    clear_keys()
    s = site('keys_identity')
    install_sites([(s, [account(uid='101')])])
    calls = []

    async def upstream(s, method, path, headers, json_body=None):
        uid = headers.get(s.api_user_key)
        calls.append({'uid': uid, 'method': method, 'path': path})
        return Response(data={'success': True, 'data': [{'id': int(uid), 'name': f'key-of-{uid}', 'key': f'FICTIONAL-SECRET-OF-{uid}'}]})

    with patched(bs, newapi_request=upstream):
        first = (await req(client, 'POST', '/api/keys/list', json={'refs': ['site:keys_identity:0']}))['accounts'][0]
        changed = await req(client, 'POST', '/api/site/keys_identity/accounts', json={'accounts': [account(uid='202').model_dump()]})
        assert changed['success']
        second = (await req(client, 'POST', '/api/keys/list', json={'refs': ['site:keys_identity:0']}))['accounts'][0]
        bs._keys_list_cache.clear()
        bs.load_keys_list_cache()
        after_restart = (await req(client, 'POST', '/api/keys/list', json={'refs': ['site:keys_identity:0']}))['accounts'][0]
    return {'first_secret': first['keys'][0]['key'], 'current_identity': bs.load_newapi_accounts(s)[0].identity,
            'second_secret': second['keys'][0]['key'], 'second_cached': second.get('cached'),
            'restart_secret': after_restart['keys'][0]['key'], 'upstream_calls': calls,
            'cross_identity_secret_leak': second['keys'][0]['key'] == first['keys'][0]['key']}


async def key_failed_rotation(client):
    clear_keys()
    s = site('rotation')
    install_sites([(s, [account()])])
    calls = []

    def controller_call(method, url, secret, body=None):
        calls.append({'kind': 'controller', 'method': method, 'body': body})
        if method == 'GET':
            return Response(data={'now': 'original', 'all': ['original', 'candidate']})
        return Response(status=500)

    async def upstream(s, method, path, headers, json_body=None):
        calls.append({'kind': 'direct', 'method': method, 'path': path})
        if method == 'GET':
            return Response(data={'success': True, 'data': [{'id': 7, 'name': 'fake', 'key': 'fake****'}]})
        return Response(status=429)

    async def proxied(s, method, path, headers, json_body=None):
        calls.append({'kind': 'proxied', 'method': method, 'path': path})
        return Response(status=429)

    async def egress():
        calls.append({'kind': 'egress'})
        return '198.51.100.42'

    with patched(bs, newapi_request=upstream, _proxied_newapi_request=proxied,
                 _mihomo_controller=lambda: ('http://controller.invalid', 'FICTIONAL'),
                 _mihomo_call=controller_call, _query_egress_ip=egress, MIHOMO_GROUP='FAKE-GROUP'):
        result = await req(client, 'POST', '/api/keys/list', json={'refs': ['site:rotation:0']})
    return {'calls': calls, 'proxied_retries_after_all_puts_failed': sum(c['kind'] == 'proxied' for c in calls),
            'warning': result['accounts'][0].get('warning')}


async def late_failure_preserved(client, kind):
    s = site(f'late_{kind}')
    a = account()
    install_sites([(s, [a])])
    entered, release = asyncio.Event(), asyncio.Event()

    async def late(*args):
        entered.set()
        await release.wait()
        if kind == 'get':
            return {'success': True, 'checked_in_today': False}
        return {'success': False, 'message': 'late rejection'}

    patches = dict(query_balance_newapi=good_balance, newapi_turnstile_status=no_turnstile)
    patches['newapi_checkin_info' if kind == 'get' else 'sign_in_newapi'] = late
    with patched(bs, **patches):
        if kind == 'get':
            job = asyncio.create_task(req(client, 'POST', f'/api/site/{s.id}/checkin/sync'))
        else:
            start = await req(client, 'POST', f'/api/site/{s.id}/checkin/start')
            assert start['success']
            job = bs.newapi_state(s)['task']
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert (await confirm(client, s, a))['success']
        finally:
            release.set()
        result = await asyncio.wait_for(job, 5)
        assert (await confirm(client, s, a))['success']
    disk = read_json(s.state_path())
    assert disk['accounts']['same']['status'] == 'signed'
    assert disk['signed'] == 1 and disk['failed'] == 0
    return {'status': disk['accounts']['same']['status'], 'signed': disk['signed'], 'failed': disk['failed'], 'sync_result_success': result['results'][0]['success'] if kind == 'get' else None}


async def identity_during_await(client, mutation):
    s = site(f'changed_{mutation}')
    a = account(auth='cookie' if mutation == 'cookie' else 'token')
    install_sites([(s, [a])])
    entered, release = asyncio.Event(), asyncio.Event()

    async def sign(*args):
        entered.set()
        await release.wait()
        return {'success': True, 'message': 'success for original identity'}

    with patched(bs, sign_in_newapi=sign, newapi_turnstile_status=no_turnstile, query_balance_newapi=good_balance):
        if mutation == 'cookie':
            job = asyncio.create_task(req(client, 'POST', f'/api/site/{s.id}/checkin/cookie', json={'name': 'same', 'turnstile': 'FAKE-ONE-TIME'}))
        else:
            assert (await req(client, 'POST', f'/api/site/{s.id}/checkin/start'))['success']
            job = bs.newapi_state(s)['task']
        try:
            await asyncio.wait_for(entered.wait(), 2)
            changed = [] if mutation == 'delete' else [account(uid='202', auth=a.auth, disabled=mutation == 'disable')]
            assert (await req(client, 'POST', f'/api/site/{s.id}/accounts', json={'accounts': [x.model_dump() for x in changed]}))['success']
        finally:
            release.set()
        result = await asyncio.wait_for(job, 5)
    state = (await req(client, 'GET', f'/api/site/{s.id}/checkin/status'))['status']
    assert state['signed'] == 0 and not state['accounts']
    if mutation == 'cookie':
        assert result['success'] is False
    return {'signed': state['signed'], 'accounts': state['accounts'], 'total': state['total'], 'cookie_result': result if mutation == 'cookie' else None}


async def midnight_sync(client):
    s, a = site('midnight'), account()
    install_sites([(s, [a])])
    entered, release = asyncio.Event(), asyncio.Event()

    async def info(*args):
        entered.set()
        await release.wait()
        return {'success': True, 'checked_in_today': False}

    Clock.value = datetime(2026, 9, 24, 23, 59, 59)
    try:
        with patched(bs, newapi_checkin_info=info, query_balance_newapi=good_balance):
            job = asyncio.create_task(req(client, 'POST', '/api/site/midnight/checkin/sync'))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                Clock.value = datetime(2026, 9, 25, 0, 0, 1)
                assert (await confirm(client, s, a))['success']
            finally:
                release.set()
            result = await asyncio.wait_for(job, 5)
        disk = read_json(s.state_path())
        assert not result['success'] and disk['date'] == '2026-09-25' and disk['signed'] == 1
        return {'response': result, 'saved_date': disk['date'], 'saved_signed': disk['signed']}
    finally:
        Clock.value = datetime(2026, 9, 24, 12, 0, 0)


async def canceled_probe(client):
    s, a = site('cancel_preflight'), account()
    install_sites([(s, [a])])
    entered = asyncio.Event()

    async def preflight(*args):
        entered.set()
        await asyncio.Event().wait()

    with patched(bs, newapi_turnstile_status=preflight):
        assert (await req(client, 'POST', '/api/site/cancel_preflight/checkin/start'))['success']
        task = bs.newapi_state(s)['task']
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        disk = read_json(s.state_path())
        running = bs.newapi_state(s)['running']
        retry = await req(client, 'POST', '/api/site/cancel_preflight/checkin/start') if running else {'success': True}
    bs.newapi_checkin_states.pop(s.id)
    bs.load_newapi_checkin_state(s)
    return {'task_done': task.done(), 'task_cancelled': task.cancelled(), 'memory_running': running,
            'disk_running': disk['running'], 'disk_finished_at': disk['finished_at'], 'retry_response': retry,
            'restart_running': bs.newapi_state(s)['running']}


async def cancellation_after_success(client):
    s = site('cancel_after_success', concurrency=1)
    install_sites([(s, [account(name='completed'), account(name='waiting', uid='202')])])
    entered = asyncio.Event()

    async def sign(s, a):
        if a.name == 'completed':
            return {'success': True, 'message': 'signed'}
        entered.set()
        await asyncio.Event().wait()

    with patched(bs, sign_in_newapi=sign, newapi_turnstile_status=no_turnstile, query_balance_newapi=good_balance):
        assert (await req(client, 'POST', f'/api/site/{s.id}/checkin/start'))['success']
        task = bs.newapi_state(s)['task']
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    disk = read_json(s.state_path())
    assert not disk['running'] and disk['accounts']['completed']['status'] == 'signed'
    usage.reset_cache()
    entry = usage.load_usage_data()['2026-09-24']['cancel_after_success:completed']
    assert entry['used0'] == 10 and entry['used'] == 10
    bs.newapi_checkin_states.pop(s.id)
    bs.load_newapi_checkin_state(s)
    assert bs.newapi_state(s)['accounts']['completed']['status'] == 'signed'
    return {'signed_preserved_on_disk': True, 'usage_preserved_on_disk': entry, 'running_after_restart': bs.newapi_state(s)['running']}


async def usage_retention():
    a, b = site('usage_a'), site('usage_b')
    install_sites([(a, [account(), account(name='disabled', uid='303', disabled=True)]), (b, [account(uid='202')])])
    today = Clock.value
    seed = {(today - timedelta(days=i)).strftime('%Y-%m-%d'): {'old:x': {'used': i, 'used0': i, 'quota': 50}} for i in range(91)}
    usage.save_usage_data(seed)
    bs.record_account_usage('usage_a', 'same', 10, 90)
    usage.flush()

    async def query(s, a):
        return {'name': a.name, 'success': True, 'used': 12 if s.id == 'usage_a' else 100, 'quota': 88 if s.id == 'usage_a' else 200}

    writes = []
    atomic = json_store.atomic_write_json

    def counted(path, data, **kwargs):
        writes.append(str(path))
        return atomic(path, data, **kwargs)

    with patched(bs, _get_waf_cookies_if_needed=const_waf, query_balance_newapi=query), patched(json_store, atomic_write_json=counted):
        await bs.take_daily_snapshot()
    usage.reset_cache()
    disk = usage.load_usage_data()
    assert len(disk) == 90 and (today - timedelta(days=90)).strftime('%Y-%m-%d') not in disk
    day = disk[today.strftime('%Y-%m-%d')]
    assert day['usage_a:same']['used0'] == 10 and day['usage_a:same']['used'] == 12
    assert day['usage_b:same']['used0'] == 100
    assert 'usage_a:disabled' not in day
    usage_writes = sum(Path(p) == usage.USAGE_FILE for p in writes)
    assert usage_writes == 1
    return {'days': len(disk), 'site_a': day['usage_a:same'], 'site_b': day['usage_b:same'], 'snapshot_usage_writes': usage_writes, 'disabled_filtered': True}


async def main():
    bs.NEWAPI_SEED_SITES = []
    report = {'source': str(Path(bs.__file__).resolve()), 'data': str(DATA), 'scenarios': {}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app), base_url='http://testserver') as client:
        missing = await client.get('/api/config')
        invalid = await client.get('/api/config', headers={'Authorization': 'Bearer NOT-VALID'})
        wrong = await req(client, 'POST', '/api/login', json={'username': 'fake-wrong', 'password': 'wrong'})
        assert missing.status_code == invalid.status_code == 401 and wrong['success'] is False
        auth = await req(client, 'POST', '/api/login', json={'username': os.environ['AUTH_USERNAME'], 'password': os.environ['AUTH_PASSWORD']})
        client.headers['Authorization'] = 'Bearer ' + auth['token']
        report['auth'] = {'missing': missing.json(), 'invalid': invalid.json(), 'wrong_login': wrong}
        checks = [
            ('data_and_auth', lambda: data_and_auth(client)),
            ('key_identity_leak', lambda: key_identity_leak(client)),
            ('key_failed_rotation', lambda: key_failed_rotation(client)),
            ('late_get_preserved', lambda: late_failure_preserved(client, 'get')),
            ('late_post_preserved', lambda: late_failure_preserved(client, 'post')),
            *[(f'identity_{m}', lambda m=m: identity_during_await(client, m)) for m in ('replace', 'delete', 'disable', 'cookie')],
            ('midnight_sync', lambda: midnight_sync(client)),
            ('canceled_preflight', lambda: canceled_probe(client)),
            ('cancellation_after_success', lambda: cancellation_after_success(client)),
            ('usage_retention', usage_retention),
        ]
        for label, check in checks:
            value = await asyncio.wait_for(check(), 20)
            report['scenarios'][label] = value
            print('PROBE', label, json.dumps(value, ensure_ascii=False))
        assert (await req(client, 'POST', '/api/logout'))['success']
        denied = await client.get('/api/config')
        assert denied.status_code == 401
        report['auth']['logout_revoked'] = True
    dest = DATA.parent / f'{DATA.name}-results.json'
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('RESULT', dest)


if __name__ == '__main__':
    with patched(bs, datetime=Clock), patched(usage, datetime=Clock):
        asyncio.run(main())
