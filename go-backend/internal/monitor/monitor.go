package monitor

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/query"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

type EmailConfig struct {
	SMTPServer string `json:"smtp_server,omitempty"`
	SMTPPort   int    `json:"smtp_port,omitempty"`
	EmailUser  string `json:"email_user,omitempty"`
	EmailPass  string `json:"email_pass,omitempty"`
	EmailTo    string `json:"email_to,omitempty"`
}

type Config struct {
	Accounts      []model.Account `json:"accounts"`
	Email         EmailConfig     `json:"email"`
	IntervalHours float64         `json:"interval_hours,omitempty"`
	Threshold     float64         `json:"threshold,omitempty"`
	SiteID        string          `json:"site_id,omitempty"`
}

type Service struct {
	repo      *store.Repository
	upstream  *upstream.Client
	query     *query.Service
	mu        sync.RWMutex
	lifecycle sync.Mutex
	running   bool
	closed    bool
	config    Config
	last      string
	next      string
	alerted   map[string]bool
	logs      []map[string]any
	cancel    context.CancelFunc
	done      chan struct{}
	mailer    smtpMailer
}

func New(repo *store.Repository, u *upstream.Client, q *query.Service) *Service {
	return &Service{repo: repo, upstream: u, query: q, alerted: make(map[string]bool)}
}

func parseConfig(value any) (Config, error) {
	if cfg, ok := value.(Config); ok {
		return cfg, nil
	}
	if cfg, ok := value.(*Config); ok && cfg != nil {
		return *cfg, nil
	}
	b, err := json.Marshal(value)
	if err != nil {
		return Config{}, err
	}
	var cfg Config
	if err := json.Unmarshal(b, &cfg); err != nil {
		return Config{}, err
	}
	return cfg, nil
}

func (s *Service) sanitizeConfig(cfg Config) map[string]any {
	return map[string]any{"interval_hours": cfg.IntervalHours, "threshold": cfg.Threshold, "account_count": len(cfg.Accounts), "email_to": cfg.Email.EmailTo}
}

func (s *Service) persistConfig(cfg Config) {
	if s.repo != nil {
		_ = s.repo.Write("monitor_settings.json", s.sanitizeConfig(cfg))
	}
}

func (s *Service) appendLog(message string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.logs = append(s.logs, map[string]any{"time": time.Now().Format("2006-01-02 15:04:05"), "message": message})
	if len(s.logs) > 100 {
		s.logs = s.logs[len(s.logs)-100:]
	}
}

// Start starts one periodic monitor loop. It accepts Config or a JSON-shaped
// map so HTTP handlers can pass decoded request payloads directly.
func (s *Service) Start(ctx context.Context, raw any) (map[string]any, error) {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	s.mu.RLock()
	closed := s.closed
	s.mu.RUnlock()
	if closed {
		return nil, fmt.Errorf("监控服务已关闭")
	}
	cfg, err := parseConfig(raw)
	if err != nil {
		return nil, err
	}
	if _, err := s.site(cfg.SiteID); err != nil {
		return nil, err
	}
	if cfg.IntervalHours <= 0 {
		cfg.IntervalHours = 6
	}
	if cfg.Threshold == 0 {
		cfg.Threshold = 10
	}
	if len(cfg.Accounts) == 0 && cfg.SiteID == "" && s.repo != nil {
		cfg.Accounts, _ = s.repo.Legacy("cookie")
	}
	s.mu.Lock()
	if s.running {
		out := s.statusLocked()
		s.mu.Unlock()
		return map[string]any{"success": false, "message": "监控已在运行", "status": out}, nil
	}
	// HTTP request cancellation must not stop a process-level monitor after the
	// start response has returned. Stop/Close own the monitor lifecycle.
	runctx, cancel := context.WithCancel(context.Background())
	s.running = true
	s.config = cfg
	s.last = ""
	s.next = time.Now().Add(time.Duration(cfg.IntervalHours * float64(time.Hour))).Format("2006-01-02 15:04:05")
	s.alerted = make(map[string]bool)
	s.logs = nil
	s.cancel = cancel
	done := make(chan struct{})
	s.done = done
	s.mu.Unlock()
	s.persistConfig(cfg)
	go func() {
		defer close(done)
		s.loop(runctx, cfg)
	}()
	return map[string]any{"success": true, "message": "监控已启动", "status": s.Status()}, nil
}

