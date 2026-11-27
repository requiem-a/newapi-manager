package upstream

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

func TestSub2APIBalanceUsesSessionAndActualDollarCost(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fixture-session" || r.Header.Get("New-Api-User") != "" || r.Header.Get("Cookie") != "" {
			t.Errorf("wrong management credentials: %v", r.Header)
		}
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/me":
			data = map[string]any{"id": 7, "email": "user@example.test", "balance": 12.34}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 2.125, "total_cost": 99.0}
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
			w.WriteHeader(404)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	a := model.Account{Name: "sub-user", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session", AccessToken: "must-not-send", Cookies: map[string]string{"session": "must-not-send"}}
	result, err := c.Query(context.Background(), site, a)
	if err != nil || result["success"] != true || result["quota"] != 12.34 || result["used"] != 2.125 {
		t.Fatalf("result=%v err=%v", result, err)
	}
}

func fakeJWTWithExpiry(expiresAt int64) string {
	payload, _ := json.Marshal(map[string]any{"exp": expiresAt})
	return "header." + base64.RawURLEncoding.EncodeToString(payload) + ".signature"
}

func TestSub2APIRefreshSessionRotatesAndPersistsValidatedPair(t *testing.T) {
	now := time.Now()
	oldAccess := fakeJWTWithExpiry(now.Add(-time.Minute).Unix())
	nextAccess := fakeJWTWithExpiry(now.Add(time.Hour).Unix())
	var refreshCalls, identityCalls, operationCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/refresh":
			refreshCalls.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["refresh_token"] != "fixture-refresh-old" || r.Header.Get("Authorization") != "Bearer "+oldAccess {
				t.Errorf("refresh request did not use the old session pair")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"access_token": nextAccess, "refresh_token": "fixture-refresh-next", "expires_in": 3600}})
		case "/api/v1/auth/me":
			identityCalls.Add(1)
			if r.Header.Get("Authorization") != "Bearer "+nextAccess {
				t.Errorf("identity check did not use the rotated JWT")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		case "/api/v1/test":
			operationCalls.Add(1)
			if r.Header.Get("Authorization") != "Bearer "+nextAccess {
				t.Errorf("protected request did not use the rotated JWT")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"ok": true}})
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{
		Name: "sub-user", Auth: "session", Email: "user@example.test", UserID: "7",
		UpstreamSessionToken: oldAccess, UpstreamRefreshToken: "fixture-refresh-old",
		UpstreamSessionExpiresAt: now.Add(-time.Minute).Unix(),
	}
	if err := repo.Write(site.AccountsFile, []model.Account{account, {Name: "other", Auth: "session", UserID: "8", UpstreamSessionToken: "other-session"}}); err != nil {
		t.Fatal(err)
	}
	c := New(repo, "")
	defer c.Close()
	if _, err := c.Request(context.Background(), site, account, http.MethodGet, "/api/v1/test", nil); err != nil {
		t.Fatal(err)
	}
	if refreshCalls.Load() != 1 || identityCalls.Load() != 1 || operationCalls.Load() != 1 {
		t.Fatalf("refresh=%d identity=%d operation=%d", refreshCalls.Load(), identityCalls.Load(), operationCalls.Load())
	}
	accounts, err := repo.Accounts(site)
	if err != nil {
		t.Fatal(err)
	}
	if accounts[0].UpstreamSessionToken != nextAccess || accounts[0].UpstreamRefreshToken != "fixture-refresh-next" || accounts[0].UpstreamSessionExpiresAt <= now.Unix() {
		t.Fatalf("rotated pair not persisted: %#v", accounts[0])
	}
	if accounts[0].AccessToken != "" || accounts[1].UpstreamSessionToken != "other-session" {
		t.Fatalf("refresh changed unrelated credentials: %#v", accounts)
	}
	stored, err := os.ReadFile(filepath.Join(repo.Root, site.AccountsFile))
	if err != nil || !strings.Contains(string(stored), "upstream_refresh_token") {
		t.Fatalf("refresh token was not saved in its distinct field: %v", err)
	}
}

