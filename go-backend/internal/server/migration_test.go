package server

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

type migrationTransport struct{}

func (migrationTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.Method != http.MethodGet || r.URL.Path != "/api/user/self" || (r.URL.Host != "a.invalid" && r.URL.Host != "b.invalid") {
		return nil, fmt.Errorf("migration fixture refused unexpected upstream operation")
	}
	body := `{"success":true,"data":{"quota":4500000,"used_quota":7500000}}`
	if r.URL.Host == "b.invalid" {
		body = `{"success":true,"data":{"quota":3500000,"used_quota":12500000}}`
	}
	return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(bytes.NewBufferString(body)), Request: r}, nil
}

func migrationWrite(t *testing.T, root, name string, value any) {
	t.Helper()
	raw, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(root, name), raw, 0600); err != nil {
		t.Fatal(err)
	}
}

func migrationRead(t *testing.T, root, name string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(root, name))
	if err != nil {
		t.Fatal(err)
	}
	var out map[string]any
	if err = json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func migrationClient(t *testing.T, root string) (*Server, func(string, string, any) map[string]any) {
	t.Helper()
	s := New(root, "")
	s.Upstream.SetHTTPClient(&http.Client{Transport: migrationTransport{}})
	t.Cleanup(s.Close)
	h := s.Handler()
	token, ok := s.Auth.Login("migration-user", "fictional-password")
	if !ok {
		t.Fatal("fixture login failed")
	}
	return s, func(method, path string, body any) map[string]any {
		t.Helper()
		raw, err := json.Marshal(body)
		if err != nil {
			t.Fatal(err)
		}
		req := httptest.NewRequest(method, path, bytes.NewReader(raw))
		req.Header.Set("Authorization", "Bearer "+token)
		res := httptest.NewRecorder()
		h.ServeHTTP(res, req)
		var out map[string]any
		if res.Code != 200 || json.Unmarshal(res.Body.Bytes(), &out) != nil || out["success"] != true {
			t.Fatalf("%s %s failed: %d %s", method, path, res.Code, res.Body.String())
		}
		return out
	}
}

