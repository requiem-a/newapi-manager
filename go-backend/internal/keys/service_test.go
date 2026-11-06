package keys

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
	"sync/atomic"
	"testing"
)

func keyFixture(t *testing.T, handler http.HandlerFunc) (*Service, *store.Repository) {
	t.Helper()
	fake := httptest.NewServer(handler)
	t.Cleanup(fake.Close)
	r := store.New(t.TempDir())
	_ = r.Write("newapi_sites.json", []model.Site{{ID: "demo", Label: "Demo", Domain: fake.URL}})
	_ = r.Write("demo_accounts.json", []model.Account{{Name: "alice", AccessToken: "fictional", UserID: "1"}})
	u := upstream.New(r, "")
	t.Cleanup(u.Close)
	return New(r, u), r
}
func onlyAccount(t *testing.T, out map[string]any) map[string]any {
	t.Helper()
	return out["accounts"].([]any)[0].(map[string]any)
}
func listBody(w http.ResponseWriter, key string) {
	_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"items": []any{map[string]any{"id": 1, "name": "key", "key": key}}, "total": 1}})
}
func TestRevealRequiresBooleanSuccessAndClearsWarning(t *testing.T) {
	for _, success := range []any{false, "true", true} {
		t.Run(stringVal(map[any]any{false: "false", "true": "string", true: "true"}[success]), func(t *testing.T) {
			s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Method == "GET" {
					listBody(w, "sk-****")
				} else {
					_ = json.NewEncoder(w).Encode(map[string]any{"success": success, "data": map[string]any{"keys": map[string]any{"1": "sk-fictional-full"}}})
				}
			})
			out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
			account := onlyAccount(t, out)
			row := account["keys"].([]any)[0].(map[string]any)
			if success == true {
				if row["masked"] != false || account["warning"] != nil {
					t.Fatalf("valid reveal marked failed: %#v", account)
				}
			} else if row["masked"] != true {
				t.Fatalf("unconfirmed reveal accepted: %#v", row)
			}
		})
	}
}
func TestUnrelatedWritesDoNotInvalidateOrAbortKeyRead(t *testing.T) {
	var calls atomic.Int32
	var repo *store.Repository
	s, r := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		_ = repo.Write("newapi_health.json", map[string]any{"unrelated": true})
		listBody(w, "sk-full")
	})
	repo = r
	out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
	if onlyAccount(t, out)["success"] != true {
		t.Fatal(out)
	}
	_, _ = s.List(context.Background(), []string{"site:demo:0"}, false)
	if calls.Load() != 1 {
		t.Fatalf("unrelated observation broke cache: %d", calls.Load())
	}
}
func TestChangedIdentityCannotReturnOldKey(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	s, r := keyFixture(t, func(w http.ResponseWriter, req *http.Request) {
		close(entered)
		<-release
		listBody(w, "old-owner-key")
	})
	done := make(chan map[string]any)
	go func() { out, _ := s.List(context.Background(), []string{"site:demo:0"}, false); done <- out }()
	<-entered
	_ = r.Write("demo_accounts.json", []model.Account{{Name: "bob", AccessToken: "other", UserID: "2"}})
	close(release)
	account := onlyAccount(t, <-done)
	if account["success"] != false || account["keys"] != nil {
		t.Fatalf("stale identity response: %#v", account)
	}
}
func TestOwnerIncludesAccountNameAndPassword(t *testing.T) {
	site := model.Site{ID: "s", Domain: "https://example.test"}
	a := model.Account{Name: "a", Username: "u", Password: "one"}
	before := digest(site, a)
	a.Password = "two"
	if digest(site, a) == before {
		t.Fatal("password not part of owner")
	}
	before = digest(site, a)
	a.Name = "b"
	if digest(site, a) == before {
		t.Fatal("name not part of owner")
	}
}
