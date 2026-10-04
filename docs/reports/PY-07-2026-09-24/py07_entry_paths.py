"""PY07-C 证据：两条入口路径的子进程摘要（runner 被拦截，不占端口）。"""
import json, os, sys, tempfile
from pathlib import Path

# 隔离：必须在**任何模块导入 balance_server 之前**设置，否则 backend.services.auth
# 会生成随机密码并写进仓库根的 .env（PY-00 记录的隔离漏洞，本脚本自带防护）。
os.environ.setdefault('AUTH_USERNAME', 'py07-entry-path-user')
os.environ.setdefault('AUTH_PASSWORD', 'py07-entry-path-pass')

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from tests.test_py07_lifecycle_resources import _run_entry_probe  # noqa: E402

data_dir = Path(tempfile.mkdtemp(prefix='py07-entry-'))
for mode in ('script', 'uvicorn'):
    summary = _run_entry_probe(mode, data_dir)
    routes = summary.pop('routes')
    print(f'# {mode}: {json.dumps(summary, ensure_ascii=False)}')
    print(f'# {mode}: 路由数={len(routes)}，前 3 条={routes[:3]}，最后一条={routes[-1]}')
