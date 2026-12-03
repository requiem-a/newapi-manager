package server

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestAccountOverviewReturnsIndependentReadOnlySectionsWithoutSecrets(t *testing.T) {
	for _, forbidGroups := range []bool{false, true} {
		t.Run(map[bool]string{false: "all-sections", true: "partial-failure"}[forbidGroups], func(t *testing.T) {
			var reads atomic.Int32
			up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				reads.Add(1)
				if r.Method != "GET" || r.Header.Get("Authorization") != "Bearer fixture-management-pat" {
					t.Errorf("unexpected upstream method or credential at %s", r.URL.Path)
				}
				switch r.URL.Path {
				case "/api/user/self":
					_, _ = w.Write([]byte(`{"success":true,"data":{"id":7,"quota":5000000,"used_quota":500000}}`))
				case "/api/user/self/groups":
					if forbidGroups {
						_, _ = w.Write([]byte(`{"success":false,"message":"fixture-secret-in-upstream-error"}`))
						return
					}
					_, _ = w.Write([]byte(`{"success":true,"data":{"vip":{"ratio":1.5}}}`))
				case "/api/token/":
					_, _ = w.Write([]byte(`{"success":true,"data":{"total":125,"items":[{"id":9,"key":"fixture-inference-secret"}]}}`))
				case "/api/pricing":
					_, _ = w.Write([]byte(`{"success":true,"data":[],"group_ratio":{"default":1}}`))
				default:
					t.Errorf("unexpected upstream path %s", r.URL.Path)
					http.NotFound(w, r)
				}
			}))
			defer up.Close()
			s, request := authenticatedServer(t)
			_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: up.URL, QuotaPerUnit: 500000}})
			_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "alice", UserID: "7", AccessToken: "fixture-management-pat"}})
			body := map[string]any{"ref": "site:demo:0", "expected_name": "alice", "expected_identity": "7"}
			for _, denied := range []struct{ method, token string }{{"GET", ""}, {"POST", ""}} {
				var response *httptest.ResponseRecorder
				if denied.method == "GET" {
					response = request("GET", "/api/site/demo/account-overview", nil)
					if response.Code != http.StatusMethodNotAllowed {
						t.Fatal("GET accepted")
					}
				} else {
					response = scriptRequest(t, s.Handler(), "POST", "/api/site/demo/account-overview", body, denied.token)
					if response.Code != http.StatusUnauthorized {
						t.Fatal("unauthenticated request accepted")
					}
				}
			}
			if reads.Load() != 0 {
				t.Fatal("denied request contacted upstream")
			}
			response := request("POST", "/api/site/demo/account-overview", body)
			var out struct {
				Success bool
				Balance struct{ Value, Used float64 }
				Groups  struct {
					Count int
					Error string
					Items []struct {
						Name       string
						Multiplier *float64
					}
				}
				Keys struct {
					Count, Loaded int
					Exact         bool
				}
				Pricing struct{ Scope string }
			}
			if json.Unmarshal(response.Body.Bytes(), &out) != nil || !out.Success || out.Balance.Value != 10 || out.Balance.Used != 1 || out.Keys.Count != 125 || out.Keys.Loaded != 1 || !out.Keys.Exact || out.Pricing.Scope != "account" {
				t.Fatalf("unexpected overview %s", response.Body.String())
			}
			if (out.Groups.Error != "") != forbidGroups || (!forbidGroups && out.Groups.Count != 1) || reads.Load() != 4 {
				t.Fatalf("partial result or read count incorrect %s", response.Body.String())
			}
			if !forbidGroups && (len(out.Groups.Items) != 1 || out.Groups.Items[0].Name != "vip" || out.Groups.Items[0].Multiplier == nil || *out.Groups.Items[0].Multiplier != 1.5) {
				t.Fatalf("group multiplier missing: %s", response.Body.String())
			}
			for _, secret := range []string{"fixture-management-pat", "fixture-inference-secret", "fixture-secret-in-upstream-error"} {
				if strings.Contains(response.Body.String(), secret) {
					t.Fatal("overview leaked upstream secret")
				}
			}
			if response.Header().Get("Cache-Control") != "no-store" {
				t.Fatal("missing private response cache policy")
			}
		})
	}
}

func TestAccountOverviewRejectsReassignedRefDuringRead(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var reads atomic.Int32
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		reads.Add(1)
		close(entered)
		<-release
		_, _ = w.Write([]byte(`{"success":true,"data":{"id":7,"quota":5000000}}`))
	}))
	defer up.Close()
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: up.URL}})
	_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "alice", UserID: "7", AccessToken: "fixture-old"}})
	finished := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		finished <- request("POST", "/api/site/demo/account-overview", map[string]any{"ref": "site:demo:0"})
	}()
	<-entered
	_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "bob", UserID: "8", AccessToken: "fixture-next"}})
	close(release)
	response := <-finished
	if !strings.Contains(response.Body.String(), `"success":false`) || strings.Contains(response.Body.String(), `"balance"`) || reads.Load() != 1 {
		t.Fatalf("stale account overview escaped %s reads=%d", response.Body.String(), reads.Load())
	}
}

