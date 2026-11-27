package server

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func TestHubwayHTTPConfigurationAndCheckin(t *testing.T) {
	var posts atomic.Int32
	var reject atomic.Bool
	today := time.Now().In(time.FixedZone("CN", 8*3600)).Format("2006-01-02")
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if reject.Load() {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		if r.Header.Get("Authorization") != "Bearer fixture-session" {
			t.Error("wrong upstream credential")
		}
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/me":
			data = map[string]any{"id": 7, "balance": 10.5}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 1.25}
		case "/api/v1/checkins/overview":
			records := []any{}
			if posts.Load() > 0 {
				records = append(records, map[string]any{"date": today})
			}
			data = map[string]any{"sandbox": false, "today": today, "portal": map[string]any{"rules": map[string]any{"enabled": true}}, "state": map[string]any{"checkins": records}}
		case "/api/v1/checkins/claim":
			posts.Add(1)
			data = map[string]any{"sandbox": false, "alreadyClaimed": false, "awardedCents": 50}
		default:
			t.Errorf("unexpected path: %s", r.URL.Path)
		}
		write(w, map[string]any{"code": 0, "data": data})
	}))
	defer fake.Close()
	s, request := authenticatedServer(t)
	decode := func(response *httptest.ResponseRecorder) map[string]any {
		t.Helper()
		var out map[string]any
		if err := json.Unmarshal(response.Body.Bytes(), &out); err != nil {
			t.Fatal(err)
		}
		return out
	}
	site := model.Site{ID: "hubway", Label: "Hubway", Domain: fake.URL, System: "sub2api", CheckinProvider: "hubway", Tier: "public", QuotaPerUnit: 1, Concurrency: 1}
	if got := decode(request("POST", "/api/sites", map[string]any{"sites": []model.Site{site}})); got["success"] != true {
		t.Fatal(got)
	}
	account := model.Account{Name: "a", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session"}
	if got := decode(request("POST", "/api/site/hubway/accounts", map[string]any{"accounts": []model.Account{account}})); got["success"] != true {
		t.Fatal(got)
	}
	info := decode(request("POST", "/api/site/hubway/checkin/sync", map[string]any{}))
	if info["checked_in"] != float64(0) || posts.Load() != 0 {
		t.Fatal("sync must not claim")
	}
	probe := decode(request("GET", "/api/site/hubway/turnstile", nil))
	if probe["turnstile"].(map[string]any)["enabled"] != false {
		t.Fatal(probe)
	}
	if got := decode(request("POST", "/api/site/hubway/checkin/start", nil)); got["success"] != true {
		t.Fatal(got)
	}
	deadline := time.Now().Add(3 * time.Second)
	var status map[string]any
	for time.Now().Before(deadline) {
		status = decode(request("GET", "/api/site/hubway/checkin/status", nil))["status"].(map[string]any)
		if status["running"] == false {
			break
		}
		time.Sleep(5 * time.Millisecond)
	}
	if status["signed"] != float64(1) || posts.Load() != 1 {
		t.Fatal(status)
	}
	var usage map[string]any
	if err := s.Repo.Read("daily_usage.json", &usage); err != nil {
		t.Fatal(err)
	}
	if len(usage) == 0 {
		t.Fatal("check-in observation was not persisted")
	}
	reject.Store(true)
	info = decode(request("POST", "/api/site/hubway/checkin/sync", map[string]any{}))
	if info["checked_in"] != float64(1) {
		t.Fatal("failed later reads downgraded success")
	}
	var disk map[string]any
	if err := s.Repo.Read(s.Repo.StateFile(site), &disk); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(disk)
	if strings.Contains(string(raw), "fixture-session") {
		t.Fatal("credential persisted in check-in state")
	}
	// The new provider cannot be selected for a New API site.
	site.System = "newapi"
	if got := decode(request("POST", "/api/sites", map[string]any{"sites": []model.Site{site}})); got["success"] != false {
		t.Fatal("wrong system accepted")
	}
}
