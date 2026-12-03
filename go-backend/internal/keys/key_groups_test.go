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

func TestGroupsReturnsProtocolStateAndUsesShortCache(t *testing.T) {
	var requests atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		if r.URL.Path != "/api/user/self/groups" {
			t.Errorf("unexpected path %s", r.URL.Path)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{
			"vip": map[string]any{"desc": "VIP", "ratio": 1.2},
		}})
	})

	first, err := svc.Groups(context.Background(), map[string]any{"ref": "site:demo:0"})
	if err != nil {
		t.Fatal(err)
	}
	second, err := svc.Groups(context.Background(), map[string]any{"ref": "site:demo:0"})
	if err != nil {
		t.Fatal(err)
	}
	if first["success"] != true || first["system"] != "newapi" || first["state"] != "available" || first["cached"] != false {
		t.Fatalf("first group response: %#v", first)
	}
	if second["success"] != true || second["cached"] != true || requests.Load() != 1 {
		t.Fatalf("cached group response=%#v upstream requests=%d", second, requests.Load())
	}
	refreshed, err := svc.Groups(context.Background(), map[string]any{"ref": "site:demo:0", "refresh": true})
	if err != nil {
		t.Fatal(err)
	}
	if refreshed["cached"] != false || requests.Load() != 2 {
		t.Fatalf("refresh did not bypass cache: %#v requests=%d", refreshed, requests.Load())
	}
}

func TestGroupsPreservesSystemOnForbiddenFailureWithoutCallingItUnsupported(t *testing.T) {
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusForbidden)
	})

	result, err := svc.Groups(context.Background(), map[string]any{"ref": "site:demo:0"})
	if err != nil {
		t.Fatal(err)
	}
	if result["success"] != false || result["system"] != "newapi" || result["state"] != "failed" || result["error_code"] != "UPSTREAM_FORBIDDEN" {
		t.Fatalf("forbidden response lost protocol/error state: %#v", result)
	}
}

func TestCreateValidatesExplicitGroupAgainstFreshDirectoryBeforeWriting(t *testing.T) {
	var creates atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/user/self/groups":
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"vip": map[string]any{"desc": "VIP", "ratio": 1.2}}})
		case r.Method == http.MethodPost && r.URL.Path == "/api/token/":
			creates.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	})

	result, _ := svc.Create(context.Background(), map[string]any{
		"ref": "site:demo:0", "name": "new", "group": "not-in-directory", "operation_id": "operation-0123456789abcdef",
	})
	if result["success"] != false || result["outcome"] != "not_sent" || creates.Load() != 0 {
		t.Fatalf("invalid group was not rejected before creation: %#v creates=%d", result, creates.Load())
	}
}

func TestConfirmedCreateKeepsOutcomeSeparateFromFailedListRefresh(t *testing.T) {
	var creates atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/token/":
			creates.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
		case r.Method == http.MethodGet && r.URL.Path == "/api/token/?p=1&page_size=100":
			w.WriteHeader(http.StatusServiceUnavailable)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	})

	result, _ := svc.Create(context.Background(), map[string]any{
		"ref": "site:demo:0", "name": "new", "operation_id": "operation-1123456789abcdef",
	})
	account, ok := result["account"].(map[string]any)
	if result["success"] != true || result["outcome"] != "confirmed" || !ok || account["success"] != false || result["warning"] == nil || creates.Load() != 1 {
		t.Fatalf("confirmed creation was conflated with list failure: %#v creates=%d", result, creates.Load())
	}
}

func TestConcurrentCreateOperationIDWritesOnce(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var creates atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/api/token/":
			creates.Add(1)
			close(entered)
			<-release
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
		case r.Method == http.MethodGet && r.URL.Path == "/api/token/?p=1&page_size=100":
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"items": []any{}, "total": 0}})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	})

	request := map[string]any{"ref": "site:demo:0", "name": "same", "operation_id": "operation-2123456789abcdef"}
	firstDone := make(chan map[string]any, 1)
	go func() { result, _ := svc.Create(context.Background(), request); firstDone <- result }()
	<-entered
	secondDone := make(chan map[string]any, 1)
	go func() { result, _ := svc.Create(context.Background(), request); secondDone <- result }()
	close(release)
	first, second := <-firstDone, <-secondDone
	if creates.Load() != 1 || first["outcome"] != "confirmed" || second["outcome"] != "confirmed" {
		t.Fatalf("duplicate operation caused an extra write or lost outcome: writes=%d first=%#v second=%#v", creates.Load(), first, second)
	}
}

