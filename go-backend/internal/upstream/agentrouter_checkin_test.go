package upstream

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestScheduledAgentRouterCheckinKeepsProxyExit(t *testing.T) {
	for _, tc := range []struct {
		name   string
		code   int
		manual bool
	}{
		{"limited", http.StatusTooManyRequests, false},
		{"login expired", http.StatusUnauthorized, true},
		{"unknown outcome", http.StatusBadGateway, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var changes, logins atomic.Int32
			controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodGet {
					_, _ = w.Write([]byte(`{"type":"Selector","now":"direct","all":["direct","secondary"]}`))
					return
				}
				changes.Add(1)
				w.WriteHeader(http.StatusForbidden)
			}))
			defer controller.Close()
			panel := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodPost || r.URL.Path != "/api/user/login" {
					t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
				}
				logins.Add(1)
				w.WriteHeader(tc.code)
			}))
			defer panel.Close()
			client := New(nil, "")
			defer client.Close()
			if err := client.ConfigureRotation(RotationConfig{ControllerURL: controller.URL, Group: "fixture"}); err != nil {
				t.Fatal(err)
			}
			site := model.Site{ID: "agentrouter", Domain: panel.URL, CheckinProvider: "agentrouter", UseProxy: true}
			account := model.Account{Name: "fixture", Auth: "login", Username: "fixture", Password: "fixture-password"}
			out, err := client.Checkin(WithoutCheckinExitChange(context.Background()), site, account, "")
			if err != nil || out["success"] != false || (out["status"] == "manual") != tc.manual || changes.Load() != 0 || logins.Load() != 1 {
				t.Fatalf("result = %#v, error = %v, proxy changes = %d, login requests = %d", out, err, changes.Load(), logins.Load())
			}
		})
	}
}
