package keys

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/upstream"
)

func TestMissingBatchUsesBoundedStrictSingleFallback(t *testing.T) {
	for _, success := range []any{true, false, "true"} {
		t.Run(fmt.Sprint(success), func(t *testing.T) {
			var singles atomic.Int32
			s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/api/token/":
					listBody(w, "sk-****")
				case "/api/token/batch/keys":
					w.WriteHeader(404)
				case "/api/token/1/key":
					singles.Add(1)
					_ = json.NewEncoder(w).Encode(map[string]any{"success": success, "data": map[string]any{"key": "sk-private"}})
				}
			})
			out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
			account := onlyAccount(t, out)
			row := account["keys"].([]any)[0].(map[string]any)
			if singles.Load() != 1 {
				t.Fatalf("single fallback calls=%d", singles.Load())
			}
			if success == true {
				if row["masked"] != false || row["key"] != "sk-private" {
					t.Fatalf("fallback not used: %#v", row)
				}
			} else if row["masked"] != true || row["key"] == "sk-private" {
				t.Fatal("unconfirmed plaintext leaked")
			}
		})
	}
}

func TestBatchAuthRateLimitAndBusinessFailuresNeverFallback(t *testing.T) {
	for _, code := range []int{401, 403, 429, 500, 200} {
		t.Run(fmt.Sprint(code), func(t *testing.T) {
			var singles atomic.Int32
			s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Method == "GET" {
					listBody(w, "sk-****")
					return
				}
				if strings.Contains(r.URL.Path, "/batch/") {
					w.WriteHeader(code)
					fmt.Fprint(w, `{"success":false,"data":{"keys":{"1":"must-not-leak"}}}`)
					return
				}
				singles.Add(1)
				fmt.Fprint(w, `{"success":true,"data":{"key":"must-not-leak"}}`)
			})
			out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
			encoded, _ := json.Marshal(out)
			if singles.Load() != 0 || strings.Contains(string(encoded), "must-not-leak") {
				t.Fatalf("unsafe fallback: %s", encoded)
			}
		})
	}
}

func TestOlderRefreshCannotReplaceNewerResult(t *testing.T) {
	first, release := make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) == 1 {
			close(first)
			<-release
			listBody(w, "old-key")
		} else {
			listBody(w, "new-key")
		}
	})
	done := make(chan map[string]any)
	go func() { out, _ := s.List(context.Background(), []string{"site:demo:0"}, true); done <- out }()
	<-first
	newer, _ := s.List(context.Background(), []string{"site:demo:0"}, true)
	close(release)
	older := <-done
	if onlyAccount(t, newer)["success"] != true {
		t.Fatal(newer)
	}
	if onlyAccount(t, older)["success"] != false {
		t.Fatal("old refresh returned obsolete plaintext")
	}
	cached, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
	raw, _ := json.Marshal(cached)
	if !strings.Contains(string(raw), "new-key") || strings.Contains(string(raw), "old-key") {
		t.Fatalf("old refresh overwrote new cache: %s", raw)
	}
}

func TestDirectAndCompleteCacheIgnoreUnavailableController(t *testing.T) {
	var calls atomic.Int32
	s, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) { calls.Add(1); listBody(w, "sk-local") })
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Error("controller contacted for direct/cached read")
		w.WriteHeader(503)
	}))
	defer controller.Close()
	if err := s.client.ConfigureRotation(upstream.RotationConfig{ControllerURL: controller.URL, Group: "test"}); err != nil {
		t.Fatal(err)
	}
	out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
	if onlyAccount(t, out)["success"] != true {
		t.Fatal(out)
	}
	sites, _ := repo.Sites()
	sites[0].UseProxy = true
	_ = repo.Write("newapi_sites.json", sites)
	site, a, _ := s.resolve("site:demo:0")
	owner := digest(site, a)
	s.mu.Lock()
	for _, e := range s.lists {
		e.Owner = owner
		s.lists[owner] = e
		break
	}
	s.mu.Unlock()
	out, _ = s.List(context.Background(), []string{"site:demo:0"}, false)
	if onlyAccount(t, out)["success"] != true || calls.Load() != 1 {
		t.Fatalf("cache unexpectedly needs network: %#v calls=%d", out, calls.Load())
	}
}

func TestProxyReveal429RotatesAndRestoresOneBatch(t *testing.T) {
	var mu sync.Mutex
	current := "original"
	var controllerReads atomic.Int32
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		if r.Method == "GET" {
			controllerReads.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"now": current, "all": []string{"original", "alternate"}})
		} else {
			var req map[string]string
			_ = json.NewDecoder(r.Body).Decode(&req)
			current = req["name"]
			w.WriteHeader(204)
		}
	}))
	defer controller.Close()
	var reveals atomic.Int32
	s, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			listBody(w, "sk-****")
			return
		}
		reveals.Add(1)
		mu.Lock()
		node := current
		mu.Unlock()
		if node == "original" {
			w.WriteHeader(429)
			return
		}
		fmt.Fprint(w, `{"success":true,"data":{"keys":{"1":"sk-rotated"}}}`)
	})
	sites, _ := repo.Sites()
	sites[0].UseProxy = true
	_ = repo.Write("newapi_sites.json", sites)
	if err := s.client.ConfigureRotation(upstream.RotationConfig{ControllerURL: controller.URL, Group: "test"}); err != nil {
		t.Fatal(err)
	}
	out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
	row := onlyAccount(t, out)["keys"].([]any)[0].(map[string]any)
	if row["key"] != "sk-rotated" || row["masked"] != false || reveals.Load() != 2 {
		t.Fatalf("rotation failed: %#v reveals=%d", row, reveals.Load())
	}
	mu.Lock()
	node := current
	mu.Unlock()
	if node != "original" || controllerReads.Load() != 2 {
		t.Fatalf("not restored: %s reads=%d", node, controllerReads.Load())
	}
}