func TestCreateWithoutExplicitGroupDoesNotReadDirectory(t *testing.T) {
	var groups, creates atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/self/groups" {
			groups.Add(1)
			w.WriteHeader(http.StatusForbidden)
			return
		}
		if r.Method == http.MethodPost && r.URL.Path == "/api/token/" {
			creates.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"items": []any{}, "total": 0}})
	})

	result, _ := svc.Create(context.Background(), map[string]any{
		"ref": "site:demo:0", "name": "inherit", "group": "", "operation_id": "operation-3123456789abcdef",
	})
	if result["outcome"] != "confirmed" || creates.Load() != 1 || groups.Load() != 0 {
		t.Fatalf("empty group did not preserve the old no-directory path: %#v groups=%d creates=%d", result, groups.Load(), creates.Load())
	}
}

func TestSub2APIGroupServiceUsesAvailableDirectory(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fixture-session" {
			t.Fatal("wrong Sub2API session")
		}
		switch r.URL.Path {
		case "/api/v1/auth/me":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7}})
		case "/api/v1/groups/available":
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": []any{
				map[string]any{"id": 9, "name": "VIP", "description": "premium", "platform": "anthropic"},
			}})
		default:
			t.Fatalf("unexpected path %s", r.URL.Path)
		}
	}))
	defer server.Close()

	repo := store.New(t.TempDir())
	if err := repo.Write("newapi_sites.json", []model.Site{{ID: "sub", System: "sub2api", Domain: server.URL}}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("sub_accounts.json", []model.Account{{Name: "alice", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session"}}); err != nil {
		t.Fatal(err)
	}
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	result, err := svc.Groups(context.Background(), map[string]any{"ref": "site:sub:0"})
	if err != nil {
		t.Fatal(err)
	}
	groups, ok := result["groups"].([]upstream.KeyGroup)
	if result["success"] != true || result["system"] != "sub2api" || result["state"] != "available" || !ok || len(groups) != 1 || groups[0].GroupID != 9 {
		t.Fatalf("Sub2API directory response: %#v", result)
	}
}

func TestDirectoryBindingRejectsReassignedRef(t *testing.T) {
	var writes atomic.Int32
	s, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "POST" {
			writes.Add(1)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{}})
	})
	req := map[string]any{"ref": "site:demo:0"}
	group, _ := s.Groups(context.Background(), req)
	binding, ok := group["account_binding"].(string)
	if !ok || binding == "" {
		t.Fatal("no binding after account directory lookup")
	}
	encoded, _ := json.Marshal(group["groups"])
	if string(encoded) != "[]" {
		t.Fatalf("empty directory sent as %s", encoded)
	}
	if err := repo.Write("demo_accounts.json", []model.Account{{Name: "bob", UserID: "2", AccessToken: "fictional-two"}}); err != nil {
		t.Fatal(err)
	}
	out, _ := s.Create(context.Background(), map[string]any{"ref": "site:demo:0", "name": "x", "account_binding": binding})
	if out["success"] != false || out["outcome"] != "not_sent" || writes.Load() != 0 {
		t.Fatalf("stale selection permitted: %#v", out)
	}
}

func TestDirectoryForbiddenDropsPreviouslyCachedGroups(t *testing.T) {
	var calls atomic.Int32
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) > 1 {
			w.WriteHeader(403)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"vip": map[string]any{"ratio": 1}}})
	})
	req := map[string]any{"ref": "site:demo:0"}
	s.Groups(context.Background(), req)
	out, _ := s.Groups(context.Background(), map[string]any{"ref": "site:demo:0", "refresh": true})
	if stringVal(out["account_binding"]) == "" || out["success"] != false {
		t.Fatal("forbidden directory needs current account binding")
	}
	out, _ = s.Groups(context.Background(), req)
	if out["success"] != false || calls.Load() != 3 {
		t.Fatal("cached stale permissions returned after 403")
	}
}

