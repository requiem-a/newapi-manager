package upstream

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/go-rod/rod/lib/launcher"
	"newapi-manager/internal/captchaocr"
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

func TestBeginSub2APILoginPersistsReturnedRefreshPair(t *testing.T) {
	access := fakeJWTWithExpiry(time.Now().Add(time.Hour).Unix())
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/login":
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["email"] != "user@example.test" || body["password"] != "fixture-password" {
				t.Error("login request omitted configured credentials")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
				"access_token": access, "refresh_token": "fixture-refresh-token", "expires_in": 3600,
				"user": map[string]any{"id": 7, "email": "user@example.test"},
			}})
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := New(repo, "")
	defer client.Close()
	result, err := client.BeginSub2APILogin(context.Background(), site, account)
	if err != nil || result.Authentication.Status != AuthStateValid || result.Authentication.Type != AuthTypeSub2APIRefresh || result.Challenge != nil {
		t.Fatalf("login result=%#v err=%v", result, err)
	}
	accounts, err := repo.Accounts(site)
	if err != nil || len(accounts) != 1 || accounts[0].Auth != "session" || accounts[0].UserID != "7" || accounts[0].UpstreamSessionToken != access || accounts[0].UpstreamRefreshToken != "fixture-refresh-token" || accounts[0].Password != "fixture-password" {
		t.Fatalf("login pair not persisted safely: %#v err=%v", accounts, err)
	}
}

func TestSub2APILoginTwoFactorUsesOpaqueSingleUseChallenge(t *testing.T) {
	access := fakeJWTWithExpiry(time.Now().Add(time.Hour).Unix())
	var finishCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/login":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 400, "message": "Two-factor authentication required", "data": map[string]any{
				"temp_token": "upstream-temp-secret", "user_email_masked": "u***@example.test",
			}})
		case "/api/v1/auth/login/2fa":
			finishCalls.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["temp_token"] != "upstream-temp-secret" || body["totp_code"] != "123456" {
				t.Error("TOTP completion request malformed")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
				"access_token": access, "refresh_token": "fixture-refresh-token", "expires_in": 3600,
				"user": map[string]any{"id": 7, "email": "user@example.test"},
			}})
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := New(repo, "")
	defer client.Close()
	started, err := client.BeginSub2APILogin(context.Background(), site, account)
	if err != nil || started.Challenge == nil || started.Challenge.ID == "" || started.Challenge.MaskedEmail != "u***@example.test" {
		t.Fatalf("2FA challenge response=%#v err=%v", started, err)
	}
	serialized, _ := json.Marshal(started)
	for _, secret := range []string{"upstream-temp-secret", "fixture-password", "fixture-refresh-token"} {
		if strings.Contains(string(serialized), secret) {
			t.Fatalf("login start leaked %s", secret)
		}
	}
	status, err := client.CompleteSub2APILogin(context.Background(), started.Challenge.ID, "123456")
	if err != nil || !status.Valid || status.Status != AuthStateValid || finishCalls.Load() != 1 {
		t.Fatalf("2FA result=%#v calls=%d err=%v", status, finishCalls.Load(), err)
	}
	if replay, err := client.CompleteSub2APILogin(context.Background(), started.Challenge.ID, "123456"); err != nil || replay.Status != AuthStateInvalid {
		t.Fatalf("TOTP challenge replay status=%#v err=%v", replay, err)
	}
	if finishCalls.Load() != 1 {
		t.Fatalf("challenge replay called upstream %d times", finishCalls.Load())
	}
}

