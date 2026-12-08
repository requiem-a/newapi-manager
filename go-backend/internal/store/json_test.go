package store

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"newapi-manager/internal/model"
)

func TestRepositoryResolvesOnlySiteRefs(t *testing.T) {
	root := t.TempDir()
	r := New(root)
	s := model.Site{ID: "demo", Label: "Demo", Domain: "https://demo.test"}
	if err := r.Write("newapi_sites.json", []model.Site{s}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("accounts/demo.json", []model.Account{{Name: "alice", UserID: "u1", AccessToken: "pat"}}); err != nil {
		t.Fatal(err)
	}
	gotSite, got, err := r.Resolve("site:demo:0")
	if err != nil || gotSite.ID != "demo" || got.Name != "alice" || got.Identity() != "u1" || got.Auth != "token" {
		t.Fatalf("resolve site ref: %#v %#v %v", gotSite, got, err)
	}
	for _, ref := range []string{"token:0", "cookie:0", "login:0", "site:demo:18446744073709551616"} {
		if _, _, err := r.Resolve(ref); err == nil {
			t.Errorf("accepted invalid ref %s", ref)
		}
	}
	if _, err := os.Stat(filepath.Join(root, "newapi_sites.json")); err != nil {
		t.Fatal(err)
	}
}

func TestUpdateAccountsPreservesOtherAccountsWhileRotatingSession(t *testing.T) {
	r := New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", AccountsFile: "sub_accounts.json"}
	accounts := []model.Account{
		{Name: "refreshing", Auth: "session", UserID: "7", UpstreamSessionToken: "old-access", UpstreamRefreshToken: "old-refresh"},
		{Name: "edited", Auth: "session", UserID: "8", UpstreamSessionToken: "edited-access"},
	}
	if err := r.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}

	// Simulate a user save immediately before the refresh lifecycle acquires the
	// repository update lock. The lifecycle must read the current array and keep
	// unrelated edits when it changes the matching session pair.
	accounts[1].Name = "edited-by-user"
	accounts[1].UpstreamSessionToken = "new-user-session"
	if err := r.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	if err := r.UpdateAccounts(site, func(current []model.Account) error {
		for i := range current {
			if current[i].Name == "refreshing" && current[i].UpstreamRefreshToken == "old-refresh" {
				current[i].UpstreamSessionToken = "new-access"
				current[i].UpstreamRefreshToken = "new-refresh"
				return nil
			}
		}
		return os.ErrNotExist
	}); err != nil {
		t.Fatal(err)
	}
	got, err := r.Accounts(site)
	if err != nil {
		t.Fatal(err)
	}
	if got[0].UpstreamSessionToken != "new-access" || got[0].UpstreamRefreshToken != "new-refresh" {
		t.Fatalf("session pair not rotated: %#v", got[0])
	}
	if got[1].Name != "edited-by-user" || got[1].UpstreamSessionToken != "new-user-session" {
		t.Fatalf("concurrent user edit was lost: %#v", got[1])
	}
}

func TestUpdateAccountsRejectsStaleRefreshWithoutWriting(t *testing.T) {
	r := New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", AccountsFile: "sub_accounts.json"}
	if err := r.Write(site.AccountsFile, []model.Account{{Name: "edited", Auth: "session", UserID: "7", UpstreamRefreshToken: "user-updated-refresh"}}); err != nil {
		t.Fatal(err)
	}
	err := r.UpdateAccounts(site, func(current []model.Account) error {
		if current[0].UpstreamRefreshToken != "old-refresh" {
			return errors.New("refresh credentials changed during rotation")
		}
		current[0].UpstreamRefreshToken = "new-refresh"
		return nil
	})
	if err == nil {
		t.Fatal("stale refresh overwrote a newer user credential")
	}
	got, readErr := r.Accounts(site)
	if readErr != nil || got[0].UpstreamRefreshToken != "user-updated-refresh" {
		t.Fatalf("stale refresh changed the file: %#v err=%v", got, readErr)
	}
}

func TestWriteBatchRollsBackPriorReplacementsWhenLaterRenameFails(t *testing.T) {
	r := New(t.TempDir())
	if err := r.Write("a.json", map[string]string{"value": "old-a"}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("b.json", map[string]string{"value": "old-b"}); err != nil {
		t.Fatal(err)
	}
	version := r.Version()
	r.renameBatchFile = func(source, destination string) error {
		if strings.HasPrefix(filepath.Base(source), ".api-manager-batch-stage-") && filepath.Base(destination) == "b.json" {
			return errors.New("injected replacement failure")
		}
		return os.Rename(source, destination)
	}
	if err := r.WriteBatch(map[string]any{
		"a.json": map[string]string{"value": "new-a"},
		"b.json": map[string]string{"value": "new-b"},
	}); err == nil || !strings.Contains(err.Error(), "injected replacement failure") {
		t.Fatalf("WriteBatch error = %v", err)
	}
	for name, want := range map[string]string{"a.json": "old-a", "b.json": "old-b"} {
		var got map[string]string
		if err := r.Read(name, &got); err != nil {
			t.Fatal(err)
		}
		if got["value"] != want {
			t.Errorf("%s value=%q want %q", name, got["value"], want)
		}
	}
	if r.Version() != version {
		t.Fatalf("failed batch changed repository version from %d to %d", version, r.Version())
	}
}

func TestWriteBatchRejectsPathOutsideRepository(t *testing.T) {
	r := New(t.TempDir())
	outside := filepath.Join(t.TempDir(), "outside.json")
	if err := r.WriteBatch(map[string]any{outside: map[string]string{"secret": "fixture"}}); err == nil {
		t.Fatal(fmt.Sprintf("WriteBatch accepted target outside its data directory: %s", outside))
	}
	if _, err := os.Stat(outside); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("outside target was created: %v", err)
	}
}

func TestWriteBatchAtVersionRejectsConcurrentRepositoryChanges(t *testing.T) {
	r := New(t.TempDir())
	if err := r.Write("accounts.json", []map[string]string{{"name": "existing"}}); err != nil {
		t.Fatal(err)
	}
	expectedVersion := r.Version()
	if err := r.Write("accounts.json", []map[string]string{{"name": "edited by user"}}); err != nil {
		t.Fatal(err)
	}
	if err := r.WriteBatchAtVersion(expectedVersion, map[string]any{
		"sites.json": []map[string]string{{"id": "imported"}},
	}); err == nil {
		t.Fatal("stale batch write replaced data after a concurrent repository update")
	}
	if _, err := os.Stat(filepath.Join(r.Root, "sites.json")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("stale batch created sites file: %v", err)
	}
}