func TestUnknownCreateKeepsLegacyFailureEnvelopeAndNeverReplays(t *testing.T) {
	var writes atomic.Int32
	s, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) { writes.Add(1); w.WriteHeader(502) })
	req := map[string]any{"ref": "site:demo:0", "name": "one", "operation_id": "fixture-create-unknown"}
	for range 2 {
		result, _ := s.Create(context.Background(), req)
		if result["success"] != false || result["outcome"] != "unknown" || result["operation_id"] != req["operation_id"] {
			t.Fatalf("unknown shown as success: %#v", result)
		}
	}
	if writes.Load() != 1 {
		t.Fatalf("writes %d", writes.Load())
	}
}

func TestGroupCacheSeparatesSitesWithTheSameGroupKey(t *testing.T) {
	var calls atomic.Int32
	svc, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		description := "Alice VIP"
		if r.Header.Get("Authorization") == "Bearer fictional-bob" {
			description = "Bob VIP"
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{
			"vip": map[string]any{"desc": description, "ratio": 1},
		}})
	})
	site, _, err := repo.Resolve("site:demo:0")
	if err != nil {
		t.Fatal(err)
	}
	otherSite := site
	otherSite.ID = "other"
	if err := repo.Write("newapi_sites.json", []model.Site{site, otherSite}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("other_accounts.json", []model.Account{{Name: "bob", AccessToken: "fictional-bob", UserID: "2"}}); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ ref, want string }{
		{"site:demo:0", "Alice VIP"}, {"site:other:0", "Bob VIP"}, {"site:demo:0", "Alice VIP"},
	} {
		out, err := svc.Groups(context.Background(), map[string]any{"ref": tc.ref})
		groups, _ := out["groups"].([]upstream.KeyGroup)
		if err != nil || out["success"] != true || len(groups) != 1 || groups[0].Name != tc.want {
			t.Fatalf("directory for %s leaked another site's group: %#v err=%v", tc.ref, out, err)
		}
	}
	if calls.Load() != 2 {
		t.Fatalf("per-site directory cache calls = %d, want 2", calls.Load())
	}
}

func TestDirectoryCannotReturnGroupsAfterRefChangesDuringRead(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	svc, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		close(entered)
		<-release
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{
			"private-alice": map[string]any{"desc": "Alice only", "ratio": 1},
		}})
	})
	done := make(chan map[string]any, 1)
	go func() { out, _ := svc.Groups(context.Background(), map[string]any{"ref": "site:demo:0"}); done <- out }()
	<-entered
	writeErr := repo.Write("demo_accounts.json", []model.Account{{Name: "bob", AccessToken: "fictional-bob", UserID: "2"}})
	close(release)
	out := <-done
	if writeErr != nil {
		t.Fatal(writeErr)
	}
	if out["success"] != false || out["error_code"] != "STALE_ACCOUNT" || out["groups"] != nil || out["account_binding"] != nil {
		t.Fatalf("late directory escaped its account binding: %#v", out)
	}
}

func TestCreateOperationIDRejectsChangedParametersAndAccount(t *testing.T) {
	var writes atomic.Int32
	svc, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			writes.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"items": []any{}, "total": 0}})
	})
	req := map[string]any{"ref": "site:demo:0", "name": "first", "operation_id": "fixture-operation-binding"}
	first, _ := svc.Create(context.Background(), req)
	if first["outcome"] != "confirmed" {
		t.Fatalf("initial creation failed: %#v", first)
	}
	changedParams, _ := svc.Create(context.Background(), map[string]any{"ref": "site:demo:0", "name": "second", "operation_id": req["operation_id"]})
	if err := repo.Write("demo_accounts.json", []model.Account{{Name: "bob", AccessToken: "fictional-bob", UserID: "2"}}); err != nil {
		t.Fatal(err)
	}
	changedAccount, _ := svc.Create(context.Background(), req)
	for _, out := range []map[string]any{changedParams, changedAccount} {
		if out["success"] != false || out["outcome"] != "not_sent" {
			t.Fatalf("operation ID accepted another payload or account: %#v", out)
		}
	}
	if writes.Load() != 1 {
		t.Fatalf("operation ID reuse caused %d writes", writes.Load())
	}
}

