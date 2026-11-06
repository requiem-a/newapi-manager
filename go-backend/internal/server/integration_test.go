package server

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"newapi-manager/internal/model"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestCookieCheckinRoutePersistsAndSurvivesRestart(t *testing.T) {
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.URL.Query().Get("turnstile") != "once" || !strings.Contains(r.Header.Get("Cookie"), "session=fictional") {
			t.Errorf("unexpected request %s %s", r.Method, r.URL)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "message": "签到成功"})
	}))
	defer fake.Close()
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Label: "Demo", Domain: fake.URL}})
	_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "a", Auth: "cookie", APIUser: "1", Cookies: map[string]string{"session": "fictional"}}})
	result := request("POST", "/api/site/demo/checkin/cookie", map[string]any{"name": "a", "turnstile": "once"})
	if !strings.Contains(result.Body.String(), `"success":true`) {
		t.Fatal(result.Body.String())
	}
	s.Close()
	restored := New(s.DataRoot, "")
	defer restored.Close()
	state := restored.Checkin.Status("site", "demo")
	if state["running"] != false || state["date"] != time.Now().Format("2006-01-02") || state["accounts"].(map[string]any)["a"].(map[string]any)["status"] != "signed" {
		t.Fatalf("lost confirmed state: %#v", state)
	}
}

func TestManualSnapshotRouteActuallyQueriesAndPersists(t *testing.T) {
	calls := 0
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"quota": 5000000, "used_quota": 2000000}})
	}))
	defer fake.Close()
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Label: "Demo", Domain: fake.URL}})
	_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "a", Auth: "token", UserID: "1", AccessToken: "fictional"}})
	result := request("POST", "/api/usage/snapshot", map[string]any{})
	if calls != 1 || !strings.Contains(result.Body.String(), `"success":true`) {
		t.Fatalf("snapshot not executed: %d %s", calls, result.Body.String())
	}
	_, err := os.Stat(filepath.Join(s.DataRoot, "daily_usage.json"))
	if err != nil {
		t.Fatal(err)
	}
}

func TestMissingSiteAccountsAndInvalidJSONCannotClearData(t *testing.T) {
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("gorouter_accounts.json", []model.Account{{Name: "old", AccessToken: "fictional", UserID: "1"}})
	for _, body := range []any{map[string]any{"other": 1}, map[string]any{"accounts": []any{map[string]any{"name": "no-creds"}}}} {
		out := request("POST", "/api/site/gorouter/accounts", body)
		var response map[string]any
		_ = json.Unmarshal(out.Body.Bytes(), &response)
		if response["success"] == true {
			t.Fatal("invalid account request accepted")
		}
	}
	raw, _ := os.ReadFile(filepath.Join(s.DataRoot, "gorouter_accounts.json"))
	if !strings.Contains(string(raw), `"old"`) {
		t.Fatal("account config overwritten")
	}
}

func TestCorruptCheckinStatusIsAPIError(t *testing.T) {
	s, request := authenticatedServer(t)
	if err := os.WriteFile(filepath.Join(s.DataRoot, "gorouter_checkin_state.json"), []byte("null"), 0600); err != nil {
		t.Fatal(err)
	}
	out := request("GET", "/api/site/gorouter/checkin/status", nil)
	var raw map[string]any
	_ = json.Unmarshal(out.Body.Bytes(), &raw)
	if raw["success"] != false || raw["error"] == nil {
		t.Fatalf("bad state hidden by successful envelope: %s", out.Body.String())
	}
}
