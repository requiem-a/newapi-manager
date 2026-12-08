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
	_ = s.Repo.Write("accounts/demo.json", []model.Account{{Name: "a", Auth: "cookie", APIUser: "1", Cookies: map[string]string{"session": "fictional"}}})
	result := request("POST", "/api/site/demo/checkin/cookie", map[string]any{"ref": "site:demo:0", "expected_identity": "1", "turnstile": "once"})
	if !strings.Contains(result.Body.String(), `"success":true`) {
		t.Fatal(result.Body.String())
	}
	s.Close()
	restored := New(s.DataRoot, "")
	defer restored.Close()
	state := restored.Checkin.Status("demo")
	if state["running"] != false || state["date"] != time.Now().Format("2006-01-02") || state["accounts"].(map[string]any)["a"].(map[string]any)["status"] != "signed" {
		t.Fatalf("lost confirmed state: %#v", state)
	}
}

func TestAgentRouterCanCheckInThroughItsSiteRoute(t *testing.T) {
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/user/login":
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "fictional"})
			_, _ = w.Write([]byte(`{"success":true,"data":{"id":42,"checked_in":false}}`))
		case "/api/user/self":
			_, _ = w.Write([]byte(`{"success":true,"data":{"id":42,"quota":5000000,"used_quota":2000000}}`))
		default:
			t.Errorf("unexpected upstream request %s", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer fake.Close()
	s, request := authenticatedServer(t)
	site := model.Site{ID: "agentrouter", Label: "AgentRouter", Domain: fake.URL, CheckinProvider: "agentrouter"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("accounts/agentrouter.json", []model.Account{{Name: "main", Auth: "login", Username: "fixture", Password: "fixture-password"}}); err != nil {
		t.Fatal(err)
	}
	scope := "/api/site/agentrouter/checkin/"
	_ = responseState(t, request("POST", scope+"start", map[string]string{"mode": "slow"}))
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		status := responseState(t, request("GET", scope+"status", nil))
		if status["running"] == false {
			row := httpAccount(t, status, "main")
			if status["mode"] != "slow" || row["auth"] != "login" || row["status"] != "signed" {
				t.Fatalf("unexpected site check-in status: %#v", status)
			}
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("AgentRouter check-in did not finish")
}

func TestMissingSiteAccountsAndInvalidJSONCannotClearData(t *testing.T) {
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("accounts/gorouter.json", []model.Account{{Name: "old", AccessToken: "fictional", UserID: "1"}})
	for _, body := range []any{map[string]any{"other": 1}, map[string]any{"accounts": []any{map[string]any{"name": "no-creds"}}}} {
		out := request("POST", "/api/site/gorouter/accounts", body)
		var response map[string]any
		_ = json.Unmarshal(out.Body.Bytes(), &response)
		if response["success"] == true {
			t.Fatal("invalid account request accepted")
		}
	}
	raw, _ := os.ReadFile(filepath.Join(s.DataRoot, "accounts/gorouter.json"))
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
