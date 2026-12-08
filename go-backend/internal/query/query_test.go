package query

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
	"newapi-manager/internal/usage"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestSiteQueryPersistsSafeHealthAndUsage(t *testing.T) {
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"quota": 5000000, "used_quota": 1500000, "access_token": "must-not-leak"}})
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "demo", Label: "Demo", Domain: fake.URL, Concurrency: 1}
	_ = repo.Write("newapi_sites.json", []model.Site{site})
	_ = repo.Write("accounts/demo.json", []model.Account{{Name: "a", AccessToken: "fictional", UserID: "1"}, {Name: "off", Disabled: true}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	out := s.Site(context.Background(), "demo")
	if out["success"] != true {
		t.Fatal(out)
	}
	var health map[string]map[string]any
	if err := repo.Read("newapi_health.json", &health); err != nil {
		t.Fatal(err)
	}
	record := health["demo"]
	if record["running"] != false || record["total"] != 1.0 {
		t.Fatalf("bad final health: %#v", record)
	}
	b, _ := json.Marshal(record)
	var clean map[string]any
	_ = json.Unmarshal(b, &clean)
	if string(b) == "" {
		t.Fatal("empty health")
	}
	baseline := s.Usage.Today()["baseline"].(map[string]any)
	if baseline["demo:a"] != 3.0 {
		t.Fatal(baseline)
	}
}

func TestSnapshotQueriesEnabledDomainsAndKeepsExistingBaseline(t *testing.T) {
	var calls atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":3500000}}`)
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	for path, data := range map[string]any{
		"newapi_sites.json":         []model.Site{{ID: "demo", Domain: fake.URL}, {ID: "disabled", Domain: fake.URL, Disabled: true}, {ID: "agentrouter", Domain: fake.URL, CheckinProvider: "agentrouter"}},
		"accounts/demo.json":        []model.Account{{Name: "a", UserID: "1", AccessToken: "pat"}, {Name: "off", Disabled: true}},
		"accounts/disabled.json":    []model.Account{{Name: "off"}},
		"accounts/agentrouter.json": []model.Account{{Name: "login", Auth: "login", Username: "do-not-login", Password: "fake"}},
	} {
		if err := repo.Write(path, data); err != nil {
			t.Fatal(err)
		}
	}
	u := upstream.New(repo, "")
	defer u.Close()
	u.SetHTTPClient(&http.Client{Transport: rewriteTransport{base: fake.Client().Transport, url: fake.URL}})
	us := usage.New(repo)
	us.Record("demo", "a", 1, 20, "public")
	us.Record("agentrouter", "login", 9, 10, "public")
	s := New(repo, u, us)
	snapshot, ok := any(s).(interface {
		Snapshot(context.Context) map[string]any
	})
	if !ok {
		t.Fatal("Snapshot must query enabled accounts, not just flush usage")
	}
	out := snapshot.Snapshot(context.Background())
	if out["success"] != true {
		t.Fatal(out)
	}
	if calls.Load() != 1 {
		t.Fatalf("wanted one enabled site read, got %d", calls.Load())
	}
	baseline := usage.New(repo).Today()["baseline"].(map[string]any)
	if baseline["demo:a"] != 1.0 || baseline["agentrouter:login"] != 9.0 {
		t.Fatalf("snapshot lost/changed baselines: %#v", baseline)
	}
}

type rewriteTransport struct {
	base http.RoundTripper
	url  string
}

func (t rewriteTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	copy := r.Clone(r.Context())
	parsed, _ := http.NewRequest(r.Method, t.url+r.URL.RequestURI(), r.Body)
	copy.URL = parsed.URL
	return t.base.RoundTrip(copy)
}

func TestChangingAccountDuringQueryCannotRecordOldIdentity(t *testing.T) {
	started, release := make(chan struct{}), make(chan struct{})
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(started)
		<-release
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":3500000}}`)
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "demo", Domain: fake.URL}
	_ = repo.Write("newapi_sites.json", []model.Site{site})
	_ = repo.Write("accounts/demo.json", []model.Account{{Name: "same", UserID: "old", AccessToken: "old-pat"}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	done := make(chan map[string]any, 1)
	go func() { done <- s.Site(context.Background(), "demo") }()
	<-started
	_ = repo.Write("accounts/demo.json", []model.Account{{Name: "same", UserID: "new", AccessToken: "new-pat"}})
	close(release)
	out := <-done
	rows := out["results"].([]map[string]any)
	if len(rows) != 1 || rows[0]["success"] != false {
		t.Fatalf("old account result returned as current: %#v", out)
	}
	if len(s.Usage.Today()["baseline"].(map[string]any)) != 0 {
		t.Fatal("old identity entered current account baseline")
	}
}

func TestCancelledQueryFlushesCompletedAccount(t *testing.T) {
	succeeded, blocked := make(chan struct{}), make(chan struct{})
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("New-Api-User") == "1" {
			_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":1500000}}`)
			close(succeeded)
			return
		}
		close(blocked)
		<-r.Context().Done()
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	_ = repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: fake.URL, Concurrency: 2}})
	_ = repo.Write("accounts/demo.json", []model.Account{{Name: "good", UserID: "1"}, {Name: "pending", UserID: "2"}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan map[string]any, 1)
	go func() { done <- s.Site(ctx, "demo") }()
	<-succeeded
	<-blocked
	deadline := time.Now().Add(time.Second)
	for s.Usage.Today()["baseline"].(map[string]any)["demo:good"] == nil && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	cancel()
	out := <-done
	if out["success"] != false || !strings.Contains(out["error"].(string), "canceled") {
		t.Fatalf("cancel not reported: %#v", out)
	}
	if usage.New(repo).Today()["baseline"].(map[string]any)["demo:good"] != 3.0 {
		t.Fatal("completed account lost on cancellation")
	}
	var health map[string]map[string]any
	_ = repo.Read("newapi_health.json", &health)
	if health["demo"]["running"] != false {
		t.Fatal("health running marker survived cancellation")
	}
}