func TestSub2APILoginTwoFactorWrongCodeKeepsChallengeRetryable(t *testing.T) {
	var twoFactorCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/login":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"requires_2fa": true, "temp_token": "temp"}})
		case "/api/v1/auth/login/2fa":
			twoFactorCalls.Add(1)
			var payload map[string]string
			_ = json.NewDecoder(r.Body).Decode(&payload)
			if payload["totp_code"] == "000000" {
				w.WriteHeader(http.StatusUnauthorized)
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 401, "message": "wrong code"})
				return
			}
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 400, "message": "wrong code"})
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()
	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	if err := client.repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	started, err := client.BeginSub2APILogin(context.Background(), site, account)
	if err != nil || started.Challenge == nil {
		t.Fatalf("start response=%#v err=%v", started, err)
	}
	for attempt := 1; attempt <= 5; attempt++ {
		status, err := client.CompleteSub2APILogin(context.Background(), started.Challenge.ID, "000000")
		if err != nil || status.Valid || status.Status != AuthStateInvalid {
			t.Fatalf("invalid TOTP attempt %d response=%#v err=%v", attempt, status, err)
		}
		if attempt < 5 && status.Message != "两步验证码无效，请检查后重试" {
			t.Fatalf("invalid TOTP attempt %d message=%q", attempt, status.Message)
		}
		if attempt == 5 && status.Message != "两步验证码尝试次数过多，验证已结束，请重新发起登录" {
			t.Fatalf("challenge was not retired at the attempt limit: %#v", status)
		}
	}
	locked, err := client.CompleteSub2APILogin(context.Background(), started.Challenge.ID, "111111")
	if err != nil || locked.Message != "登录验证已过期，请重新发起登录" || twoFactorCalls.Load() != 5 {
		t.Fatalf("TOTP challenge remained reusable after the attempt limit: %#v calls=%d err=%v", locked, twoFactorCalls.Load(), err)
	}
}

func TestSub2APILoginSharesConcurrencyGateAcrossExplicitLogins(t *testing.T) {
	firstRequest := make(chan struct{}, 1)
	secondRequest := make(chan struct{}, 1)
	releaseFirst := make(chan struct{})
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/login":
			call := calls.Add(1)
			if call == 1 {
				firstRequest <- struct{}{}
				<-releaseFirst
			} else {
				secondRequest <- struct{}{}
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
				"access_token": fakeJWTWithExpiry(time.Now().Add(time.Hour).Unix()), "refresh_token": "refresh", "expires_in": 3600,
				"user": map[string]any{"id": 7, "email": "user@example.test"},
			}})
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	firstSite := model.Site{ID: "sub-a", System: "sub2api", Domain: server.URL, AccountsFile: "a.json"}
	secondSite := model.Site{ID: "sub-b", System: "sub2api", Domain: server.URL, AccountsFile: "b.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	for _, site := range []model.Site{firstSite, secondSite} {
		if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
			t.Fatal(err)
		}
	}
	client := New(repo, "")
	defer client.Close()
	firstDone := make(chan struct{})
	go func() {
		defer close(firstDone)
		_, _ = client.BeginSub2APILogin(context.Background(), firstSite, account)
	}()
	select {
	case <-firstRequest:
	case <-time.After(time.Second):
		t.Fatal("first login request did not start")
	}
	secondDone := make(chan struct{})
	go func() {
		defer close(secondDone)
		_, _ = client.BeginSub2APILogin(context.Background(), secondSite, account)
	}()
	select {
	case <-secondRequest:
		close(releaseFirst)
		t.Fatal("concurrent explicit Sub2API login bypassed the shared login gate")
	case <-time.After(50 * time.Millisecond):
	}
	close(releaseFirst)
	select {
	case <-secondRequest:
	case <-time.After(time.Second):
		t.Fatal("second login did not proceed after the shared gate was released")
	}
	select {
	case <-firstDone:
	case <-time.After(time.Second):
		t.Fatal("first login did not finish")
	}
	select {
	case <-secondDone:
	case <-time.After(time.Second):
		t.Fatal("second login did not finish")
	}
}

func TestSub2APILoginFailureReturnsOnlySanitizedCategory(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
		_ = json.NewEncoder(w).Encode(map[string]any{"code": "INVALID_CREDENTIALS", "message": "fixture-secret-password was rejected"})
	}))
	defer server.Close()
	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-secret-password"}
	if err := client.repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	result, err := client.BeginSub2APILogin(context.Background(), site, account)
	if err != nil || result.FailureKind != "credentials_rejected" {
		t.Fatalf("login failure result=%#v err=%v", result, err)
	}
	encoded, _ := json.Marshal(result)
	for _, secret := range []string{"fixture-secret-password", "INVALID_CREDENTIALS"} {
		if strings.Contains(string(encoded), secret) {
			t.Fatalf("login failure response leaked raw data %q", secret)
		}
	}
}

func TestBeginSub2APILoginDoesNotExposeBrowserChallengeSecrets(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 400, "message": "Cloudflare captcha verification required", "data": map[string]any{
			"temp_token": "fixture-browser-secret",
		}})
	}))
	defer server.Close()
	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	result, err := client.BeginSub2APILogin(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{
		Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password",
	})
	if err != nil || result.Authentication.Status != AuthStateManual || result.Challenge != nil || !result.BrowserRequired {
		t.Fatalf("browser challenge result=%#v err=%v", result, err)
	}
	encoded, _ := json.Marshal(result)
	for _, secret := range []string{"fixture-browser-secret", "fixture-password"} {
		if strings.Contains(string(encoded), secret) {
			t.Fatalf("browser challenge response exposed %q", secret)
		}
	}
}

