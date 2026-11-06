"""Process-owned data-directory lock shared with the Go runtime and data tool.

The permanent file is never removed: unlinking it permits two lock owners on
different inodes. OS release on process exit handles crashes without PID files.
"""

import os
import threading
from pathlib import Path

LOCK_FILE = '.newapi-manager.lock'


class DataDirectoryLock:
	def __init__(self, file):
		self._file = file
		self._mutex = threading.Lock()

	@classmethod
	def acquire(cls, root):
		root = Path(root).resolve()
		root.mkdir(parents=True, exist_ok=True)
		path = root / LOCK_FILE
		if path.is_symlink():
			raise RuntimeError('数据目录锁不能是符号链接')
		file = path.open('a+b')
		try:
			if os.name == 'nt':
				_windows_lock(file, unlock=False)
			else:
				import fcntl
				fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
		except OSError as exc:
			file.close()
			raise RuntimeError('数据目录已被其他服务占用，或无法取得独占锁') from exc
		return cls(file)

	def close(self):
		with self._mutex:
			file, self._file = self._file, None
			if file is None:
				return
			try:
				if os.name == 'nt':
					_windows_lock(file, unlock=True)
				else:
					import fcntl
					fcntl.flock(file.fileno(), fcntl.LOCK_UN)
			finally:
				file.close()

	def release_after(self, completion):
		"""Retain the OS handle until deferred raw-work persistence is finished."""
		completion.add_done_callback(lambda _future: self.close())


def _windows_lock(file, *, unlock):
	import ctypes
	import msvcrt
	from ctypes import wintypes

	class Overlapped(ctypes.Structure):
		_fields_ = [
			('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
			('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD), ('hEvent', wintypes.HANDLE),
		]

	dll = ctypes.WinDLL('kernel32', use_last_error=True)
	handle = wintypes.HANDLE(msvcrt.get_osfhandle(file.fileno()))
	overlapped = Overlapped()
	if unlock:
		fn = dll.UnlockFileEx
		fn.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
		fn.restype = wintypes.BOOL
		ok = fn(handle, 0, 1, 0, ctypes.byref(overlapped))
	else:
		fn = dll.LockFileEx
		fn.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
		fn.restype = wintypes.BOOL
		ok = fn(handle, 3, 0, 1, 0, ctypes.byref(overlapped))
	if not ok:
		raise ctypes.WinError(ctypes.get_last_error())
