package checkin

import (
	"context"
	"errors"
	"math"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type controlledProvider struct {
	check func(context.Context, model.Account) (map[string]any, error)
	info  func(context.Context, model.Account) (map[string]any, error)
}

func (p controlledProvider) Name() string { return "controlled" }
func (p controlledProvider) Probe(context.Context, model.Site) (map[string]any, error) {
	return map[string]any{"enabled": false}, nil
}
func (p controlledProvider) Checkin(ctx context.Context, _ model.Site, a model.Account, _ string) (map[string]any, error) {
	return p.check(ctx, a)
}
func (p controlledProvider) Info(ctx context.Context, _ model.Site, a model.Account) (map[string]any, error) {
	if p.info != nil {
		return p.info(ctx, a)
	}
	return map[string]any{"success": true, "checked_in_today": false}, nil
}

func lifecycleService(t *testing.T, count int, p controlledProvider) (*Service, model.Site, []model.Account) {
	t.Helper()
	site := model.Site{ID: "demo", AccountsFile: "demo_accounts.json", CheckinProvider: "controlled", CheckinMode: "server"}
	accounts := []model.Account{{Name: "a", Auth: "token", UserID: "1", AccessToken: "fake"}}
	if count > 1 {
		accounts = append(accounts, model.Account{Name: "b", Auth: "token", UserID: "2", AccessToken: "fake-2"})
	}
	repo := testRepo(t, site, accounts)
	sites, err := repo.Sites()
	if err != nil {
		t.Fatal(err)
	}
	site = sites[0]
	accounts, err = repo.Accounts(site)
	if err != nil {
		t.Fatal(err)
	}
	svc := New(repo, upstream.New(repo, ""))
	if err := svc.Providers().Register(p); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(svc.Close)
	return svc, site, accounts
}

func TestStopWaitsForWorkerAndRejectsOverlappingStart(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(ctx context.Context, _ model.Account) (map[string]any, error) {
		calls.Add(1)
		close(entered)
		<-ctx.Done()
		<-release
		return nil, ctx.Err()
	}})
	if _, err := svc.Start(context.Background(), "site", "demo", "fast"); err != nil {
		t.Fatal(err)
	}
	<-entered
	stopped := make(chan struct{})
	go func() { _ = svc.Stop("site", "demo"); close(stopped) }()
	select {
	case <-stopped:
		close(release)
		t.Fatal("Stop returned before worker cleanup")
	case <-time.After(30 * time.Millisecond):
	}
	out, err := svc.Start(context.Background(), "site", "demo", "fast")
	if err != nil {
		t.Fatal(err)
	}
	if out["success"] != false {
		t.Error("start overlapped stopping worker")
	}
	close(release)
	<-stopped
	if calls.Load() != 1 {
		t.Errorf("calls = %d", calls.Load())
	}
	if svc.Status("site", "demo")["running"] != false {
		t.Fatal("stopped state still running")
	}
}

func TestClosePreventsRestart(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true}, nil
	}})
	svc.Close()
	if _, err := svc.Start(context.Background(), "site", "demo", "fast"); err == nil {
		t.Fatal("closed service accepted a new run")
	}
}

func TestSlowRunWaitsBetweenAccountsAndCanStop(t *testing.T) {
	first := make(chan struct{})
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 2, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		if calls.Add(1) == 1 {
			close(first)
		}
		return map[string]any{"success": true}, nil
	}})
	if _, err := svc.Start(context.Background(), "site", "demo", "slow"); err != nil {
		t.Fatal(err)
	}
	<-first
	deadline := time.Now().Add(time.Second)
	for svc.Status("site", "demo")["next_at"] == nil && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if calls.Load() != 1 {
		t.Errorf("slow run submitted %d accounts without waiting", calls.Load())
	}
	if svc.Status("site", "demo")["next_at"] == nil {
		t.Error("slow wait has no next_at")
	}
	if err := svc.Stop("site", "demo"); err != nil {
		t.Fatal(err)
	}
}

func TestSyncDoesNotDowngradeConfirmedServerSuccess(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	waitState(t, svc, "demo", statusSigned)
	out, err := svc.Sync(context.Background(), "demo", nil)
	if err != nil {
		t.Fatal(err)
	}
	if out["checked_in"] != 1 {
		t.Errorf("sync lost confirmed success: %#v", out)
	}
	if svc.Status("site", "demo")["accounts"].(map[string]any)["a"].(map[string]any)["status"] != statusSigned {
		t.Fatal("sync downgraded confirmed result")
	}
}