func TestBeginSub2APILoginRoutesHTMLVerificationToBrowser(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html")
		_, _ = io.WriteString(w, "<html><title>Just a moment...</title></html>")
	}))
	defer server.Close()
	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	result, err := client.BeginSub2APILogin(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{
		Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password",
	})
	if err != nil || !result.BrowserRequired || result.Challenge != nil {
		t.Fatalf("HTML verification did not create browser fallback: result=%#v err=%v", result, err)
	}
	if result.ChallengeKind != "browser_verification" {
		t.Fatalf("browser challenge kind=%q", result.ChallengeKind)
	}
}

func TestSub2APIBrowserLoginCapturesOnlyConfiguredAuthResponses(t *testing.T) {
	site := model.Site{ID: "sub", System: "sub2api", Domain: "https://sub.example.test"}
	for _, test := range []struct {
		url     string
		want    string
		matched bool
	}{
		{url: "https://sub.example.test/api/v1/auth/login", want: "login", matched: true},
		{url: "https://sub.example.test/api/v1/auth/login/2fa", want: "login", matched: true},
		{url: "https://sub.example.test/api/v1/auth/me", want: "me", matched: true},
		{url: "https://evil.example.test/api/v1/auth/login", matched: false},
		{url: "https://sub.example.test/api/v1/auth/refresh", matched: false},
	} {
		kind, ok := sub2APIBrowserResponseKind(site, test.url)
		if ok != test.matched || (ok && kind != test.want) {
			t.Fatalf("browser response URL %q kind=%q matched=%v", test.url, kind, ok)
		}
	}
}

func TestSub2APIBrowserLoginParsesOnlySuccessfulSessionAndIdentityResponses(t *testing.T) {
	login, ok := parseSub2APIBrowserLoginResponse(200, []byte(`{"code":0,"data":{"access_token":"access","refresh_token":"refresh","expires_in":3600,"user":{"id":7,"email":"user@example.test"}}}`))
	if !ok || stringValue(login["access_token"]) != "access" || stringValue(login["refresh_token"]) != "refresh" {
		t.Fatalf("successful browser login response rejected: %#v", login)
	}
	if _, ok := parseSub2APIBrowserLoginResponse(200, []byte(`{"code":1,"data":{"access_token":"access","refresh_token":"refresh","user":{"id":7}}}`)); ok {
		t.Fatal("non-zero Sub2API response was accepted")
	}
	if _, ok := parseSub2APIBrowserLoginResponse(200, []byte(`{"code":0,"data":{"access_token":"access","user":{"email":"user@example.test"}}}`)); ok {
		t.Fatal("login response without an identity was accepted")
	}
	user, ok := parseSub2APIBrowserMeResponse(200, []byte(`{"code":0,"data":{"id":7,"email":"user@example.test"}}`))
	if !ok || upstreamIdentity(user["id"]) != "7" {
		t.Fatalf("successful browser identity response rejected: %#v", user)
	}
	if _, ok := parseSub2APIBrowserMeResponse(401, []byte(`{"code":401,"message":"unauthorized"}`)); ok {
		t.Fatal("unauthorized profile response was accepted")
	}
}

func TestSub2APIBrowserLoginFormMustRemainOnConfiguredSite(t *testing.T) {
	site := "https://sub.example.test/panel"
	loginURL, err := sub2APILoginPageURL(site)
	if err != nil {
		t.Fatal(err)
	}
	if !sub2APIBrowserLoginFormAllowed(site, loginURL, loginURL, loginURL) {
		t.Fatal("same-origin login form was rejected")
	}
	for _, test := range []struct {
		pageURL string
		action  string
	}{
		{pageURL: "https://evil.example.test/panel/login", action: loginURL},
		{pageURL: loginURL, action: "https://evil.example.test/collect"},
		{pageURL: "https://sub.example.test/panel/dashboard", action: loginURL},
	} {
		if sub2APIBrowserLoginFormAllowed(site, loginURL, test.pageURL, test.action) {
			t.Fatalf("accepted cross-site or non-login-page form page=%q action=%q", test.pageURL, test.action)
		}
	}
	if got := browserNavigationErrorKind(errors.New("Page.navigate: net::ERR_NAME_NOT_RESOLVED at https://user:password@example.test")); got != "err_name_not_resolved" {
		t.Fatalf("navigation error classification leaked or lost browser error code: %q", got)
	}
}

