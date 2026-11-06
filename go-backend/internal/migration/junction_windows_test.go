package migration

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// Directory junctions need no symlink privilege on Windows and exercise the
// same refusal of redirected paths with a real filesystem reparse point.
func TestWindowsJunctionInConfiguredDataPathIsRejected(t *testing.T) {
	source := dataFixture(t)
	external := filepath.Join(t.TempDir(), "nested")
	if err := os.Rename(filepath.Join(source, "nested"), external); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(source, "nested")
	if out, err := exec.Command("cmd", "/c", "mklink", "/J", link, external).CombinedOutput(); err != nil {
		t.Fatalf("create local test junction: %v: %s", err, out)
	}
	defer os.Remove(link)
	if _, err := Backup(context.Background(), source, filepath.Join(t.TempDir(), "backup")); err == nil {
		t.Fatal("configured data junction was followed")
	}
	if _, err := Backup(context.Background(), link, filepath.Join(t.TempDir(), "backup")); err == nil {
		t.Fatal("junction root was followed")
	}
}
