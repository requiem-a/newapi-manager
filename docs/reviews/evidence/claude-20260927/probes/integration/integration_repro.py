"""Additional independent integration checks; invoked only through the offline runner."""
import asyncio
import contextlib
import copy
from datetime import datetime
import json
import os
from pathlib import Path
import random
import smtplib
import sys
import threading
import time

import httpx
import balance_server as bs
from backend.infra import http as ih, pool as ip
from backend.services import usage
from curl_cffi import requests as cffi

MODE, OUT = sys.argv[1], Path(sys.argv[2])
DATA = Path(os.environ['NEWAPI_DATA_DIR'])
EVENTS = []
TODAY = datetime.now().strftime('%Y-%m-%d')


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def emit(value):
    value.update(source=str(Path(bs.__file__).resolve()), mode=MODE, events=list(EVENTS))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


async def until(check, timeout=5):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError('independent setup timeout')
        await asyncio.sleep(.01)


async def headers(client, user=None, password=None):
    r = await client.post('/api/login', json={'username':user or os.environ['AUTH_USERNAME'], 'password':password or os.environ['AUTH_PASSWORD']})
    assert r.status_code == 200 and r.json()['success'], r.text
    return {'Authorization':'Bearer ' + r.json()['token']}


def fixture():
    write(bs.CONFIG_FILE, {'accounts':[]})
    write(bs.NEW_ACCOUNTS_FILE, [])
    write(bs.NEWAPI_SITES_FILE, [])
    write(bs.CHECKIN_SETTINGS_FILE, {'agentrouter_auto':False,'anyrouter_auto':False,'agentrouter_gap_min':1,'agentrouter_gap_max':1})
    write(usage.USAGE_FILE, {TODAY:{}})
    usage.reset_cache()


def accounts():
    value = [bs.LoginAccountItem(name=x,username='fictional-'+x,password='fake-password') for x in ['a','b']]
    write(bs.AGENTROUTER_ACCOUNTS_FILE, [a.model_dump() for a in value])
    assert len(bs.load_login_accounts())==2
    return value


class Response:
    status_code=200
    text='{}'
    cookies={}
    def __init__(self, value): self.value=value
    def json(self): return self.value


class TransportSession:
    def __init__(self, **kwargs):
        self.cookies={name:'fictional-waf' for name in bs.ANYROUTER_CONFIG['waf_cookie_names']}
    def get(self, url, **kwargs):
        EVENTS.append('HTTP GET transport substitute')
        return Response({'success':True,'data':{'id':123,'quota':2500000,'used_quota':1500000,'username':'fictional'}})
    def post(self, url, **kwargs):
        EVENTS.append('HTTP POST transport substitute')
        self.cookies['session']='fictional-session'
        return Response({'success':True,'data':{'id':123,'checked_in':False}})
    def request(self, method, url, **kwargs):
        return self.get(url, **kwargs) if method.upper()=='GET' else self.post(url, **kwargs)
    def close(self): EVENTS.append('Session.close')


async def factory_config():
    from backend.app import AppDeps, create_app
    a, b = DATA/'app-a', DATA/'app-b'
    a.mkdir(); b.mkdir()
    apps = [create_app(AppDeps(data_dir=p,auth_username='factory',auth_password='fake',frontend_dist=p/'dist',legacy_index=p/'index.html'),register_routes=bs._register_routes) for p in [a,b]]
    bodies=[]
    for i,app in enumerate(apps):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
            h=await headers(client,'factory','fake')
            if i==0:
                r=await client.post('/api/config',headers=h,json={'review_marker':'belongs-only-to-a','accounts':[]})
                assert r.status_code==200,r.text
            bodies.append((await client.get('/api/config',headers=h)).json())
    result={'app_a_declared_data_dir':str(apps[0].state.data_dir),'app_b_declared_data_dir':str(apps[1].state.data_dir),'actual_config_path':str(bs.CONFIG_FILE),'app_a_file_exists':(a/bs.CONFIG_FILE.name).exists(),'app_b_file_exists':(b/bs.CONFIG_FILE.name).exists(),'app_a_body':bodies[0],'app_b_body':bodies[1],'default_path_written':bs.CONFIG_FILE.exists()}
    emit(result)
    assert result['app_a_file_exists'] and 'belongs-only-to-a' not in json.dumps(bodies[1]), 'PY01/07 factory data-dir injection does not control actual handlers'


async def factory_tasks():
    from backend.app import AppDeps, TaskRegistry, create_app
    registry=TaskRegistry()
    app=create_app(AppDeps(data_dir=DATA/'app',auth_username='factory',auth_password='fake',frontend_dist=DATA/'dist',legacy_index=DATA/'index.html',tasks=registry),register_routes=bs._register_routes)
    async def waf(): return {}
    bs._get_waf_cookies_if_needed=waf
    task=None
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
            h=await headers(client,'factory','fake')
            r=await client.post('/api/monitor/start',headers=h,json={'accounts':[], 'email':{'smtp_server':'smtp.invalid','email_user':'fake','email_pass':'fake','email_to':'fake@example.invalid'}})
            assert r.json()['success'],r.text
            task=bs.monitor_state['task']
            await asyncio.sleep(.02)
            counts={'current_app_registry_tasks':len(registry.tasks),'default_entry_registry_tasks':len(bs._background_tasks)}
    result={**counts,'task_done_after_app_close':task.done(),'monitor_running_after_close':bs.monitor_state['running']}
    emit(result)
    assert task.done(), 'PY01/07 factory tasks belong to entry registry rather than the requesting app'


