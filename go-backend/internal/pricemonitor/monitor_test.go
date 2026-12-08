package pricemonitor

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

type inbox []notify.Message

func (i *inbox) Notify(_ context.Context, message notify.Message) error {
	*i = append(*i, message)
	return nil
}

func number(n float64) *float64 { return &n }
func limit(n int64) *int64      { return &n }

func quote(name string, input float64) upstream.PricingModel {
	return upstream.PricingModel{Name: name, Unit: "million_tokens", Base: upstream.Prices{Input: number(input)}}
}

func group(id string, rate float64, models ...upstream.PricingModel) upstream.PricingGroup {
	return upstream.PricingGroup{ID: id, Name: id, DefaultMultiplier: number(rate), Models: models}
}

func pricing(scope string, groups ...upstream.PricingGroup) upstream.SitePricing {
	return upstream.SitePricing{Scope: scope, Source: "/api/pricing", Groups: groups}
}

func setup(t *testing.T) (*store.Repository, model.Site) {
	t.Helper()
	repo := store.New(t.TempDir())
	site := model.Site{ID: "example", Label: "Example", Domain: "https://pricing.example.test", PriceMonitor: true}
	if err := repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	return repo, site
}

func scan(t *testing.T, s *Service, scheduled bool) Status {
	t.Helper()
	if err := s.run(context.Background(), scheduled); err != nil {
		t.Fatal(err)
	}
	status, err := s.Status()
	if err != nil {
		t.Fatal(err)
	}
	return status
}

func TestPriceDiffCoalescesModelsAndRecordsActualChanges(t *testing.T) {
	before := quote("gpt", 1)
	before.HasLongContext = true
	before.LongContextMode = "marginal"
	before.Tiers = []upstream.PricingTier{{MinTokens: limit(100), Base: upstream.Prices{Output: number(2)}}}
	after := before
	after.Base.Input = number(1.00000001)
	after.Tiers = []upstream.PricingTier{{MinTokens: limit(200), Base: upstream.Prices{Output: number(3)}}}
	dynamic := quote("dynamic", 1)
	dynamic.HasLongContext, dynamic.LongContextMode, dynamic.DynamicSignature = true, "dynamic", "first"
	newDynamic := dynamic
	newDynamic.DynamicSignature = "second"
	newDynamic.TimePricingSummary = "晚间 ×2"
	newModel := quote("new-model", 0)
	newModel.HasLongContext = true

	oldGroup := group("a", 1, before, dynamic, quote("renamed-price", 1))
	oldGroup.UserMultiplier, oldGroup.PeakSummary = number(1.1), "工作日 2 倍"
	newGroup := group("a", 2, after, newDynamic, quote("renamed-price", 0), newModel)
	newGroup.UserMultiplier, newGroup.PeakSummary = number(1.3), "工作日 3 倍"
	old := snapshot{SitePricing: pricing("account", oldGroup, group("b", 1))}
	current := pricing("account", newGroup, group("b", 1, newModel))
	changes, push, missing := diff(old, current, 1)
	if len(changes) != 6 || len(push) != 6 || len(missing) != 0 {
		t.Fatalf("changes = %+v, push = %+v, missing = %+v", changes, push, missing)
	}
	for _, c := range changes {
		switch c.Kind {
		case "model_added":
			if c.Model != "new-model" || !c.HasLongContext || !slices.Equal(c.Groups, []string{"a", "b"}) {
				t.Fatal(c)
			}
		case "multiplier_changed":
			if c.Model == "" && c.After != "默认倍率 2、专属倍率 1.3、分时 工作日 3 倍" {
				t.Fatal(c)
			}
			if c.Model != "" && (c.Model != "dynamic" || c.After != "晚间 ×2") {
				t.Fatal(c)
			}
		case "price_changed":
			if c.Model != "renamed-price" || c.Before != "输入 1" || c.After != "输入 0" {
				t.Fatal(c)
			}
		case "long_context_changed":
			if c.Model == "gpt" && (!strings.Contains(c.After, "200–不限 token") || !strings.Contains(c.After, "输出 3")) {
				t.Fatal(c)
			}
			if c.Model == "dynamic" && !strings.Contains(c.After, "规则已改") {
				t.Fatal(c)
			}
		}
	}
}

