package checkin

import (
	"context"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

type settingsService interface {
	Init() error
	Settings() (map[string]any, error)
	UpdateSettings(map[string]any) (map[string]any, error)
	Reconfigure() error
}

func requireSettings(t *testing.T, s *Service) settingsService {
	t.Helper()
	v, ok := any(s).(settingsService)
	if !ok {
		t.Fatal("check-in service does not restore/reconfigure settings")
	}
	return v
}

func TestSettingsMatchesPythonStorageAndValidation(t *testing.T) {
	svc, site, _ := lifecycleService(t, 1, controlledProvider{})
	api := requireSettings(t, svc)
	before, err := api.Settings()
	if err != nil {
		t.Fatal(err)
	}
	if before["agentrouter_gap_min"] != 30 || before["agentrouter_gap_max"] != 60 || before["anyrouter_auto"] != true || before["demo_auto"] != false {
		t.Fatalf("defaults: %#v", before)
	}
	after, err := api.UpdateSettings(map[string]any{"demo_auto": true, "anyrouter_auto": false, "agentrouter_auto": "false", "agentrouter_gap_min": float64(1500), "agentrouter_gap_max": float64(0), "unknown": true})
	if err != nil {
		t.Fatal(err)
	}
	if after["agentrouter_gap_min"] != 1 || after["agentrouter_gap_max"] != 1440 || after["agentrouter_auto"] != true || after["demo_auto"] != true {
		t.Fatalf("normalized settings: %#v", after)
	}
	var disk map[string]any
	if err := svc.repo.Read("checkin_settings.json", &disk); err != nil {
		t.Fatal(err)
	}
	if len(disk) != 4 || disk["demo_auto"] != nil || disk["unknown"] != nil {
		t.Fatalf("site setting stored in wrong file: %#v", disk)
	}
	sites, err := svc.repo.Sites()
	if err != nil || len(sites) != 1 || sites[0].ID != site.ID || !sites[0].AutoCheckin {
		t.Fatalf("site auto not persisted: %#v %v", sites, err)
	}
	after, err = api.UpdateSettings(map[string]any{"agentrouter_gap_min": true, "agentrouter_gap_max": 3.5})
	if err != nil {
		t.Fatal(err)
	}
	if after["agentrouter_gap_min"] != 1 || after["agentrouter_gap_max"] != 1440 {
		t.Fatalf("invalid interval accepted: %#v", after)
	}
}

func TestInitMigratesLegacySiteSwitchAndRunsOnlyOnce(t *testing.T) {
	var calls atomic.Int32
	svc, site, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		return map[string]any{"success": true}, nil
	}})
	if err := svc.repo.Write("checkin_settings.json", map[string]any{"demo_auto": true, "anyrouter_auto": false, "agentrouter_auto": false}); err != nil {
		t.Fatal(err)
	}
	api := requireSettings(t, svc)
	if err := api.Init(); err != nil {
		t.Fatal(err)
	}
	waitState(t, svc, "demo", statusSigned)
	if err := api.Init(); err != nil {
		t.Fatal(err)
	}
	if err := api.Reconfigure(); err != nil {
		t.Fatal(err)
	}
	time.Sleep(20 * time.Millisecond)
	if calls.Load() != 1 {
		t.Fatalf("duplicate startup: %d", calls.Load())
	}
	if !svc.Scheduler().Running("daily-checkin") {
		t.Fatal("daily schedule not registered")
	}
	var disk map[string]any
	_ = svc.repo.Read("checkin_settings.json", &disk)
	if disk["demo_auto"] != nil {
		t.Fatal("legacy switch not removed")
	}
	sites, _ := svc.repo.Sites()
	if !sites[0].AutoCheckin || sites[0].ID != site.ID {
		t.Fatal("legacy switch not migrated")
	}
	if svc.Status("site", "demo")["trigger"] != "auto" {
		t.Fatal("startup run not marked auto")
	}
}

