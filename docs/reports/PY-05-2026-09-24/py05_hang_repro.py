r"""旧夹具形态的死锁复现（证据脚本，不是测试）。

**背景**：PY05-H 要求从真实 HTTP 入口分别触发 fast 请求内 await 路径与 slow 后台路径。
旧写法用**不进上下文**的 `TestClient(bs.app)`：Starlette 在没有 `with` 时每次请求都新建
一个 blocking portal（事件循环），响应返回后立刻关闭该循环。slow 路径
（`POST /api/login-accounts/checkin/start`）登记的后台任务是**那个循环里的 task**，
循环关闭时的 `loop.shutdown_default_executor()` 会等待默认线程池收尾；而在途签到正卡在
`run_in_executor(None, release.wait)` 上，放行语句只在测试主线程的后续步骤里 —— 但主线程
此刻还阻塞在 `c.post(...)` 里，永远走不到那一步。

本脚本用**旧形态**跑一遍并打印卡住线程的调用栈，作为「夹具缺陷」的可复现证据：
进程不会挂住调用方 —— 复现放在 daemon 线程里，30 秒未结束就打印栈并用 `os._exit(0)`
结束（`ThreadPoolExecutor` 的工作线程是非 daemon，且注册了 atexit join，必须硬退出）。

用法（工作目录=仓库根）：

    uv run python -X utf8 docs/reports/PY-05-2026-09-24/py05_hang_repro.py

预期输出：`结果: DEADLOCK（30s 内未返回）` + 卡住线程的栈。
修复后的形态见 `tests/test_py05_checkin_orchestration.py` 的 `run_http`
（同一循环里用 httpx ASGITransport 驱动，6 秒内通过 23 个用例）。
"""

import asyncio
import os
import sys
import tempfile
import threading
import traceback
from pathlib import Path

# ── 隔离：必须在导入业务模块之前设好，绝不落到真实数据目录/真实凭据 ──
os.environ.setdefault('AUTH_USERNAME', 'py05-hang-repro')
os.environ.setdefault('AUTH_PASSWORD', 'py05-hang-repro')
os.environ.setdefault('NEWAPI_DATA_DIR', tempfile.mkdtemp(prefix='py05-hang-repro-'))

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))

from fastapi.testclient import TestClient  # noqa: E402

import balance_server as bs  # noqa: E402
from backend.services import auth as auth_service  # noqa: E402

TMP = Path(os.environ['NEWAPI_DATA_DIR'])
RELEASE = threading.Event()
STEPS: list = []


def _stub_environment() -> dict:
	"""把上游/状态/代理全部换成替身，只留真实路由与真实编排。"""
	bs.CHECKIN_STATE_FILE = TMP / 'checkin_state.json'
	bs.CHECKIN_SETTINGS_FILE = TMP / 'checkin_settings.json'
	bs.load_login_accounts = lambda: [bs.LoginAccountItem(name='h0', username='u', password='p')]
	bs.checkin_gap_seconds = lambda: 0  # 绝不睡生产级 30~60 分钟间隔

	class NoRotator:
		ip_count = 0
		current = 0

		async def start(self) -> bool:
			return False

		async def next_ip(self) -> None:
			return None

		async def restore(self) -> None:
			return None

	bs.ExitRotator = NoRotator
	bs._balances_query_lock = asyncio.Lock()
	bs.checkin_state.update({'running': False, 'task': None, 'accounts': {}})

	async def blocking_sign_in(acc):
		# 在途请求：线程池里的阻塞等待，只有 RELEASE 放行才返回（不可被打断）
		await asyncio.get_running_loop().run_in_executor(None, RELEASE.wait)
		return {'name': acc.name, 'success': True, 'message': '签到成功', 'quota': 1.0, 'used': 0.5}

	bs.sign_in_login = blocking_sign_in
	token = auth_service.issue_token(bs.active_tokens)
	return {'Authorization': f'Bearer {token}'}


def _old_harness() -> None:
	"""旧形态：无 `with` 的 TestClient，slow start 之后主线程就再也走不动。"""
	h = _stub_environment()
	client = TestClient(bs.app)  # ← 没有 with：每次请求一个临时事件循环
	STEPS.append('POST /api/login-accounts/checkin/start')
	r = client.post('/api/login-accounts/checkin/start', headers=h)
	STEPS.append(f'响应返回 running={r.json().get("status", {}).get("running")}')
	# 下面这两步在旧形态下永远执行不到（主线程卡在上面的 post 里）：
	client.post('/api/login-accounts/checkin/stop', headers=h)
	RELEASE.set()
	STEPS.append('stop + 放行完成')


def main() -> int:
	t = threading.Thread(target=_old_harness, name='old-harness', daemon=True)
	t.start()
	t.join(30)
	if not t.is_alive():
		print(f'结果: NO-HANG（未复现）steps={STEPS}')
		return 1
	print(f'结果: DEADLOCK（30s 内未返回）已完成步骤={STEPS}')
	print(f'测试主线程实际只是阻塞在: {STEPS[-1] if STEPS else "(未进入请求)"}')
	sys.stdout.flush()
	print('卡住线程的调用栈（daemon 线程 old-harness）:')
	frame = sys._current_frames().get(t.ident)
	if frame is not None:
		traceback.print_stack(frame, file=sys.stdout)
	else:
		print('  (取不到栈)')
	print('退出：ThreadPoolExecutor 工作线程是非 daemon 且注册了 atexit join，必须硬退出。')
	sys.stdout.flush()
	os._exit(0)


if __name__ == '__main__':
	sys.exit(main())
