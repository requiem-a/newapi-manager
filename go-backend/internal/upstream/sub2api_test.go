package upstream

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func TestSub2APIBalanceUsesSessionAndActualDollarCost(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fixture-session" || r.Header.Get("New-Api-User") != "" || r.Header.Get("Cookie") != "" {
			t.Errorf("wrong management credentials: %v", r.Header)
		}
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/me":
			data = map[string]any{"id": 7, "email": "user@example.test", "balance": 12.34}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 2.125, "total_cost": 99.0}
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
			w.WriteHeader(404)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	a := model.Account{Name: "sub-user", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session", AccessToken: "must-not-send", Cookies: map[string]string{"session": "must-not-send"}}
	result, err := c.Query(context.Background(), site, a)
	if err != nil || result["success"] != true || result["quota"] != 12.34 || result["used"] != 2.125 {
		t.Fatalf("result=%v err=%v", result, err)
	}
}

func TestSub2APIPrincipalKeepsDecimalUserIDs(t *testing.T) {
	if err := subPrincipal(map[string]any{"id": float64(10000001)}, model.Account{UserID: "10000001"}); err != nil {
		t.Fatal(err)
	}
	if subPrincipal(map[string]any{"id": float64(7.5)}, model.Account{}) == nil {
		t.Fatal("fractional identity accepted")
	}
}

func TestSub2APIRejectsMissingUsageAndNonBooleanSuccessEnvelope(t *testing.T) {
	for _, payload := range []map[string]any{{"code": "0", "data": map[string]any{"total_actual_cost": 3.0}}, {"code": 0, "data": map[string]any{"total_cost": 99.0}}} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/api/v1/auth/me" {
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7, "balance": 5.0}})
				return
			}
			_ = json.NewEncoder(w).Encode(payload)
		}))
		c := New(nil, "")
		out, _ := c.Query(context.Background(), model.Site{ID: "sub", System: "sub2api", Domain: server.URL}, model.Account{Name: "a", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"})
		if out["success"] == true || out["used"] != nil {
			t.Fatalf("invalid usage accepted: %v", out)
		}
		c.Close()
		server.Close()
	}
}

func TestSub2APIConcurrentLoginWithProxyScopeAndClose(t *testing.T) {
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"now": "original", "all": []string{"original"}})
	}))
	defer controller.Close()
	var logins atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data := map[string]any{"id": 7, "email": "user@example.test", "balance": 1.0}
		switch r.URL.Path {
		case "/api/v1/auth/login":
			logins.Add(1)
			data = map[string]any{"access_token": "session", "expires_in": 3600, "user": data}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 0.5}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	if err := c.ConfigureRotation(RotationConfig{ControllerURL: controller.URL, Group: "g"}); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			out, err := c.Query(ctx, model.Site{ID: "sub", System: "sub2api", Domain: server.URL, UseProxy: true}, model.Account{Name: "a", Auth: "password", Email: "user@example.test", Password: "fixture"})
			if err != nil || out["success"] != true {
				t.Errorf("query %v %v", out, err)
			}
		}()
	}
	wg.Wait()
	if logins.Load() != 1 {
		t.Fatalf("duplicate logins=%d", logins.Load())
	}
	c.Close()
	out, _ := c.Query(context.Background(), model.Site{System: "sub2api", Domain: server.URL}, model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"})
	if out["success"] == true {
		t.Fatal("request accepted after close")
	}
}

func TestSub2APILoginIsReusedAndChecksPrincipal(t *testing.T) {
	var logins atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/login":
			logins.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["email"] != "user@example.test" || body["password"] != "fixture-password" || r.Header.Get("Authorization") != "" {
				t.Error("incorrect login exchange")
			}
			data = map[string]any{"access_token": "fixture-session", "expires_in": 3600, "user": map[string]any{"id": 7, "email": "user@example.test"}}
		case "/api/v1/auth/me":
			data = map[string]any{"id": 7, "email": "user@example.test", "balance": 3.0}
		case "/api/v1/usage/dashboard/stats":
			data = map[string]any{"total_actual_cost": 1.0}
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer server.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	a := model.Account{Name: "sub-user", Auth: "password", Email: "user@example.test", Password: "fixture-password"}
	for i := 0; i < 2; i++ {
		result, _ := c.Query(context.Background(), site, a)
		if result["success"] != true {
			t.Fatal(result)
		}
	}
	if logins.Load() != 1 {
		t.Fatalf("login calls=%d", logins.Load())
	}
	a.UserID = "8"
	result, _ := c.Query(context.Background(), site, a)
	if result["success"] == true {
		t.Fatal("accepted another principal")
	}
}
