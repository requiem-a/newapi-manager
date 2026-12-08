package monitor

import (
	"context"
	"errors"
	"fmt"
	"os"
	"sort"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

type Config struct {
	Email         notify.EmailConfig `json:"email"`
	IntervalHours float64            `json:"interval_hours,omitempty"`
	Threshold     float64            `json:"threshold,omitempty"`
	SiteID        string             `json:"site_id,omitempty"`
}

type savedConfig struct {
	Config
	Running      bool `json:"running"`
	AccountCount int  `json:"account_count"`
}

type Service struct {
	repo          *store.Repository
	upstream      *upstream.Client
	notifications *notify.Service
	mu            sync.RWMutex
	lifecycle     sync.Mutex
	running       bool
	closed        bool
	config        Config
	accountCount  int
	last          string
	next          string
	alerted       map[string]bool
	logs          []map[string]any
	cancel        context.CancelFunc
	done          chan struct{}
}

func New(repo *store.Repository, u *upstream.Client, notifications *notify.Service) *Service {
	s := &Service{repo: repo, upstream: u, notifications: notifications, alerted: make(map[string]bool)}
	var saved savedConfig
	if repo.Read(notify.SettingsFile, &saved) == nil {
		s.config = saved.Config
		s.config.Email = notify.EmailConfig{}
		s.accountCount = saved.AccountCount
	}
	return s
}

func (s *Service) persistConfig(cfg Config, count int, running bool) error {
	if err := s.repo.Update(notify.SettingsFile, func(file map[string]any) error {
		file["interval_hours"] = cfg.IntervalHours
		file["threshold"] = cfg.Threshold
		file["account_count"] = count
		file["site_id"] = cfg.SiteID
		file["running"] = running
		return nil
	}); err != nil {
		return errors.New("余额监控设置没保存，请检查数据目录是否可写")
	}
	return nil
}

func (s *Service) appendLog(message string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.logs = append(s.logs, map[string]any{"time": time.Now().Format("2006-01-02 15:04:05"), "message": message})
	if len(s.logs) > 100 {
		s.logs = s.logs[len(s.logs)-100:]
	}
}

func (s *Service) Start(_ context.Context, cfg Config) (map[string]any, error) {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	return s.start(cfg, true)
}

func (s *Service) Resume() error {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	var saved savedConfig
	if err := s.repo.Read(notify.SettingsFile, &saved); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return errors.New("读不到余额监控设置，请检查数据目录")
	}
	if !saved.Running {
		return nil
	}
	saved.Email = notify.EmailConfig{}
	_, err := s.start(saved.Config, false)
	return err
}

func (s *Service) start(cfg Config, persist bool) (map[string]any, error) {
	s.mu.RLock()
	closed, running := s.closed, s.running
	s.mu.RUnlock()
	if closed {
		return nil, fmt.Errorf("监控服务已关闭")
	}
	if running {
		return map[string]any{"success": false, "message": "监控已在运行", "status": s.Status()}, nil
	}
	site, err := s.site(cfg.SiteID)
	if err != nil {
		return nil, err
	}
	accounts, err := s.repo.Accounts(site)
	if err != nil {
		return nil, err
	}
	if cfg.IntervalHours <= 0 {
		cfg.IntervalHours = 6
	}
	if cfg.Threshold == 0 {
		cfg.Threshold = 10
	}
	if cfg.Email != (notify.EmailConfig{}) {
		// Earlier panels sent their email settings alongside the start request.
		cfg.Email.Enabled = true
		if _, err := s.notifications.Configure(notify.Update{Email: &cfg.Email}); err != nil {
			return nil, err
		}
		cfg.Email = notify.EmailConfig{}
	}
	if persist {
		if err := s.persistConfig(cfg, len(accounts), true); err != nil {
			return nil, err
		}
	}
	// HTTP request cancellation must not stop a process-level monitor after the
	// start response has returned. Stop/Close own the monitor lifecycle.
	runctx, cancel := context.WithCancel(context.Background())
	s.mu.Lock()
	s.running = true
	s.config = cfg
	s.accountCount = len(accounts)
	s.last = ""
	s.next = time.Now().Add(time.Duration(cfg.IntervalHours * float64(time.Hour))).Format("2006-01-02 15:04:05")
	s.alerted = make(map[string]bool)
	s.logs = nil
	s.cancel = cancel
	done := make(chan struct{})
	s.done = done
	s.mu.Unlock()
	go func() {
		defer close(done)
		s.loop(runctx, cfg)
	}()
	return map[string]any{"success": true, "message": "监控已启动", "status": s.Status()}, nil
}

func (s *Service) loop(ctx context.Context, cfg Config) {
	interval := time.Duration(cfg.IntervalHours * float64(time.Hour))
	if interval <= 0 {
		interval = 6 * time.Hour
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	s.check(ctx, cfg)
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			s.check(ctx, cfg)
		}
	}
}

func (s *Service) site(id string) (model.Site, error) {
	sites, err := s.repo.Sites()
	if err != nil {
		return model.Site{}, err
	}
	for _, site := range sites {
		if site.ID == id {
			if site.Disabled {
				return model.Site{}, fmt.Errorf("监控站点已停用，请重新启用或选择另一站点")
			}
			return site, nil
		}
	}
	return model.Site{}, fmt.Errorf("监控站点找不到，请选择另一站点")
}

