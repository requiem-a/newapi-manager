package upstream

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

func TestGroupsClassifiesOnlyDirectory404(t *testing.T) {
	for _, missingProfile := range []bool{true, false} {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/api/v1/auth/me" && !missingProfile {
				_, _ = w.Write([]byte(`{"code":0,"data":{"id":7}}`))
				return
			}
			http.NotFound(w, r)
		}))
		client := New(nil, "")
		_, err := client.KeyGroups(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: srv.URL}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"})
		if err == nil || errors.Is(err, ErrKeyGroupsUnsupported) == missingProfile {
			t.Errorf("missing profile %v: %v", missingProfile, err)
		}
		client.Close()
		srv.Close()
	}
}

func TestCreateKeyStrictOutcomeAndPreflight(t *testing.T) {
	for _, tc := range []struct {
		body     string
		gate     bool
		rejected bool
	}{{`{}`, false, false}, {`{"success":false}`, false, true}, {`{"success":true}`, true, false}} {
		calls := 0
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { calls++; _, _ = w.Write([]byte(tc.body)) }))
		client := New(nil, "")
		_, err := client.CreateKey(context.Background(), model.Site{Domain: srv.URL}, model.Account{}, KeyMutation{Method: "POST", Path: "/api/token/", Body: map[string]any{"name": "test"}}, "", func(model.Account) error {
			if tc.gate {
				return errors.New("changed")
			}
			return nil
		})
		var notSent *NotSentError
		var rejected *BusinessError
		if err == nil || errors.As(err, &notSent) != tc.gate || errors.As(err, &rejected) != tc.rejected || (calls == 0) != tc.gate {
			t.Errorf("case %+v calls=%d err=%v", tc, calls, err)
		}
		client.Close()
		srv.Close()
	}
}

func TestSub2APIKeyCreateDoesNotReplayBrokenConnection(t *testing.T) {
	var writes atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/auth/me" {
			_, _ = w.Write([]byte(`{"code":0,"data":{"id":7}}`))
			return
		}
		if r.URL.Path != "/api/v1/keys" || r.Method != http.MethodPost {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
			return
		}
		if r.Header.Get("Idempotency-Key") == "" {
			t.Error("missing operation header")
		}
		writes.Add(1)
		conn, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		_ = conn.Close()
	}))
	defer server.Close()
	client := New(nil, "")
	defer client.Close()
	_, err := client.CreateKey(context.Background(), model.Site{System: "sub2api", Domain: server.URL}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"}, KeyMutation{Method: http.MethodPost, Path: "/api/v1/keys", Body: map[string]any{"name": "fixture"}}, "fixture-operation", nil)
	var preflight *NotSentError
	if err == nil || errors.As(err, &preflight) || writes.Load() != 1 {
		t.Fatalf("ambiguous write was replayed or misclassified, writes=%d err=%v", writes.Load(), err)
	}
}

func TestSub2APIKeyCreateRequiresExplicitSuccessCode(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/auth/me" {
			_, _ = w.Write([]byte(`{"code":0,"data":{"id":7}}`))
			return
		}
		_, _ = w.Write([]byte(`{}`))
	}))
	defer server.Close()
	client := New(nil, "")
	defer client.Close()
	_, err := client.CreateKey(context.Background(), model.Site{System: "sub2api", Domain: server.URL}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"}, KeyMutation{Method: http.MethodPost, Path: "/api/v1/keys", Body: map[string]any{"name": "fixture"}}, "fixture-operation", nil)
	var refused *BusinessError
	if err == nil || errors.As(err, &refused) {
		t.Fatalf("missing creation outcome was treated as a definite rejection, err=%v", err)
	}
}

func TestKeyListMarksFullPageWithoutTotal(t *testing.T) {
	items := make([]map[string]any, 100)
	for i := range items {
		items[i] = map[string]any{"id": i + 1, "group": "vip"}
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": items})
	}))
	defer srv.Close()
	client := New(nil, "")
	defer client.Close()
	list, err := client.ListKeys(context.Background(), model.Site{Domain: srv.URL}, model.Account{})
	if err != nil || !list.Truncated || list.TotalKnown || list.Rows[0].(map[string]any)["group_key"] != "vip" {
		t.Fatal("missing total or group key", err)
	}
	for _, v := range []any{nil, float64(7)} {
		row := keyRow(model.Site{System: "sub2api"}, map[string]any{"group_id": v, "group": map[string]any{"name": "VIP"}})
		got, ok := row["group_id"]
		if !ok || !reflect.DeepEqual(got, v) && !(v == float64(7) && got == int64(7)) {
			t.Errorf("group_id %v => %#v", v, row)
		}
	}
}

