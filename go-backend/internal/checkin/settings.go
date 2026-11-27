package checkin

import (
	"context"
	"errors"
	"fmt"
	"math"
	"math/rand/v2"
	"os"
	"time"

	"newapi-manager/internal/model"
)

func defaultSettings() map[string]any {
	return map[string]any{"agentrouter_auto": true, "agentrouter_gap_min": 30, "agentrouter_gap_max": 60, "anyrouter_auto": true}
}

func intervalValue(v any) (int, bool) {
	var n int
	switch x := v.(type) {
	case int:
		n = x
	case float64:
		if math.IsNaN(x) || math.IsInf(x, 0) || x != math.Trunc(x) {
			return 0, false
		}
		if x < 1 {
			return 1, true
		}
		if x > 1440 {
			return 1440, true
		}
		n = int(x)
	default:
		return 0, false
	}
	if n < 1 {
		n = 1
	}
	if n > 1440 {
		n = 1440
	}
	return n, true
}

func applySettings(dst, patch map[string]any) {
	for _, k := range []string{"agentrouter_auto", "anyrouter_auto"} {
		if b, ok := patch[k].(bool); ok {
			dst[k] = b
		}
	}
	for _, k := range []string{"agentrouter_gap_min", "agentrouter_gap_max"} {
		if n, ok := intervalValue(patch[k]); ok {
			dst[k] = n
		}
	}
	if dst["agentrouter_gap_min"].(int) > dst["agentrouter_gap_max"].(int) {
		dst["agentrouter_gap_min"], dst["agentrouter_gap_max"] = dst["agentrouter_gap_max"], dst["agentrouter_gap_min"]
	}
}

func (s *Service) readSettings() (map[string]any, map[string]any, error) {
	raw := map[string]any{}
	if err := s.repo.Read("checkin_settings.json", &raw); err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, nil, err
	}
	settings := defaultSettings()
	applySettings(settings, raw)
	return settings, raw, nil
}

func (s *Service) settingsLocked() (map[string]any, error) {
	settings, _, err := s.readSettings()
	if err != nil {
		return nil, err
	}
	sites, err := s.repo.Sites()
	if err != nil {
		return nil, err
	}
	for _, site := range sites {
		settings[site.ID+"_auto"] = site.AutoCheckin
	}
	return settings, nil
}

// Settings returns the Python-compatible flattened settings, without the HTTP envelope.
func (s *Service) Settings() (map[string]any, error) {
	s.settingsMu.Lock()
	defer s.settingsMu.Unlock()
	return s.settingsLocked()
}

// UpdateSettings accepts the same booleans and whole-minute bounds as Python.
// Site switches stay in newapi_sites.json; only the four legacy settings are
// stored in checkin_settings.json.
func (s *Service) UpdateSettings(patch map[string]any) (map[string]any, error) {
	s.settingsMu.Lock()
	defer s.settingsMu.Unlock()
	s.mu.RLock()
	closed := s.closed
	initialized := s.initialized
	s.mu.RUnlock()
	if closed {
		return nil, errors.New("check-in service is closed")
	}
	settings, _, err := s.readSettings()
	if err != nil {
		return nil, err
	}
	applySettings(settings, patch)
	if err = s.writeSettings(settings, patch); err != nil {
		return nil, err
	}
	if initialized {
		if err = s.reconfigureLocked(); err != nil {
			return nil, err
		}
	}
	return s.settingsLocked()
}

func (s *Service) writeSettings(settings, patch map[string]any) error {
	// Read raw site records so unrelated/extension fields survive a switch update.
	if _, err := s.repo.Sites(); err != nil {
		return err
	}
	var sites []map[string]any
	if err := s.repo.Read("newapi_sites.json", &sites); err != nil {
		return err
	}
	changed := false
	for _, site := range sites {
		if b, ok := patch[stringAny(site["id"])+"_auto"].(bool); ok && site["auto_checkin"] != b {
			site["auto_checkin"] = b
			changed = true
		}
	}
	if changed {
		if err := s.repo.Write("newapi_sites.json", sites); err != nil {
			return err
		}
	}
	return s.repo.Write("checkin_settings.json", settings)
}

