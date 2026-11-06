// Package datalock gives one application instance exclusive ownership of its
// data directory. Python and Go use the same permanent lock file and OS lock.
package datalock

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

const FileName = ".newapi-manager.lock"

// ErrLocked means another open handle already owns this data directory.
var ErrLocked = errors.New("data directory is already in use")

// Lock owns the OS handle until Close. Keep it alive for the whole application
// lifetime, after acquiring it and before reading or writing any data files.
type Lock struct {
	mu       sync.Mutex
	file     *os.File
	closeErr error
}

// Acquire creates the directory when missing and acquires a nonblocking,
// exclusive lock on its permanent marker. Marker contents are never changed.
func Acquire(root string) (*Lock, error) {
	if strings.TrimSpace(root) == "" {
		return nil, errors.New("data directory must not be empty")
	}
	abs, err := filepath.Abs(filepath.Clean(root))
	if err != nil {
		return nil, fmt.Errorf("resolve data directory: %w", err)
	}
	if err = os.MkdirAll(abs, 0700); err != nil {
		return nil, fmt.Errorf("create data directory: %w", err)
	}
	path := filepath.Join(abs, FileName)
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, fmt.Errorf("open data lock: %w", err)
	}
	info, err := file.Stat()
	if err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("inspect data lock: %w", err)
	}
	if !info.Mode().IsRegular() {
		_ = file.Close()
		return nil, errors.New("data lock must be a regular file")
	}
	if err = lockFile(file); err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("acquire data directory %s: %w", abs, err)
	}
	return &Lock{file: file}, nil
}

// Close releases ownership and closes the handle without removing the marker.
// Concurrent/repeated calls return the same result and never close a new owner.
func (l *Lock) Close() error {
	if l == nil {
		return nil
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.file == nil {
		return l.closeErr
	}
	l.closeErr = errors.Join(unlockFile(l.file), l.file.Close())
	l.file = nil
	return l.closeErr
}