func TestSub2APIBrowserUsesConfiguredSiteProxyPool(t *testing.T) {
	proxy := "http://127.0.0.1:7890"
	if got := sub2APIBrowserProxy(model.Site{UseProxy: true}, proxy); got != proxy {
		t.Fatalf("proxy-enabled site got browser proxy %q", got)
	}
	if got := sub2APIBrowserProxy(model.Site{UseProxy: false}, proxy); got != "" {
		t.Fatalf("direct site unexpectedly used browser proxy %q", got)
	}
	if got := sub2APIBrowserProxy(model.Site{UseProxy: true}, "  "); got != "" {
		t.Fatalf("empty configured proxy produced browser proxy %q", got)
	}
}

func TestSub2APIBrowserLoginDoesNotSubmitUncertainOCRCandidate(t *testing.T) {
	binary, found := launcher.LookPath()
	if !found {
		t.Skip("no installed Chromium-compatible browser")
	}
	captchaImage := fixtureCaptchaDataURL(t)
	var ocrCalls atomic.Int32
	var prefillCalls atomic.Int32
	var loginCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/login":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = io.WriteString(w, `<html><body>
<form method="post" action="/api/v1/auth/login">
<input type="email" name="email"><input type="password" name="password">
<img alt="验证码" src="`+captchaImage+`"><input id="login-captcha" name="captcha_code">
<button type="submit">登录</button>
</form>
<script>
document.querySelector('#login-captcha').addEventListener('input', (event) => {
  if (event.target.value === '9FYwJH') fetch('/captcha-prefilled', {method: 'POST'});
});
</script></body></html>`)
		case "/captcha-prefilled":
			prefillCalls.Add(1)
			w.WriteHeader(http.StatusNoContent)
		case "/api/v1/auth/login":
			loginCalls.Add(1)
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 400, "message": "bad captcha"})
		case "/favicon.ico":
			w.WriteHeader(http.StatusNoContent)
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()

	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := New(repo, "")
	defer client.Close()
	client.SetSub2APILoginCaptchaRecognizer(testCaptchaRecognizer(func(context.Context, string) (captchaocr.Result, error) {
		ocrCalls.Add(1)
		return captchaocr.Result{Status: "needs_review", Text: "9FYwJH", Confidence: 0.62}, nil
	}))
	challenge, err := client.startSub2APIBrowserLogin(context.Background(), site, account, binary, true)
	if err != nil {
		t.Fatalf("start browser login: %v", err)
	}
	deadline := time.Now().Add(20 * time.Second)
	var latest AuthStatus
	for time.Now().Before(deadline) {
		status, ok := client.Sub2APIBrowserLoginStatus(challenge.ID)
		latest = status
		if ok && strings.Contains(status.Message, "需要核对") && prefillCalls.Load() > 0 {
			client.CancelSub2APIBrowserLogin(challenge.ID)
			client.browserOperations.Wait()
			if status.Status != AuthStateManual || ocrCalls.Load() != 1 {
				t.Fatalf("expected manual review after one OCR call, status=%#v OCR calls=%d", status, ocrCalls.Load())
			}
			if loginCalls.Load() != 0 {
				t.Fatalf("uncertain OCR candidate was submitted %d times", loginCalls.Load())
			}
			return
		}
		time.Sleep(50 * time.Millisecond)
	}
	client.CancelSub2APIBrowserLogin(challenge.ID)
	client.browserOperations.Wait()
	t.Fatalf("uncertain OCR review did not complete, status=%#v OCR calls=%d prefills=%d login requests=%d", latest, ocrCalls.Load(), prefillCalls.Load(), loginCalls.Load())
}

func TestSub2APIBrowserLoginCompletesAgainstLocalHTTPSubstitute(t *testing.T) {
	binary, found := launcher.LookPath()
	if !found {
		t.Skip("no installed Chromium-compatible browser")
	}
	access := fakeJWTWithExpiry(time.Now().Add(time.Hour).Unix())
	captchaImage := fixtureCaptchaDataURL(t)
	var loginCalls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/login":
			_, _ = io.WriteString(w, `<html><body>
<form id="login-form">
<input type="email" name="email" placeholder="请输入邮箱" required>
<input type="password" name="password" placeholder="请输入密码" required>
<img id="login-captcha-image" alt="登录图形验证码" data-src="`+captchaImage+`">
<input id="login-captcha" name="captcha_code" placeholder="6位验证码" minlength="6" maxlength="6" required>
<button id="login-submit" type="submit" disabled>登录</button>
</form>
<script>
setTimeout(() => { document.querySelector('#login-captcha-image').src = document.querySelector('#login-captcha-image').dataset.src; }, 350);
document.querySelector('#login-form').addEventListener('input', () => {
  const form = document.querySelector('#login-form');
  document.querySelector('#login-submit').disabled = !form.elements.email.value || !form.elements.password.value || form.elements.captcha_code.value.length !== 6;
});
document.querySelector('#login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const response = await fetch('/api/v1/auth/login', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({email:form.elements.email.value, password:form.elements.password.value, captcha_code:form.elements.captcha_code.value})
  });
  const result = await response.json();
  if (result.code === 0) await fetch('/api/v1/auth/me', {headers:{Authorization:'Bearer ' + result.data.access_token}});
});
</script></body></html>`)
		case "/api/v1/auth/login":
			loginCalls.Add(1)
			var request map[string]string
			if err := json.NewDecoder(r.Body).Decode(&request); err != nil || request["email"] != "user@example.test" || request["password"] != "fixture-password" || request["captcha_code"] != "9FYwJH" {
				t.Errorf("browser login form submitted unexpected fields")
				w.WriteHeader(http.StatusBadRequest)
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 1, "message": "invalid login payload"})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
				"access_token": access, "refresh_token": "fixture-refresh-token", "expires_in": 3600,
				"user": map[string]any{"id": 7, "email": "user@example.test"},
			}})
		case "/api/v1/auth/me":
			if r.Header.Get("Authorization") != "Bearer "+access {
				t.Errorf("identity request used unexpected session")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "user@example.test"}})
		case "/favicon.ico":
			w.WriteHeader(http.StatusNoContent)
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()

	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL, AccountsFile: "sub_accounts.json"}
	account := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	if err := repo.Write(site.AccountsFile, []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := New(repo, "")
	defer client.Close()
	client.SetSub2APILoginCaptchaRecognizer(testCaptchaRecognizer(func(_ context.Context, image string) (captchaocr.Result, error) {
		if !strings.HasPrefix(image, "data:image/png;base64,") {
			t.Error("OCR did not receive the site captcha image")
		}
		return captchaocr.Result{Status: "recognized", Text: "9FYwJH", Confidence: 0.91}, nil
	}))
	challenge, err := client.startSub2APIBrowserLogin(context.Background(), site, account, binary, true)
	if err != nil || challenge.ID == "" {
		t.Fatalf("browser login start challenge=%#v err=%v", challenge, err)
	}
	deadline := time.Now().Add(30 * time.Second)
	var latest AuthStatus
	for time.Now().Before(deadline) {
		status, ok := client.Sub2APIBrowserLoginStatus(challenge.ID)
		latest = status
		if !ok {
			t.Fatal("browser challenge disappeared before completion")
		}
		if status.Valid {
			if loginCalls.Load() != 1 {
				t.Fatalf("browser login submitted %d requests, want one OCR-backed submission", loginCalls.Load())
			}
			accounts, readErr := repo.Accounts(site)
			if readErr != nil || len(accounts) != 1 || accounts[0].Auth != "session" || accounts[0].UpstreamSessionToken != access || accounts[0].UpstreamRefreshToken != "fixture-refresh-token" {
				t.Fatalf("browser login did not persist the verified session pair: %#v err=%v", accounts, readErr)
			}
			return
		}
		if status.Status == AuthStateInvalid {
			t.Fatalf("browser login failed with safe status %#v", status)
		}
		if strings.Contains(status.Message, "未接受本次登录") {
			t.Fatalf("browser login was rejected with safe status %#v", status)
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatalf("browser login did not finish within the local test deadline: status=%#v", latest)
}

type testCaptchaRecognizer func(context.Context, string) (captchaocr.Result, error)

func fixtureCaptchaDataURL(t *testing.T) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "ocr-service", "fixtures", "01.png"))
	if err != nil {
		t.Fatal(err)
	}
	return "data:image/png;base64," + base64.StdEncoding.EncodeToString(data)
}

func (recognizer testCaptchaRecognizer) Recognize(ctx context.Context, image string) (captchaocr.Result, error) {
	return recognizer(ctx, image)
}