func TestConfirmationDoesNotRelabelYesterdayAsToday(t *testing.T) {
	svc, site, accounts := lifecycleService(t, 2, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) { return nil, nil }})
	st := blank(site)
	st["date"] = time.Now().AddDate(0, 0, -1).Format("2006-01-02")
	st["accounts"] = map[string]any{"a": map[string]any{"status": statusSigned, "auth": "token", "user_id": "1"}, "b": map[string]any{"status": statusSigned, "auth": "token", "user_id": "2"}}
	if err := svc.repo.Write(svc.repo.StateFile(site), st); err != nil {
		t.Fatal(err)
	}
	svc.Confirm("demo", []model.Confirmation{{Name: accounts[0].Name, Auth: "token", UserID: "1", Status: statusSigned, CheckedAt: float64(time.Now().Unix())}})
	got := svc.Status("site", "demo")
	if rec := got["accounts"].(map[string]any)["b"].(map[string]any); rec["status"] == statusSigned {
		t.Fatal("yesterday success became today's success")
	}
}

func TestStatusDeepCopiesTypedSlices(t *testing.T) {
	svc, site, _ := lifecycleService(t, 1, controlledProvider{})
	svc.mu.Lock()
	st, err := svc.loadState("site:demo", "site", site)
	if err != nil {
		svc.mu.Unlock()
		t.Fatal(err)
	}
	st["order"] = []string{"a"}
	st["details"] = []map[string]any{{"value": "original"}}
	svc.mu.Unlock()
	got := svc.Status("site", "demo")
	got["order"].([]string)[0] = "changed"
	got["details"].([]map[string]any)[0]["value"] = "changed"
	again := svc.Status("site", "demo")
	if again["order"].([]string)[0] != "a" || again["details"].([]map[string]any)[0]["value"] != "original" {
		t.Fatal("status shares nested state")
	}
}

func TestInFlightResultCannotAttachToReplacementIdentity(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	svc, site, accounts := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		close(entered)
		<-release
		return map[string]any{"success": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	accounts[0].UserID = "replacement"
	if err := svc.repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	close(release)
	_ = svc.Stop("site", "demo")
	st := svc.Status("site", "demo")
	rec := st["accounts"].(map[string]any)["a"].(map[string]any)
	if rec["status"] == statusSigned || rec["user_id"] != "replacement" {
		t.Fatalf("result attached to stale identity: %#v", rec)
	}
}

func TestInFlightResultDoesNotBecomeNewDaySuccess(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		close(entered)
		<-release
		return map[string]any{"success": true}, nil
	}})
	var current atomic.Int64
	base := time.Now()
	current.Store(base.Unix())
	svc.now = func() time.Time { return time.Unix(current.Load(), 0) }
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	current.Store(base.AddDate(0, 0, 1).Unix())
	close(release)
	_ = svc.Stop("site", "demo")
	st := svc.Status("site", "demo")
	if st["date"] != base.AddDate(0, 0, 1).Format("2006-01-02") || st["signed"] != 0 {
		t.Fatalf("stale day result: %#v", st)
	}
}

func TestSuccessObservationIsFlushedBeforeStopReturns(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true, "quota": 12.0, "used": 3.0}, nil
	}})
	setter, ok := any(svc).(interface {
		SetObservationHandler(func(model.Site, model.Account, map[string]any) error)
	})
	if !ok {
		t.Fatal("observation recording is not connected")
	}
	entered, release := make(chan struct{}), make(chan struct{})
	setter.SetObservationHandler(func(site model.Site, a model.Account, result map[string]any) error {
		if site.ID != "demo" || a.UserID != "1" || result["quota"] != 12.0 {
			t.Error("wrong observation identity")
		}
		close(entered)
		<-release
		return errors.New("disk unavailable")
	})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	stopped := make(chan struct{})
	go func() { _ = svc.Stop("site", "demo"); close(stopped) }()
	select {
	case <-stopped:
		close(release)
		t.Fatal("Stop returned before observation completed")
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	<-stopped
	st := svc.Status("site", "demo")
	if st["accounts"].(map[string]any)["a"].(map[string]any)["status"] != statusSigned {
		t.Fatal("observation error downgraded success")
	}
	if len(st["logs"].([]any)) == 0 {
		t.Fatal("observation save failure was hidden")
	}
}

