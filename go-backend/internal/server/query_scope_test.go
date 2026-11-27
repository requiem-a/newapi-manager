package server

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"sync"
	"testing"

	"newapi-manager/internal/model"
)

func TestSelectedBalanceQueryNeverQueriesOtherOrDisabledAccounts(t *testing.T) {
	s, request := authenticatedServer(t)
	var mu sync.Mutex
	var users []string
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		users = append(users, r.Header.Get("new-api-user"))
		mu.Unlock()
		_, _ = w.Write([]byte(`{"success":true,"data":{"quota":0,"used_quota":0}}`))
	}))
	defer fake.Close()
	site := model.Site{ID: "demo", Label: "Demo", Domain: fake.URL, Concurrency: 1}
	_ = s.Repo.Write("newapi_sites.json", []model.Site{site})
	_ = s.Repo.Write("demo_accounts.json", []model.Account{{Name: "a", UserID: "1", AccessToken: "fake"}, {Name: "b", UserID: "2", AccessToken: "fake"}, {Name: "off", UserID: "3", AccessToken: "fake", Disabled: true}})
	previousHealth := map[string]any{"demo": map[string]any{"time": "previous", "results": []any{map[string]any{"name": "a", "success": true, "quota": 10}}}}
	_ = s.Repo.Write("newapi_health.json", previousHealth)
	for _, names := range [][]string{{"b", "off", "missing"}, {}} {
		response := request("POST", "/api/site/demo/query", map[string]any{"names": names})
		var result map[string]any
		if json.Unmarshal(response.Body.Bytes(), &result) != nil || result["success"] != true {
			t.Fatal(response.Body.String())
		}
	}
	if !reflect.DeepEqual(users, []string{"2"}) {
		t.Fatalf("unexpected upstream users: %v", users)
	}
	var savedHealth map[string]any
	_ = s.Repo.Read("newapi_health.json", &savedHealth)
	if savedHealth["demo"].(map[string]any)["time"] != "previous" {
		t.Fatal("partial query replaced whole-site health")
	}
	site.Disabled = true
	_ = s.Repo.Write("newapi_sites.json", []model.Site{site})
	response := request("POST", "/api/site/demo/query", map[string]any{"names": []string{"a"}})
	var result map[string]any
	_ = json.Unmarshal(response.Body.Bytes(), &result)
	if result["success"] != false || len(users) != 1 {
		t.Fatalf("disabled site queried: %v", result)
	}
}