func TestCreateConfirmedAfterAccountChangeDoesNotReturnOldKeys(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var writes, reads atomic.Int32
	svc, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			writes.Add(1)
			close(entered)
			<-release
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
			return
		}
		reads.Add(1)
		listBody(w, "fictional-old-secret")
	})
	done := make(chan map[string]any, 1)
	go func() {
		out, _ := svc.Create(context.Background(), map[string]any{"ref": "site:demo:0", "name": "first", "operation_id": "fixture-change-after-send"})
		done <- out
	}()
	<-entered
	writeErr := repo.Write("demo_accounts.json", []model.Account{{Name: "bob", AccessToken: "fictional-bob", UserID: "2"}})
	close(release)
	out := <-done
	if writeErr != nil {
		t.Fatal(writeErr)
	}
	account, _ := out["account"].(map[string]any)
	if out["success"] != true || out["outcome"] != "confirmed" || out["warning"] == nil || account["success"] != false || account["keys"] != nil || writes.Load() != 1 || reads.Load() != 0 {
		t.Fatalf("confirmed old-account write was exposed or lost: %#v writes=%d reads=%d", out, writes.Load(), reads.Load())
	}
}

func TestCancelingDuplicateCreateWaitDoesNotReplayTheWrite(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var writes atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			writes.Add(1)
			close(entered)
			<-release
			_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"items": []any{}, "total": 0}})
	})
	req := map[string]any{"ref": "site:demo:0", "name": "first", "operation_id": "fixture-canceled-waiter"}
	done := make(chan map[string]any, 1)
	go func() { out, _ := svc.Create(context.Background(), req); done <- out }()
	<-entered
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	canceled, _ := svc.Create(ctx, req)
	close(release)
	first := <-done
	repeated, _ := svc.Create(context.Background(), req)
	if canceled["outcome"] != "unknown" || canceled["success"] != false || first["outcome"] != "confirmed" || repeated["outcome"] != "confirmed" || writes.Load() != 1 {
		t.Fatalf("canceled waiter changed operation: canceled=%#v first=%#v repeated=%#v writes=%d", canceled, first, repeated, writes.Load())
	}
}

func TestCancelingDispatchedCreateKeepsUnknownWithoutReplay(t *testing.T) {
	entered := make(chan struct{})
	release := make(chan struct{})
	var writes atomic.Int32
	svc, _ := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
		writes.Add(1)
		close(entered)
		<-release
		_ = json.NewEncoder(w).Encode(map[string]any{"success": true})
	})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	req := map[string]any{"ref": "site:demo:0", "name": "first", "operation_id": "fixture-canceled-dispatch"}
	done := make(chan map[string]any, 1)
	go func() { out, _ := svc.Create(ctx, req); done <- out }()
	<-entered
	cancel()
	first := <-done
	repeated, _ := svc.Create(context.Background(), req)
	close(release)
	if first["success"] != false || first["outcome"] != "unknown" || repeated["outcome"] != "unknown" || writes.Load() != 1 {
		t.Fatalf("canceled dispatch was treated as rolled back or retried: first=%#v repeated=%#v writes=%d", first, repeated, writes.Load())
	}
}