func (s *Service) StartConfig(ctx context.Context, cfg Config) (map[string]any, error) {
	return s.Start(ctx, cfg)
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
	if id == "" {
		return model.LegacySite("cookie"), nil
	}
	if s.repo == nil {
		return model.Site{}, fmt.Errorf("站点不存在")
	}
	sites, err := s.repo.Sites()
	if err != nil {
		return model.Site{}, err
	}
	for _, site := range sites {
		if site.ID == id {
			if site.Disabled {
				return model.Site{}, fmt.Errorf("站点已停用")
			}
			return site, nil
		}
	}
	return model.Site{}, fmt.Errorf("站点不存在")
}

func (s *Service) check(ctx context.Context, cfg Config) {
	if s.upstream == nil {
		s.appendLog("上游客户端不可用")
		return
	}
	site, err := s.site(cfg.SiteID)
	if err != nil {
		s.appendLog("监控站点不可用，跳过检测")
		return
	}
	rows := make([]map[string]any, 0, len(cfg.Accounts))
	low := make([]map[string]any, 0)
	for _, account := range cfg.Accounts {
		select {
		case <-ctx.Done():
			return
		default:
		}
		if account.Disabled {
			continue
		}
		// Python's legacy monitor payload uses AccountItem (Cookie + api_user)
		// without an auth tag. Preserve that known request contract locally.
		if cfg.SiteID == "" && account.Auth == "" {
			account.Auth = "cookie"
		}
		result, err := s.upstream.Query(ctx, site, account)
		if ctx.Err() != nil {
			return
		}
		if err != nil {
			rows = append(rows, map[string]any{"name": account.Name, "success": false, "error": err.Error()})
			continue
		}
		rows = append(rows, result)
		quota, _ := result["quota"].(float64)
		if !boolValue(result["success"]) {
			continue
		}
		k := account.Name
		s.mu.Lock()
		if quota < cfg.Threshold && !s.alerted[k] {
			low = append(low, result)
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
		subject := fmt.Sprintf("AnyRouter 余额告警：%d 个账号余额不足", len(low))
		var body strings.Builder
		fmt.Fprintf(&body, "以下账号余额低于 $%.2f：\n", cfg.Threshold)
		for _, row := range low {
			fmt.Fprintf(&body, "  %s：$%.2f\n", row["name"], row["quota"])
		}
		body.WriteString("\n所有账号余额汇总：\n")
		for _, row := range rows {
			if boolValue(row["success"]) {
				fmt.Fprintf(&body, "  %s：余额 $%.2f，累计已用 $%.2f\n", row["name"], row["quota"], row["used"])
			} else {
				fmt.Fprintf(&body, "  %s：查询失败\n", row["name"])
			}
		}
		err := s.mailer.send(ctx, cfg.Email, subject, body.String())
		if ctx.Err() != nil {
			return
		}
		if err != nil {
			// SMTP replies may echo credentials. Keep those outside status/logs.
			s.appendLog("告警邮件发送失败，下轮重试")
		} else {
			s.mu.Lock()
			for _, row := range low {
				name, _ := row["name"].(string)
				s.alerted[name] = true
			}
			s.mu.Unlock()
			s.appendLog(fmt.Sprintf("告警邮件已发送：%d 个账号余额不足", len(low)))
		}
	}
	s.mu.Lock()
	if ctx.Err() != nil {
		s.mu.Unlock()
		return
	}
	s.last = time.Now().Format("2006-01-02 15:04:05")
	s.next = time.Now().Add(time.Duration(cfg.IntervalHours * float64(time.Hour))).Format("2006-01-02 15:04:05")
	s.mu.Unlock()
}

func boolValue(v any) bool { b, _ := v.(bool); return b }

func (s *Service) Stop() {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	s.stop()
}

// stop runs with lifecycle held. Start cannot reuse state until the previous
// query and SMTP connection have both returned and the loop has exited.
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

func (s *Service) statusLocked() map[string]any {
	accounts := make([]string, 0, len(s.alerted))
	for name := range s.alerted {
		accounts = append(accounts, name)
	}
	sort.Strings(accounts)
	logs := make([]map[string]any, len(s.logs))
	copy(logs, s.logs)
	var config any
	if s.running || s.config.IntervalHours > 0 || s.config.Threshold > 0 || len(s.config.Accounts) > 0 {
		config = s.sanitizeConfig(s.config)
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
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.statusLocked()
}

func (s *Service) Close() {
	s.lifecycle.Lock()
	defer s.lifecycle.Unlock()
	s.mu.Lock()
	s.closed = true
	s.mu.Unlock()
	s.stop()
}
