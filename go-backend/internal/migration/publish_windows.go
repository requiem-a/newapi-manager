package migration

import "syscall"

// MoveFile (without REPLACE_EXISTING) fails even when another process creates
// an empty destination directory between validation and this system call.
func renameNew(source, target string) error {
	from, err := syscall.UTF16PtrFromString(source)
	if err != nil {
		return err
	}
	to, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return err
	}
	return syscall.MoveFile(from, to)
}