func TestFailedAccountScanKeepsSavedPrices(t *testing.T) {
	repo, site := setup(t)
	first := model.Account{Name: "first", Auth: "token", UserID: "1", AccessToken: "fixture-first"}
	second := model.Account{Name: "second", Auth: "token", UserID: "2", AccessToken: "fixture-second"}
	if err := repo.Write(store.SiteAccountsFile(site.ID), []model.Account{first, second}); err != nil {
		t.Fatal(err)
	}
	mode := "account"
	var calls int
	var messages inbox
	s, err := New(repo, func(_ context.Context, _ model.Site, account *model.Account) (upstream.SitePricing, error) {
		calls++
		if account == nil || account.Name != "first" {
			t.Fatalf("requested the wrong account: %+v", account)
		}
		if mode == "err" {
			return upstream.SitePricing{}, errors.New("登录已过期（HTTP 401），请重新登录")
		}
		return pricing(mode, group("normal", 1, quote("gpt", 1))), nil
	}, &messages)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	firstRun := scan(t, s, true)
	if len(firstRun.Sites) != 1 || firstRun.Sites[0].Scope != "account" || len(firstRun.Changes) != 0 {
		t.Fatal(firstRun)
	}
	file := filepath.Join(repo.Root, snapshotFile(site.ID))
	original, err := os.ReadFile(file)
	if err != nil {
		t.Fatal(err)
	}
	if err := repo.Write(store.SiteAccountsFile(site.ID), []model.Account{second, first}); err != nil {
		t.Fatal(err)
	}
	for _, mode = range []string{"err", "public"} {
		status := scan(t, s, true)
		if status.Sites[0].Error == "" || status.Sites[0].Scope != "account" || len(status.Changes) != 0 {
			t.Fatal(status)
		}
		current, err := os.ReadFile(file)
		if err != nil || !bytes.Equal(original, current) {
			t.Fatal("previous account quote changed after a failed scan", err)
		}
	}
	if calls != 3 || len(messages) != 0 {
		t.Fatalf("calls %d, notices %v", calls, messages)
	}
}

func TestRemovalNeedsTwoScheduledScansAndWebKeepsUnfilteredHistory(t *testing.T) {
	repo, _ := setup(t)
	var messages inbox
	models := []upstream.PricingModel{quote("Gpt", 1)}
	rate := 1.0
	fail := false
	fetch := func(_ context.Context, _ model.Site, account *model.Account) (upstream.SitePricing, error) {
		if account != nil {
			t.Fatal("a site without an account should use public prices")
		}
		if fail {
			return upstream.SitePricing{}, errors.New("查询失败")
		}
		return pricing("public", group("normal", rate, models...)), nil
	}
	s, err := New(repo, fetch, &messages)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { s.Close() }()
	if err := s.UpdateSettings(Settings{IntervalHours: 6, Keywords: []string{" gPt "}}); err != nil {
		t.Fatal(err)
	}
	scan(t, s, true)
	models, rate = []upstream.PricingModel{quote("other", 1)}, 2
	manual := scan(t, s, false)
	if len(manual.Changes) != 3 || len(messages) != 1 ||
		strings.Contains(messages[0].Body, "Gpt") || strings.Contains(messages[0].Body, "other") ||
		!strings.Contains(messages[0].Body, "默认倍率 2") {
		t.Fatalf("history %+v, notifications %+v", manual.Changes, messages)
	}
	scan(t, s, true)
	scan(t, s, false)
	models = append(models, quote("Gpt", 1))
	scan(t, s, true)
	if len(messages) != 1 {
		t.Fatalf("temporary absence sent a notification: %+v", messages)
	}

	models = models[:1]
	scan(t, s, true)
	fail = true
	scan(t, s, true)
	fail = false
	scan(t, s, true)
	s.Close()
	s, err = New(repo, fetch, &messages)
	if err != nil {
		t.Fatal(err)
	}
	if len(messages) != 1 {
		t.Fatalf("a failed check counted toward confirmation: %+v", messages)
	}
	confirmed := scan(t, s, true)
	scan(t, s, true)
	if len(messages) != 2 || !strings.Contains(messages[1].Body, "Gpt") ||
		!strings.Contains(messages[1].Body, "连续两次定时巡检") || len(confirmed.Changes) != 5 {
		t.Fatalf("history %+v, notifications %+v", confirmed.Changes, messages)
	}
}

func TestHistoryKeepsMostRecentThousandChanges(t *testing.T) {
	repo, _ := setup(t)
	var messages inbox
	models := []upstream.PricingModel{quote("old", 1)}
	s, err := New(repo, func(context.Context, model.Site, *model.Account) (upstream.SitePricing, error) {
		return pricing("public", group("normal", 1, models...)), nil
	}, &messages)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	scan(t, s, false)
	history := make([]Change, historyLimit)
	history[historyLimit-1] = Change{Model: "oldest"}
	if err := repo.Write(changesFile, history); err != nil {
		t.Fatal(err)
	}
	models = append(models, quote("newest", 1))
	updated := scan(t, s, false).Changes
	if len(updated) != historyLimit || updated[0].Model != "newest" || updated[historyLimit-1].Model == "oldest" {
		t.Fatalf("unexpected truncated history (%d entries)", len(updated))
	}
}

func TestScheduleKeepsDueTimeAfterRestart(t *testing.T) {
	repo, _ := setup(t)
	last := time.Now().UTC().Add(-4 * time.Hour)
	if err := repo.Write(settingsFile, savedSettings{Settings: Settings{IntervalHours: 6}, LastScheduledAt: &last}); err != nil {
		t.Fatal(err)
	}
	var messages inbox
	s, err := New(repo, nil, &messages)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	if err := s.StartSchedule(); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		status, err := s.Status()
		if err != nil {
			t.Fatal(err)
		}
		if status.NextAt != nil {
			if !status.NextAt.Equal(last.Add(6 * time.Hour)) {
				t.Fatalf("next scheduled check = %v, want %v", status.NextAt, last.Add(6*time.Hour))
			}
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("scheduled check was not registered")
}
