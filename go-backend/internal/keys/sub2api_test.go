package keys

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

func TestSub2APIKeyCRUDKeepsDollarQuotaAndUsesPanelSession(t *testing.T) {
	var creates, deletes atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fixture-session" || r.Header.Get("New-Api-User") != "" {
			t.Error("wrong credentials")
		}
		var data any
		switch {
		case r.URL.Path == "/api/v1/auth/me":
			data = map[string]any{"id": 7, "balance": 8.0}
		case r.URL.Path == "/api/v1/keys" && r.Method == "GET":
			data = map[string]any{"total": 1, "items": []any{map[string]any{"id": 3, "name": "demo", "key": "fixture-inference-key", "quota": 10.0, "quota_used": 2.25, "status": "active", "expires_at": "2027-01-01T00:00:00Z"}}}
		case r.URL.Path == "/api/v1/keys" && r.Method == "POST":
			creates.Add(1)
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["quota"] != 5.0 || body["expires_in_days"] != 2.0 || body["remain_quota"] != nil {
				t.Errorf("wrong request %v", body)
			}
			data = map[string]any{"id": 4}
		case r.URL.Path == "/api/v1/keys/3" && r.Method == "DELETE":
			deletes.Add(1)
			data = map[string]any{"message": "deleted"}
		default:
			t.Errorf("unexpected %s %s", r.Method, r.URL.Path)
			w.WriteHeader(404)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	_ = repo.Write("newapi_sites.json", []model.Site{{ID: "sub", System: "sub2api", Domain: fake.URL}})
	_ = repo.Write("sub_accounts.json", []model.Account{{Name: "user", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session"}})
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	out, _ := svc.List(context.Background(), []string{"site:sub:0"}, false)
	a := onlyAccount(t, out)
	if a["success"] != true {
		t.Fatal(a)
	}
	row := a["keys"].([]any)[0].(map[string]any)
	if row["remain_quota"] != 7.75 || row["used_quota"] != 2.25 || row["masked"] != false {
		t.Fatal(row)
	}
	created, _ := svc.Create(context.Background(), map[string]any{"ref": "site:sub:0", "name": "new", "remain_quota": 5.0, "unlimited_quota": false, "expired_time": float64(time.Now().Add(47 * time.Hour).Unix())})
	if created["success"] != true || creates.Load() != 1 {
		t.Fatal(created)
	}
	deleted, _ := svc.Delete(context.Background(), map[string]any{"ref": "site:sub:0", "id": float64(3)})
	if deleted["success"] != true || deletes.Load() != 1 {
		t.Fatal(deleted)
	}
}
