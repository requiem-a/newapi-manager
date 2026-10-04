"""PY08-A 契约对比：把 HEAD 与最终修订的合同探针输出逐项比较。

用法：python py08_contract_diff.py <head.json> <final.json>

比较内容：
1. 路由注册集合（method, path, handler）逐条；
2. 每条请求的 status / content-type / 规范化后的响应体；
3. 替身调用计数与网络守卫计数（仅提示，不参与通过判定，但差异必须能被解释）。
输出 JSON 摘要并打印结论。
"""

import json
import sys
from pathlib import Path

head = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
final = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))

report: dict = {}


def route_key(r: dict) -> tuple:
	return (r['method'], r['path'])


head_routes = {route_key(r): r for r in head['routes']}
final_routes = {route_key(r): r for r in final['routes']}
report['routes'] = {
	'head_count': len(head_routes),
	'final_count': len(final_routes),
	'missing_in_final': sorted(f'{m} {p}' for m, p in set(head_routes) - set(final_routes)),
	'extra_in_final': sorted(f'{m} {p}' for m, p in set(final_routes) - set(head_routes)),
	'handler_mismatch': [
		{
			'method': m,
			'path': p,
			'head_handler': head_routes[(m, p)]['handler'],
			'final_handler': final_routes[(m, p)]['handler'],
		}
		for m, p in sorted(set(head_routes) & set(final_routes))
		if head_routes[(m, p)]['handler'] != final_routes[(m, p)]['handler']
	],
	'handler_module_changed': [
		{
			'method': m,
			'path': p,
			'head_module': head_routes[(m, p)]['module'],
			'final_module': final_routes[(m, p)]['module'],
		}
		for m, p in sorted(set(head_routes) & set(final_routes))
		if head_routes[(m, p)]['module'] != final_routes[(m, p)]['module']
	],
	'framework_paths_head': head['framework_route_paths'],
	'framework_paths_final': final['framework_route_paths'],
}

head_resp = head['responses']
final_resp = final['responses']
report['responses'] = {
	'head_count': len(head_resp),
	'final_count': len(final_resp),
	'missing_in_final': sorted(set(head_resp) - set(final_resp)),
	'extra_in_final': sorted(set(final_resp) - set(head_resp)),
}
diffs = []
for key in sorted(set(head_resp) & set(final_resp)):
	h, f = head_resp[key], final_resp[key]
	if h != f:
		fields = sorted({*h.keys(), *f.keys()})
		detail = {field: {'head': h.get(field), 'final': f.get(field)} for field in fields if h.get(field) != f.get(field)}
		diffs.append({'request': key, 'diff': detail})
report['response_diffs'] = diffs
report['informational'] = {
	'standins_applied_head': head['standins_applied'],
	'standins_applied_final': final['standins_applied'],
	'standin_call_counts_head': head['standin_call_counts'],
	'standin_call_counts_final': final['standin_call_counts'],
	'network_guard_attempts_head': head['network_guard_attempts'],
	'network_guard_attempts_final': final['network_guard_attempts'],
	'dynamic_keys_exempted': head['dynamic_keys_exempted'],
}
report['summary'] = {
	'routes_identical': not (
		report['routes']['missing_in_final']
		or report['routes']['extra_in_final']
		or report['routes']['handler_mismatch']
	),
	'framework_identical': head['framework_route_paths'] == final['framework_route_paths'],
	'response_diffs_count': len(diffs),
	'compared_responses': len(set(head_resp) & set(final_resp)),
}
print(json.dumps(report, ensure_ascii=False, indent=2))
ok = report['summary']['routes_identical'] and report['summary']['framework_identical'] and not diffs
print(f'\nPY08-A 契约一致性结论: {"通过" if ok else "未通过"}')
raise SystemExit(0 if ok else 1)