func TestDeleteDuringRevealCannotReturnOrRestoreDeletedKey(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var deleted atomic.Bool
	s, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == "GET":
			if deleted.Load() {
				fmt.Fprint(w, `{"success":true,"data":{"items":[],"total":0}}`)
			} else {
				listBody(w, "sk-****")
			}
		case r.Method == "DELETE":
			deleted.Store(true)
			fmt.Fprint(w, `{"success":true}`)
		default:
			close(entered)
			<-release
			fmt.Fprint(w, `{"success":true,"data":{"keys":{"1":"deleted-private-key"}}}`)
		}
	})
	done := make(chan map[string]any)
	go func() { out, _ := s.List(context.Background(), []string{"site:demo:0"}, false); done <- out }()
	<-entered
	mutation, err := s.Delete(context.Background(), map[string]any{"ref": "site:demo:0", "id": float64(1)})
	if err != nil || mutation["success"] != true {
		t.Fatalf("delete: %#v %v", mutation, err)
	}
	close(release)
	out := <-done
	raw, _ := json.Marshal(out)
	if strings.Contains(string(raw), "deleted-private-key") || onlyAccount(t, out)["success"] != false {
		t.Fatalf("old reveal returned: %s", raw)
	}
	reloaded := New(repo, s.client)
	cached, _ := reloaded.List(context.Background(), []string{"site:demo:0"}, false)
	raw, _ = json.Marshal(cached)
	if strings.Contains(string(raw), "deleted-private-key") {
		t.Fatalf("deleted key survived restart: %s", raw)
	}
}

func TestOldBatchDoesNotFallbackAboveFiveKeys(t *testing.T) {
	var singles atomic.Int32
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			rows := []any{}
			for i := 1; i <= 6; i++ {
				rows = append(rows, map[string]any{"id": i, "key": "sk-****"})
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": rows})
			return
		}
		if strings.Contains(r.URL.Path, "batch") {
			w.WriteHeader(404)
			return
		}
		singles.Add(1)
	})
	out, _ := s.List(context.Background(), []string{"site:demo:0"}, false)
	if singles.Load() != 0 || onlyAccount(t, out)["warning"] == nil {
		t.Fatalf("fallback limit not enforced: %#v", out)
	}
}

func TestDuplicateRefsDoNotInvalidateTheSameBatch(t *testing.T) {
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) { listBody(w, "sk-full") })
	out, _ := s.List(context.Background(), []string{"site:demo:0", "site:demo:0"}, true)
	for _, value := range out["accounts"].([]any) {
		if value.(map[string]any)["success"] != true {
			t.Fatalf("same batch invalidated itself: %#v", out)
		}
	}
}

func TestDeleteRejectsNonNumericIDBeforeRequest(t *testing.T) {
	var calls atomic.Int32
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) { calls.Add(1); fmt.Fprint(w, `{"success":true}`) })
	out, _ := s.Delete(context.Background(), map[string]any{"ref": "site:demo:0", "id": "../user/token"})
	if out["success"] != false || calls.Load() != 0 {
		t.Fatalf("invalid id reached upstream: %#v calls=%d", out, calls.Load())
	}
}

func TestFailedDeleteCachePersistenceDoesNotResurrectOnRestart(t *testing.T) {
	var deleted atomic.Bool
	s, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "DELETE" {
			deleted.Store(true)
			fmt.Fprint(w, `{"success":true}`)
			return
		}
		if deleted.Load() {
			fmt.Fprint(w, `{"success":true,"data":[]}`)
		} else {
			listBody(w, "sk-deleted")
		}
	})
	_, _ = s.List(context.Background(), []string{"site:demo:0"}, false)
	if err := os.Mkdir(filepath.Join(repo.Root, cacheFile+".tmp"), 0700); err != nil {
		t.Fatal(err)
	}
	_, _ = s.Delete(context.Background(), map[string]any{"ref": "site:demo:0", "id": 1})
	restarted := New(repo, s.client)
	out, _ := restarted.List(context.Background(), []string{"site:demo:0"}, false)
	raw, _ := json.Marshal(out)
	if strings.Contains(string(raw), "sk-deleted") {
		t.Fatalf("failed cache invalidation resurrected deleted key: %s", raw)
	}
}

func TestConcurrentCacheSaveCannotClearPendingMutationMarker(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	s, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "DELETE" {
			close(entered)
			<-release
			fmt.Fprint(w, `{"success":true}`)
			return
		}
		listBody(w, "sk-full")
	})
	_, _ = s.List(context.Background(), []string{"site:demo:0"}, false)
	done := make(chan struct{})
	go func() {
		_, _ = s.Delete(context.Background(), map[string]any{"ref": "site:demo:0", "id": 1})
		close(done)
	}()
	<-entered
	s.mu.Lock()
	s.saveLocked()
	s.mu.Unlock()
	_, err := os.Stat(filepath.Join(repo.Root, invalidCacheFile))
	close(release)
	<-done
	if err != nil {
		t.Fatal("pending mutation marker removed by unrelated save")
	}
}

func TestSuccessfulDeleteKeepsSuccessWhenRefreshFails(t *testing.T) {
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "DELETE" {
			fmt.Fprint(w, `{"success":true}`)
		} else {
			w.WriteHeader(503)
		}
	})
	out, err := s.Delete(context.Background(), map[string]any{"ref": "site:demo:0", "id": 1})
	if err != nil || out["success"] != true || out["warning"] == nil {
		t.Fatalf("mutation result lost refresh warning: %#v %v", out, err)
	}
}
