package server

import (
	"net/http"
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
		{"/api/token/accounts", "GET, POST"},
		{"/api/login-accounts/accounts", "GET, POST"},
		{"/api/query", "POST"},
		{"/api/token/query", "POST"},
		{"/api/login-accounts/balances", "GET"},
		{"/api/login-accounts/query", "POST"},
		{"/api/keys/groups", "POST"},
		{"/api/keys/list", "POST"},
		{"/api/keys/create", "POST"},
		{"/api/keys/delete", "POST"},
		{"/api/checkin", "POST"},
		{"/api/token/checkin", "POST"},
		{"/api/checkin/settings", "GET, POST"},
		{"/api/checkin/providers", "GET"},
		{"/api/login-accounts/checkin/fast", "POST"},
		{"/api/login-accounts/checkin/start", "POST"},
		{"/api/login-accounts/checkin/stop", "POST"},
		{"/api/login-accounts/checkin/status", "GET"},
		{"/api/anyrouter/checkin/start", "POST"},
		{"/api/anyrouter/checkin/status", "GET"},
		{"/api/anyrouter/cookie-status", "GET"},
		{"/api/anyrouter/renew", "POST"},
		{"/api/monitor/start", "POST"},
		{"/api/monitor/stop", "POST"},
		{"/api/monitor/status", "GET"},
		{"/api/usage/today", "GET"},
		{"/api/usage/history", "GET"},
		{"/api/usage/snapshot", "POST"},
		{"/api/waf/warmup", "GET"},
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
		{"/api/site/gorouter/checkin/script", "GET, POST"},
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