func TestPythonJSONMigrationRoundTripThroughGoHTTPAndRestart(t *testing.T) {
	t.Setenv("AUTH_USERNAME", "migration-user")
	t.Setenv("AUTH_PASSWORD", "fictional-password")
	root := t.TempDir()
	now := time.Now()
	today := now.Format("2006-01-02")
	yesterday := now.AddDate(0, 0, -1).Format("2006-01-02")
	confirmedAt := float64(now.Unix())
	confirmedTime := now.Format("2006-01-02 15:04:05")
	sites := []any{
		map[string]any{"id": "a", "label": "Site A", "domain": "https://a.invalid", "use_proxy": false, "auto_checkin": false},
		map[string]any{"id": "b", "label": "Site B", "domain": "https://b.invalid", "accounts_file": "custom-b.json", "use_proxy": false, "auto_checkin": false},
	}
	migrationWrite(t, root, "newapi_sites.json", sites)
	migrationWrite(t, root, "a_accounts.json", []any{map[string]any{"name": "same", "auth": "token", "user_id": "101", "access_token": "fictional-pat-a"}})
	migrationWrite(t, root, "custom-b.json", []any{map[string]any{"name": "same", "auth": "cookie", "api_user": "202", "cookies": map[string]string{"session": "fictional-b"}}})
	migrationWrite(t, root, "saved_config.json", map[string]any{"accounts": []any{map[string]any{"name": "legacy-cookie", "api_user": "301", "cookies": map[string]string{"session": "fictional-cookie"}}}, "interval_hours": 6, "threshold": 10})
	migrationWrite(t, root, "new_accounts_config.json", map[string]any{"accounts": []any{map[string]any{"name": "legacy-pat", "user_id": "302", "access_token": "fictional-pat"}}})
	migrationWrite(t, root, "agentrouter_accounts.json", []any{map[string]any{"name": "legacy-login", "username": "fixture-login", "password": "fictional-login-password"}})
	migrationWrite(t, root, "checkin_settings.json", map[string]any{"agentrouter_auto": false, "anyrouter_auto": false})
	migrationWrite(t, root, "daily_usage.json", map[string]any{
		today: map[string]any{
			"a:same":                   map[string]any{"used": 12, "used0": 10, "quota": 9, "tier": "public"},
			"b:same":                   map[string]any{"used": 22, "used0": 20, "quota": 7, "tier": "paid"},
			"agentrouter:legacy-login": map[string]any{"used": 6, "used0": 5, "quota": 3, "tier": "public"},
		},
		yesterday: map[string]any{
			"a:same":                   map[string]any{"used": 9, "used0": 8, "quota": 10, "tier": "public"},
			"agentrouter:legacy-login": map[string]any{"used": 4, "used0": 3, "quota": 5, "tier": "public"},
		},
	})
	migrationWrite(t, root, "a_checkin_state.json", map[string]any{"date": today, "site_id": "a", "running": false, "accounts": map[string]any{"same": map[string]any{"status": "signed", "auth": "token", "user_id": "101", "time": confirmedTime, "message": "签到成功"}}})
	migrationWrite(t, root, "b_checkin_state.json", map[string]any{"date": yesterday, "site_id": "b", "running": false, "accounts": map[string]any{"same": map[string]any{"status": "signed", "auth": "cookie", "user_id": "202", "message": "yesterday"}}})
	legacyAgentRouter, err := os.ReadFile(filepath.Join(root, "agentrouter_accounts.json"))
	if err != nil {
		t.Fatal(err)
	}

	s, request := migrationClient(t, root)
	if err := s.Start(); err != nil {
		t.Fatal(err)
	}
	registered := request("GET", "/api/sites", nil)["sites"].([]any)
	if len(registered) != 3 {
		t.Fatalf("expected three sites, got %d", len(registered))
	}
	for _, value := range registered {
		site := value.(map[string]any)
		id := site["id"].(string)
		if site["accounts_file"] != "accounts/"+id+".json" {
			t.Fatalf("site %s did not switch to accounts/%s.json", id, id)
		}
		if _, err := os.Stat(filepath.Join(root, "accounts", id+".json")); err != nil {
			t.Fatal(err)
		}
		if id == "agentrouter" && (site["label"] != "AgentRouter" || site["domain"] != "https://agentrouter.org" || site["checkin_provider"] != "agentrouter" || site["use_proxy"] != true || site["auto_checkin"] != false) {
			t.Fatalf("AgentRouter site was not migrated with its provider, proxy and auto-checkin settings: %#v", site)
		}
	}
	backup, err := os.ReadFile(filepath.Join(root, "legacy-agentrouter.bak.json"))
	if err != nil || !bytes.Equal(backup, legacyAgentRouter) {
		t.Fatalf("legacy AgentRouter backup differs from the original: %v", err)
	}
	config := request("GET", "/api/config", nil)["data"].(map[string]any)
	if _, hasAccounts := config["accounts"]; hasAccounts || config["threshold"] != float64(10) {
		t.Fatal("system config includes retired accounts or lost its threshold")
	}
	login := request("GET", "/api/site/agentrouter/accounts", nil)["accounts"].([]any)
	if len(login) != 1 || login[0].(map[string]any)["auth"] != "login" || login[0].(map[string]any)["username"] != "fixture-login" {
		t.Fatal("legacy login was not migrated into the AgentRouter site")
	}
	site, account, err := s.Repo.Resolve("site:agentrouter:0")
	if err != nil || site.ID != "agentrouter" || account.Identity() != "fixture-login" {
		t.Fatalf("migrated account could not be addressed through the site reference: %v", err)
	}
	for _, id := range []string{"a", "b"} {
		request("POST", "/api/site/"+id+"/query", map[string]any{})
	}
	baseline := request("GET", "/api/usage/today", nil)["baseline"].(map[string]any)
	if baseline["a:same"] != float64(10) || baseline["b:same"] != float64(20) || baseline["agentrouter:legacy-login"] != float64(5) {
		t.Fatalf("migration or queries changed the daily baselines: %#v", baseline)
	}
	aState := request("GET", "/api/site/a/checkin/status", nil)["status"].(map[string]any)
	bState := request("GET", "/api/site/b/checkin/status", nil)["status"].(map[string]any)
	if aState["date"] != today || httpAccount(t, aState, "same")["status"] != "signed" {
		t.Fatalf("same-day success lost: %#v", aState)
	}
	if httpAccount(t, bState, "same")["status"] == "signed" {
		t.Fatal("yesterday success became today's success")
	}
	config["threshold"] = float64(12)
	config["accounts"] = []any{}
	request("POST", "/api/config", config)
	if _, hasAccounts := migrationRead(t, root, "saved_config.json")["accounts"]; hasAccounts {
		t.Fatal("system config still saves the retired account list")
	}
	request("POST", "/api/site/agentrouter/accounts", map[string]any{"accounts": []any{map[string]any{"name": "legacy-login", "auth": "login", "username": "fixture-login", "password": "fictional-updated"}}})
	updatedSites := request("GET", "/api/sites", nil)["sites"].([]any)
	updatedSites[0].(map[string]any)["label"] = "Site A updated"
	request("POST", "/api/sites", map[string]any{"sites": updatedSites})
	request("POST", "/api/site/a/accounts", map[string]any{"accounts": []any{map[string]any{"name": "same", "auth": "token", "user_id": "101", "access_token": "fictional-pat-a-updated"}}})
	request("POST", "/api/site/a/checkin/confirm", map[string]any{"confirmed": []any{map[string]any{"name": "same", "auth": "token", "user_id": "101", "status": "signed", "checked_at": confirmedAt}}})
	s.Close()

	restarted, read := migrationClient(t, root)
	if err := restarted.Start(); err != nil {
		t.Fatal(err)
	}
	if read("GET", "/api/config", nil)["data"].(map[string]any)["threshold"] != float64(12) {
		t.Fatal("updated config not restored")
	}
	login = read("GET", "/api/site/agentrouter/accounts", nil)["accounts"].([]any)
	if len(login) != 1 || login[0].(map[string]any)["password"] != "fictional-updated" {
		t.Fatal("restart duplicated the AgentRouter account or restored its old credentials")
	}
	if read("GET", "/api/sites", nil)["sites"].([]any)[0].(map[string]any)["label"] != "Site A updated" {
		t.Fatal("site update not restored")
	}
	if read("GET", "/api/site/a/accounts", nil)["accounts"].([]any)[0].(map[string]any)["access_token"] != "fictional-pat-a-updated" {
		t.Fatal("site account update not restored")
	}
	if read("GET", "/api/site/b/accounts", nil)["accounts"].([]any)[0].(map[string]any)["api_user"] != "202" {
		t.Fatal("same-name account on other site was changed")
	}
	state := read("GET", "/api/site/a/checkin/status", nil)["status"].(map[string]any)
	record := httpAccount(t, state, "same")
	if state["date"] != today || record["status"] != "signed" || record["time"] != confirmedTime || state["running"] != false {
		t.Fatalf("confirmed state changed on restart: %#v", state)
	}
	history := read("GET", "/api/usage/history", nil)["history"].(map[string]any)
	day := history[today].(map[string]any)
	if day["a:same"].(map[string]any)["used0"] != float64(10) || day["a:same"].(map[string]any)["used"] != float64(15) || day["b:same"].(map[string]any)["used0"] != float64(20) || day["b:same"].(map[string]any)["used"] != float64(25) {
		t.Fatalf("usage reconciliation failed: %#v", day)
	}
	prior := history[yesterday].(map[string]any)
	if prior["a:same"].(map[string]any)["used0"] != float64(8) || prior["agentrouter:legacy-login"].(map[string]any)["used0"] != float64(3) {
		t.Fatal("migration changed prior-day usage baselines")
	}
	if day["agentrouter:legacy-login"].(map[string]any)["used0"] != float64(5) {
		t.Fatal("restart changed the AgentRouter baseline for today")
	}
	restarted.Close()
	for _, name := range []string{"a_checkin_state.json", "b_checkin_state.json"} {
		disk := migrationRead(t, root, name)
		if disk["running"] != false || disk["task"] != nil || disk["current"] != nil || disk["next_at"] != nil {
			t.Fatalf("runtime marker persisted in %s: %#v", name, disk)
		}
	}
}