func TestDisabledAutomaticSettingsDoNotDisableManualRun(t *testing.T) {
	var calls atomic.Int32
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		return map[string]any{"success": true}, nil
	}})
	api := requireSettings(t, svc)
	if _, err := api.UpdateSettings(map[string]any{"anyrouter_auto": false, "agentrouter_auto": false, "demo_auto": false}); err != nil {
		t.Fatal(err)
	}
	if err := api.Init(); err != nil {
		t.Fatal(err)
	}
	if svc.Scheduler().Running("daily-checkin") || calls.Load() != 0 {
		t.Fatal("disabled automatic task started")
	}
	_, _ = svc.Start(context.Background(), "site", "demo", "fast")
	waitState(t, svc, "demo", statusSigned)
	if calls.Load() != 1 {
		t.Fatal("manual run was disabled")
	}
}

func TestSettingsRestoreErrorIsNotSilentlyIgnored(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	if err := svc.repo.Write("checkin_settings.json", []string{"wrong shape"}); err != nil {
		t.Fatal(err)
	}
	if err := requireSettings(t, svc).Init(); err == nil {
		t.Fatal("invalid persisted settings accepted")
	}
}

func TestDailyDelayTracksLocalMidnight(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	fn, ok := any(svc).(interface{ dailyDelay() time.Duration })
	if !ok {
		t.Fatal("local midnight schedule missing")
	}
	svc.now = func() time.Time { return time.Date(2026, 11, 6, 23, 59, 55, 0, time.FixedZone("local", 8*3600)) }
	if got := fn.dailyDelay(); got != 15*time.Second {
		t.Fatalf("delay=%s", got)
	}
}

func TestReconfigureDisablesFutureAutomaticRuns(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		return map[string]any{"success": true}, nil
	}})
	api := requireSettings(t, svc)
	if _, err := api.UpdateSettings(map[string]any{"demo_auto": true, "anyrouter_auto": false, "agentrouter_auto": false}); err != nil {
		t.Fatal(err)
	}
	if err := api.Init(); err != nil {
		t.Fatal(err)
	}
	waitState(t, svc, "demo", statusSigned)
	if _, err := api.UpdateSettings(map[string]any{"demo_auto": false}); err != nil {
		t.Fatal(err)
	}
	if svc.Scheduler().Running("daily-checkin") {
		t.Fatal("disabled daily scheduler still running")
	}
	svc.Close()
	if err := api.Reconfigure(); err == nil {
		t.Fatal("reconfigured closed service")
	}
}

func TestRestartDoesNotRepeatCompletedStartupCatchup(t *testing.T) {
	var calls atomic.Int32
	provider := controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
		calls.Add(1)
		return map[string]any{"success": true}, nil
	}}
	svc, _, _ := lifecycleService(t, 1, provider)
	api := requireSettings(t, svc)
	_, err := api.UpdateSettings(map[string]any{"demo_auto": true, "anyrouter_auto": false, "agentrouter_auto": false})
	if err != nil {
		t.Fatal(err)
	}
	if err = api.Init(); err != nil {
		t.Fatal(err)
	}
	waitState(t, svc, "demo", statusSigned)
	svc.Close()
	restarted := New(svc.repo, svc.upstream)
	defer restarted.Close()
	_ = restarted.Providers().Register(provider)
	if err = restarted.Init(); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 1 {
		t.Fatalf("restart repeated completed checkin: %d", calls.Load())
	}
	if !restarted.Scheduler().Running("daily-checkin") {
		t.Fatal("restart did not restore schedule")
	}
}

func TestReconfigureBeforeInitDoesNotEnableAutomaticTasks(t *testing.T) {
	svc, _, _ := lifecycleService(t, 1, controlledProvider{})
	if err := svc.Reconfigure(); err != nil {
		t.Fatal(err)
	}
	if svc.Scheduler().Running("daily-checkin") {
		t.Fatal("Reconfigure implicitly enabled automatic execution")
	}
}
