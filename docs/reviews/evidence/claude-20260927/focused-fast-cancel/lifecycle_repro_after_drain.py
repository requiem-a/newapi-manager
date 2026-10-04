"""Independent PY03E/PY05H/PY07E checks. Run through harness/run_python.py."""
import asyncio
import contextlib
import copy
from datetime import datetime
import json
import os
from pathlib import Path
import random
import sys
import threading
import time

import httpx
import balance_server as bs
from backend.infra import http as infra_http, pool as infra_pool
from backend.services import usage

MODE = sys.argv[1]
OUTPUT = Path(sys.argv[2])
DATA = Path(os.environ['NEWAPI_DATA_DIR'])
DATA.mkdir(parents=True, exist_ok=True)
TODAY = datetime.now().strftime('%Y-%m-%d')
LOG = []


def emit(data):
    data.update(mode=MODE, source=str(Path(bs.__file__).resolve()), events=list(LOG))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str), flush=True)


async def until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('review setup timeout')
        await asyncio.sleep(.005)


async def auth(client):
    r = await client.post('/api/login', json={'username': os.environ['AUTH_USERNAME'], 'password': os.environ['AUTH_PASSWORD']})
    assert r.status_code == 200 and r.json()['success'], r.text
    return {'Authorization': 'Bearer ' + r.json()['token']}


class Response:
    status_code = 200
    text = '{}'
    cookies = {}
    def __init__(self, data):
        self.data = data
    def json(self):
        return self.data


def rotation_fakes(cached=True):
    bs._mihomo_controller = lambda: ('http://controller.invalid', 'fictional-secret')
    bs.WAF_BATCH_SIZE = 1
    bs.WAF_ROUND_GAP = 0
    bs.WAF_DEGRADED_GAP = 0
    bs._waf_pass_cache.update(ts=time.time() if cached else 0, nodes=['review-node'] if cached else [], ips=['198.51.100.7'] if cached else [])
    def controller(method, url, secret, body=None):
        if method == 'GET':
            return Response({'now': 'review-original', 'all': ['review-original', 'review-node']})
        LOG.append('select:' + body['name'])
        return Response({})
    bs._mihomo_call = controller


def setup_accounts():
    accounts = [bs.LoginAccountItem(name='a', username='fictional-a', password='fake-a'), bs.LoginAccountItem(name='b', username='fictional-b', password='fake-b')]
    bs.AGENTROUTER_ACCOUNTS_FILE.write_text(json.dumps([a.model_dump() for a in accounts]), encoding='utf-8')
    # Use the real repository/entry loader below, not a mocked loader.
    loaded = bs.load_login_accounts()
    assert [a.name for a in loaded] == ['a','b'], loaded
    return accounts


def read_state():
    disk = json.loads(bs.CHECKIN_STATE_FILE.read_text(encoding='utf-8'))
    memory = {k:v for k,v in bs.checkin_state.items() if k != 'task'}
    used = json.loads(usage.USAGE_FILE.read_text(encoding='utf-8')) if usage.USAGE_FILE.exists() else {}
    return {'memory': copy.deepcopy(memory), 'disk': disk, 'usage': used,
            'task_done': bs.checkin_state.get('task').done() if bs.checkin_state.get('task') is not None else None}


async def fast_check():
    setup_accounts()
    rotation_fakes()
    entered = asyncio.Event()
    async def sign(account):
        LOG.append('sign:' + account.name)
        if account.name == 'a':
            return {'name': account.name, 'success': True, 'message': 'signed', 'quota': 9, 'used': 3}
        entered.set()
        if MODE == 'fast-error':
            from review_guard import ReviewNetworkBlocked
            raise ReviewNetworkBlocked('controlled test guard error')
        await asyncio.Event().wait()
    bs.sign_in_login = sign
    error_name = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app), base_url='http://testserver') as client:
        headers = await auth(client)
        request = asyncio.create_task(client.post('/api/login-accounts/checkin/fast', headers=headers))
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert bs.checkin_state['accounts']['a']['status'] == 'signed'
        if MODE == 'fast-cancel':
            request.cancel()
        try:
            await asyncio.wait_for(request, timeout=5)
        except BaseException as e:
            error_name = type(e).__name__
        obs = read_state()
        status = await client.get('/api/login-accounts/checkin/status', headers=headers)
        repeated = await client.post('/api/login-accounts/checkin/fast', headers=headers)
        obs.update(propagated=error_name, status_response=status.json(), retry_response=repeated.json(), proxy_lock_locked=bs._balances_query_lock.locked())
    emit(obs)
    assert obs['memory']['running'] is False and obs['disk']['running'] is False, 'PY05-H violated: canceled fast request leaves running state true'


async def slow_check():
    setup_accounts()
    random.shuffle = lambda seq: None
    bs.checkin_gap_seconds = lambda: 60
    async def sign(account):
        LOG.append('sign:' + account.name)
        return {'name': account.name, 'success': True, 'message': 'signed', 'quota': 9, 'used': 3}
    bs.sign_in_login = sign
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app), base_url='http://testserver') as client:
        headers = await auth(client)
        r = await client.post('/api/login-accounts/checkin/start', headers=headers)
        assert r.status_code == 200 and r.json()['success'], r.text
        await until(lambda: bs.checkin_state.get('next_at') is not None)
        task = bs.checkin_state['task']
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        obs = read_state()
        obs['status_response'] = (await client.get('/api/login-accounts/checkin/status', headers=headers)).json()
    emit(obs)
    assert obs['disk']['running'] is False and obs['memory']['next_at'] is None and obs['memory']['finished_at'] is not None, 'PY05-H violated: slow cancellation skips final state save and marker reset'