func TestSlowRunUsesConfiguredMinuteBounds(t *testing.T) {
	first := make(chan struct{})
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 2, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		if calls.Add(1) == 1 {
			close(first)
		}
		return map[string]any{"success": true}, nil
	}})
	api := requireSettings(t, svc)
	_, err := api.UpdateSettings(map[string]any{"agentrouter_gap_min": 2, "agentrouter_gap_max": 2})
	if err != nil {
		t.Fatal(err)
	}
	_, _ = svc.Start(context.Background(), "site", "demo", "slow")
	<-first
	deadline := time.Now().Add(time.Second)
	var st map[string]any
	for time.Now().Before(deadline) {
		st = svc.Status("site", "demo")
		if st["next_at"] != nil {
			break
		}
		time.Sleep(time.Millisecond)
	}
	next, err := time.ParseInLocation("2006-01-02 15:04:05", stringAny(st["next_at"]), time.Local)
	if err != nil {
		t.Fatal(err)
	}
	if delay := time.Until(next); delay < 119*time.Second || delay > 121*time.Second {
		t.Fatalf("configured delay ignored: %s", delay)
	}
	_ = svc.Stop("site", "demo")
}

func TestConcurrentStartCreatesOneWorker(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var once sync.Once
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		once.Do(func() { close(entered) })
		<-release
		return map[string]any{"success": true}, nil
	}})
	var wg sync.WaitGroup
	var accepted atomic.Int32
	for range 20 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			out, err := svc.Start(context.Background(), "site", "demo", "fast")
			if err == nil && out["success"] == true {
				accepted.Add(1)
			}
		}()
	}
	wg.Wait()
	<-entered
	close(release)
	_ = svc.Stop("site", "demo")
	if accepted.Load() != 1 || calls.Load() != 1 {
		t.Fatalf("accepted=%d calls=%d", accepted.Load(), calls.Load())
	}
}

func TestSignedAggregateIncludesAlready(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true, "already_signed": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	st := waitState(t, svc, "demo", statusAlready)
	if st["signed"] != 1 || st["already"] != 1 || st["done"] != 1 {
		t.Fatalf("completed aggregate: %#v", st)
	}
}

func TestSyncUsesProviderManualResult(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": false, "status": "manual", "message": "需要原站验证"}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	waitState(t, svc, "demo", statusManual)
}

func TestRestartKeepsLegacyPythonSuccessWithoutIdentityFields(t *testing.T) {
	var calls atomic.Int32
	svc, site, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		return map[string]any{"success": true}, nil
	}})
	// Legacy Python buckets used names, without identity/auth fields. Generic
	// sites require their explicit identity, and must not inherit this record.
	st := blank(site)
	st["date"] = svc.today()
	st["accounts"] = map[string]any{"a": map[string]any{"status": statusSigned}}
	if err := svc.repo.Write(svc.repo.StateFile(site), st); err != nil {
		t.Fatal(err)
	}
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	waitState(t, svc, "demo", statusSigned)
	if calls.Load() != 1 {
		t.Fatalf("generic site inherited unbound legacy success: %d", calls.Load())
	}
}

func TestStopReportsFinalPersistenceFailure(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	svc, site, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		close(entered)
		<-release
		return map[string]any{"success": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	// Make the next atomic write impossible without touching any real data.
	if err := os.Mkdir(svc.repo.StateFile(site)+".tmp", 0700); err != nil {
		t.Fatal(err)
	}
	close(release)
	if err := svc.Stop("site", "demo"); err == nil {
		t.Fatal("final persistence failure was hidden")
	}
	st := svc.Status("site", "demo")
	if st["persistence_error"] == nil || st["accounts"].(map[string]any)["a"].(map[string]any)["status"] != statusSigned {
		t.Fatalf("success/persistence diagnostics lost: %#v", st)
	}
}

func TestCrossDayFinishPersistsNewDateWithoutSuccess(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	svc, site, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		close(entered)
		<-release
		return map[string]any{"success": true}, nil
	}})
	var current atomic.Int64
	base := time.Now()
	current.Store(base.Unix())
	svc.now = func() time.Time { return time.Unix(current.Load(), 0) }
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	current.Store(base.AddDate(0, 0, 1).Unix())
	close(release)
	_ = svc.Stop("site", "demo")
	var disk map[string]any
	if err := svc.repo.Read(filepath.Base(svc.repo.StateFile(site)), &disk); err != nil {
		t.Fatal(err)
	}
	if disk["date"] != base.AddDate(0, 0, 1).Format("2006-01-02") || disk["signed"] != float64(0) {
		t.Fatalf("disk has stale date: %#v", disk)
	}
}

func TestLegacyPythonStateRetainsSameDayNameBoundSuccess(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	if err := svc.repo.Write("agentrouter_accounts.json", []model.Account{{Name: "a", Username: "user", Password: "fake"}}); err != nil {
		t.Fatal(err)
	}
	if err := svc.repo.Write("checkin_state.json", map[string]any{"date": svc.today(), "accounts": map[string]any{"a": map[string]any{"status": "signed", "message": "已完成"}}, "running": true, "total": 1}); err != nil {
		t.Fatal(err)
	}
	st := svc.Status("login", "")
	if st["running"] != false || st["signed"] != 1 {
		t.Fatalf("Python legacy state was not restored: %#v", st)
	}
}

