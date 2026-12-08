package checkin

import (
	"context"
	"reflect"
	"sync"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
	"newapi-manager/internal/store"
)

type retryProvider func(context.Context, model.Site, model.Account) (Result, error)

func (retryProvider) Name() string { return "retry-test" }

func (p retryProvider) Checkin(ctx context.Context, site model.Site, account model.Account) (Result, error) {
	return p(ctx, site, account)
}

type reportFailures chan notify.Message

func (r reportFailures) Notify(_ context.Context, msg notify.Message) error {
	r <- msg
	return nil
}

func retryFixture(t *testing.T, sites []model.Site, accounts map[string][]string, provider retryProvider) *Service {
	t.Helper()
	repo := store.New(t.TempDir())
	for i := range sites {
		sites[i].CheckinProvider = provider.Name()
		var rows []model.Account
		for _, name := range accounts[sites[i].ID] {
			rows = append(rows, model.Account{Name: name, Auth: "token", UserID: name})
		}
		if err := repo.Write(store.SiteAccountsFile(sites[i].ID), rows); err != nil {
			t.Fatal(err)
		}
	}
	if err := repo.Write("newapi_sites.json", sites); err != nil {
		t.Fatal(err)
	}
	service := New(repo, nil)
	t.Cleanup(service.Close)
	if err := service.Providers().Register(provider); err != nil {
		t.Fatal(err)
	}
	return service
}

func TestAutomaticCheckinRetriesAndSendsOneSummary(t *testing.T) {
	sites := []model.Site{
		{ID: "one", Label: "Site one", AutoCheckin: true},
		{ID: "two", Label: "Site two", AutoCheckin: true},
	}
	var mu sync.Mutex
	calls := map[string]int{}
	provider := retryProvider(func(_ context.Context, _ model.Site, account model.Account) (Result, error) {
		mu.Lock()
		defer mu.Unlock()
		calls[account.Name]++
		switch account.Name {
		case "requires-user":
			return Result{Status: statusManual}, nil
		case "recovers":
			if calls[account.Name] == 2 {
				return Result{Status: statusAlready}, nil
			}
		}
		return Result{Status: statusFailed}, nil
	})
	s := retryFixture(t, sites, map[string][]string{
		"one": {"first-failure", "recovers", "requires-user"},
		"two": {"second-failure"},
	}, provider)
	s.retryDelays = [3]time.Duration{}
	reports := make(reportFailures, 2)
	s.SetFailureNotifier(reports)
	targets, err := s.automaticTargets()
	if err != nil {
		t.Fatal(err)
	}
	if err := s.startAutomatic(context.Background(), targets); err != nil {
		t.Fatal(err)
	}

	select {
	case report := <-reports:
		want := notify.Message{Subject: "签到失败提醒", Body: "共 2 个账号重试 3 次后仍未签到。请打开签到页查看原因。\n1. Site one（first-failure）\n2. Site two（second-failure）\n"}
		if report != want {
			t.Fatalf("failure report = %+v", report)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("missing automatic check-in summary")
	}
	if err := s.startAutomatic(context.Background(), targets); err != nil {
		t.Fatal(err)
	}
	s.notifyTasks.Wait()
	if len(reports) != 0 {
		t.Fatal("a completed same-day run sent a second notification")
	}
	mu.Lock()
	defer mu.Unlock()
	if want := (map[string]int{"first-failure": 4, "second-failure": 4, "recovers": 2, "requires-user": 1}); !reflect.DeepEqual(calls, want) {
		t.Fatalf("provider calls = %v, want %v", calls, want)
	}
}

func TestStoppingScheduledRetryCancelsWait(t *testing.T) {
	calls := make(chan struct{}, 5)
	s := retryFixture(t, []model.Site{{ID: "one", Label: "Site one", AutoCheckin: true}}, map[string][]string{"one": {"account"}},
		retryProvider(func(context.Context, model.Site, model.Account) (Result, error) {
			calls <- struct{}{}
			return Result{Status: statusFailed}, nil
		}))
	s.retryDelays = [3]time.Duration{time.Hour, time.Hour, time.Hour}
	reports := make(reportFailures, 1)
	s.SetFailureNotifier(reports)
	if err := s.startAutomatic(context.Background(), []automaticTarget{{"one", "fast"}}); err != nil {
		t.Fatal(err)
	}
	select {
	case <-calls:
	case <-time.After(3 * time.Second):
		t.Fatal("check-in did not start")
	}
	if err := s.Stop("one"); err != nil {
		t.Fatal(err)
	}
	s.notifyTasks.Wait()
	if len(calls) > 0 || len(reports) > 0 || boolAny(s.Status("one")["running"]) {
		t.Fatal("stopped job retried or sent an alert")
	}
}
