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

func TestKeyRoutesUseServerBoundary(t *testing.T) {
	var reads, creates, deletes atomic.Int32
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fictional-management-pat" {
			t.Error("wrong upstream credential")
		}
		switch r.Method {
		case "GET":
			reads.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"items": []any{map[string]any{"id": 1, "name": "key", "key": "sk-fictional-full"}}, "total": 1}})
		case "POST":
			creates.Add(1)
			write(w, map[string]any{"success": true})
		case "DELETE":
			deletes.Add(1)
			write(w, map[string]any{"success": true})
		default:
			t.Errorf("unexpected upstream method: %s", r.Method)
		}
	}))
	defer up.Close()
	s, request := authenticatedServer(t)
	if err := s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Label: "Demo", Domain: up.URL}}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("accounts/demo.json", []model.Account{{Name: "alice", AccessToken: "fictional-management-pat", UserID: "1"}}); err != nil {
		t.Fatal(err)
	}
	for _, action := range []string{"list", "create", "delete"} {
		path := "/api/keys/" + action
		if res := request("GET", path, nil); res.Code != 405 {
			t.Fatalf("GET %s accepted", path)
		}
		if res := requestWithToken(t, s.Handler(), "POST", path, map[string]any{}, ""); res.Code != 401 {
			t.Fatalf("unauthenticated %s accepted", path)
		}
		if res := request("POST", path, nil); !strings.Contains(res.Body.String(), "invalid JSON") {
			t.Fatalf("null %s accepted", path)
		}
	}
	if reads.Load()+creates.Load()+deletes.Load() != 0 {
		t.Fatal("rejected requests contacted upstream")
	}
	for _, action := range []string{"list", "create", "delete"} {
		res := request("POST", "/api/keys/"+action, map[string]any{"refs": []string{"site:demo:0"}, "ref": "site:demo:0", "id": 1, "name": "new key", "refresh": true})
		var body map[string]any
		if res.Code != 200 || json.Unmarshal(res.Body.Bytes(), &body) != nil || body["success"] != true {
			t.Fatalf("%s response: %d %s", action, res.Code, res.Body.String())
		}
		if res.Header().Get("Content-Type") != "application/json; charset=utf-8" {
			t.Fatal("not using server JSON writer")
		}
	}
	if creates.Load() != 1 || deletes.Load() != 1 || reads.Load() < 1 {
		t.Fatalf("calls read/create/delete: %d/%d/%d", reads.Load(), creates.Load(), deletes.Load())
	}
}

func TestKeyGroupsRouteIsAuthenticatedAndPostOnly(t *testing.T) {
	var upstreamReads atomic.Int32
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		upstreamReads.Add(1)
		if r.Method != http.MethodGet || r.URL.Path != "/api/user/self/groups" {
			t.Errorf("unexpected upstream request %s %s", r.Method, r.URL.Path)
		}
		if r.Header.Get("Authorization") != "Bearer fictional-management-pat" {
			t.Error("wrong upstream credential")
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{
			"vip": map[string]any{"desc": "VIP", "ratio": 1.25},
		}})
	}))
	defer up.Close()

	s, request := authenticatedServer(t)
	if err := s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Label: "Demo", Domain: up.URL}}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("accounts/demo.json", []model.Account{{Name: "alice", AccessToken: "fictional-management-pat", UserID: "1"}}); err != nil {
		t.Fatal(err)
	}

	if response := requestWithToken(t, s.Handler(), http.MethodPost, "/api/keys/groups", map[string]any{"ref": "site:demo:0"}, ""); response.Code != http.StatusUnauthorized {
		t.Fatalf("unauthenticated group request accepted: %d %s", response.Code, response.Body.String())
	}
	if response := request(http.MethodGet, "/api/keys/groups", nil); response.Code != http.StatusMethodNotAllowed {
		t.Fatalf("GET group route accepted: %d", response.Code)
	}
	if upstreamReads.Load() != 0 {
		t.Fatalf("rejected requests contacted upstream %d times", upstreamReads.Load())
	}

	response := request(http.MethodPost, "/api/keys/groups", map[string]any{"ref": "site:demo:0"})
	var body map[string]any
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &body) != nil || body["success"] != true || body["system"] != "newapi" || body["state"] != "available" {
		t.Fatalf("group response: %d %s", response.Code, response.Body.String())
	}
	if upstreamReads.Load() != 1 {
		t.Fatalf("expected one upstream read, got %d", upstreamReads.Load())
	}
}

func TestKeyCreationRejectsRoundedFractionalGroupBeforeDirectoryLookup(t *testing.T) {
	var reads atomic.Int32
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		reads.Add(1)
		http.Error(w, "unexpected request", http.StatusInternalServerError)
	}))
	defer up.Close()
	s, request := authenticatedServer(t)
	if err := s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", System: "sub2api", Domain: up.URL}}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("accounts/demo.json", []model.Account{{Name: "alice", Auth: "session", UserID: "1", UpstreamSessionToken: "fixture"}}); err != nil {
		t.Fatal(err)
	}
	response := request(http.MethodPost, "/api/keys/create", map[string]any{
		"ref": "site:demo:0", "name": "limited", "group_id": json.Number("9007199254740990.1"),
	})
	var result struct {
		Outcome string
		Error   string
	}
	if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil || result.Outcome != "not_sent" || !strings.Contains(result.Error, "group_id") || reads.Load() != 0 {
		t.Fatalf("invalid group accepted: outcome=%q error=%q requests=%d", result.Outcome, result.Error, reads.Load())
	}
}
