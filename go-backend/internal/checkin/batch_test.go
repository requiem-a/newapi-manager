package checkin

import (
	"context"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

type batchService interface {
	Batch(context.Context, string, []model.Account) (map[string]any, error)
}

func requireBatch(t *testing.T, s *Service) batchService {
	t.Helper()
	v, ok := any(s).(batchService)
	if !ok {
		t.Fatal("synchronous batch contract missing")
	}
	return v
}

func TestBatchReturnsCompletedRowsForProvidedAccounts(t *testing.T) {
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	_ = svc.Providers().Register(namedProvider{controlledProvider: controlledProvider{check: func(_ context.Context, a model.Account) (map[string]any, error) {
		calls.Add(1)
		return map[string]any{"success": true, "name": a.Name, "already_signed": a.Name == "b"}, nil
	}}})
	rows := []model.Account{{Name: "a", Auth: "token", UserID: "1"}, {Name: "b", Auth: "token", UserID: "2"}}
	out, err := requireBatch(t, svc).Batch(context.Background(), "token", rows)
	if err != nil {
		t.Fatal(err)
	}
	if out["success"] != true || calls.Load() != 2 || len(out["results"].([]map[string]any)) != 2 {
		t.Fatalf("not a completed batch: %#v", out)
	}
	summary := out["summary"].(map[string]any)
	if summary["total"] != 2 || summary["success"] != 2 || summary["new_signed"] != 1 {
		t.Fatalf("legacy summary contract: %#v", summary)
	}
	if svc.Status("token", "")["running"] != false {
		t.Fatal("batch returned before final state")
	}
}

func TestLoginFastReturnsPythonSummaryAndFinishedStatus(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	_ = svc.repo.Write("agentrouter_accounts.json", []model.Account{{Name: "a", Username: "a", Password: "fake"}})
	_ = svc.Providers().Register(namedProvider{controlledProvider: controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true}, nil
	}}})
	out, err := requireBatch(t, svc).Batch(context.Background(), "login", nil)
	if err != nil {
		t.Fatal(err)
	}
	summary := out["summary"].(map[string]any)
	if summary["new_signed"] != 1 || summary["already"] != 0 || summary["aborted"] != false {
		t.Fatalf("login fast contract: %#v", out)
	}
	status, ok := out["status"].(map[string]any)
	if !ok || status["running"] != false {
		t.Fatalf("not a finished status: %#v", out)
	}
}

type namedProvider struct{ controlledProvider }

func (namedProvider) Name() string { return "newapi" }

func TestBatchCancellationWaitsAndDoesNotSubmitRemainingAccounts(t *testing.T) {
	entered := make(chan struct{})
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	_ = svc.Providers().Register(namedProvider{controlledProvider: controlledProvider{check: func(ctx context.Context, a model.Account) (map[string]any, error) {
		calls.Add(1)
		close(entered)
		<-ctx.Done()
		return nil, ctx.Err()
	}}})
	api := requireBatch(t, svc)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error)
	go func() {
		_, err := api.Batch(ctx, "token", []model.Account{{Name: "a", Auth: "token", UserID: "1"}, {Name: "b", Auth: "token", UserID: "2"}})
		done <- err
	}()
	<-entered
	cancel()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("cancellation not reported")
		}
	case <-time.After(time.Second):
		t.Fatal("batch cancellation did not finish")
	}
	if calls.Load() != 1 || svc.Status("token", "")["running"] != false {
		t.Fatal("cancelled batch continued")
	}
}

func TestBatchAndAsyncRunAreMutuallyExclusive(t *testing.T) {
	entered, release := make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	_ = svc.Providers().Register(namedProvider{controlledProvider: controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		close(entered)
		<-release
		return map[string]any{"success": true}, nil
	}}})
	api := requireBatch(t, svc)
	done := make(chan struct{})
	go func() {
		_, _ = api.Batch(context.Background(), "token", []model.Account{{Name: "a", Auth: "token", UserID: "1"}})
		close(done)
	}()
	<-entered
	out, err := svc.Start(context.Background(), "token", "", "fast")
	close(release)
	<-done
	if err == nil && out["success"] == true {
		t.Fatal("async run overlapped sync batch")
	}
	if calls.Load() != 1 {
		t.Fatal("duplicate submit")
	}
}