// Init restores settings, migrates legacy site switches, and starts one
// local-midnight scheduler plus one startup catch-up. It is idempotent.
func (s *Service) Init() error {
	s.settingsMu.Lock()
	defer s.settingsMu.Unlock()
	s.mu.RLock()
	closed, initialized := s.closed, s.initialized
	s.mu.RUnlock()
	if closed {
		return errors.New("check-in service is closed")
	}
	if initialized {
		return nil
	}
	settings, raw, err := s.readSettings()
	if err != nil {
		return err
	}
	if err = s.writeSettings(settings, raw); err != nil {
		return err
	}
	if err = s.reconfigureLocked(); err != nil {
		return err
	}
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return errors.New("check-in service is closed")
	}
	s.initialized = true
	s.mu.Unlock()
	targets, err := s.automaticTargets(settings)
	if err != nil {
		return err
	}
	return s.startAutomatic(context.Background(), targets)
}

// Reconfigure rereads site enablement after configuration changes. It never
// starts an immediate run; the next midnight consumes the new configuration.
func (s *Service) Reconfigure() error {
	s.settingsMu.Lock()
	defer s.settingsMu.Unlock()
	s.mu.RLock()
	closed, initialized := s.closed, s.initialized
	s.mu.RUnlock()
	if closed {
		return errors.New("check-in service is closed")
	}
	if !initialized {
		return nil
	}
	return s.reconfigureLocked()
}

type automaticTarget struct{ kind, id, mode string }

func (s *Service) automaticTargets(settings map[string]any) ([]automaticTarget, error) {
	var targets []automaticTarget
	if boolAny(settings["agentrouter_auto"]) {
		targets = append(targets, automaticTarget{"login", "", "slow"})
	}
	if boolAny(settings["anyrouter_auto"]) {
		targets = append(targets, automaticTarget{"cookie", "", "fast"})
	}
	sites, err := s.repo.Sites()
	if err != nil {
		return nil, err
	}
	for _, site := range sites {
		if !site.Disabled && site.AutoCheckin && site.HasCheckin() && !site.ManualCheckin() {
			targets = append(targets, automaticTarget{"site", site.ID, "fast"})
		}
	}
	return targets, nil
}

func (s *Service) reconfigureLocked() error {
	s.mu.RLock()
	closed := s.closed
	s.mu.RUnlock()
	if closed {
		return errors.New("check-in service is closed")
	}
	settings, _, err := s.readSettings()
	if err != nil {
		return err
	}
	targets, err := s.automaticTargets(settings)
	if err != nil {
		return err
	}
	if len(targets) == 0 {
		s.sched.Stop("daily-checkin")
		return nil
	}
	return s.sched.StartAfter("daily-checkin", s.dailyDelay, func(ctx context.Context) {
		// Reconfiguration replaces this immutable target set after the old callback
		// has returned; each Start still resolves current account/site settings.
		_ = s.startAutomatic(ctx, targets)
	})
}

func (s *Service) dailyDelay() time.Duration {
	now := s.now()
	midnight := time.Date(now.Year(), now.Month(), now.Day()+1, 0, 0, 10, 0, now.Location())
	return midnight.Sub(now)
}

func (s *Service) startAutomatic(ctx context.Context, targets []automaticTarget) error {
	var failures []error
	for _, target := range targets {
		if err := ctx.Err(); err != nil {
			return err
		}
		_, accounts, err := s.target(target.kind, target.id)
		if err != nil {
			failures = append(failures, err)
			continue
		}
		if len(accounts) == 0 {
			continue
		}
		st := s.Status(target.kind, target.id)
		if boolAny(st["running"]) || completeToday(st, accounts, s.now().Format("2006-01-02")) {
			continue
		}
		if _, err = s.start(ctx, target.kind, "auto", target.id, target.mode); err != nil {
			failures = append(failures, fmt.Errorf("automatic check-in %s: %w", target.id, err))
		}
	}
	return errors.Join(failures...)
}

func completeToday(st map[string]any, accounts []model.Account, date string) bool {
	if st["date"] != date {
		return false
	}
	rows, _ := st["accounts"].(map[string]any)
	for _, a := range accounts {
		rec := accountRecord(rows[a.Name])
		if rec == nil || rec["auth"] != a.Auth || rec["user_id"] != accountIdentity(a) || rec["status"] == statusPending {
			return false
		}
	}
	return len(accounts) > 0
}

func (s *Service) gapDuration() time.Duration {
	settings, err := s.Settings()
	if err != nil {
		return 30 * time.Minute
	}
	min, max := settings["agentrouter_gap_min"].(int), settings["agentrouter_gap_max"].(int)
	return time.Duration(min+rand.IntN(max-min+1)) * time.Minute
}