func TestExplicitRefreshDoesNotReuseCurrentCachedSession(t *testing.T) {
	oldAccess := fakeJWTWithExpiry(time.Now().Add(5 * time.Minute).Unix())
	nextAccess := fakeJWTWithExpiry(time.Now().Add(time.Hour).Unix())
	var refreshCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/refresh":
			refreshCalls.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"access_token": nextAccess, "refresh_token": "next-refresh", "expires_in": 3600}})
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "session", UserID: "7", Email: "user@example.test", UpstreamSessionToken: oldAccess, UpstreamRefreshToken: "old-refresh", UpstreamSessionExpiresAt: time.Now().Add(5 * time.Minute).Unix()}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := New(repo, "")
	defer client.Close()
	key := subBinding(site, account)
	client.subSessions[key] = subSession{token: oldAccess, refreshToken: "old-refresh", expires: time.Now().Add(5 * time.Minute)}

	status, err := client.RefreshAuthentication(context.Background(), site, account)
	if err != nil || !status.Valid || status.Status != AuthStateValid || refreshCalls.Load() != 1 {
		t.Fatalf("explicit refresh status=%#v refreshes=%d err=%v", status, refreshCalls.Load(), err)
	}
	accounts, err := repo.Accounts(site)
	if err != nil || accounts[0].UpstreamSessionToken != nextAccess || accounts[0].UpstreamRefreshToken != "next-refresh" {
		t.Fatalf("explicit refresh did not rotate stored credentials: %#v err=%v", accounts, err)
	}
}

func TestSub2APIRefreshSessionRejectsIdentityMismatchWithoutPersisting(t *testing.T) {
	oldAccess := fakeJWTWithExpiry(time.Now().Add(-time.Minute).Unix())
	nextAccess := fakeJWTWithExpiry(time.Now().Add(time.Hour).Unix())
	var refreshCalls, operationCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/refresh":
			refreshCalls.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"access_token": nextAccess, "refresh_token": "rotated-secret", "expires_in": 3600}})
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 8, "email": "other@example.test"}})
		case "/api/v1/test":
			operationCalls.Add(1)
			w.WriteHeader(http.StatusOK)
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "session", UserID: "7", Email: "user@example.test", UpstreamSessionToken: oldAccess, UpstreamRefreshToken: "old-refresh", UpstreamSessionExpiresAt: time.Now().Add(-time.Minute).Unix()}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	c := New(repo, "")
	defer c.Close()
	_, err := c.Request(context.Background(), site, account, http.MethodGet, "/api/v1/test", nil)
	if err == nil || strings.Contains(err.Error(), "old-refresh") || strings.Contains(err.Error(), "rotated-secret") {
		t.Fatalf("identity mismatch did not return a sanitized failure: %v", err)
	}
	if refreshCalls.Load() != 1 || operationCalls.Load() != 0 {
		t.Fatalf("refresh=%d protected calls=%d", refreshCalls.Load(), operationCalls.Load())
	}
	accounts, readErr := repo.Accounts(site)
	if readErr != nil || accounts[0].UpstreamSessionToken != oldAccess || accounts[0].UpstreamRefreshToken != "old-refresh" {
		t.Fatalf("mismatched session was persisted: %#v err=%v", accounts, readErr)
	}
}