func TestKeyAmountAndTimeRange(t *testing.T) {
	for _, req := range []map[string]any{{"name": "k", "unlimited_quota": false, "remain_quota": math.MaxFloat64}, {"name": "k", "expired_time": math.MaxFloat64}, {"name": "k", "expired_time": 3.5}, {"name": "k", "unlimited_quota": "false"}} {
		if _, err := PlanKeyMutation(model.Site{}, true, req); err == nil {
			t.Errorf("accepted %#v", req)
		}
	}
}

func TestKeyGroupsPreservesNewAPIGroupKeysAndAutoRatio(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/user/self/groups" || r.Method != http.MethodGet {
			t.Fatalf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		if r.Header.Get("Authorization") != "Bearer fixture-pat" {
			t.Fatal("New API group request did not use the management PAT")
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{
			"vip":  map[string]any{"desc": "VIP", "ratio": 1.25},
			"auto": map[string]any{"desc": "自动", "ratio": "auto"},
		}})
	}))
	defer server.Close()

	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	groups, err := client.KeyGroups(context.Background(), model.Site{ID: "newapi", Domain: server.URL}, model.Account{
		Name: "alice", Auth: "token", AccessToken: "fixture-pat", UserID: "17",
	})
	if err != nil {
		t.Fatal(err)
	}
	want := []KeyGroup{
		{System: "newapi", Value: "auto", Name: "自动", Description: "自动", Ratio: "auto", Selectable: true},
		{System: "newapi", Value: "vip", Name: "VIP", Description: "VIP", Ratio: 1.25, Selectable: true},
	}
	if !reflect.DeepEqual(groups, want) {
		t.Fatalf("groups = %#v, want %#v", groups, want)
	}
}

func TestKeyGroupsKeepsSub2APIGroupIDsAndOnlyUsesAvailableGroups(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fixture-session" {
			t.Fatal("Sub2API group request did not use the panel session")
		}
		switch r.URL.Path {
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "email": "alice@example.test"}})
		case "/api/v1/groups/available":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": []any{
				map[string]any{"id": 12, "name": "VIP", "description": "premium", "platform": "anthropic", "rate_multiplier": 1.5, "subscription_type": "standard", "status": "active"},
			}})
		default:
			t.Fatalf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()

	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	groups, err := client.KeyGroups(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{
		Name: "alice", Auth: "session", UserID: "7", Email: "alice@example.test", UpstreamSessionToken: "fixture-session",
	})
	if err != nil {
		t.Fatal(err)
	}
	want := []KeyGroup{{
		System: "sub2api", Value: "12", GroupID: 12, Name: "VIP", Description: "premium", Platform: "anthropic",
		RateMultiplier: fixedPrice(1.5), SubscriptionType: "standard", Selectable: true,
	}}
	if !reflect.DeepEqual(groups, want) {
		t.Fatalf("groups = %#v, want %#v", groups, want)
	}
}

func TestSub2APIGroupMultiplierPreservesExplicitZeroAndAbsence(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/auth/me" {
			_, _ = w.Write([]byte(`{"code":0,"data":{"id":7}}`))
			return
		}
		_, _ = w.Write([]byte(`{"code":0,"data":[{"id":1,"name":"free","rate_multiplier":0},{"id":2,"name":"unknown"}]}`))
	}))
	defer server.Close()
	client := New(nil, "")
	defer client.Close()
	groups, err := client.KeyGroups(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"})
	if err != nil || len(groups) != 2 || groups[0].RateMultiplier == nil || *groups[0].RateMultiplier != 0 || groups[1].RateMultiplier != nil {
		t.Fatalf("zero/unknown group multiplier conflated: groups=%#v err=%v", groups, err)
	}
	encoded, err := json.Marshal(groups)
	if err != nil || !strings.Contains(string(encoded), `"rate_multiplier":0`) || strings.Count(string(encoded), `"rate_multiplier"`) != 1 {
		t.Fatalf("group multiplier wire value: %s err=%v", encoded, err)
	}
}

