package checkin

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

func hubwayOverview(date string, checked bool) map[string]any {
	records := []any{}
	if checked {
		records = append(records, map[string]any{"date": date})
	}
	return map[string]any{"sandbox": false, "today": date, "portal": map[string]any{"rules": map[string]any{"enabled": true}},
		"state": map[string]any{"checkins": records}}
}

func TestHubwayCheckinProtocolAndUncertainResponse(t *testing.T) {
	for _, scenario := range []string{"signed", "already", "response-lost-confirmed", "response-lost-unconfirmed", "sandbox", "missing-proof", "wrong-id", "expired", "string-code", "stale-date", "paused", "balance-failed"} {
		t.Run(scenario, func(t *testing.T) {
			var posts atomic.Int32
			var reads atomic.Int32
			date := "2026-11-10"
			h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer fixture-jwt" || r.Header.Get("Cookie") != "" || r.Header.Get("New-Api-User") != "" {
					t.Errorf("incorrect credential branch")
				}
				if r.URL.Path == "/api/v1/auth/login" {
					t.Error("session account must never log in")
				}
				if scenario == "expired" {
					w.WriteHeader(401)
					return
				}
				var data any
				code := any(0)
				switch r.URL.Path {
				case "/api/v1/auth/me":
					if r.Header.Get("X-User-UI-Request") != "1" {
						t.Error("Hubway profile request lacks its UI protocol header")
					}
					id := 7
					if scenario == "wrong-id" {
						id = 8
					}
					data = map[string]any{"id": id, "balance": 10.5}
				case "/api/v1/checkins/overview":
					reads.Add(1)
					if scenario == "string-code" {
						code = "0"
					}
					day := date
					if scenario == "stale-date" {
						day = "2026-11-09"
					}
					value := hubwayOverview(day, scenario == "already" || scenario == "response-lost-confirmed" && posts.Load() > 0)
					if scenario == "paused" {
						value["portal"] = map[string]any{"rules": map[string]any{"enabled": false}}
					}
					data = value
				case "/api/v1/checkins/claim":
					posts.Add(1)
					if r.Method != "POST" {
						t.Error("claim must be POST")
					}
					var body map[string]any
					if json.NewDecoder(r.Body).Decode(&body) != nil || body == nil || len(body) != 0 {
						t.Error("claim body must be {}")
					}
					if strings.HasPrefix(scenario, "response-lost") {
						_, _ = w.Write([]byte("not-json"))
						return
					}
					data = map[string]any{"sandbox": scenario == "sandbox", "alreadyClaimed": false, "awardedCents": 50}
					if scenario == "missing-proof" {
						data = map[string]any{"awardedCents": 50}
					}
				case "/api/v1/usage/dashboard/stats":
					if scenario == "balance-failed" {
						w.WriteHeader(500)
						return
					}
					data = map[string]any{"total_actual_cost": 1.25}
				default:
					t.Errorf("unexpected endpoint %s", r.URL.Path)
				}
				_ = json.NewEncoder(w).Encode(map[string]any{"code": code, "data": data})
			}))
			defer h.Close()
			client := upstream.New(nil, "")
			defer client.Close()
			p := hubwayProvider{client: client, now: func() time.Time { return time.Date(2026, 11, 10, 0, 1, 0, 0, time.FixedZone("CN", 8*3600)) }}
			site := model.Site{ID: "fixture", System: "sub2api", Domain: h.URL, CheckinProvider: "hubway"}
			account := model.Account{Name: "a", Auth: "session", UpstreamSessionToken: "fixture-jwt", UserID: "7", AccessToken: "stale-pat", Cookies: map[string]string{"session": "stale-cookie"}}
			result, err := p.Checkin(context.Background(), site, account, "")
			wantSuccess := scenario == "signed" || scenario == "already" || scenario == "response-lost-confirmed" || scenario == "balance-failed"
			if (err == nil && result["success"] == true) != wantSuccess {
				t.Fatalf("result=%v err=%v", result, err)
			}
			if posts.Load() > 1 {
				t.Fatal("POST replayed")
			}
			if scenario == "already" || scenario == "wrong-id" || scenario == "expired" || scenario == "string-code" || scenario == "stale-date" || scenario == "paused" {
				if posts.Load() != 0 {
					t.Fatal("preflight should prevent POST")
				}
			}
			if scenario == "signed" && (result["quota"] != 10.5 || result["used"] != 1.25 || !strings.Contains(fmt.Sprint(result["message"]), "$0.50")) {
				t.Fatal(result)
			}
			if strings.HasPrefix(scenario, "response-lost") && reads.Load() != 2 {
				t.Fatal("must verify after uncertain response")
			}
			if strings.Contains(fmt.Sprint(result, err), "fixture-jwt") {
				t.Fatal("JWT leaked")
			}
		})
	}
}

func TestHubwayRegisteredProviderPersistsThroughExistingService(t *testing.T) {
	var posts atomic.Int32
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/me":
			data = map[string]any{"id": 7, "balance": 10.5}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 1.25}
		case "/api/v1/checkins/overview":
			data = hubwayOverview((hubwayProvider{}).today(), posts.Load() > 0)
		case "/api/v1/checkins/claim":
			posts.Add(1)
			data = map[string]any{"sandbox": false, "alreadyClaimed": false, "awardedCents": 50}
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer h.Close()
	site := model.Site{ID: "hubway", System: "sub2api", Domain: h.URL, CheckinProvider: "hubway", AccountsFile: "hubway_accounts.json"}
	a := model.Account{Name: "a", Auth: "session", UpstreamSessionToken: "fixture-jwt", UserID: "7"}
	repo := testRepo(t, site, []model.Account{a})
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	if _, err := svc.Start(context.Background(), "site", site.ID, "fast"); err != nil {
		t.Fatal(err)
	}
	waitState(t, svc, site.ID, statusSigned)
	var disk map[string]any
	if err := repo.Read(repo.StateFile(site), &disk); err != nil {
		t.Fatal(err)
	}
	encoded, _ := json.Marshal(disk)
	if strings.Contains(string(encoded), "fixture-jwt") || disk["running"] != false {
		t.Fatal("unsafe persisted state")
	}
	svc.Close()
	sites, err := repo.Sites()
	if err != nil {
		t.Fatal(err)
	}
	site = sites[0]
	reopened := New(repo, client)
	defer reopened.Close()
	if out, err := reopened.CheckinAccount(context.Background(), site, a, ""); err != nil || out["already_signed"] != true {
		t.Fatalf("%v %v", out, err)
	}
	if posts.Load() != 1 {
		t.Fatal("restart replayed check-in")
	}
	a.UserID = "8"
	_ = repo.Write(site.AccountsFile, []model.Account{a})
	if reopened.Status("site", site.ID)["signed"] != 0 {
		t.Fatal("new identity inherited success")
	}
}

func TestHubwayCancellationDuringPreflightDoesNotClaim(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var posts atomic.Int32
	h := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "POST" {
			posts.Add(1)
		}
		if r.URL.Path == "/api/v1/auth/me" {
			_, _ = w.Write([]byte(`{"code":0,"data":{"id":7}}`))
			return
		}
		cancel()
		<-r.Context().Done()
	}))
	defer h.Close()
	client := upstream.New(nil, "")
	defer client.Close()
	p := hubwayProvider{client: client}
	_, err := p.Checkin(ctx, model.Site{System: "sub2api", Domain: h.URL, CheckinProvider: "hubway"}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"}, "")
	if err == nil || posts.Load() != 0 {
		t.Fatalf("err=%v posts=%d", err, posts.Load())
	}
}
