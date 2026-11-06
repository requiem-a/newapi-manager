//go:build !windows && !darwin && !dragonfly && !freebsd && !linux && !netbsd && !openbsd

package datalock

import (
	"errors"
	"os"
)

func lockFile(*os.File) error {
	return errors.New("data directory locking is unsupported on this operating system")
}
func unlockFile(*os.File) error { return nil }
