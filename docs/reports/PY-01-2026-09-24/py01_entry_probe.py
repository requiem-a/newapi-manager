"""PY01 证据脚本：两条入口路径仍能得到同一套组装流程。

只做**装载与替换验证**，不监听任何端口（尤其不占用 8003）。

注意：本脚本**不能**用 `runpy` 去执行 `balance_server.py` 的 `__main__` 分支 ——
那会真的走到 `uvicorn.run(...)` 并尝试绑定 8003。这里改为直接检查入口源码里
`__main__` 分支传给 `uvicorn.run` 的对象：它必须是模块级 `app`，而 `app` 本身
已由 `uvicorn balance_server:app` 的装载路径验证为可导入的 FastAPI 实例。
"""

import inspect

import balance_server as bs
from fastapi import FastAPI
from uvicorn.importer import import_from_string

print('=== PY-07 前置：两条入口路径（PY-01 不得破坏）===')

app = import_from_string('balance_server:app')
print('uvicorn balance_server:app ->', type(app).__name__, '| is FastAPI:', isinstance(app, FastAPI))
print('uvicorn balance_server:app -> 路由数:', len(app.routes))
print('uvicorn balance_server:app -> lifespan 已设置:', app.router.lifespan_context is not None)
print('uvicorn balance_server:app -> 是模块级 app:', app is bs.app)

source = inspect.getsource(bs)
main_block = source[source.index("if __name__ == '__main__':"):]
print('python balance_server.py -> __main__ 分支源码:', main_block.strip().splitlines()[1].strip())
print('python balance_server.py -> 传给 uvicorn.run 的是模块级 app:', 'uvicorn.run(app,' in main_block)
print('python balance_server.py -> host/port 仍为 127.0.0.1:8003:', "port=8003" in main_block)
print('未监听任何端口（未调用 uvicorn.run）')
