package server

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func maintenanceJWT(exp int64) string {
	claims, _ := json.Marshal(map[string]int64{"exp": exp})
	return "header." + base64.RawURLEncoding.EncodeToString(claims) + ".signature"
}

func TestSessionMaintenanceAutomaticallyRefreshesNearExpirySub2APIJWT(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	now := time.Now()
	oldAccess := maintenanceJWT(now.Add(time.Minute).Unix())
	nextAccess := maintenanceJWT(now.Add(time.Hour).Unix())
	var refreshCalls atomic.Int32
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/refresh":
			refreshCalls.Add(1)
			var payload map[string]string
			_ = json.NewDecoder(r.Body).Decode(&payload)
			if payload["refresh_token"] != "fixture-refresh-old" || r.Header.Get("Authorization") != "Bearer "+oldAccess {
				t.Errorf("refresh request does not use the configured Sub2API session")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"access_token": nextAccess, "refresh_token": "fixture-refresh-next", "expires_in": 3600}})
		case "/api/v1/auth/me":
			if r.Header.Get("Authorization") != "Bearer "+nextAccess {
				t.Errorf("identity check did not use refreshed JWT")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "sub@example.test"}})
		default:
			t.Errorf("unexpected request path %s", r.URL.Path)
		}
	}))
	defer upstream.Close()

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "sub", System: "sub2api", Label: "Sub2API", Domain: upstream.URL, Tier: "paid", Concurrency: 1, QuotaPerUnit: 1, AccountsFile: "sub_accounts.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	account := model.Account{
		Name: "sub-user", Auth: "session", UserID: "7", Email: "sub@example.test",
		UpstreamSessionToken: oldAccess, UpstreamRefreshToken: "fixture-refresh-old",
		UpstreamSessionExpiresAt: now.Add(time.Minute).Unix(),
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	if err := s.runSessionRenewalScan(context.Background(), now); err != nil {
		t.Fatal(err)
	}
	accounts, err := s.Repo.Accounts(site)
	if err != nil || len(accounts) != 1 || accounts[0].UpstreamSessionToken != nextAccess || accounts[0].UpstreamRefreshToken != "fixture-refresh-next" {
		t.Fatalf("automatic session renewal did not persist rotated pair: %#v err=%v", accounts, err)
	}
	if refreshCalls.Load() != 1 {
		t.Fatalf("refresh requests = %d, want 1", refreshCalls.Load())
	}
	status := s.sessionMaintenanceSnapshot()
	if len(status.Accounts) != 1 || status.Accounts[0].Status != "valid" || status.Accounts[0].ExpiresAt == nil || *status.Accounts[0].ExpiresAt <= now.Unix() {
		t.Fatalf("session maintenance status = %#v", status)
	}
}

func TestSessionMaintenanceRefreshesUnknownExpiryAfterIdentityRejectsJWT(t *testing.T) {
	oldAccess := "opaque-old-access"
	nextAccess := "opaque-new-access"
	var refreshCalls atomic.Int32
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/me":
			if r.Header.Get("Authorization") == "Bearer "+oldAccess {
				w.WriteHeader(http.StatusUnauthorized)
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 401, "message": "expired"})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "sub@example.test"}})
		case "/api/v1/auth/refresh":
			refreshCalls.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["refresh_token"] != "fixture-refresh-old" {
				t.Errorf("refresh token did not match configured session")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"access_token": nextAccess, "refresh_token": "fixture-refresh-next", "expires_in": 3600}})
		default:
			t.Errorf("unexpected request path %s", r.URL.Path)
		}
	}))
	defer upstream.Close()

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "sub", System: "sub2api", Label: "Sub2API", Domain: upstream.URL, Tier: "paid", Concurrency: 1, QuotaPerUnit: 1, AccountsFile: "sub_accounts.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{{
		Name: "sub-user", Auth: "session", UserID: "7", Email: "sub@example.test",
		UpstreamSessionToken: oldAccess, UpstreamRefreshToken: "fixture-refresh-old",
	}}); err != nil {
		t.Fatal(err)
	}
	if err := s.runSessionRenewalScan(context.Background(), time.Now()); err != nil {
		t.Fatal(err)
	}
	accounts, err := s.Repo.Accounts(site)
	if err != nil || accounts[0].UpstreamSessionToken != nextAccess || accounts[0].UpstreamRefreshToken != "fixture-refresh-next" {
		t.Fatalf("session with unknown expiry was not recovered after identity rejection: %#v err=%v", accounts, err)
	}
	if refreshCalls.Load() != 1 {
		t.Fatalf("refresh calls = %d, want 1", refreshCalls.Load())
	}
}

