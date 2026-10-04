"""Independently enumerate actual app routes, enforce each protected route's auth, compare schema."""
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import sys
import threading

from review_guard import attempts

OUT = Path(sys.argv[1])
DATA = Path(os.environ['NEWAPI_DATA_DIR']).resolve()
before_files = sorted(str(p.relative_to(DATA)) for p in DATA.rglob('*') if p.is_file())
before_threads = {t.ident for t in threading.enumerate()}
import balance_server as bs
from backend import config as cfg
from fastapi.routing import APIRoute
import httpx

after_files = sorted(str(p.relative_to(DATA)) for p in DATA.rglob('*') if p.is_file())
routes = []
framework = []
for r in bs.app.routes:
    item = {'methods': sorted(r.methods), 'path': r.path, 'name': r.name,
            'handler': getattr(r.endpoint, '__name__', ''), 'module': getattr(r.endpoint, '__module__', '')}
    if isinstance(r, APIRoute):
        item['operation_id'] = r.operation_id
        routes.append(item)
    else:
        framework.append(item)

path_names = ['CONFIG_FILE','NEW_ACCOUNTS_FILE','USAGE_FILE','AGENTROUTER_ACCOUNTS_FILE','CHECKIN_STATE_FILE','ANYROUTER_CHECKIN_STATE_FILE','CHECKIN_SETTINGS_FILE','NEWAPI_SITES_FILE','KEYS_CACHE_FILE','AGENTROUTER_SESSION_FILE','NEWAPI_HEALTH_FILE']
paths = {}
for name in path_names:
    value = getattr(bs,name)
    paths['balance_server.'+name] = {'path':str(value), 'inside_data':value.resolve().is_relative_to(DATA)}
for name in ['DATA_DIR','AGENTROUTER_SESSIONS_FILE','NEWAPI_HEALTH_FILE']:
    value = getattr(cfg,name)
    paths['backend.config.'+name] = {'path':str(value), 'inside_data':value.resolve().is_relative_to(DATA)}
site = bs.NewapiSite(id='review-path', label='Review', domain='https://review.invalid', accounts_file='custom-accounts.json', state_file='custom-state.json')
for name in ['accounts_path','state_path']:
    value = getattr(site,name)()
    paths['NewapiSite.'+name] = {'path':str(value), 'inside_data':value.resolve().is_relative_to(DATA)}

async def main():
    auth_rows = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=bs.app), base_url='http://testserver') as client:
        for r in routes:
            if not r['path'].startswith('/api/') or r['path'] in {'/api/login','/api/logout','/api/check-auth'}:
                continue
            path = r['path'].replace('{site_id}','review-unknown')
            for kind,headers in [('missing',{}),('invalid',{'Authorization':'Bearer fictional-invalid'})]:
                response = await client.request(r['methods'][0], path, headers=headers, json={})
                auth_rows.append({'method':r['methods'][0], 'path':r['path'], 'credential':kind, 'status':response.status_code, 'body':response.json()})
                assert response.status_code == 401, (r,response.text)
                assert response.json() == {'success':False, 'error':'未登录' if kind == 'missing' else '登录已过期'}, response.text
        wrong = await client.post('/api/login', json={'username':'wrong-review', 'password':'wrong-review'})
        login = await client.post('/api/login', json={'username':os.environ['AUTH_USERNAME'],'password':os.environ['AUTH_PASSWORD']})
        headers = {'Authorization':'Bearer '+login.json()['token']}
        authenticated = await client.get('/api/check-auth', headers=headers)
        valid = await client.get('/api/config', headers=headers)
        logout = await client.post('/api/logout', headers=headers)
        revoked = await client.get('/api/config', headers=headers)
        notauth = await client.get('/api/check-auth', headers=headers)
        assert authenticated.json() == {'authenticated':True}
        assert notauth.json() == {'authenticated':False}
        assert revoked.status_code == 401
        flows = {'wrong_login':[wrong.status_code,wrong.json()], 'authenticated':[authenticated.status_code,authenticated.json()], 'valid_config_status':valid.status_code, 'logout':[logout.status_code,logout.json()], 'revoked':[revoked.status_code,revoked.json()], 'after_logout':[notauth.status_code,notauth.json()]}
    counts = Counter((m,r['path']) for r in routes for m in r['methods'])
    assert len(routes) == 52 and all(v == 1 for v in counts.values())
    assert routes[-1]['path'] == '/{full_path:path}'
    assert all(v['inside_data'] for v in paths.values())
    result = {'source':str(Path(bs.__file__).resolve()), 'routes':routes, 'framework_routes':framework, 'auth':auth_rows, 'auth_flow':flows, 'isolation':{'paths':paths,'files_before_import':before_files,'files_after_import':after_files,'threads_created_on_import':[t.name for t in threading.enumerate() if t.ident not in before_threads], 'network_attempts':list(attempts), 'source_dotenv_exists':(Path(bs.__file__).parent/'.env').exists()}, 'openapi':bs.app.openapi()}
    OUT.parent.mkdir(parents=True,exist_ok=True)
    OUT.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'routes':len(routes), 'protected_requests':len(auth_rows), 'framework':len(framework), 'paths_inside_data':len(paths), 'network_attempts':len(attempts), 'source':result['source']},ensure_ascii=False))

asyncio.run(main())