async def preparation_check():
    accounts = setup_accounts()
    rotation_fakes(cached=False)
    entered = asyncio.Event()
    calls = 0
    async def egress():
        nonlocal calls
        calls += 1
        if calls == 1:
            return '198.51.100.1'
        entered.set()
        if MODE == 'prepare-error':
            raise RuntimeError('controlled preparation failure after switch')
        await asyncio.Event().wait()
    bs._query_egress_ip = egress
    async def work(account, force):
        raise AssertionError('should not reach account work during preparation')
    task = asyncio.create_task(bs._run_with_rotation(accounts, work))
    await asyncio.wait_for(entered.wait(), timeout=5)
    if MODE == 'prepare-cancel':
        task.cancel()
    propagated = None
    try:
        await task
    except BaseException as e:
        propagated = type(e).__name__
    restored = 'select:review-original' in LOG
    emit({'propagated': propagated, 'restored_original': restored, 'selected_node': [e for e in LOG if e.startswith('select:')][-1]})
    assert restored, 'PY03-E violated: preparation switched proxy, then cancel/error escaped without restoration'


async def inflight_check():
    accounts = setup_accounts()[:1]
    rotation_fakes()
    entered, gate, finished = threading.Event(), threading.Event(), threading.Event()
    class Session:
        cookies = {}
        def post(self, *args, **kwargs):
            LOG.append('request-start')
            entered.set()
            if not gate.wait(5):
                raise AssertionError('review blocked request timed out')
            LOG.append('request-done')
            finished.set()
            return Response({'success': True, 'data': {'id': 123}})
        def get(self, *args, **kwargs):
            return Response({'success': True, 'data': {'quota': 4500000, 'used_quota': 1500000}})
        def close(self):
            LOG.append('session-close')
    infra_http.new_session = lambda **kwargs: Session()
    task = asyncio.create_task(bs._run_with_rotation(accounts, bs._sign_in_one))
    try:
        await until(entered.is_set)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        restored = 'select:review-original' in LOG
        obs = {'coroutine_done': task.done(), 'synchronous_request_finished': finished.is_set(), 'restored_original': restored, 'restored_before_request_done': restored and not finished.is_set()}
        emit(obs)
    finally:
        gate.set()
        await until(finished.is_set)
    assert not obs['restored_before_request_done'], 'PY03-E violated: proxy restored while synchronous upstream login still runs'


async def resource_check():
    from backend import upstream
    entered, gate, finished = threading.Event(), threading.Event(), threading.Event()
    closed_while_running = []
    class Session:
        cookies = {}
        def close(self):
            closed_while_running.append(not finished.is_set())
            LOG.append('session-close')
    infra_http.new_session = lambda **kwargs: Session()
    def work():
        infra_http.get_session('review-blocked', None)
        LOG.append('request-start')
        entered.set()
        gate.wait(5)
        LOG.append('request-done')
        finished.set()
        return 'done'
    future = infra_pool.upstream_pool().submit(work)
    waiter = asyncio.wrap_future(future)
    try:
        await until(entered.is_set)
        waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiter
        if MODE == 'resources-normal':
            asyncio.get_running_loop().call_later(.03, gate.set)
        report = await upstream.release_resources(timeout=.06 if MODE == 'resources-timeout' else 2)
        obs = {'release_report': report, 'waiter_cancelled': waiter.cancelled(), 'thread_future_running': future.running(), 'thread_future_done': future.done(), 'closed_while_running': closed_while_running, 'registered_sessions': infra_http.registered_session_count()}
        emit(obs)
    finally:
        gate.set()
        await until(finished.is_set)
        await until(future.done)
    assert not any(closed_while_running), 'PY07-E violated: shutdown timeout closes a Session while its request is still running'


async def main():
    try:
        if MODE.startswith('fast-'):
            await fast_check()
        elif MODE == 'slow-cancel':
            await slow_check()
        elif MODE.startswith('prepare-'):
            await preparation_check()
        elif MODE == 'inflight-restore':
            await inflight_check()
        elif MODE.startswith('resources-'):
            await resource_check()
        else:
            raise ValueError(MODE)
    finally:
        # Controlled requests have already been released; cleanup never masks observations.
        for task in list(bs._background_tasks):
            if not task.done():
                task.cancel()
        if bs._background_tasks:
            await asyncio.gather(*list(bs._background_tasks), return_exceptions=True)
        infra_pool.shutdown_upstream_pool(wait=True)
        if hasattr(infra_http, 'close_all_sessions'):
            infra_http.close_all_sessions()

        OUTPUT.with_name(OUTPUT.stem + '-after-drain.json').write_text(json.dumps({'events_after_pool_drain': list(LOG), 'source': str(Path(bs.__file__).resolve())}, ensure_ascii=False, indent=2), encoding='utf-8')

asyncio.run(main())