func (s *Service) check(ctx context.Context, cfg Config) {
	site, err := s.site(cfg.SiteID)
	if err != nil {
		s.appendLog("监控站点不可用，跳过检测")
		return
	}
	accounts, err := s.repo.Accounts(site)
	if err != nil {
		s.appendLog("读不到监控账号，请检查站点账号配置")
		return
	}
	type balance struct {
		name  string
		quota float64
		used  float64
		ok    bool
	}
	rows := make([]balance, 0, len(accounts))
	var low []balance
	for _, account := range accounts {
		select {
		case <-ctx.Done():
			return
		default:
		}
		if account.Disabled {
			continue
		}
		result, err := s.upstream.Query(ctx, site, account)
		if ctx.Err() != nil {
			return
		}
		quota, hasQuota := result["quota"].(float64)
		used, _ := result["used"].(float64)
		success, _ := result["success"].(bool)
		row := balance{name: account.Name, quota: quota, used: used, ok: err == nil && success && hasQuota}
		rows = append(rows, row)
		if !row.ok {
			continue
		}
		k := account.Name
		s.mu.Lock()
		if quota < cfg.Threshold && !s.alerted[k] {
			low = append(low, row)
		}
		if quota >= cfg.Threshold {
			delete(s.alerted, k)
		}
		s.mu.Unlock()
	}
	if ctx.Err() != nil {
		return
	}
	if len(low) > 0 {
		subject := fmt.Sprintf("%s 余额告警：%d 个账号余额不足", site.Label, len(low))
		var body strings.Builder
		fmt.Fprintf(&body, "以下账号余额低于 $%.2f：\n", cfg.Threshold)
		for _, row := range low {
			fmt.Fprintf(&body, "  %s：$%.2f\n", row.name, row.quota)
		}
		body.WriteString("\n所有账号余额汇总：\n")
		for _, row := range rows {
			if row.ok {
				fmt.Fprintf(&body, "  %s：余额 $%.2f，累计已用 $%.2f\n", row.name, row.quota, row.used)
			} else {
				fmt.Fprintf(&body, "  %s：查询失败\n", row.name)
			}
		}
		err := s.notifications.Notify(ctx, notify.Message{Subject: subject, Body: body.String()})
		if ctx.Err() != nil {
			return
		}
		if err != nil {
			if errors.Is(err, notify.ErrNotConfigured) {
				s.appendLog("余额不足，请到设置里开启通知")
			} else {
				s.appendLog("余额提醒没发出去，请检查通知设置")
			}
		} else {
			s.mu.Lock()
			for _, row := range low {
				s.alerted[row.name] = true
			}
			s.mu.Unlock()
			s.appendLog(fmt.Sprintf("已发提醒，%d 个账号余额不足", len(low)))
		}
	}
	s.mu.Lock()
	if ctx.Err() != nil {
		s.mu.Unlock()
		return
	}
	s.last = time.Now().Format("2006-01-02 15:04:05")
	s.accountCount = len(accounts)
	s.next = time.Now().Add(time.Duration(cfg.IntervalHours * float64(time.Hour))).Format("2006-01-02 15:04:05")
	s.mu.Unlock()
}

func (s *Service) Stop() error {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	s.mu.RLock()
	cfg, count, closed := s.config, s.accountCount, s.closed
	s.mu.RUnlock()
	if !closed && cfg.SiteID != "" {
		if err := s.persistConfig(cfg, count, false); err != nil {
			return err
		}
	}
	s.stop()
	return nil
}

// stop runs with lifecycle held. Start cannot reuse state until the previous
// query and notification have both returned and the loop has exited.
func (s *Service) stop() {
	s.mu.Lock()
	cancel := s.cancel
	done := s.done
	s.running = false
	s.next = ""
	s.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	if done != nil {
		<-done
	}
	s.mu.Lock()
	s.cancel = nil
	s.done = nil
	s.next = ""
	s.mu.Unlock()
}

func (s *Service) statusLocked(emailTo string) map[string]any {
	accounts := make([]string, 0, len(s.alerted))
	for name := range s.alerted {
		accounts = append(accounts, name)
	}
	sort.Strings(accounts)
	logs := make([]map[string]any, len(s.logs))
	copy(logs, s.logs)
	var config any
	if s.config.SiteID != "" {
		config = map[string]any{
			"interval_hours": s.config.IntervalHours,
			"threshold":      s.config.Threshold,
			"account_count":  s.accountCount,
			"email_to":       emailTo,
			"site_id":        s.config.SiteID,
		}
	}
	return map[string]any{"running": s.running, "config": config, "last_check": nilIfEmpty(s.last), "next_check": nilIfEmpty(s.next), "alerted_accounts": accounts, "logs": logs}
}

func nilIfEmpty(value string) any {
	if value == "" {
		return nil
	}
	return value
}

func (s *Service) Status() map[string]any {
	settings, _ := s.notifications.Settings()
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.statusLocked(settings.Email.EmailTo)
}

func (s *Service) Close() {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	s.mu.Lock()
	s.closed = true
	s.mu.Unlock()
	s.stop()
}
