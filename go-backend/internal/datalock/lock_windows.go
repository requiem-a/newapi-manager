package datalock

import (
	"errors"
	"os"
	"runtime"
	"syscall"
	"unsafe"
)

var (
	kernel32     = syscall.NewLazyDLL("kernel32.dll")
	lockFileEx   = kernel32.NewProc("LockFileEx")
	unlockFileEx = kernel32.NewProc("UnlockFileEx")
)

func lockFile(file *os.File) error {
	// Offset 0, length 1. Locking beyond EOF is supported and avoids changing
	// the permanent file, matching the Python LockFileEx implementation.
	var overlapped syscall.Overlapped
	result, _, err := lockFileEx.Call(file.Fd(), 0x00000002|0x00000001, 0, 1, 0, uintptr(unsafe.Pointer(&overlapped)))
	runtime.KeepAlive(file)
	if result != 0 {
		return nil
	}
	if errors.Is(err, syscall.Errno(33)) {
		return ErrLocked
	} // ERROR_LOCK_VIOLATION
	if err == syscall.Errno(0) {
		return syscall.EINVAL
	}
	return err
}

func unlockFile(file *os.File) error {
	var overlapped syscall.Overlapped
	result, _, err := unlockFileEx.Call(file.Fd(), 0, 1, 0, uintptr(unsafe.Pointer(&overlapped)))
	runtime.KeepAlive(file)
	if result != 0 {
		return nil
	}
	if err == syscall.Errno(0) {
		return syscall.EINVAL
	}
	return err
}
