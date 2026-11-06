//go:build !windows && !(linux && amd64)

package migration

import "errors"

func renameNew(source, target string) error {
	return errors.New("atomic non-replacing publication is unsupported on this platform")
}