func TestDailyCatchupIgnoresStaleIdentityAndSkipsCompletedAccounts(t *testing.T) {
	var calls atomic.Int32
	svc, site, accounts := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		return map[string]any{"success": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	waitState(t, svc, "demo", statusSigned)
	targets := []automaticTarget{{kind: "site", id: "demo", mode: "fast"}}
	if err := svc.startAutomatic(context.Background(), targets); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 1 {
		t.Fatal("completed account was resubmitted")
	}
	accounts[0].UserID = "new"
	if err := svc.repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	if err := svc.startAutomatic(context.Background(), targets); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(time.Second)
	for calls.Load() < 2 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if calls.Load() != 2 {
		t.Fatal("replacement identity inherited old success")
	}
}

func TestQueuedAccountChangedBeforeSubmitIsNotSent(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	svc, site, accounts := lifecycleService(t, 2, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		if calls.Add(1) == 1 {
			close(entered)
			<-release
		}
		return map[string]any{"success": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	accounts[1].UserID = "replacement"
	if err := svc.repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	close(release)
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		if svc.Status("site", "demo")["running"] == false {
			break
		}
		time.Sleep(time.Millisecond)
	}
	if calls.Load() != 1 {
		t.Fatalf("submitted outdated queued account: %d calls", calls.Load())
	}
}

func TestSingleAccountCheckinPersistsConfirmedResult(t *testing.T) {
	svc, site, accounts := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true, "used": 2.0, "quota": 3.0}, nil
	}})
	var observations atomic.Int32
	svc.SetObservationHandler(func(model.Site, model.Account, map[string]any) error { observations.Add(1); return nil })
	out, err := svc.CheckinAccount(context.Background(), site, accounts[0], "one-use-proof")
	if err != nil || out["success"] != true {
		t.Fatalf("result: %#v %v", out, err)
	}
	st := svc.Status("site", "demo")
	if st["signed"] != 1 || st["running"] != false || observations.Load() != 1 {
		t.Fatalf("single result not integrated: %#v observations=%d", st, observations.Load())
	}
	var disk map[string]any
	if err := svc.repo.Read(svc.repo.StateFile(site), &disk); err != nil {
		t.Fatal(err)
	}
	if disk["signed"] != float64(1) {
		t.Fatal("confirmed result not persisted")
	}
}

func TestSingleAccountCheckinRefusesActiveBatch(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	svc, site, accounts := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		if calls.Add(1) == 1 {
			close(entered)
			<-release
		}
		return map[string]any{"success": true}, nil
	}})
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	<-entered
	out, err := svc.CheckinAccount(context.Background(), site, accounts[0], "proof")
	close(release)
	_ = svc.Stop("site", "demo")
	if err == nil && out["success"] == true {
		t.Fatal("single submission overlapped active batch")
	}
	if calls.Load() != 1 {
		t.Fatalf("duplicate submissions=%d", calls.Load())
	}
}

func TestConfirmationRequiresDatedFiniteTimestampAndKeepsOriginalTime(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	for _, stamp := range []float64{0, -1, math.NaN(), math.Inf(1)} {
		out := svc.Confirm("demo", []model.Confirmation{{Name: "a", Auth: "token", UserID: "1", Status: statusSigned, CheckedAt: stamp}})
		if out["accepted"] != 0 {
			t.Errorf("accepted invalid checked_at %v", stamp)
		}
	}
	now := time.Now()
	first := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 1, 0, now.Location())
	out := svc.Confirm("demo", []model.Confirmation{{Name: "a", Auth: "token", UserID: "1", Status: statusSigned, CheckedAt: float64(first.Unix())}})
	if out["accepted"] != 1 {
		t.Fatal("valid confirmation rejected")
	}
	record := out["status"].(map[string]any)["accounts"].(map[string]any)["a"].(map[string]any)
	if record["time"] != first.Format("2006-01-02 15:04:05") {
		t.Fatalf("actual confirmation timestamp lost: %#v", record)
	}
	out = svc.Confirm("demo", []model.Confirmation{{Name: "a", Auth: "token", UserID: "1", Status: statusAlready, CheckedAt: float64(first.Add(time.Second).Unix())}})
	record = out["status"].(map[string]any)["accounts"].(map[string]any)["a"].(map[string]any)
	if record["time"] != first.Format("2006-01-02 15:04:05") {
		t.Fatal("repeat confirmation changed original success time")
	}
}
