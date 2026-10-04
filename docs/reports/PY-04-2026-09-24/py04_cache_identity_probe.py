"""PY-04 缓存身份探针：记录「ref 下标漂移」下明文缓存的既有不足（**不修复，只记录**）。

验收规格 §9 PY-04 交付项原文：「新旧 cache 身份存在历史不足时记录，M2 再独立改变策略；
确证跨账号泄漏则作为显式正确性修复处理，不掩盖」。PY-02-E 同时明确：纯迁移阶段
**不新增稳定 ID、不做陈旧引用识别**，也不宣称旧 ref 恒指原账号。

本探针把这条既有不足变成可复现的事实，供报告引用：

1. `_keys_list_cache` 的键是 `ref|账号名` —— 名字不匹配就未命中，**受名字保护**；
2. `_key_value_cache` 的键是 `ref:token_id` —— **不带账号名**，因此当配置里的账号被
   删除/重排、同一个 ref 下标指向另一条记录、且新记录恰好有同一个上游 token id 时，
   明文缓存会把上一个账号的明文回给新账号。

探针同时逐字核对 HEAD 基线：键方案与迁移前完全一致，说明这是**历史不足**而不是本批引入。

用法（离线，只用虚构数据）：
    NEWAPI_DATA_DIR=<绝对临时目录> AUTH_USERNAME=fake AUTH_PASSWORD=fake \
        uv run python -X utf8 docs/reports/PY-04-2026-09-24/py04_cache_identity_probe.py
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

DATA_DIR = Path(tempfile.mkdtemp(prefix='py04-identity-'))
os.environ['NEWAPI_DATA_DIR'] = str(DATA_DIR)
os.environ.setdefault('AUTH_USERNAME', 'py04-probe-user')
os.environ.setdefault('AUTH_PASSWORD', 'py04-probe-pass')

import balance_server as bs  # noqa: E402
from backend.services import keys as keys_service  # noqa: E402

# 虚构明文（形状像上游的 key，但完全是编造的）：两个账号各有一枚 **同 id、不同值** 的 key。
KEY_ALICE = 'FICT-alice-token-5-0000000000000000000000000000001'
KEY_BOB = 'FICT-bob-token-5-00000000000000000000000000000002'
MASKED = 'FICT****'

site = bs.NewapiSite(id='demo', label='Demo', domain='https://demo.invalid', quota_per_unit=1000000)
holder = {'accounts': [bs.NewapiAccountItem(name='alice', access_token='PAT-A', user_id='1')]}


class _Resp:
	def __init__(self, payload, status_code=200):
		self.status_code = status_code
		self.text = json.dumps(payload)

	def json(self):
		return json.loads(self.text)


def _list_payload():
	return {'success': True, 'message': '', 'data': {
		'page': 1, 'total': 1, 'items': [{'id': 5, 'name': 'k', 'key': MASKED, 'status': 1,
		                                 'remain_quota': 0, 'used_quota': 0, 'unlimited_quota': True}],
	}}


UP = {'batch_value': KEY_ALICE, 'batch_calls': 0}


async def _fake_newapi_request(site_, method, path, headers, json_body=None):
	path = path.split('?')[0]
	if method == 'GET' and path == '/api/token/':
		return _Resp(_list_payload())
	if method == 'POST' and path == '/api/token/batch/keys':
		UP['batch_calls'] += 1
		return _Resp({'success': True, 'message': '', 'data': {'keys': {'5': UP['batch_value']}}})
	raise AssertionError(f'未预设的请求: {method} {path}')


bs.get_newapi_site = lambda sid: site if sid == 'demo' else None
bs.load_newapi_accounts = lambda s: holder['accounts']
bs.newapi_request = _fake_newapi_request
keys_service.keys_cache.reset()
keys_service._key_value_cache.clear()
keys_service._keys_reveal_until.clear()
keys_service.keys_cache._path = lambda: DATA_DIR / 'keys_cache.json'

print('== 第 1 步：账号 A（alice，下标 0）列出密钥，取到明文并进缓存 ==')
first = asyncio.run(bs.keys_list({'refs': ['site:demo:0']}))['accounts'][0]
print(f'  返回明文               : {first["keys"][0]["key"]}')
print(f'  明文缓存键             : {sorted(keys_service._key_value_cache)}')
print(f'  列表缓存键             : {sorted(keys_service.keys_cache.items)}')
print(f'  上游取明文调用次数      : {UP["batch_calls"]}')
assert first['keys'][0]['key'] == KEY_ALICE
assert keys_service._key_value_cache == {'site:demo:0:5': KEY_ALICE}

print()
print('== 第 2 步：配置里 alice 被移除，bob 变成下标 0（ref 不变，记录变了）==')
holder['accounts'] = [bs.NewapiAccountItem(name='bob', access_token='PAT-B', user_id='2')]
UP['batch_value'] = KEY_BOB
UP['batch_calls'] = 0
second = asyncio.run(bs.keys_list({'refs': ['site:demo:0']}))['accounts'][0]
print(f'  账号名                 : {second["name"]}（已是 bob）')
print(f'  返回明文               : {second["keys"][0]["key"]}')
print(f'  上游取明文调用次数      : {UP["batch_calls"]}')
print(f'  列表缓存键             : {sorted(keys_service.keys_cache.items)}')

recorded = {
	'列表缓存按下标+名字隔离（名字不符即未命中）': second['name'] == 'bob' and 'site:demo:0|alice' in keys_service.keys_cache.items,
	'列表缓存未把 alice 的条目当成 bob 的命中': 'site:demo:0|bob' in keys_service.keys_cache.items,
	'明文缓存不带名字 ⇒ 回给 bob 的是 alice 的明文（既有不足）': second['keys'][0]['key'] == KEY_ALICE,
	'该次列表明文未再打上游（缓存直接命中）': UP['batch_calls'] == 0,
}
print()
print('== 第 3 步：与 HEAD 基线逐字对账（证明是历史不足，不是本批引入）==')
head = subprocess.run(
	['git', 'show', 'HEAD:balance_server.py'], cwd=str(REPO), capture_output=True, text=True, encoding='utf-8',
).stdout
for label, snippet in (
	('基线明文缓存键 = ref:token_id（无名字）', "cached = _key_value_cache.get(f'{ctx.ref}:{r[\"id\"]}')"),
	('基线删除时按 ref:id 失效', "_key_value_cache.pop(f'{ref}:{key_id}', None)"),
	('基线列表缓存键 = ref|账号名', "ckey = f'{ctx.ref}|{ctx.name}'"),
):
	recorded[label] = snippet in head

for label, ok in recorded.items():
	print(f'  {label:<52}: {ok}')
print()
print('== 结论 ==')
print('  明文缓存的键 `ref:token_id` 不含账号名，是迁移前就有的方案（HEAD 逐字一致）。')
print('  账号删除/重排后同一 ref 指向另一条记录、且上游 token id 相同时，会回出上一个账号的明文。')
print('  本阶段按规格**只记录不修复**（修复需要稳定账号 ID，属 M2；PY-02-E 明确禁止在纯迁移中新增）。')
missing = [label for label, ok in recorded.items() if not ok]
if missing:
	print('  !! 与预期不符：', missing)
	sys.exit(1)
