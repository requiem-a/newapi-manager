from pathlib import Path
import ast
import json
import sys
sys.path.insert(0, str(Path(__file__).parent))
from run_checks import PY, RUNNER, WORK, record

PROBES = WORK / 'probes/routes'
for version in ('final','baseline'):
    name = '10-routes-' + version
    cmd = [PY,'-X','utf8',RUNNER,'--source',str(WORK/version),'--data',str(PROBES/('data-'+version)),'--guard-log',str(PROBES/(version+'-guard.json')),'script',str(PROBES/'route_auth_probe.py'),str(PROBES/(version+'.json'))]
    row = record(name,cmd,timeout=60)
    assert row['exit_code'] == 0, row
final = json.loads((PROBES/'final.json').read_text(encoding='utf-8'))
base = json.loads((PROBES/'baseline.json').read_text(encoding='utf-8'))
static = []
for node in ast.walk(ast.parse((WORK/'baseline/balance_server.py').read_text(encoding='utf-8-sig'))):
    if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
        continue
    for dec in node.decorator_list:
        if isinstance(dec,ast.Call) and isinstance(dec.func,ast.Attribute) and isinstance(dec.func.value,ast.Name) and dec.func.value.id=='app' and dec.func.attr in {'get','post','put','delete','patch'}:
            static.append([dec.func.attr.upper(),ast.literal_eval(dec.args[0]),node.name])
def route_rows(items):
    return [[m,r['path'],r['handler']] for r in items for m in r['methods']]
def strip_docs(value):
    if isinstance(value,dict):
        return {k:strip_docs(v) for k,v in value.items() if k not in {'description','summary'}}
    if isinstance(value,list):
        return [strip_docs(v) for v in value]
    return value

def diffs(a,b,path=''):
    if type(a)!=type(b):
        return [{'path':path,'baseline':a,'final':b}]
    if isinstance(a,dict):
        result=[]
        for k in sorted(set(a)|set(b)):
            if k not in a or k not in b:
                result.append({'path':path+'/'+k,'baseline':a.get(k),'final':b.get(k)})
            else:
                result.extend(diffs(a[k],b[k],path+'/'+k))
        return result
    if a!=b:
        return [{'path':path,'baseline':a,'final':b}]
    return []
summary={'explicit_routes':len(final['routes']),'static_baseline_count':len(static),'actual_routes_order_handlers_identical':route_rows(base['routes'])==route_rows(final['routes']),'static_baseline_matches_actual':static==route_rows(final['routes']), 'module_changes':[{'path':a['path'],'from':a['module'],'to':b['module']} for a,b in zip(base['routes'],final['routes']) if a['module']!=b['module']], 'auth_responses_identical':base['auth']==final['auth'], 'auth_flow_identical':base['auth_flow']==final['auth_flow'], 'framework_identical':base['framework_routes']==final['framework_routes'],'schema_differences_except_docs':diffs(strip_docs(base['openapi']),strip_docs(final['openapi']))}
(PROBES/'comparison.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(summary,ensure_ascii=False,indent=2))