func TestSub2APICreateRotatesExpiredSessionBeforeOneWrite(t *testing.T) {
	var refreshes, writes, profiles, groupReads atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var data any
		switch r.URL.Path {
		case "/api/v1/auth/refresh":
			refreshes.Add(1)
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if r.Header.Get("Authorization") != "Bearer fixture-access-old" || body["refresh_token"] != "fixture-refresh-old" {
				t.Error("refresh did not use the saved session pair")
			}
			data = map[string]any{"access_token": "fixture-access-next", "refresh_token": "fixture-refresh-next", "expires_in": 3600}
		case "/api/v1/auth/me":
			profileNumber := profiles.Add(1)
			want := "Bearer fixture-access-next"
			if profileNumber == 1 {
				want = "Bearer fixture-access-old"
			}
			if r.Header.Get("Authorization") != want {
				t.Error("identity verification used the wrong session generation")
			}
			data = map[string]any{"id": 7}
		case "/api/v1/groups/available":
			groupReads.Add(1)
			data = []any{map[string]any{"id": 9, "name": "VIP"}}
		case "/api/v1/keys":
			if r.Method == http.MethodPost {
				writes.Add(1)
				if r.Header.Get("Authorization") != "Bearer fixture-access-next" || r.Header.Get("Idempotency-Key") == "" {
					t.Error("create did not use rotated credentials and an operation key")
				}
				var body map[string]any
				_ = json.NewDecoder(r.Body).Decode(&body)
				if body["group_id"] != float64(9) {
					t.Error("create lost the selected group after session rotation")
				}
				data = map[string]any{"id": 3, "group_id": 9, "key": "fixture-inference-next"}
			} else {
				if r.Header.Get("Authorization") != "Bearer fixture-access-next" {
					t.Error("post-create list used an outdated session")
				}
				data = map[string]any{"total": 1, "items": []any{map[string]any{"id": 3, "name": "new", "group_id": 9, "key": "fixture-****", "status": "active"}}}
			}
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
			http.NotFound(w, r)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data})
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: fake.URL}
	account := model.Account{Name: "alice", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-access-old", UpstreamRefreshToken: "fixture-refresh-old", UpstreamSessionExpiresAt: time.Now().Add(time.Hour).Unix()}
	if err := repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("sub_accounts.json", []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	directory, _ := svc.Groups(context.Background(), map[string]any{"ref": "site:sub:0"})
	if directory["success"] != true {
		t.Fatal("initial directory failed", directory)
	}
	account.UpstreamSessionExpiresAt = time.Now().Add(-time.Minute).Unix()
	if err := repo.Write("sub_accounts.json", []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	out, _ := svc.Create(context.Background(), map[string]any{"ref": "site:sub:0", "name": "new", "group_id": float64(9), "operation_id": "fixture-expired-session", "account_binding": directory["account_binding"]})
	current, err := repo.Accounts(site)
	if err != nil || len(current) != 1 || current[0].UpstreamSessionToken != "fixture-access-next" || current[0].UpstreamRefreshToken != "fixture-refresh-next" {
		t.Fatal("rotated pair was not persisted", err)
	}
	listed, _ := out["account"].(map[string]any)
	rows, _ := listed["keys"].([]any)
	if out["outcome"] != "confirmed" || listed["success"] != true || len(rows) != 1 {
		t.Fatalf("rotation interrupted create/list ownership: %#v", out)
	}
	row := rows[0].(map[string]any)
	if row["key"] != "fixture-inference-next" || row["masked"] != false || row["group_id"] != int64(9) {
		t.Fatalf("rotated account lost or misbound its created key: %#v", row)
	}
	if refreshes.Load() != 1 || writes.Load() != 1 || profiles.Load() < 2 || groupReads.Load() != 2 {
		t.Fatalf("refresh=%d write=%d profile=%d directory=%d", refreshes.Load(), writes.Load(), profiles.Load(), groupReads.Load())
	}
}

func TestSub2APICreateUnauthorizedDoesNotRefreshOrReplayWrite(t *testing.T) {
	var refreshes, writes, profiles atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/auth/me":
			profiles.Add(1)
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7}})
		case "/api/v1/auth/refresh":
			refreshes.Add(1)
			t.Error("actual create 401 triggered a session refresh")
			w.WriteHeader(http.StatusUnauthorized)
		case "/api/v1/keys":
			if r.Method != http.MethodPost {
				t.Error("rejected create unexpectedly requested a list")
			}
			writes.Add(1)
			w.WriteHeader(http.StatusUnauthorized)
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
			http.NotFound(w, r)
		}
	}))
	defer fake.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: fake.URL}
	account := model.Account{Name: "alice", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-access", UpstreamRefreshToken: "fixture-refresh", UpstreamSessionExpiresAt: time.Now().Add(time.Hour).Unix()}
	if err := repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("sub_accounts.json", []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	req := map[string]any{"ref": "site:sub:0", "name": "new", "operation_id": "fixture-rejected-session"}
	for range 2 {
		out, _ := svc.Create(context.Background(), req)
		if out["success"] != false || out["outcome"] != "rejected" {
			t.Fatalf("write rejection was not preserved: %#v", out)
		}
	}
	if refreshes.Load() != 0 || writes.Load() != 1 || profiles.Load() != 1 {
		t.Fatalf("refresh=%d write=%d profile=%d", refreshes.Load(), writes.Load(), profiles.Load())
	}
}

func TestSub2APICreatePreservesOneTimeSecretAndRejectsOperationReuse(t *testing.T) {
	var writes atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/api/v1/auth/me":
			_, _ = w.Write([]byte(`{"code":0,"data":{"id":7}}`))
		case r.URL.Path == "/api/v1/keys" && r.Method == http.MethodPost:
			writes.Add(1)
			_, _ = w.Write([]byte(`{"code":0,"data":{"id":9,"group_id":null,"key":"fixture-one-time-key"}}`))
		case r.URL.Path == "/api/v1/keys" && r.Method == http.MethodGet:
			_, _ = w.Write([]byte(`{"code":0,"data":{"items":[{"id":9,"key":"fixture***","group_id":null}],"total":1}}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "sub", System: "sub2api", Domain: server.URL}
	if err := repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("sub_accounts.json", []model.Account{{Name: "alice", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"}}); err != nil {
		t.Fatal(err)
	}
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	req := map[string]any{"ref": "site:sub:0", "name": "one", "operation_id": "fixture-one-time-operation"}
	created, _ := svc.Create(context.Background(), req)
	account, _ := created["account"].(map[string]any)
	rows, _ := account["keys"].([]any)
	if created["outcome"] != "confirmed" || len(rows) != 1 || rows[0].(map[string]any)["key"] != "fixture-one-time-key" || rows[0].(map[string]any)["masked"] != false {
		t.Fatalf("creation did not retain one-time secret, outcome=%v keys=%d", created["outcome"], len(rows))
	}
	req["name"] = "different"
	reused, _ := svc.Create(context.Background(), req)
	if reused["outcome"] != "not_sent" || writes.Load() != 1 {
		t.Fatalf("operation reused with different parameters, outcome=%v writes=%d", reused["outcome"], writes.Load())
	}
}

func TestLegacyDiskCachePreservesSecretsAndReportsFullPageUncertainty(t *testing.T) {
	for _, tc := range []struct {
		name      string
		rows      int
		total     int
		explicit  bool
		known     bool
		truncated bool
	}{
		{name: "ambiguous-full-page", rows: 100, total: 100, known: false, truncated: true},
		{name: "known-larger-total", rows: 100, total: 125, known: true, truncated: true},
		{name: "short-complete-page", rows: 99, total: 99, known: true, truncated: false},
		{name: "explicit-complete-page", rows: 100, total: 100, explicit: true, known: true, truncated: false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var requests atomic.Int32
			svc, repo := keyFixture(t, func(w http.ResponseWriter, r *http.Request) {
				requests.Add(1)
				http.Error(w, "unexpected cache miss", http.StatusInternalServerError)
			})
			site, account, err := svc.resolve("site:demo:0")
			if err != nil {
				t.Fatal(err)
			}
			owner := digest(site, account)
			rows := make([]any, tc.rows)
			for i := range rows {
				rows[i] = map[string]any{"id": i + 1, "name": "fixture", "key": "fixture-saved-key", "masked": false}
			}
			result := map[string]any{"success": true, "keys": rows, "total": tc.total, "truncated": tc.total > tc.rows}
			if tc.explicit {
				result["total_known"] = true
			}
			if err := repo.Write(cacheFile, diskCache{Version: 1, Entries: map[string]entry{owner: {TS: time.Now(), Owner: owner, Result: result}}}); err != nil {
				t.Fatal(err)
			}
			reloaded := New(repo, svc.client)
			out, _ := reloaded.List(context.Background(), []string{"site:demo:0"}, false)
			cached := onlyAccount(t, out)
			cachedRows, _ := cached["keys"].([]any)
			if cached["success"] != true || cached["total_known"] != tc.known || cached["truncated"] != tc.truncated || len(cachedRows) != tc.rows || requests.Load() != 0 {
				t.Fatalf("legacy metadata mismatch, known=%v truncated=%v rows=%d requests=%d", cached["total_known"], cached["truncated"], len(cachedRows), requests.Load())
			}
			if cachedRows[0].(map[string]any)["key"] != "fixture-saved-key" || cachedRows[0].(map[string]any)["masked"] != false {
				t.Fatal("legacy cache lost its complete key")
			}
		})
	}
}
