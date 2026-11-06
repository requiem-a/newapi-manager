package scripts

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRegistryPublishActivateRollbackAndIntegrity(t *testing.T) {
	r := New(t.TempDir())
	one, err := r.Register(RegisterRequest{SiteID: "demo", Version: "v1", Script: "console.log('one')"})
	if err != nil {
		t.Fatal(err)
	}
	if one.SHA256 == "" || one.Size == 0 {
		t.Fatalf("manifest = %#v", one)
	}
	if _, err := r.Activate("demo", "v1"); err != nil {
		t.Fatal(err)
	}
	two, err := r.Register(RegisterRequest{SiteID: "demo", Version: "v2", Script: "console.log('two')"})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := r.Activate("demo", two.Version); err != nil {
		t.Fatal(err)
	}
	active, err := r.Active("demo")
	if err != nil || active.Version != "v2" {
		t.Fatalf("active = %#v, %v", active, err)
	}
	rolled, err := r.Rollback("demo", "")
	if err != nil || rolled.Version != "v1" {
		t.Fatalf("rollback = %#v, %v", rolled, err)
	}
	manifest, content, err := r.Read("demo", "v1")
	if err != nil || manifest.Version != "v1" || !strings.Contains(content, "one") {
		t.Fatalf("read = %#v %q %v", manifest, content, err)
	}
	if _, err := r.Register(RegisterRequest{SiteID: "demo", Version: "v1", Script: "overwrite"}); err != ErrConflict {
		t.Fatalf("overwrite error = %v", err)
	}
	path := filepath.Join(t.TempDir(), "isolated")
	_ = path
}

func TestRegistryRejectsTraversalAndTampering(t *testing.T) {
	r := New(t.TempDir())
	if _, err := r.Register(RegisterRequest{SiteID: "../escape", Version: "v1", Script: "x"}); err != ErrInvalidSite {
		t.Fatalf("site validation = %v", err)
	}
	if _, err := r.Register(RegisterRequest{SiteID: "demo", Version: "v1", EntryPoint: "../run", Script: "x"}); err != ErrInvalidEntry {
		t.Fatalf("entry validation = %v", err)
	}
	if _, err := r.Register(RegisterRequest{SiteID: "demo", Version: "v1", SHA256: "deadbeef", Script: "x"}); err != ErrIntegrity {
		t.Fatalf("hash validation = %v", err)
	}
	if _, err := r.Register(RegisterRequest{SiteID: "demo", Version: "v1", Script: "x"}); err != nil {
		t.Fatal(err)
	}
	manifestPath := filepath.Join(r.root, "demo", "versions", "v1", "manifest.json")
	if err := os.WriteFile(manifestPath, []byte(`{"site_id":"demo","version":"v1","entrypoint":"checkin","sha256":"bad","size":1}`), 0600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := r.Read("demo", "v1"); err != ErrIntegrity {
		t.Fatalf("tamper error = %v", err)
	}
}
