package server

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"testing"
)

func TestManagementRouteMethodsAreRecognized(t *testing.T) {
	routes := []struct {
		path  string
		allow string
	}{
		{"/api/login", "POST"},
		{"/api/logout", "POST"},
		{"/api/check-auth", "GET"},
		{"/api/auth/sessions/validate", "POST"},
		{"/api/auth/sessions/refresh", "POST"},
		{"/api/auth/sessions/login", "POST"},
		{"/api/auth/sessions/login/2fa", "POST"},
		{"/api/auth/sessions/login/browser", "POST"},
		{"/api/auth/sessions/login/browser/status", "GET"},
		{"/api/auth/sessions/login/browser/cancel", "POST"},
		{"/api/auth/sessions/automatic", "GET"},
		{"/api/import/all-api-hub/preview", "POST"},
		{"/api/import/all-api-hub/apply", "POST"},
		{"/api/config", "GET, POST"},
		{"/api/sites", "GET, POST"},
		{"/api/sites/probe", "POST"},
		{"/api/sites/health", "GET"},
		{"/api/keys/groups", "POST"},
		{"/api/keys/list", "POST"},
		{"/api/keys/create", "POST"},
		{"/api/keys/delete", "POST"},
		{"/api/checkin/settings", "GET, POST"},
		{"/api/checkin/providers", "GET"},
		{"/api/monitor/start", "POST"},
		{"/api/monitor/stop", "POST"},
		{"/api/monitor/status", "GET"},
		{"/api/notify/settings", "GET, POST"},
		{"/api/notify/test", "POST"},
		{"/api/pricing/monitor", "GET"},
		{"/api/pricing/monitor/run", "POST"},
		{"/api/pricing/monitor/settings", "POST"},
		{"/api/pricing/monitor/site", "POST"},
		{"/api/usage/today", "GET"},
		{"/api/usage/history", "GET"},
		{"/api/system/proxy-info", "GET"},
		{"/api/site/gorouter/accounts", "GET, POST"},
		{"/api/site/gorouter/accounts/add", "POST"},
		{"/api/site/gorouter/query", "POST"},
		{"/api/site/gorouter/account-overview", "POST"},
		{"/api/site/gorouter/connect-login", "POST"},
		{"/api/site/gorouter/turnstile", "GET"},
		{"/api/site/gorouter/pricing", "GET"},
		{"/api/site/gorouter/checkin/start", "POST"},
		{"/api/site/gorouter/checkin/stop", "POST"},
		{"/api/site/gorouter/checkin/confirm", "POST"},
		{"/api/site/gorouter/checkin/sync", "POST"},
		{"/api/site/gorouter/checkin/cookie", "POST"},
		{"/api/site/gorouter/checkin/captcha", "POST"},
		{"/api/site/gorouter/checkin/browser", "POST"},
		{"/api/site/gorouter/checkin/status", "GET"},
		{"/api/site/gorouter/checkin/info", "GET"},
	}
	s, request := authenticatedServer(t)
	s.Upstream.SetHTTPClient(&http.Client{Transport: offlineTransport{}})
	for _, route := range routes {
		t.Run(route.path, func(t *testing.T) {
			out := request(http.MethodPut, route.path, nil)
			if out.Code != http.StatusMethodNotAllowed {
				t.Fatalf("PUT status = %d, want 405", out.Code)
			}
			if allow := out.Header().Get("Allow"); allow != route.allow {
				t.Errorf("Allow = %q, want %q", allow, route.allow)
			}
		})
	}
}

func TestCheckinProviderRegistryRequiresPanelLogin(t *testing.T) {
	s, request := authenticatedServer(t)
	const path = "/api/checkin/providers"
	anonymous := httptest.NewRecorder()
	s.Handler().ServeHTTP(anonymous, httptest.NewRequest(http.MethodGet, path, nil))
	if anonymous.Code != http.StatusUnauthorized {
		t.Fatalf("anonymous response = %d, want 401", anonymous.Code)
	}
	out := request(http.MethodGet, path, nil)
	var body struct {
		Providers []string `json:"providers"`
	}
	if err := json.Unmarshal(out.Body.Bytes(), &body); err != nil || out.Code != http.StatusOK {
		t.Fatalf("provider response = %d %s", out.Code, out.Body.String())
	}
	want := []string{"agentrouter", "browser_click", "manual", "newapi"}
	if !reflect.DeepEqual(want, body.Providers) {
		t.Fatalf("providers = %v, want %v", body.Providers, want)
	}
}

func TestRetiredRoutesReturnNotFound(t *testing.T) {
	_, request := authenticatedServer(t)
	paths := []string{
		"/api/query", "/api/token/accounts", "/api/token/query", "/api/token/checkin",
		"/api/checkin", "/api/anyrouter/checkin/start", "/api/anyrouter/checkin/status",
		"/api/anyrouter/cookie-status", "/api/anyrouter/renew", "/api/waf/warmup",
		"/api/login-accounts/accounts", "/api/login-accounts/query", "/api/login-accounts/balances",
		"/api/login-accounts/checkin/start", "/api/login-accounts/checkin/fast",
		"/api/login-accounts/checkin/status", "/api/login-accounts/checkin/stop",
		"/api/checkin/scripts", "/api/site/gorouter/checkin/script",
		"/api/usage/snapshot",
	}
	for _, path := range paths {
		for _, method := range []string{http.MethodGet, http.MethodPost} {
			if out := request(method, path, nil); out.Code != http.StatusNotFound {
				t.Errorf("%s %s = %d, want 404", method, path, out.Code)
			}
		}
	}
}
