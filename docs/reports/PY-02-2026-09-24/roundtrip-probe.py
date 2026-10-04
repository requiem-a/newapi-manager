"""PY-02 数据往返样例：四类账号经仓储写入/读出，比较解析后的键值。"""
import os, sys, tempfile, json
os.environ.setdefault('AUTH_USERNAME', 'py02-rt-user')
os.environ.setdefault('AUTH_PASSWORD', 'py02-rt-pass')
DATA = tempfile.mkdtemp(prefix='py02-rt-')
os.environ.setdefault('NEWAPI_DATA_DIR', DATA)
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))

import balance_server as bs

def dump(label, obj):
    return {'label': label, 'value': obj}

out = []

# 1) 站点注册表往返（含自定义文件名）
s = bs.NewapiSite(id='gosite', label='GoSite', domain='https://gosite.invalid',
                  accounts_file='gosite_accounts.json', state_file='gosite_state.json')
bs.save_newapi_sites([s])
re_sites = bs.load_newapi_sites()
out.append(dump('site_registry_roundtrip', {
    'equal': [x.model_dump() for x in re_sites] == [s.model_dump()],
    'accounts_path': str(re_sites[0].accounts_path().name),
    'state_path': str(re_sites[0].state_path().name),
}))

# 2) 站点账号：token + cookie 混合，含 disabled
accts = [
    bs.NewapiAccountItem(name='tok', auth='token', access_token='PAT-XYZ', user_id='777', disabled=True),
    bs.NewapiAccountItem(name='ck', auth='cookie', cookies={'session': 'S1'}, api_user='888'),
]
bs.save_newapi_accounts(re_sites[0], accts)
back = bs.load_newapi_accounts(re_sites[0])
out.append(dump('site_accounts_roundtrip', {
    'names': [a.name for a in back],
    'equal': [a.model_dump() for a in back] == [a.model_dump() for a in accts],
    'identity_tok': back[0].identity,
    'identity_ck': back[1].identity,
    'disabled_tok': back[0].disabled,
}))

# 3) PAT 桶往返（provider 默认保留）
bs._atomic_write_json(bs.NEW_ACCOUNTS_FILE, [
    {'name': 'pat0', 'access_token': 'PAT-0', 'user_id': '1', 'provider': 'anyrouter'},
], indent=2)
pat = bs.load_token_accounts()
out.append(dump('pat_bucket_roundtrip', {'names': [a.name for a in pat], 'access_token': pat[0].access_token}))

# 4) 旧 cookie 桶往返（{'accounts': [...]} 形态）
bs._atomic_write_json(bs.CONFIG_FILE, {
    'accounts': [{'name': 'ck0', 'cookies': {'session': 'CS0'}, 'api_user': '5'}],
    'email': {'smtp_server': 'smtp.invalid'},
    'monitor': {'interval': 9},
}, indent=2)
ck = bs.load_cookie_accounts()
import asyncio
read = asyncio.run(bs.get_config())
out.append(dump('cookie_bucket_and_config', {
    'cookie_names': [a.name for a in ck],
    'config_keys': sorted(read['data'].keys()),
    'email_preserved': read['data']['email'] == {'smtp_server': 'smtp.invalid'},
}))

# 5) ref 定位
located, err = __import__('backend.repositories.ref', fromlist=['locate']).locate(
    'site:gosite:0', load_site_accounts=bs.load_newapi_accounts, get_site=bs.get_newapi_site)
out.append(dump('ref_locate_site', {'err': err, 'name': getattr(located, 'name', None),
                                     'provider': getattr(located, 'provider', None)}))

print(json.dumps(out, ensure_ascii=False, indent=2))