func TestQueryReportsPersistenceFailureAndKeepsSuccessfulResult(t *testing.T) {
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":1500000}}`)
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	_ = repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Domain: fake.URL}})
	_ = repo.Write("accounts/demo.json", []model.Account{{Name: "a", UserID: "1"}})
	path := filepath.Join(repo.Root, "daily_usage.json")
	broken := []byte(`{"broken":`)
	_ = os.WriteFile(path, broken, 0600)
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	out := s.Site(context.Background(), "demo")
	if out["success"] != false || !strings.Contains(out["error"].(string), "保存观测失败") {
		t.Fatalf("save failure hidden: %#v", out)
	}
	rows := out["results"].([]map[string]any)
	if len(rows) != 1 || rows[0]["success"] != true {
		t.Fatal("upstream success was discarded")
	}
	raw, _ := os.ReadFile(path)
	if string(raw) != string(broken) {
		t.Fatal("corrupt usage overwritten")
	}
}

func TestSnapshotContinuesAfterFailureAndFlushesOtherDomains(t *testing.T) {
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("New-Api-User") == "bad" {
			w.WriteHeader(503)
			return
		}
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":1500000}}`)
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	_ = repo.Write("newapi_sites.json", []model.Site{{ID: "bad", Domain: fake.URL}, {ID: "good", Domain: fake.URL}})
	_ = repo.Write("accounts/bad.json", []model.Account{{Name: "a", UserID: "bad"}})
	_ = repo.Write("accounts/good.json", []model.Account{{Name: "a", UserID: "good"}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	out := s.Snapshot(context.Background())
	if out["success"] != false {
		t.Fatalf("partial snapshot reported complete: %#v", out)
	}
	if usage.New(repo).Today()["baseline"].(map[string]any)["good:a"] != 3.0 {
		t.Fatal("successful later domain was lost")
	}
}

func TestAgentRouterSiteQuerySharesOneRotationScope(t *testing.T) {
	var mu sync.Mutex
	gets := 0
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		gets++
		_, _ = io.WriteString(w, `{"now":"original","all":["original","other"]}`)
	}))
	defer controller.Close()
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/login" {
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "fake"})
			_, _ = io.WriteString(w, `{"success":true,"data":{"id":42}}`)
			return
		}
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":1500000}}`)
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	u := upstream.New(repo, "")
	defer u.Close()
	if err := u.ConfigureRotation(upstream.RotationConfig{ControllerURL: controller.URL, Group: "query-batch"}); err != nil {
		t.Fatal(err)
	}
	s := New(repo, u, usage.New(repo))
	site := model.Site{ID: "agentrouter", Domain: fake.URL, UseProxy: true, CheckinProvider: "agentrouter"}
	if err := repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("accounts/agentrouter.json", []model.Account{{Name: "a", Auth: "login", Username: "u", Password: "fake"}, {Name: "b", Auth: "login", Username: "u", Password: "fake"}}); err != nil {
		t.Fatal(err)
	}
	out := s.Site(context.Background(), site.ID)
	if out["success"] != true || out["summary"].(map[string]any)["success_count"] != 2 {
		t.Fatal(out)
	}
	mu.Lock()
	defer mu.Unlock()
	if gets != 1 {
		t.Fatalf("batch acquired %d rotation scopes", gets)
	}
}

func TestAgentRouterSiteQueryFiltersNamesAndReusesSession(t *testing.T) {
	var logins, self atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/login" {
			logins.Add(1)
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "fake"})
			_, _ = io.WriteString(w, `{"success":true,"data":{"id":42}}`)
			return
		}
		self.Add(1)
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":5000000,"used_quota":1500000}}`)
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "agentrouter", Domain: fake.URL, CheckinProvider: "agentrouter"}
	_ = repo.Write("newapi_sites.json", []model.Site{site})
	_ = repo.Write("accounts/agentrouter.json", []model.Account{{Name: "one", Auth: "login", Username: "u", Password: "fake"}, {Name: "two", Auth: "login", Username: "other", Password: "fake"}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	for i := 0; i < 3; i++ {
		out := s.SiteSelected(context.Background(), site.ID, []string{"one", "missing"})
		if out["success"] != true || out["summary"].(map[string]any)["account_count"] != 1 {
			t.Fatalf("names filter failed: %#v", out)
		}
	}
	if logins.Load() != 1 || self.Load() != 3 {
		t.Fatalf("logins=%d self=%d; queries should reuse the valid session", logins.Load(), self.Load())
	}
	out := s.SiteSelected(context.Background(), site.ID, []string{})
	if out["summary"].(map[string]any)["account_count"] != 0 || self.Load() != 3 {
		t.Fatalf("empty selection queried all accounts: %#v", out)
	}
}
func TestNegativeConcurrencyDoesNotPanic(t *testing.T) {
	repo := store.New(t.TempDir())
	_ = repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Concurrency: -1}})
	s := New(repo, upstream.New(repo, ""), usage.New(repo))
	defer s.Upstream.Close()
	s.Site(context.Background(), "demo")
}
