package plugins

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/checkin"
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

func waitState(t *testing.T, svc *checkin.Service, id string, want string) map[string]any {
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
	site := model.Site{ID: "demo", Domain: h.URL, SignInPath: "/api/user/checkin", StatusPath: "/api/status", AccountsFile: "accounts/demo.json"}
	repo := testRepo(t, site, []model.Account{{Name: "a", Auth: "token", AccessToken: "pat", UserID: "u1"}})
	up := upstream.New(repo, "")
	svc := checkin.New(repo, up)
	t.Cleanup(svc.Close)
	t.Cleanup(up.Close)
	if err := RegisterAll(svc.Providers(), checkin.Deps{HTTP: up}); err != nil {
		t.Fatal(err)
	}
	if _, err := svc.Start("demo", "fast"); err != nil {
		t.Fatal(err)
	}
	st := waitState(t, svc, "demo", "signed")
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
	var posts atomic.Int32
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Method == http.MethodPost {
			posts.Add(1)
		}
		_, _ = w.Write([]byte(`{"success":true,"data":{"turnstile_check":true,"turnstile_site_key":"k"}}`))
	}))
	defer h.Close()
	site := model.Site{ID: "manual", Domain: h.URL, SignInPath: "/api/user/checkin", StatusPath: "/api/status", AccountsFile: "accounts/manual.json"}
	repo := testRepo(t, site, []model.Account{{Name: "a", Auth: "cookie", APIUser: "u1"}})
	client := upstream.New(repo, "")
	svc := checkin.New(repo, client)
	t.Cleanup(svc.Close)
	t.Cleanup(client.Close)
	if err := RegisterAll(svc.Providers(), checkin.Deps{HTTP: client}); err != nil {
		t.Fatal(err)
	}
	if _, err := svc.Start("manual", "fast"); err != nil {
		t.Fatal(err)
	}
	waitState(t, svc, "manual", "manual")
	if posts.Load() != 0 {
		t.Fatalf("turnstile flow must not replay checkin POST: %d", posts.Load())
	}
}

func TestNewAPIReconcilesOnlyWithReadOnlyStatus(t *testing.T) {
	cases := []struct {
		name, status, info   string
		mode                 string
		human                bool
		wantStatus           string
		wantPosts, wantReads int32
	}{
		{name: "already after unknown response", info: `{"success":true,"data":{"stats":{"checked_in_today":true}}}`, wantStatus: "already", wantPosts: 1, wantReads: 1},
		{name: "pending after unknown response", info: `{"success":true,"data":{"stats":{"checked_in_today":false}}}`, wantStatus: "failed", wantPosts: 1, wantReads: 1},
		{name: "unknown after unknown response", info: `{"success":true,"data":{"stats":{"checked_in_today":"false"}}}`, wantStatus: "manual", wantPosts: 1, wantReads: 1},
		{name: "graphic challenge declared without Turnstile flag", status: `{"success":true,"data":{"checkin_captcha_enabled":true}}`, wantStatus: "manual"},
		{name: "verification challenge response", human: true, wantStatus: "manual", wantPosts: 1},
		{name: "explicit manual browser mode", mode: "browser", wantStatus: "manual"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			var posts, reads atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/api/status" {
					status := tc.status
					if status == "" {
						status = `{"success":true,"data":{"turnstile_check":false}}`
					}
					_, _ = w.Write([]byte(status))
					return
				}
				if r.URL.Path != "/api/user/checkin" {
					t.Errorf("unexpected endpoint %q", r.URL.Path)
					w.WriteHeader(http.StatusNotFound)
					return
				}
				if r.Method == http.MethodGet {
					reads.Add(1)
					_, _ = w.Write([]byte(tc.info))
					return
				}
				posts.Add(1)
				if tc.human {
					w.Header().Set("Cf-Mitigated", "challenge")
					w.WriteHeader(http.StatusForbidden)
					return
				}
				w.WriteHeader(http.StatusBadGateway)
			}))
			defer server.Close()
			client := upstream.New(nil, "")
			defer client.Close()
			p := newAPI{client}
			got, err := p.Checkin(context.Background(), model.Site{ID: "demo", Domain: server.URL, CheckinMode: tc.mode}, model.Account{Auth: "token", UserID: "1", AccessToken: "fixture"})
			if err != nil || got.Status != tc.wantStatus || posts.Load() != tc.wantPosts || reads.Load() != tc.wantReads {
				t.Fatalf("check-in = %#v, error = %v, POST/GET = %d/%d", got, err, posts.Load(), reads.Load())
			}
		})
	}
}
