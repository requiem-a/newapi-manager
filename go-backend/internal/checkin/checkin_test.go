package checkin

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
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
		st := svc.Status("site", id)
		if accounts, ok := st["accounts"].(map[string]any); ok {
			if rec, ok := accounts["a"].(map[string]any); ok && rec["status"] == want && st["running"] == false {
				return st
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("status did not become %s: %#v", want, svc.Status("site", id))
	return nil
}

func TestStartPersistsSignedResult(t *testing.T) {
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Method == http.MethodGet && r.URL.Path == "/api/status" {
			_, _ = w.Write([]byte(`{"success":true,"data":{"turnstile_check":false}}`))
			return
		}
		_, _ = w.Write([]byte(`{"success":true,"message":"签到成功"}`))
	}))
	defer h.Close()
	site := model.Site{ID: "demo", Domain: h.URL, SignInPath: "/api/user/checkin", StatusPath: "/api/status", AccountsFile: "demo_accounts.json"}
	repo := testRepo(t, site, []model.Account{{Name: "a", Auth: "token", AccessToken: "pat", UserID: "u1"}})
	up := upstream.New(repo, "")
	svc := New(repo, up)
	if _, err := svc.Start(context.Background(), "site", "demo", "fast"); err != nil {
		t.Fatal(err)
	}
	st := waitState(t, svc, "demo", statusSigned)
	if st["running"] != false {
		t.Fatalf("run should finish: %#v", st)
	}
	var disk map[string]any
	if err := repo.Read(repo.StateFile(site), &disk); err != nil {
		t.Fatal(err)
	}
	if disk["running"] != false {
		t.Fatalf("running marker persisted: %#v", disk)
	}
}

func TestTurnstileRunBecomesManualWithoutPost(t *testing.T) {
	posts := 0
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Method == http.MethodPost {
			posts++
		}
		_, _ = w.Write([]byte(`{"success":true,"data":{"turnstile_check":true,"turnstile_site_key":"k"}}`))
	}))
	defer h.Close()
	site := model.Site{ID: "manual", Domain: h.URL, SignInPath: "/api/user/checkin", StatusPath: "/api/status", AccountsFile: "manual_accounts.json"}
	repo := testRepo(t, site, []model.Account{{Name: "a", Auth: "cookie", APIUser: "u1"}})
	svc := New(repo, upstream.New(repo, ""))
	if _, err := svc.Start(context.Background(), "site", "manual", "fast"); err != nil {
		t.Fatal(err)
	}
	waitState(t, svc, "manual", statusManual)
	if posts != 0 {
		t.Fatalf("turnstile flow must not replay checkin POST: %d", posts)
	}
}
