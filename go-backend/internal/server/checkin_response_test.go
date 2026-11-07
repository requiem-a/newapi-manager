package server

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func responseState(t *testing.T, r *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var out map[string]any
	if err := json.Unmarshal(r.Body.Bytes(), &out); err != nil {
		t.Fatal(err)
	}
	if out["success"] != true {
		t.Fatalf("HTTP failure: %s", r.Body.String())
	}
	state, ok := out["status"].(map[string]any)
	if !ok {
		t.Fatalf("missing status: %s", r.Body.String())
	}
	return state
}
func httpAccount(t *testing.T, state map[string]any, name string) map[string]any {
	t.Helper()
	rows, ok := state["accounts"].([]any)
	if !ok {
		t.Fatalf("frontend requires accounts array, got %T", state["accounts"])
	}
	for _, value := range rows {
		row := value.(map[string]any)
		if row["name"] == name {
			return row
		}
	}
	t.Fatalf("missing account %s: %#v", name, rows)
	return nil
}

func TestCheckinHTTPResponsesUseAccountArrays(t *testing.T) {
	s, request := authenticatedServer(t)
	s.Upstream.SetHTTPClient(&http.Client{Transport: transportFunc(func(r *http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(`{"success":true,"data":{"turnstile_check":false,"stats":{"checked_in_today":true}},"message":"签到成功"`)), Request: r}, nil
	})})
	_ = s.Repo.Write("newapi_sites.json", []map[string]any{{"id": "demo", "label": "Demo", "domain": "https://fixture.invalid", "use_proxy": false, "auto_checkin": false}})
	_ = s.Repo.Write("demo_accounts.json", []map[string]any{{"name": "z", "user_id": "1", "access_token": "fictional"}, {"name": "a", "auth": "cookie", "api_user": "2", "cookies": map[string]string{"session": "fictional"}}})
	confirm := map[string]any{"confirmed": []map[string]any{{"name": "z", "auth": "token", "user_id": "1", "status": "signed", "checked_at": time.Now().Unix()}}}
	for _, test := range []struct {
		method, path string
		body         any
	}{{"GET", "/api/site/demo/checkin/status", nil}, {"POST", "/api/site/demo/checkin/confirm", confirm}, {"POST", "/api/site/demo/checkin/sync", map[string]any{"confirmed": []any{}}}, {"POST", "/api/site/demo/checkin/start", nil}} {
		t.Run(test.path, func(t *testing.T) {
			st := responseState(t, request(test.method, test.path, test.body))
			row := httpAccount(t, st, "z")
			if row["auth"] != "token" || row["user_id"] != "1" {
				t.Fatalf("identity lost: %#v", row)
			}
			rows := st["accounts"].([]any)
			if rows[0].(map[string]any)["name"] != "z" {
				t.Fatal("configuration order changed")
			}
		})
	}
	_ = s.Checkin.Stop("site", "demo")
	if _, ok := s.Checkin.Status("site", "demo")["accounts"].(map[string]any); !ok {
		t.Fatal("HTTP formatting changed service state")
	}
	var disk map[string]any
	_ = s.Repo.Read("demo_checkin_state.json", &disk)
	if _, ok := disk["accounts"].(map[string]any); !ok {
		t.Fatal("HTTP formatting changed disk contract")
	}
}

func TestLoginFastHTTPStateUsesArrayAndRunOrder(t *testing.T) {
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("agentrouter_accounts.json", []map[string]any{{"name": "z", "username": "z", "password": "fake"}, {"name": "a", "username": "a", "password": "fake"}})
	_ = s.Repo.Write("checkin_state.json", map[string]any{"date": time.Now().Format("2006-01-02"), "order": []string{"a", "z"}, "accounts": map[string]any{"a": map[string]any{"status": "signed"}, "z": map[string]any{"status": "signed"}}})
	for _, test := range []struct{ method, path string }{{"GET", "/api/login-accounts/checkin/status"}, {"POST", "/api/login-accounts/checkin/fast"}} {
		st := responseState(t, request(test.method, test.path, nil))
		_ = httpAccount(t, st, "a")
		if st["accounts"].([]any)[0].(map[string]any)["name"] != "a" {
			t.Fatal("run order lost")
		}
	}
}

func TestEmptyCheckinHTTPAccountsIsArray(t *testing.T) {
	_, request := authenticatedServer(t)
	st := responseState(t, request("GET", "/api/anyrouter/checkin/status", nil))
	rows, ok := st["accounts"].([]any)
	if !ok || len(rows) != 0 {
		t.Fatalf("empty state must serialize []: %#v", st)
	}
}
