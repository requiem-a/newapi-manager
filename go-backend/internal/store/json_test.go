package store

import (
	"os"
	"path/filepath"
	"strings"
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

func TestPythonAccountAuthDefaultsRespectConfigurationBucket(t *testing.T) {
	r := New(t.TempDir())
	if err := r.Write("newapi_sites.json", []map[string]any{{"id": "old", "label": "Old", "domain": "https://example.invalid"}}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("old_accounts.json", []map[string]any{{"name": "site", "access_token": "fake", "user_id": "1"}}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("saved_config.json", map[string]any{"accounts": []map[string]any{{"name": "cookie", "api_user": "2", "cookies": map[string]string{"session": "fake"}}}}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("agentrouter_accounts.json", []map[string]any{{"name": "login", "username": "u", "password": "fake"}}); err != nil {
		t.Fatal(err)
	}
	for ref, want := range map[string]string{"site:old:0": "token", "cookie:0": "cookie", "login:0": "login"} {
		_, account, err := r.Resolve(ref)
		if err != nil {
			t.Fatal(err)
		}
		if account.Auth != want {
			t.Errorf("%s auth=%q want %q", ref, account.Auth, want)
		}
	}
	// Reading supplies protocol defaults without rewriting the original JSON.
	data, err := os.ReadFile(filepath.Join(r.Root, "old_accounts.json"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), `"auth"`) {
		t.Fatal("read unexpectedly rewrote original account file")
	}
}
