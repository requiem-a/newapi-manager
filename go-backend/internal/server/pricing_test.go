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

func TestPricingRouteIsReadOnlySiteBoundAndSkipsDisabled(t *testing.T) {
	var calls atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Method != "GET" || r.URL.Path != "/api/pricing" {
			t.Error("wrong request")
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": []any{}, "group_ratio": map[string]any{"default": 1}})
	}))
	defer fake.Close()
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: fake.URL}, {ID: "off", Domain: fake.URL, Disabled: true}})
	out := request("GET", "/api/site/demo/pricing", nil)
	var payload map[string]any
	if out.Code != 200 || json.Unmarshal(out.Body.Bytes(), &payload) != nil || payload["pricing"] == nil {
		t.Fatalf("response must be one JSON value: %s", out.Body.String())
	}
	if out := request("GET", "/api/site/demo/pricing?ref=site:other:0", nil); !strings.Contains(out.Body.String(), `"success":false`) {
		t.Fatal("cross-site credentials accepted")
	}
	if out := request("POST", "/api/site/demo/pricing", nil); out.Code != 405 {
		t.Fatal("price endpoint allows writes")
	}
	if out := request("GET", "/api/site/off/pricing", nil); !strings.Contains(out.Body.String(), `"success":false`) {
		t.Fatal("disabled site queried")
	}
	if calls.Load() != 1 {
		t.Fatalf("unexpected upstream calls %d", calls.Load())
	}
}
