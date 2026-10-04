"""PY01-D / PY01-E 证据脚本：三个阶段分开，以及两个 app 之间状态隔离。

只用注入的虚构依赖，不发任何上游请求（也不启动真实调度器）。
"""

import asyncio
from pathlib import Path

import balance_server as bs
from backend import app as app_factory


def _deps(**overrides):
	base = dict(
		data_dir=Path(bs._cfg.DATA_DIR),
		auth_username='probe-user',
		auth_password='probe-pass',
		frontend_dist=bs.FRONTEND_DIST,
		legacy_index=bs.LEGACY_INDEX,
	)
	base.update(overrides)
	return app_factory.AppDeps(**base)


print('=== PY01-D ===')
print('A. 导入后（模块已 import）：入口受管任务数 =', len(bs._background_tasks))
print('A. 导入后：app 已创建 =', bs.app is not None)

calls = []
cleaned = []


async def probe_startup():
	calls.append('startup')


async def worker(tag):
	try:
		await asyncio.Event().wait()
	finally:
		await asyncio.sleep(0)
		cleaned.append(tag)


registry = app_factory.TaskRegistry()
app = app_factory.create_app(_deps(tasks=registry, startup=probe_startup))
print('B. create_app 后：startup 调用次数 =', len(calls), '任务数 =', len(registry.tasks))

task_holder = {}


async def enter_exit():
	async with app.router.lifespan_context(app):
		task_holder['t1'] = registry.spawn(worker('cycle-1'))
		await asyncio.sleep(0)
		print('C. lifespan 进入后：startup 调用次数 =', len(calls))
		print('C. lifespan 进入后：已登记任务未完成 =', not task_holder['t1'].done())
	print('C. lifespan 退出后：任务已完成 =', task_holder['t1'].done())
	print('C. lifespan 退出后：替身收尾已执行 =', cleaned == ['cycle-1'])
	print('C. lifespan 退出后：startup 仍只调用 1 次 =', len(calls) == 1)


asyncio.run(enter_exit())

print()
print('=== PY01-E ===')
reg_a = app_factory.TaskRegistry()
reg_b = app_factory.TaskRegistry()
app_a = app_factory.create_app(_deps(tasks=reg_a))
app_b = app_factory.create_app(_deps(tasks=reg_b))

print('两个 app 的 active_tokens 是同一对象 =', app_a.state.active_tokens is app_b.state.active_tokens)
print('两个 app 的任务表是同一对象 =', reg_a.tasks is reg_b.tasks)
print('新 registry 起始任务数 A/B =', len(reg_a.tasks), '/', len(reg_b.tasks))


async def two_cycles():
	async with app_a.router.lifespan_context(app_a):
		t = reg_a.spawn(worker('a'))
		await asyncio.sleep(0)
	b_after_a = len(reg_b.tasks)
	async with app_b.router.lifespan_context(app_b):
		t2 = reg_b.spawn(worker('b'))
		await asyncio.sleep(0)
	return t, t2, b_after_a


ta, tb, b_snapshot = asyncio.run(two_cycles())
print('A 退出后 B 的任务表仍为空（无泄漏）=', b_snapshot == 0)
print('两轮任务互不登记在对方表里 =', ta not in reg_b.tasks and tb not in reg_a.tasks)
print('两轮任务都已结束 =', ta.done() and tb.done())
print('两次替身收尾顺序 =', cleaned)
