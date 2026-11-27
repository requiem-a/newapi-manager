package server

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func TestAuthSessionValidationUsesSiteAdapterAndDoesNotExposeCredentials(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	identityID := int64(731)
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/user/self" {
			t.Errorf("path = %s", r.URL.Path)
		}
		if got := r.Header.Get("Authorization"); got != "Bearer fixture-management-pat" {
			t.Errorf("authorization = %q", got)
		}
		if got := r.Header.Get("New-Api-User"); got != "731" {
			t.Errorf("user header = %q", got)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"success": true,
			"data":    map[string]any{"id": identityID, "username": "fixture", "quota": 1000.0, "used_quota": 0.0},
		})
	}))
	defer upstream.Close()

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "fixture", Label: "Fixture", Domain: upstream.URL, Tier: "public", Concurrency: 1, QuotaPerUnit: 1}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("fixture_accounts.json", []model.Account{{Name: "account", Auth: "token", UserID: "731", AccessToken: "fixture-management-pat"}}); err != nil {
		t.Fatal(err)
	}

	loginBody, _ := json.Marshal(map[string]string{"username": "admin", "password": "local-manager-password"})
	login := httptest.NewRecorder()
	s.Handler().ServeHTTP(login, httptest.NewRequest(http.MethodPost, "/api/login", bytes.NewReader(loginBody)))
	var loginResult struct {
		Token string `json:"token"`
	}
	if err := json.Unmarshal(login.Body.Bytes(), &loginResult); err != nil || loginResult.Token == "" {
		t.Fatalf("local manager login response = %s", login.Body.String())
	}

	requestBody, _ := json.Marshal(map[string]string{"ref": "site:fixture:0"})
	req := httptest.NewRequest(http.MethodPost, "/api/auth/sessions/validate", bytes.NewReader(requestBody))
	req.Header.Set("Authorization", "Bearer "+loginResult.Token)
	rec := httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("validation status = %d, body = %s", rec.Code, rec.Body.String())
	}
	if strings.Contains(rec.Body.String(), "fixture-management-pat") {
		t.Fatal("validation response exposed the upstream management PAT")
	}
	var result map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	validation, ok := result["authentication"].(map[string]any)
	if result["success"] != true || !ok || validation["type"] != "management_pat" || validation["status"] != "valid" || validation["identity"] != "731" {
		t.Fatalf("authentication validation = %#v", result)
	}

	identityID = 999
	req = httptest.NewRequest(http.MethodPost, "/api/auth/sessions/validate", bytes.NewReader(requestBody))
	req.Header.Set("Authorization", "Bearer "+loginResult.Token)
	rec = httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, req)
	_ = json.Unmarshal(rec.Body.Bytes(), &result)
	validation, _ = result["authentication"].(map[string]any)
	if validation["status"] != "invalid" || validation["message"] != "上游认证身份与账号配置不匹配" {
		t.Fatalf("mismatched upstream identity = %#v", validation)
	}
}

func TestAuthSessionValidationHidesUpstreamLoginErrorDetails(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"success": false, "message": "login rejected password-secret otp-secret", "requires_2fa": true})
	}))
	defer upstream.Close()

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "agentrouter", Label: "AgentRouter", Domain: upstream.URL, Tier: "public", Concurrency: 1, QuotaPerUnit: 1}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("agentrouter_accounts.json", []model.Account{{Name: "account", Username: "fixture-user", Password: "password-secret", Domain: upstream.URL}}); err != nil {
		t.Fatal(err)
	}

	loginBody, _ := json.Marshal(map[string]string{"username": "admin", "password": "local-manager-password"})
	login := httptest.NewRecorder()
	s.Handler().ServeHTTP(login, httptest.NewRequest(http.MethodPost, "/api/login", bytes.NewReader(loginBody)))
	var loginResult struct {
		Token string `json:"token"`
	}
	_ = json.Unmarshal(login.Body.Bytes(), &loginResult)

	requestBody, _ := json.Marshal(map[string]string{"ref": "login:0"})
	req := httptest.NewRequest(http.MethodPost, "/api/auth/sessions/validate", bytes.NewReader(requestBody))
	req.Header.Set("Authorization", "Bearer "+loginResult.Token)
	rec := httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("validation status = %d, body = %s", rec.Code, rec.Body.String())
	}
	for _, secret := range []string{"password-secret", "otp-secret"} {
		if strings.Contains(rec.Body.String(), secret) {
			t.Fatalf("validation response exposed upstream detail %q", secret)
		}
	}
	var result struct {
		Authentication struct {
			Status  string `json:"status"`
			Message string `json:"message"`
		} `json:"authentication"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	if result.Authentication.Status != "manual_action_required" || !strings.Contains(result.Authentication.Message, "原站") {
		t.Fatalf("2FA response should hand off to the original site: %#v", result.Authentication)
	}
}

func TestAuthSessionManagerRenewsAnyRouterCookieWithoutReturningCookie(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	oldSession := base64.RawURLEncoding.EncodeToString([]byte(fmt.Sprintf("%d|fixture", time.Now().Unix())))
	renewedSession := base64.RawURLEncoding.EncodeToString([]byte(fmt.Sprintf("%d|rotated", time.Now().Unix())))
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/user/self":
			if got := r.Header.Get("New-Api-User"); got != "1" {
				t.Errorf("user header = %q", got)
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"id": 1, "quota": 100.0, "used_quota": 1.0}})
		case "/api/oauth/state":
			w.Header().Add("Set-Cookie", "session="+renewedSession+"; Path=/")
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"id": 1}})
		default:
			t.Errorf("unexpected path = %s", r.URL.Path)
			http.NotFound(w, r)
		}
	}))
	defer upstream.Close()

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "anyrouter", Label: "AnyRouter", Domain: upstream.URL, AccountsFile: "anyrouter_site_accounts.json", Tier: "public", Concurrency: 1, QuotaPerUnit: 500000}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{{Name: "cookie-user", APIUser: "1", Auth: "cookie", Cookies: map[string]string{"session": oldSession}}}); err != nil {
		t.Fatal(err)
	}
	managerToken := authSessionTestToken(t, s)
	body, _ := json.Marshal(map[string]string{"ref": "site:anyrouter:0"})
	req := httptest.NewRequest(http.MethodPost, "/api/auth/sessions/refresh", bytes.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+managerToken)
	rec := httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK || strings.Contains(rec.Body.String(), renewedSession) {
		t.Fatalf("cookie renewal response status=%d body=%s", rec.Code, rec.Body.String())
	}
	var response struct {
		Authentication struct {
			Type             string `json:"type"`
			Status           string `json:"status"`
			RefreshSupported bool   `json:"refresh_supported"`
			ExpiresAt        int64  `json:"expires_at"`
		} `json:"authentication"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &response); err != nil {
		t.Fatal(err)
	}
	if response.Authentication.Type != "newapi_cookie" || response.Authentication.Status != "valid" || !response.Authentication.RefreshSupported || response.Authentication.ExpiresAt <= time.Now().Unix() {
		t.Fatalf("cookie authentication status = %#v", response.Authentication)
	}
	savedAccounts, err := s.Repo.Accounts(site)
	if err != nil {
		t.Fatal(err)
	}
	if savedAccounts[0].Cookies["session"] != renewedSession {
		t.Fatalf("renewed site cookie was not saved: %#v", savedAccounts)
	}
}
