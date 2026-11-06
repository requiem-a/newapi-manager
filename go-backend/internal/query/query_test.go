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
	_ = repo.Write("demo_accounts.json", []model.Account{{Name: "a", AccessToken: "fictional", UserID: "1"}, {Name: "off", Disabled: true}})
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
		"newapi_sites.json":         []model.Site{{ID: "demo", Domain: fake.URL}, {ID: "disabled", Domain: fake.URL, Disabled: true}},
		"demo_accounts.json":        []model.Account{{Name: "a", UserID: "1", AccessToken: "pat"}, {Name: "off", Disabled: true}},
		"disabled_accounts.json":    []model.Account{{Name: "off"}},
		"new_accounts_config.json":  map[string]any{"accounts": []model.Account{{Name: "pat", UserID: "2", AccessToken: "pat"}}},
		"saved_config.json":         map[string]any{"accounts": []model.Account{{Name: "cookie", APIUser: "3", Cookies: map[string]string{"session": "fake"}}}},
		"agentrouter_accounts.json": []model.Account{{Name: "login", Username: "do-not-login", Password: "fake"}},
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
	if calls.Load() != 3 {
		t.Fatalf("wanted cookie/PAT/site reads only, got %d", calls.Load())
	}
	baseline := usage.New(repo).Today()["baseline"].(map[string]any)
	if baseline["demo:a"] != 1.0 || baseline["agentrouter:login"] != 9.0 || baseline["anyrouter:pat"] != 7.0 || baseline["anyrouter:cookie"] != 7.0 {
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
	_ = repo.Write("demo_accounts.json", []model.Account{{Name: "same", UserID: "old", AccessToken: "old-pat"}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	done := make(chan map[string]any, 1)
	go func() { done <- s.Site(context.Background(), "demo") }()
	<-started
	_ = repo.Write("demo_accounts.json", []model.Account{{Name: "same", UserID: "new", AccessToken: "new-pat"}})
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
	_ = repo.Write("demo_accounts.json", []model.Account{{Name: "good", UserID: "1"}, {Name: "pending", UserID: "2"}})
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
	_ = repo.Write("demo_accounts.json", []model.Account{{Name: "a", UserID: "1"}})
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
	_ = repo.Write("bad_accounts.json", []model.Account{{Name: "a", UserID: "bad"}})
	_ = repo.Write("good_accounts.json", []model.Account{{Name: "a", UserID: "good"}})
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

func TestLoginBatchSharesOneRotationScope(t *testing.T) {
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
	out := s.Legacy(context.Background(), "login", []model.Account{{Name: "a", Username: "u", Password: "fake", Domain: fake.URL}, {Name: "b", Username: "u", Password: "fake", Domain: fake.URL}})
	if out["success"] != true || out["summary"].(map[string]any)["success_count"] != 2 {
		t.Fatal(out)
	}
	mu.Lock()
	defer mu.Unlock()
	if gets != 1 {
		t.Fatalf("batch acquired %d rotation scopes", gets)
	}
}

func TestExplicitEmptyLegacyAccountsDoesNotReadSavedAccounts(t *testing.T) {
	repo := store.New(t.TempDir())
	_ = repo.Write("new_accounts_config.json", map[string]any{"accounts": []model.Account{{Name: "saved", UserID: "1"}}})
	var calls atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":100}}`)
	}))
	defer fake.Close()
	u := upstream.New(repo, "")
	defer u.Close()
	u.SetHTTPClient(&http.Client{Transport: rewriteTransport{base: fake.Client().Transport, url: fake.URL}})
	s := New(repo, u, usage.New(repo))
	out := s.Legacy(context.Background(), "token", []model.Account{})
	if calls.Load() != 0 || out["summary"].(map[string]any)["account_count"] != 0 {
		t.Fatalf("empty explicit selection queried saved accounts: %#v", out)
	}
}

func TestLoginBalancesFiltersNamesAndDistinguishesForcedLogin(t *testing.T) {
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
	_ = repo.Write("agentrouter_accounts.json", []model.Account{{Name: "one", Username: "u", Password: "fake", Domain: fake.URL}, {Name: "two", Username: "other", Password: "fake", Domain: fake.URL}})
	u := upstream.New(repo, "")
	defer u.Close()
	s := New(repo, u, usage.New(repo))
	balances, ok := any(s).(interface {
		LoginBalances(context.Context, bool, string) map[string]any
	})
	if !ok {
		t.Fatal("missing login balance live/names contract")
	}
	for _, force := range []bool{false, false, true} {
		out := balances.LoginBalances(context.Background(), force, " one, missing ")
		if out["success"] != true || out["summary"].(map[string]any)["account_count"] != 1 {
			t.Fatalf("names filter failed: %#v", out)
		}
	}
	if logins.Load() != 2 || self.Load() != 3 {
		t.Fatalf("logins=%d self=%d; default must reuse session, live forces one fresh login", logins.Load(), self.Load())
	}
	out := balances.LoginBalances(context.Background(), false, "missing")
	if out["summary"].(map[string]any)["account_count"] != 0 || self.Load() != 3 {
		t.Fatalf("unknown selection queried all accounts: %#v", out)
	}
}
func TestNegativeConcurrencyDoesNotPanic(t *testing.T) {
	repo := store.New(t.TempDir())
	_ = repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Concurrency: -1}})
	s := New(repo, upstream.New(repo, ""), usage.New(repo))
	defer s.Upstream.Close()
	s.Site(context.Background(), "demo")
}