func TestSub2APIRefreshSessionDoesNotRetryUncertainRotation(t *testing.T) {
	var refreshCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/auth/refresh" {
			refreshCalls.Add(1)
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"message":"fixture-refresh-secret"}`))
			return
		}
		t.Errorf("uncertain rotation must stop before %s", r.URL.Path)
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "session", UserID: "7", UpstreamSessionToken: fakeJWTWithExpiry(time.Now().Add(-time.Minute).Unix()), UpstreamRefreshToken: "fixture-refresh-secret", UpstreamSessionExpiresAt: time.Now().Add(-time.Minute).Unix()}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	c := New(repo, "")
	defer c.Close()
	_, err := c.Request(context.Background(), site, account, http.MethodGet, "/api/v1/test", nil)
	if err == nil || strings.Contains(err.Error(), "fixture-refresh-secret") {
		t.Fatalf("uncertain refresh did not return a sanitized error: %v", err)
	}
	if refreshCalls.Load() != 1 {
		t.Fatalf("uncertain refresh was replayed %d times", refreshCalls.Load())
	}
}

func TestSub2APIMissingJWTExpiryUsesIdentityValidationBeforeRefresh(t *testing.T) {
	var refreshCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/auth/refresh" {
			refreshCalls.Add(1)
			t.Error("session without exp was refreshed before an upstream identity rejection")
		}
		if r.URL.Path == "/api/v1/auth/me" {
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"ok": true}})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	account := model.Account{Name: "sub-user", Auth: "session", UserID: "7", UpstreamSessionToken: "opaque-session", UpstreamRefreshToken: "refresh-secret"}
	if _, err := c.Request(context.Background(), site, account, http.MethodGet, "/api/v1/test", nil); err != nil {
		t.Fatal(err)
	}
	if refreshCalls.Load() != 0 {
		t.Fatal(fmt.Sprintf("unexpected refresh count %d", refreshCalls.Load()))
	}
}

func TestValidateAuthenticationReportsTypedStatelessNewAPICredentials(t *testing.T) {
	for _, test := range []struct {
		name      string
		auth      string
		wantType  AuthType
		checkAuth func(*http.Request) bool
	}{
		{
			name:     "management PAT",
			auth:     "token",
			wantType: AuthTypeManagementPAT,
			checkAuth: func(r *http.Request) bool {
				return r.Header.Get("Authorization") == "Bearer fixture-management-pat" && r.Header.Get("Cookie") == ""
			},
		},
		{
			name:     "New API cookie session",
			auth:     "cookie",
			wantType: AuthTypeNewAPICookie,
			checkAuth: func(r *http.Request) bool {
				return r.Header.Get("Cookie") == "session=fixture-cookie" && r.Header.Get("Authorization") == ""
			},
		},
	} {
		t.Run(test.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if !test.checkAuth(r) {
					t.Errorf("wrong credential transport for %s", test.name)
				}
				if r.Header.Get("new-api-user") != "7" {
					t.Errorf("user identity header=%q", r.Header.Get("new-api-user"))
				}
				_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"id": 7, "quota": 1.0, "used_quota": 0.0}})
			}))
			defer server.Close()
			c := New(nil, "")
			defer c.Close()
			site := model.Site{ID: "newapi", Label: "New API", Domain: server.URL}
			account := model.Account{Name: "account", Auth: test.auth, UserID: "7", AccessToken: "fixture-management-pat", APIUser: "7"}
			if test.auth == "cookie" {
				account.Cookies = map[string]string{"session": "fixture-cookie"}
			}
			status, err := c.ValidateAuthentication(context.Background(), site, account)
			if err != nil || !status.Valid || status.Status != AuthStateValid || status.Type != test.wantType || status.Identity != "7" || status.RefreshSupported {
				t.Fatalf("status=%#v err=%v", status, err)
			}
			serialized, _ := json.Marshal(status)
			if strings.Contains(string(serialized), "fixture-management-pat") || strings.Contains(string(serialized), "fixture-cookie") {
				t.Fatalf("authentication status leaked a credential: %s", serialized)
			}
		})
	}
}

func TestValidateAuthenticationRejectsNewAPIIdentityMismatch(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"id": 8, "quota": 1.0, "used_quota": 0.0}})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	status, err := c.ValidateAuthentication(context.Background(), model.Site{ID: "site", Domain: server.URL}, model.Account{Name: "a", Auth: "token", UserID: "7", AccessToken: "fixture-pat"})
	if err != nil || status.Valid || status.Status != AuthStateInvalid || status.Type != AuthTypeManagementPAT || status.RefreshSupported {
		t.Fatalf("status=%#v err=%v", status, err)
	}
}

func TestSub2APISessionWithoutRefreshReportsNoRenewalSupport(t *testing.T) {
	c := New(nil, "")
	defer c.Close()
	status, err := c.RefreshAuthentication(context.Background(), model.Site{ID: "sub", System: "sub2api"}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session"})
	if err != nil || status.Type != AuthTypeSub2APISession || status.RefreshSupported || status.Status != AuthStateInvalid {
		t.Fatalf("status=%#v err=%v", status, err)
	}
}

func TestSub2APIPrincipalKeepsDecimalUserIDs(t *testing.T) {
	if err := subPrincipal(map[string]any{"id": float64(10000001)}, model.Account{UserID: "10000001"}); err != nil {
		t.Fatal(err)
	}
	if subPrincipal(map[string]any{"id": float64(7.5)}, model.Account{}) == nil {
		t.Fatal("fractional identity accepted")
	}
}

func TestSub2APIRejectsMissingUsageAndNonBooleanSuccessEnvelope(t *testing.T) {
	for _, payload := range []map[string]any{{"code": "0", "data": map[string]any{"total_actual_cost": 3.0}}, {"code": 0, "data": map[string]any{"total_cost": 99.0}}} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/api/v1/auth/me" {
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "balance": 5.0}})
				return
			}
			_ = json.NewEncoder(w).Encode(payload)
		}))
		c := New(nil, "")
		out, _ := c.Query(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{Name: "a", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"})
		if out["success"] == true || out["used"] != nil {
			t.Fatalf("invalid usage accepted: %v", out)
		}
		c.Close()
		server.Close()
	}
}

func TestSub2APIConcurrentLoginWithProxyScopeAndClose(t *testing.T) {
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"now": "original", "all": []string{"original"}})
	}))
	defer controller.Close()
	var logins atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data := map[string]any{"id": 7, "email": "user@example.test", "balance": 1.0}
		switch r.URL.Path {
		case "/api/v1/auth/login":
			logins.Add(1)
			data = map[string]any{"access_token": "session", "expires_in": 3600, "user": data}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 0.5}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	if err := c.ConfigureRotation(RotationConfig{ControllerURL: controller.URL, Group: "g"}); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			out, err := c.Query(ctx, model.Site{ID: "sub", System: "sub2api", Domain: server.URL, UseProxy: true}, model.Account{Name: "a", Auth: "password", Email: "user@example.test", Password: "fixture"})
			if err != nil || out["success"] != true {
				t.Errorf("query %v %v", out, err)
			}
		}()
	}
	wg.Wait()
	if logins.Load() != 1 {
		t.Fatalf("duplicate logins=%d", logins.Load())
	}
	c.Close()
	out, _ := c.Query(context.Background(), model.Site{System: "sub2api", Domain: server.URL}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"})
	if out["success"] == true {
		t.Fatal("request accepted after close")
	}
}

func TestSub2APILoginIsReusedAndChecksPrincipal(t *testing.T) {
	var logins atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/login":
			logins.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["email"] != "user@example.test" || body["password"] != "fixture-password" || r.Header.Get("Authorization") != "" {
				t.Error("incorrect login exchange")
			}
			data = map[string]any{"access_token": "fixture-session", "expires_in": 3600, "user": map[string]any{"id": 7, "email": "user@example.test"}}
		case "/api/v1/auth/me":
			data = map[string]any{"id": 7, "email": "user@example.test", "balance": 3.0}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 1.0}
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	a := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	for i := 0; i < 2; i++ {
		result, _ := c.Query(context.Background(), site, a)
		if result["success"] != true {
			t.Fatal(result)
		}
	}
	if logins.Load() != 1 {
		t.Fatalf("login calls=%d", logins.Load())
	}
	a.UserID = "8"
	result, _ := c.Query(context.Background(), site, a)
	if result["success"] == true {
		t.Fatal("accepted another principal")
	}
}

func TestSub2APIPasswordAuthenticationReportsCachedSessionExpiry(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/login":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
				"access_token": "fixture-access-session", "expires_in": 900,
				"user": map[string]any{"id": 7, "email": "user@example.test"},
			}})
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()
	client := New(nil, "")
	defer client.Close()
	status, err := client.ValidateAuthentication(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{
		Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password", UserID: "7",
	})
	if err != nil || !status.Valid || status.Type != AuthTypeSub2APIPassword || status.ExpiresAt == nil || *status.ExpiresAt <= time.Now().Unix() {
		t.Fatalf("password authentication status=%#v err=%v", status, err)
	}
}