type migrationCancelTransport struct{ entered chan struct{} }

func (t migrationCancelTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.Method == http.MethodGet && r.URL.Path == "/api/status" {
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(bytes.NewBufferString(`{"success":true,"data":{"turnstile_check":false}}`)), Request: r}, nil
	}
	if r.Method == http.MethodPost && r.URL.Path == "/api/user/checkin" {
		close(t.entered)
		<-r.Context().Done()
		return nil, r.Context().Err()
	}
	return nil, fmt.Errorf("migration cancellation fixture refused unexpected operation")
}

func TestGoShutdownPersistsNoRuntimeMarkersBeforeRestart(t *testing.T) {
	t.Setenv("AUTH_USERNAME", "migration-user")
	t.Setenv("AUTH_PASSWORD", "fictional-password")
	root := t.TempDir()
	migrationWrite(t, root, "newapi_sites.json", []any{map[string]any{"id": "a", "label": "A", "domain": "https://a.invalid", "use_proxy": false, "auto_checkin": false}})
	migrationWrite(t, root, "a_accounts.json", []any{map[string]any{"name": "same", "auth": "token", "user_id": "101", "access_token": "fictional-pat"}})
	s, request := migrationClient(t, root)
	entered := make(chan struct{})
	s.Upstream.SetHTTPClient(&http.Client{Transport: migrationCancelTransport{entered: entered}})
	request("POST", "/api/site/a/checkin/start", map[string]any{})
	select {
	case <-entered:
	case <-time.After(time.Second):
		t.Fatal("checkin worker did not start")
	}
	closed := make(chan struct{})
	go func() { s.Close(); close(closed) }()
	select {
	case <-closed:
	case <-time.After(time.Second):
		t.Fatal("server did not drain canceled worker")
	}
	disk := migrationRead(t, root, "a_checkin_state.json")
	if disk["running"] != false || disk["task"] != nil || disk["current"] != nil || disk["next_at"] != nil {
		t.Fatalf("shutdown persisted active state: %#v", disk)
	}
	restarted, read := migrationClient(t, root)
	defer restarted.Close()
	state := read("GET", "/api/site/a/checkin/status", nil)["status"].(map[string]any)
	if state["running"] != false || state["current"] != nil || state["next_at"] != nil {
		t.Fatalf("restart revived task: %#v", state)
	}
}