func TestSessionMaintenanceSkipsStaticSub2APISessionAndPasswordlessNewAPI(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Errorf("static or PAT accounts must not be sent to session maintenance: %s", r.URL.Path)
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer server.Close()
	s := New(t.TempDir(), "")
	defer s.Close()
	sites := []model.Site{
		{ID: "sub", System: "sub2api", Label: "Sub", Domain: server.URL, Tier: "paid", Concurrency: 1, QuotaPerUnit: 1, AccountsFile: "sub_accounts.json"},
		{ID: "new", System: "newapi", Label: "New", Domain: server.URL, Tier: "paid", Concurrency: 1, QuotaPerUnit: 500000, AccountsFile: "new_accounts.json"},
	}
	if err := s.Repo.Write("newapi_sites.json", sites); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("sub_accounts.json", []model.Account{
		{Name: "static", Auth: "session", UserID: "7", UpstreamSessionToken: "opaque-static-jwt"},
		{Name: "password", Auth: "password", Email: "user@example.test", Password: "fixture-password"},
	}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("new_accounts.json", []model.Account{{Name: "pat", Auth: "token", UserID: "8", AccessToken: "fixture-pat"}}); err != nil {
		t.Fatal(err)
	}
	if err := s.runSessionRenewalScan(context.Background(), time.Now()); err != nil {
		t.Fatal(err)
	}
	if len(s.sessionMaintenanceSnapshot().Accounts) != 0 {
		t.Fatalf("unsupported sessions entered the automatic-renewal set: %#v", s.sessionMaintenanceSnapshot())
	}
}

func TestSessionMaintenanceStartsOneRecurringWorkerAndStopsWithServer(t *testing.T) {
	s := New(t.TempDir(), "")
	if err := s.StartSessionMaintenance(); err != nil {
		t.Fatal(err)
	}
	if err := s.StartSessionMaintenance(); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if s.sessionMaintenanceSnapshot().LastScanAt > 0 {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	snapshot := s.sessionMaintenanceSnapshot()
	if !snapshot.Enabled || snapshot.LastScanAt == 0 {
		t.Fatalf("background session renewal did not start: %#v", snapshot)
	}
	s.Close()
	if s.sessionScheduler.Running(sessionRenewalTaskName) {
		t.Fatal("background session renewal worker survived server close")
	}
}

func TestSessionMaintenanceKeepsPreviousStatusWhenAccountFileIsUnreadable(t *testing.T) {
	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "sub", System: "sub2api", Label: "Sub", Domain: "https://sub.invalid", Tier: "paid", Concurrency: 1, QuotaPerUnit: 1, AccountsFile: "sub_accounts.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	account := model.Account{
		Name: "sub-user", Auth: "session", UserID: "7", UpstreamSessionToken: maintenanceJWT(time.Now().Add(time.Hour).Unix()),
		UpstreamRefreshToken: "fixture-refresh", UpstreamSessionExpiresAt: time.Now().Add(time.Hour).Unix(),
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	if err := s.runSessionRenewalScan(context.Background(), time.Now()); err != nil {
		t.Fatal(err)
	}
	before := s.sessionMaintenanceSnapshot()
	if len(before.Accounts) != 1 {
		t.Fatalf("initial renewal status = %#v", before)
	}
	if err := os.WriteFile(s.Repo.AccountsFile(site), []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := s.runSessionRenewalScan(context.Background(), time.Now()); err != nil {
		t.Fatal(err)
	}
	after := s.sessionMaintenanceSnapshot()
	if len(after.Accounts) != 1 || after.Accounts[0].Ref != before.Accounts[0].Ref {
		t.Fatalf("transient unreadable account file cleared renewal status: %#v", after)
	}
}

func TestSessionMaintenanceStatusNeverExposesRefreshCredentials(t *testing.T) {
	oldUser := os.Getenv("AUTH_USERNAME")
	defer os.Setenv("AUTH_USERNAME", oldUser)
	_ = os.Setenv("AUTH_USERNAME", "admin")
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")
	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "sub", System: "sub2api", Label: "Sub", Domain: "http://127.0.0.1:1", Tier: "paid", Concurrency: 1, QuotaPerUnit: 1, AccountsFile: "sub_accounts.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{{
		Name: "account", Auth: "session", UserID: "7", UpstreamSessionToken: maintenanceJWT(time.Now().Add(time.Hour).Unix()),
		UpstreamRefreshToken: "secret-refresh-token", UpstreamSessionExpiresAt: time.Now().Add(time.Hour).Unix(),
	}}); err != nil {
		t.Fatal(err)
	}
	if err := s.runSessionRenewalScan(context.Background(), time.Now()); err != nil {
		t.Fatal(err)
	}
	route := s.Handler()
	req := httptest.NewRequest(http.MethodGet, "/api/auth/sessions/automatic", nil)
	req.Header.Set("Authorization", "Bearer "+authSessionTestToken(t, s))
	rec := httptest.NewRecorder()
	route.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("automatic session status returned HTTP %d: %s", rec.Code, rec.Body.String())
	}
	if strings.Contains(rec.Body.String(), "secret-refresh-token") {
		t.Fatalf("automatic renewal status exposed a refresh token: %s", rec.Body.String())
	}
	var response struct {
		Automatic sessionMaintenanceSnapshot `json:"automatic"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &response); err != nil || len(response.Automatic.Accounts) != 1 || response.Automatic.Accounts[0].Status != "scheduled" {
		t.Fatalf("automatic renewal status response = %#v err=%v", response, err)
	}
}
