package server

import (
	"newapi-manager/internal/datalock"
	"testing"
)

func TestServerOpenOwnsDataUntilClosed(t *testing.T) {
	root := t.TempDir()
	first, err := Open(root, "")
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	if other, err := Open(root, ""); err == nil {
		other.Close()
		t.Fatal("second server acquired same data")
	}
	if lock, err := datalock.Acquire(root); err == nil {
		lock.Close()
		t.Fatal("data tool can enter active server directory")
	}
	first.Close()
	second, err := Open(root, "")
	if err != nil {
		t.Fatal(err)
	}
	second.Close()
}