async def real_lifespan():
    fixture(); accounts()
    settings=json.loads(bs.CHECKIN_SETTINGS_FILE.read_text())
    settings['agentrouter_auto']=True
    write(bs.CHECKIN_SETTINGS_FILE,settings)
    # Replace transport construction only; startup, schedulers, workers, repositories and providers stay real.
    ih.new_session=lambda **kwargs:TransportSession(**kwargs)
    cffi.Session=TransportSession
    random.shuffle=lambda seq:None
    circles=[]
    for _ in range(2):
        async with bs.app.router.lifespan_context(bs.app):
            await until(lambda:bs.checkin_state.get('next_at') is not None)
            task=bs.checkin_state['task']
            circles.append({'active_tasks':sorted(t.get_coro().__qualname__ for t in bs._background_tasks),'success_a':bs.checkin_state['accounts']['a']['status']})
        state=json.loads(bs.CHECKIN_STATE_FILE.read_text())
        circles[-1].update(task_done=task.done(),registered_after_exit=len(bs._background_tasks),disk_running=state['running'],disk_finished_at=state['finished_at'],memory_next_at=bs.checkin_state['next_at'],used0=json.loads(usage.USAGE_FILE.read_text())[TODAY]['agentrouter:a']['used0'],pool_cleared=ip._pool is None)
    emit({'cycles':circles,'startup_worker_scheduler_mocks':False})
    assert all(not c['disk_running'] and c['disk_finished_at'] for c in circles), 'PY07-D actual slow worker lifecycle does not persist final runtime markers'


async def smtp_lifespan():
    fixture(); write(bs.AGENTROUTER_ACCOUNTS_FILE,[])
    ih.new_session=lambda **kwargs:TransportSession(**kwargs)
    cffi.Session=TransportSession
    gate=threading.Event(); entered=threading.Event(); finished=threading.Event()
    class SMTP:
        def __init__(self,*a,**kw): EVENTS.append('smtp-timeout='+str(kw.get('timeout')))
        def __enter__(self): return self
        def __exit__(self,*a): EVENTS.append('smtp-exit')
        def login(self,*a): pass
        def send_message(self,msg):
            EVENTS.append('smtp-send-start'); entered.set()
            gate.wait(5)
            EVENTS.append('smtp-send-done'); finished.set()
    smtplib.SMTP_SSL=SMTP
    try:
        async with bs.app.router.lifespan_context(bs.app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app),base_url='http://testserver') as client:
                h=await headers(client)
                r=await client.post('/api/monitor/start',headers=h,json={'accounts':[{'name':'fake','cookies':{'session':'fake'},'api_user':'1'}], 'threshold':10, 'email':{'smtp_server':'smtp.invalid','email_user':'fake','email_pass':'fake','email_to':'fake@example.invalid'}})
                assert r.json()['success'],r.text
                await until(entered.is_set)
                task=bs.monitor_state['task']
        result={'monitor_task_done':task.done(),'smtp_finished_at_lifespan_exit':finished.is_set(),'monitor_running_at_lifespan_exit':bs.monitor_state['running'],'registered_tasks_at_exit':len(bs._background_tasks),'upstream_pool_cleared':ip._pool is None}
        emit(result)
    finally:
        gate.set(); await until(finished.is_set)
    # Observation only: stop-return vs application-exit guarantees are assessed separately.


async def query_cancel():
    accounts()
    bs._mihomo_controller=lambda:None
    bs.WAF_BATCH_SIZE=1; bs.WAF_DEGRADED_GAP=0
    started=asyncio.Event(); seen=[]
    async def one(account,force):
        seen.append(account.name)
        if account.name=='a':
            return {'name':'a','success':True,'used':3,'quota':9,'username':'a'}
        started.set(); await asyncio.Event().wait()
    bs._login_balance_one=one
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app),base_url='http://testserver') as client:
        h=await headers(client)
        request=asyncio.create_task(client.get('/api/login-accounts/balances?live=true',headers=h))
        await started.wait(); request.cancel()
        with contextlib.suppress(asyncio.CancelledError): await request
    value=usage.load_usage_data() if hasattr(usage,'load_usage_data') else bs.load_usage_data()
    result={'completed_success_before_cancellation':['a'],'called_accounts':seen,'usage_file_exists':usage.USAGE_FILE.exists(),'usage_after_cancellation':value,'proxy_lock_released':not bs._balances_query_lock.locked()}
    emit(result)
    assert value.get(TODAY,{}).get('agentrouter:a',{}).get('used')==3, 'PY06-D partially confirmed balance result is dropped on cancellation'


async def main():
    try:
        await {'factory-config':factory_config,'factory-tasks':factory_tasks,'real-lifespan':real_lifespan,'smtp-lifespan':smtp_lifespan,'query-cancel':query_cancel}[MODE]()
    finally:
        tasks=list(bs._background_tasks)
        for task in tasks:
            if not task.done(): task.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
        ip.shutdown_upstream_pool(wait=True)
        if hasattr(ih,'close_all_sessions'): ih.close_all_sessions()

asyncio.run(main())
