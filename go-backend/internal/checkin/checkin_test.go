package checkin

import (
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

func testRepo(t *testing.T, site model.Site, accounts []model.Account) *store.Repository {
	t.Helper()
	repo := store.New(t.TempDir())
	if err := repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	return repo
}

func waitState(t *testing.T, svc *Service, id string, want string) map[string]any {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		st := svc.Status(id)
		if accounts, ok := st["accounts"].(map[string]any); ok {
			if rec, ok := accounts["a"].(map[string]any); ok && rec["status"] == want && st["running"] == false {
				return st
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("status did not become %s: %#v", want, svc.Status(id))
	return nil
}