func TestKeyGroupsRejectsMalformedDirectoryInsteadOfInventingDefault(t *testing.T) {
	for name, data := range map[string]any{
		"newapi-not-map":    []any{},
		"sub2api-not-array": map[string]any{"items": []any{}},
	} {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/api/v1/auth/me" {
					_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7}})
					return
				}
				if r.URL.Path == "/api/user/self/groups" {
					_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": data})
					return
				}
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
			}))
			defer server.Close()

			client := New(store.New(t.TempDir()), "")
			defer client.Close()
			site := model.Site{ID: "newapi", Domain: server.URL}
			account := model.Account{Name: "alice", Auth: "token", AccessToken: "fixture-pat", UserID: "17"}
			if name == "sub2api-not-array" {
				site.System = "sub2api"
				account = model.Account{Name: "alice", Auth: "session", UpstreamSessionToken: "fixture-session", UserID: "7"}
			}
			if groups, err := client.KeyGroups(context.Background(), site, account); err == nil || len(groups) != 0 {
				t.Fatalf("malformed directory returned groups=%#v err=%v", groups, err)
			}
		})
	}
}

func TestPlanKeyMutationRequiresProtocolCorrectGroupValues(t *testing.T) {
	newAPI := model.Site{ID: "newapi"}
	for _, req := range []map[string]any{
		{"name": "new", "group": 7},
		{"name": "new", "group": "vip", "group_id": 7.0},
	} {
		if _, err := PlanKeyMutation(newAPI, true, req); err == nil {
			t.Fatalf("New API accepted invalid group fields: %#v", req)
		}
	}
	if plan, err := PlanKeyMutation(newAPI, true, map[string]any{"name": "new", "group": "vip"}); err != nil {
		t.Fatal(err)
	} else if body := plan.Body.(map[string]any); body["group"] != "vip" {
		t.Fatalf("New API group was changed: %#v", body)
	}

	sub2api := model.Site{ID: "sub", System: "sub2api"}
	for _, groupID := range []any{0.0, -1.0, 7.5, "7", float64(9007199254740992)} {
		if _, err := PlanKeyMutation(sub2api, true, map[string]any{"name": "new", "group_id": groupID}); err == nil {
			t.Errorf("Sub2API accepted invalid group_id %#v", groupID)
		}
	}
	if _, err := PlanKeyMutation(sub2api, true, map[string]any{"name": "new", "group": "vip"}); err == nil {
		t.Fatal("Sub2API accepted New API group field")
	}
	if plan, err := PlanKeyMutation(sub2api, true, map[string]any{"name": "new", "group_id": 7.0}); err != nil {
		t.Fatal(err)
	} else if body := plan.Body.(map[string]any); body["group_id"] != int64(7) {
		t.Fatalf("Sub2API group_id was changed: %#v", body)
	}
}

func TestRequestWithIdempotencyKeyIsLimitedToSub2APIKeyCreation(t *testing.T) {
	var gotHeader string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/auth/me" {
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7}})
			return
		}
		gotHeader = r.Header.Get("Idempotency-Key")
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 9, "key": "fixture-key"}})
	}))
	defer server.Close()

	client := New(store.New(t.TempDir()), "")
	defer client.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	account := model.Account{Name: "alice", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session"}
	if _, err := client.RequestWithIdempotencyKey(context.Background(), site, account, http.MethodPost, "/api/v1/keys", map[string]any{"name": "new"}, "fixture-operation-key"); err != nil {
		t.Fatal(err)
	}
	if gotHeader != "fixture-operation-key" {
		t.Fatalf("Idempotency-Key = %q", gotHeader)
	}
	if _, err := client.RequestWithIdempotencyKey(context.Background(), site, account, http.MethodGet, "/api/v1/keys", nil, "fixture-operation-key"); err == nil {
		t.Fatal("idempotency key was allowed on a non-create request")
	}
}
