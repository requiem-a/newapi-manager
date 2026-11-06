package store

import (
	"os"
	"path/filepath"
	"testing"

	"newapi-manager/internal/model"
)

func TestRepositoryResolveSiteAndLegacyRefs(t *testing.T) {
	root := t.TempDir()
	r := New(root)
	s := model.Site{ID: "demo", Label: "Demo", Domain: "https://demo.test"}
	if err := r.Write("newapi_sites.json", []model.Site{s}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("demo_accounts.json", []model.Account{{Name: "alice", Auth: "token", UserID: "u1", AccessToken: "pat"}}); err != nil {
		t.Fatal(err)
	}
	gotSite, got, err := r.Resolve("site:demo:0")
	if err != nil || gotSite.ID != "demo" || got.Name != "alice" || got.Identity() != "u1" {
		t.Fatalf("resolve site ref: %#v %#v %v", gotSite, got, err)
	}
	if err := r.Write("new_accounts_config.json", map[string]any{"accounts": []model.Account{{Name: "legacy", AccessToken: "pat", UserID: "u2"}}}); err != nil {
		t.Fatal(err)
	}
	_, legacy, err := r.Resolve("token:0")
	if err != nil || legacy.Name != "legacy" || legacy.Auth != "token" {
		t.Fatalf("resolve legacy ref: %#v %v", legacy, err)
	}
	if _, err := os.Stat(filepath.Join(root, "newapi_sites.json")); err != nil {
		t.Fatal(err)
	}
}
