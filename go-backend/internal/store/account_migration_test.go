package store

import (
	"bytes"
	"errors"
	"os"
	"testing"

	"newapi-manager/internal/model"
)

func TestAgentRouterMigrationResumesAfterBackup(t *testing.T) {
	repo := New(t.TempDir())
	raw := []byte("[{ \"name\": \"旧账号\", \"username\": \"old\", \"password\": \"fixture\" }]\n")
	for _, name := range []string{legacyAgentRouter, archivedAgentRouter} {
		if err := os.WriteFile(repo.path(name), raw, 0600); err != nil {
			t.Fatal(err)
		}
	}
	canonical := SiteAccountsFile("agentrouter")
	existing := []model.Account{{Name: "已配置", Auth: "login", Username: "new", Password: "existing"}}
	if err := repo.Write(canonical, existing); err != nil {
		t.Fatal(err)
	}
	if err := repo.MigrateAccounts(); err != nil {
		t.Fatal(err)
	}
	site, migrated, err := repo.Resolve("site:agentrouter:1")
	if err != nil || !site.UseProxy || site.CheckinProviderID() != "agentrouter" || migrated.Auth != "login" || migrated.Username != "old" {
		t.Fatalf("migration did not recover: site %q, auth %q, username %q, error %v", site.ID, migrated.Auth, migrated.Username, err)
	}
	if saved, err := os.ReadFile(repo.path(archivedAgentRouter)); err != nil || !bytes.Equal(raw, saved) {
		t.Fatalf("backup changed: %v", err)
	}
	if _, err := os.Stat(repo.path(legacyAgentRouter)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("old active file remains: %v", err)
	}
	accounts, err := repo.Accounts(site)
	if err != nil || len(accounts) != 2 || accounts[0].Username != "new" {
		t.Fatalf("existing account was not preserved: %v", err)
	}
	if err := repo.Write(canonical, existing); err != nil {
		t.Fatal(err)
	}
	version := repo.Version()
	if err := repo.MigrateAccounts(); err != nil {
		t.Fatal(err)
	}
	if repo.Version() != version {
		t.Fatal("restart wrote migration data again")
	}
}
