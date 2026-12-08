package pricemonitor

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
	"newapi-manager/internal/scheduler"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

const (
	settingsFile = "price_monitor_settings.json"
	changesFile  = "price_changes.json"
	historyLimit = 1000
)

type Settings struct {
	IntervalHours int      `json:"interval_hours"`
	Keywords      []string `json:"keywords"`
}

type savedSettings struct {
	Settings
	LastAt          *time.Time           `json:"last_at,omitempty"`
	LastScheduledAt *time.Time           `json:"last_scheduled_at,omitempty"`
	ScheduledRun    uint64               `json:"scheduled_run,omitempty"`
	Checks          map[string]siteCheck `json:"checks,omitempty"`
}

type siteCheck struct {
	CheckedAt *time.Time `json:"checked_at,omitempty"`
	Error     string     `json:"error,omitempty"`
}

type SiteStatus struct {
	ID    string `json:"id"`
	Label string `json:"label"`
	siteCheck
	Scope   string                `json:"scope,omitempty"`
	Pricing *upstream.SitePricing `json:"pricing,omitempty"`
}

type Status struct {
	Settings
	Running bool         `json:"running"`
	LastAt  *time.Time   `json:"last_at,omitempty"`
	NextAt  *time.Time   `json:"next_at,omitempty"`
	Error   string       `json:"error,omitempty"`
	Sites   []SiteStatus `json:"sites"`
	Changes []Change     `json:"changes"`
}

type snapshot struct {
	upstream.SitePricing
	Domain  string         `json:"domain"`
	System  string         `json:"system"`
	Account string         `json:"account,omitempty"`
	Missing []missingModel `json:"missing,omitempty"`
}

type Service struct {
	repo     *store.Repository
	fetch    func(context.Context, model.Site, *model.Account) (upstream.SitePricing, error)
	notify   notify.Notifier
	schedule *scheduler.Scheduler
	ctx      context.Context
	cancel   context.CancelFunc
	worker   sync.WaitGroup

	mu        sync.Mutex
	cfg       savedSettings
	nextAt    *time.Time
	running   bool
	closed    bool
	scheduled bool
	lastError string
}

func New(repo *store.Repository, fetch func(context.Context, model.Site, *model.Account) (upstream.SitePricing, error), notifier notify.Notifier) (*Service, error) {
	cfg := savedSettings{Settings: Settings{IntervalHours: 6, Keywords: []string{}}}
	if err := repo.Read(settingsFile, &cfg); err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("读取价格监控设置失败: %w", err)
	}
	if !validInterval(cfg.IntervalHours) {
		cfg.IntervalHours = 6
	}
	if cfg.Keywords == nil {
		cfg.Keywords = []string{}
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &Service{repo: repo, fetch: fetch, notify: notifier, schedule: scheduler.New(), cfg: cfg, ctx: ctx, cancel: cancel}, nil
}

func validInterval(hours int) bool {
	return hours > 0 && int64(hours) <= int64((1<<63-1)/time.Hour)
}

func (s *Service) StartSchedule() error {
	s.mu.Lock()
	s.scheduled = true
	s.mu.Unlock()
	return s.configureSchedule()
}

func (s *Service) configureSchedule() error {
	first := true
	return s.schedule.StartAfter("pricing", func() time.Duration {
		s.mu.Lock()
		defer s.mu.Unlock()
		interval := time.Duration(s.cfg.IntervalHours) * time.Hour
		now := time.Now().UTC()
		next := now.Add(interval)
		if first {
			next = now
			if last := s.cfg.LastScheduledAt; last != nil && last.Add(interval).After(now) {
				next = last.Add(interval)
			}
			first = false
		}
		s.nextAt = &next
		return next.Sub(now)
	}, func(context.Context) { s.startRun(true) })
}

func (s *Service) UpdateSettings(settings Settings) error {
	if !validInterval(settings.IntervalHours) {
		return errors.New("巡检间隔请填写正整数小时")
	}
	keywords := []string{}
	seen := map[string]bool{}
	for _, keyword := range settings.Keywords {
		keyword = strings.TrimSpace(keyword)
		key := strings.ToLower(keyword)
		if key != "" && !seen[key] {
			seen[key] = true
			keywords = append(keywords, keyword)
		}
	}
	settings.Keywords = keywords
	s.mu.Lock()
	cfg := s.cfg
	restart := s.scheduled && cfg.IntervalHours != settings.IntervalHours
	cfg.Settings = settings
	err := s.repo.Write(settingsFile, cfg)
	if err == nil {
		s.cfg = cfg
	}
	s.mu.Unlock()
	if err == nil && restart {
		return s.configureSchedule()
	}
	return err
}

func (s *Service) SetEnabled(id string, enabled bool) error {
	return s.repo.UpdateSites(func(sites []model.Site) error {
		for i := range sites {
			if sites[i].ID == id {
				if enabled && sites[i].Disabled {
					return errors.New("站点已停用，请先启用站点")
				}
				sites[i].PriceMonitor = enabled
				return nil
			}
		}
		return errors.New("找不到该站点，请刷新站点列表")
	})
}

func (s *Service) Status() (Status, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := Status{
		Settings: s.cfg.Settings, Running: s.running, LastAt: s.cfg.LastAt,
		NextAt: s.nextAt, Error: s.lastError, Sites: []SiteStatus{}, Changes: []Change{},
	}
	sites, err := s.repo.Sites()
	if err != nil {
		return out, err
	}
	for _, site := range sites {
		if site.Disabled || !site.PriceMonitor {
			continue
		}
		status := SiteStatus{ID: site.ID, Label: site.Label, siteCheck: s.cfg.Checks[site.ID]}
		saved, err := loadSnapshot(s.repo, site.ID)
		if err != nil {
			status.Error = "本地价格快照读不了，请检查数据目录"
		} else if saved.Domain == site.Domain && saved.System == site.SystemID() {
			status.Scope = saved.Scope
			status.Pricing = &saved.SitePricing
		}
		out.Sites = append(out.Sites, status)
	}
	if err := s.repo.Read(changesFile, &out.Changes); err != nil && !errors.Is(err, os.ErrNotExist) {
		return out, err
	}
	return out, nil
}

func (s *Service) RunNow() bool { return s.startRun(false) }

func (s *Service) startRun(scheduled bool) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.running || s.closed {
		return false
	}
	s.running = true
	s.worker.Add(1)
	go func() {
		defer s.worker.Done()
		err := s.run(s.ctx, scheduled)
		s.mu.Lock()
		defer s.mu.Unlock()
		s.running = false
		s.lastError = ""
		if err != nil && s.ctx.Err() == nil {
			s.lastError = err.Error()
		}
	}()
	return true
}

func (s *Service) Close() {
	s.mu.Lock()
	s.closed = true
	s.cancel()
	s.mu.Unlock()
	s.schedule.Shutdown()
	s.worker.Wait()
}

func snapshotFile(id string) string { return path.Join("price_snapshots", id+".json") }

func loadSnapshot(repo *store.Repository, id string) (snapshot, error) {
	var saved snapshot
	err := repo.Read(snapshotFile(id), &saved)
	if errors.Is(err, os.ErrNotExist) {
		err = nil
	}
	return saved, err
}