func TestAccountOverviewRejectsCrossSiteAndStaleSelectionBeforeRead(t *testing.T) {
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: "http://127.0.0.1:1"}})
	_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "alice", UserID: "7", AccessToken: "fixture-pat"}})
	for _, body := range []any{
		nil,
		map[string]any{"ref": "site:other:0"},
		map[string]any{"ref": "site:demo:0", "expected_name": "bob"},
		map[string]any{"ref": "site:demo:0", "expected_identity": "8"},
		map[string]any{"ref": "site:demo:0", "expected_domain": "https://old.invalid"},
		map[string]any{"ref": "site:demo:0", "expected_system": "sub2api"},
	} {
		response := request("POST", "/api/site/demo/account-overview", body)
		if !strings.Contains(response.Body.String(), `"success":false`) || strings.Contains(response.Body.String(), `"balance"`) {
			t.Fatalf("invalid selection accepted %s", response.Body.String())
		}
	}
}

func TestSub2APIAccountOverviewProbesOneExistingInferenceKey(t *testing.T) {
	const inferenceKey = "fictional-inference-for-overview"
	for _, tc := range []struct {
		name, state, keys string
		billingStatus     int
		probes            int32
	}{
		{"available", "available", `[{"status":"inactive","key":"ignored-inactive"},{"status":"active","key":"masked****"},{"status":"active","key":"ignored-expired","expires_at":"2000-01-01T00:00:00Z"},{"status":"active","key":"fictional-inference-for-overview","name":"Primary"},{"status":"active","key":"ignored-other"}]`, http.StatusOK, 2},
		{"partial", "partial", `[{"status":"active","key":"fictional-inference-for-overview"}]`, http.StatusNotFound, 2},
		{"no-usable-key", "no_usable_key", `[{"status":"active","key":"masked****"}]`, http.StatusOK, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var probes, lists atomic.Int32
			up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodGet {
					t.Errorf("unexpected method at %s", r.URL.Path)
				}
				gateway := r.URL.Path == "/v1/sub2api/billing" || r.URL.Path == "/v1/models"
				expected := "Bearer fictional-panel-session"
				if gateway {
					probes.Add(1)
					expected = "Bearer " + inferenceKey
				}
				if r.Header.Get("Authorization") != expected || r.Header.Get("Cookie") != "" {
					t.Errorf("wrong credential at %s", r.URL.Path)
				}
				switch r.URL.Path {
				case "/api/v1/auth/me":
					_, _ = w.Write([]byte(`{"code":0,"data":{"id":7,"balance":42}}`))
				case "/api/v1/usage/dashboard/stats":
					_, _ = w.Write([]byte(`{"code":0,"data":{"total_actual_cost":0}}`))
				case "/api/v1/groups/available":
					_, _ = w.Write([]byte(`{"code":0,"data":[]}`))
				case "/api/v1/keys":
					lists.Add(1)
					_, _ = w.Write([]byte(`{"code":0,"data":{"items":` + tc.keys + `}}`))
				case "/api/v1/model-plaza":
					_, _ = w.Write([]byte(`{"code":0,"data":{"groups":[]}}`))
				case "/v1/sub2api/billing":
					if r.URL.Query().Get("include") != "group" {
						t.Error("billing probe omitted include=group")
					}
					if tc.billingStatus != http.StatusOK {
						http.Error(w, inferenceKey, tc.billingStatus)
						return
					}
					_, _ = w.Write([]byte(`{"object":"sub2api.key_billing","schema_version":1,"billing_scope":"token","group_rate_multiplier":1,"resolved_rate_multiplier":2,"effective_rate_multiplier":0,"peak_rate_enabled":false}`))
				case "/v1/models":
					_, _ = w.Write([]byte(`{"object":"list","data":[{"id":"gpt-example","ignored":"fictional-inference-for-overview"},{"id":"gpt-example"},{"id":"vendor/other"}]}`))
				default:
					t.Errorf("unexpected upstream path %s", r.URL.Path)
					http.NotFound(w, r)
				}
			}))
			defer up.Close()
			s, request := authenticatedServer(t)
			_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: up.URL, System: "sub2api"}})
			_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "alice", UserID: "7", Auth: "session", UpstreamSessionToken: "fictional-panel-session"}})
			res := request("POST", "/api/site/demo/account-overview", map[string]any{"ref": "site:demo:0"})
			var result struct {
				Success         bool
				Balance         struct{ Value float64 }
				KeyCapabilities struct {
					State, Error string
					KeyName      string `json:"key_name"`
					Billing      struct {
						Effective *float64 `json:"effective_rate_multiplier"`
						Error     string
					}
					Models struct{ IDs []string }
				} `json:"key_capabilities"`
			}
			if err := json.Unmarshal(res.Body.Bytes(), &result); err != nil || !result.Success || result.Balance.Value != 42 || result.KeyCapabilities.State != tc.state {
				t.Fatalf("overview projection invalid: state=%q success=%t err=%v", result.KeyCapabilities.State, result.Success, err)
			}
			caps := result.KeyCapabilities
			if lists.Load() != 1 || probes.Load() != tc.probes || strings.Contains(res.Body.String(), inferenceKey) || strings.Contains(res.Body.String(), "fictional-panel-session") {
				t.Fatal("overview repeated requests or exposed a credential")
			}
			if tc.state != "no_usable_key" && strings.Join(caps.Models.IDs, ",") != "gpt-example,vendor/other" {
				t.Fatal("valid model ids were not preserved after billing probe")
			}
			if tc.state == "available" && (caps.KeyName != "Primary" || caps.Billing.Effective == nil || *caps.Billing.Effective != 0) {
				t.Fatal("selected key or explicit zero rate was lost")
			}
			if tc.state == "partial" && caps.Billing.Error == "" || tc.state == "no_usable_key" && caps.Error == "" {
				t.Fatal("missing explanation")
			}
		})
	}
}
