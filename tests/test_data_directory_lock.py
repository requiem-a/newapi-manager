"""Cross-process data ownership and lifespan tests, using fictional temp roots."""

import asyncio
import os
import subprocess
import sys
from concurrent.futures import Future

import pytest

from backend.app import AppDeps, create_app


def _deps(root, **kwargs):
	return AppDeps(data_dir=root, auth_username='test', auth_password='fictional',
		frontend_dist=root / 'dist', legacy_index=root / 'index.html', **kwargs)


def test_same_data_root_rejects_second_lifespan_before_startup(tmp_path):
	started = []

	async def startup():
		started.append(True)

	first, second = create_app(_deps(tmp_path)), create_app(_deps(tmp_path, startup=startup))

	async def scenario():
		async with first.router.lifespan_context(first):
			with pytest.raises(RuntimeError, match='数据目录'):
				async with second.router.lifespan_context(second):
					pass
		assert started == []
		async with second.router.lifespan_context(second):
			assert started == [True]

	asyncio.run(scenario())


def test_lock_survives_until_deferred_cleanup_finishes(tmp_path):
	from backend.storage.data_lock import DataDirectoryLock
	lock = DataDirectoryLock.acquire(tmp_path)
	completion = Future()
	lock.release_after(completion)
	with pytest.raises(RuntimeError, match='数据目录'):
		DataDirectoryLock.acquire(tmp_path)
	completion.set_result(None)
	DataDirectoryLock.acquire(tmp_path).close()


def test_python_lock_conflicts_across_process_and_releases_on_crash(tmp_path):
	from backend.storage.data_lock import DataDirectoryLock
	if os.environ.get('REVIEW_OFFLINE'):
		pytest.skip('Hard-kill releases are verified separately: R01 requires child finish records')
	# Isolated subprocess imports only the lock primitive, never the app entry.
	script = 'from backend.storage.data_lock import DataDirectoryLock; import sys; lock=DataDirectoryLock.acquire(sys.argv[1]); print("held", flush=True); sys.stdin.read()'
	proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-c', script, str(tmp_path)],
		stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
	try:
		assert proc.stdout.readline().strip() == 'held'
		with pytest.raises(RuntimeError, match='数据目录'):
			DataDirectoryLock.acquire(tmp_path)
	finally:
		proc.kill()
		proc.communicate(timeout=10)
	DataDirectoryLock.acquire(tmp_path).close()
	assert (tmp_path / '.newapi-manager.lock').exists()


def test_startup_failure_releases_data_lock(tmp_path):
	from backend.storage.data_lock import DataDirectoryLock

	async def fail():
		raise ValueError('fictional failure')

	app = create_app(_deps(tmp_path, startup=fail))

	async def scenario():
		with pytest.raises(ValueError, match='fictional failure'):
			async with app.router.lifespan_context(app):
				pass

	asyncio.run(scenario())
	DataDirectoryLock.acquire(tmp_path).close()
