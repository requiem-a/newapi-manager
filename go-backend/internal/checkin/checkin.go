package checkin

import (
	"context"
	"errors"
	"fmt"
	"math"
	"os"
	"reflect"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/scheduler"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

const (
	statusPending = "pending"
	statusSigned  = "signed"
	statusAlready = "already"
	statusFailed  = "failed"
	statusManual  = "manual"
)

// Service is the Go check-in orchestrator. State is persisted after every
// account result, while cancellation handles remain process-local and are
// deliberately never serialized.
type Service struct {
	repo        *store.Repository
	upstream    *upstream.Client
	sched       *scheduler.Scheduler
	mu          sync.RWMutex
	states      map[string]map[string]any
	cancels     map[string]context.CancelFunc
	dones       map[string]chan struct{}
	closed      bool
	closeDone   chan struct{}
	now         func() time.Time
	settingsMu  sync.Mutex
	initialized bool
	observation func(model.Site, model.Account, map[string]any) error
	providers   *Registry
}

// New accepts an optional scheduler to keep the constructor source-compatible
// with both the first Go integration and callers that do not need scheduling.
func New(repo *store.Repository, client *upstream.Client, extras ...any) *Service {
	var s *scheduler.Scheduler
	for _, extra := range extras {
		if candidate, ok := extra.(*scheduler.Scheduler); ok {
			s = candidate
		}
	}
	if s == nil {
		s = scheduler.New(repo)
	}
	return &Service{repo: repo, upstream: client, sched: s, providers: NewRegistry(client), states: make(map[string]map[string]any), cancels: make(map[string]context.CancelFunc), dones: make(map[string]chan struct{}), closeDone: make(chan struct{}), now: time.Now}
}

func (s *Service) Providers() *Registry { return s.providers }
func (s *Service) provider(site model.Site) (Provider, error) {
	if s.providers == nil {
		s.providers = NewRegistry(s.upstream)
	}
	return s.providers.Resolve(site)
}
func (s *Service) CheckinAccount(ctx context.Context, site model.Site, account model.Account, token string) (map[string]any, error) {
	p, e := s.provider(site)
	if e != nil {
		return nil, e
	}
	if !s.matchesCurrentTarget("site", site, account) {
		return nil, errors.New("账号或站点配置已变化")
	}
	k := key("site", site.ID)
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return nil, errors.New("check-in service is closed")
	}
	st, err := s.loadState(k, "site", site)
	if err != nil {
		s.mu.Unlock()
		return nil, err
	}
	if boolAny(st["running"]) {
		s.mu.Unlock()
		return nil, errors.New("签到已在运行")
	}
	s.refreshAccountsLocked(st, site)
	if rec := accountRecord(st["accounts"].(map[string]any)[account.Name]); rec != nil && (rec["status"] == statusSigned || rec["status"] == statusAlready) {
		s.mu.Unlock()
		return map[string]any{"success": true, "already_signed": true, "message": "今日已签到"}, nil
	}
	date := s.today()
	runctx, cancel := context.WithCancel(ctx)
	s.cancels[k] = cancel
	s.dones[k] = make(chan struct{})
	st["running"] = true
	st["current"] = account.Name
	st["trigger"] = "manual"
	st["started_at"] = s.nowString()
	if err := s.save("site", site, st); err != nil {
		st["running"] = false
		delete(s.cancels, k)
		delete(s.dones, k)
		cancel()
		s.mu.Unlock()
		return nil, err
	}
	s.mu.Unlock()
	defer cancel()
	defer s.finish(k, "site", site)
	result, err := p.Checkin(runctx, site, account, token)
	if s.today() != date || !s.matchesCurrentTarget("site", site, account) {
		return map[string]any{"success": false, "message": "签到返回时日期或账号配置已变化，请重新核对"}, nil
	}
	status, message := statusFailed, "签到失败"
	if err != nil {
		message = err.Error()
	} else if boolAny(result["success"]) {
		status = statusSigned
		if boolAny(result["already_signed"]) {
			status = statusAlready
		}
		message = stringAny(result["message"])
		if message == "" {
			message = "签到成功"
		}
	} else {
		message = stringAny(result["message"])
		if result["status"] == statusManual || boolAny(result["turnstile_blocked"]) {
			status = statusManual
		}
	}
	if s.setResult(k, "site", site, account, status, message, result) && (status == statusSigned || status == statusAlready) {
		s.recordObservation(k, "site", site, account, result)
	}
	return result, err
}
func (s *Service) ProbeSite(ctx context.Context, site model.Site) (map[string]any, error) {
	p, e := s.provider(site)
	if e != nil {
		return nil, e
	}
	return p.Probe(ctx, site)
}

func (s *Service) today() string     { return s.now().Format("2006-01-02") }
func (s *Service) nowString() string { return s.now().Format("2006-01-02 15:04:05") }

// SetObservationHandler is called by the application before Init. A successful
// result is persisted before any observation callback; callback failures never
// downgrade that result and are exposed in the run log.
func (s *Service) SetObservationHandler(fn func(model.Site, model.Account, map[string]any) error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.observation = fn
}
func cloneMap(in map[string]any) map[string]any {
	out := make(map[string]any, len(in))
	for k, v := range in {
		switch x := v.(type) {
		case map[string]any:
			out[k] = cloneMap(x)
		case []any:
			y := make([]any, len(x))
			for i := range x {
				if m, ok := x[i].(map[string]any); ok {
					y[i] = cloneMap(m)
				} else {
					y[i] = x[i]
				}
			}
			out[k] = y
		case []string:
			out[k] = append([]string(nil), x...)
		case []map[string]any:
			y := make([]map[string]any, len(x))
			for i := range x {
				y[i] = cloneMap(x[i])
			}
			out[k] = y
		default:
			out[k] = v
		}
	}
	return out
}

func key(kind, siteID string) string {
	if kind == "site" || kind == "newapi" {
		return "site:" + siteID
	}
	if siteID != "" {
		return kind + ":" + siteID
	}
	return kind
}

func normalize(kind, siteID string) (string, string) {
	if siteID == "" && strings.Contains(kind, ":") {
		parts := strings.SplitN(kind, ":", 2)
		return parts[0], parts[1]
	}
	return kind, siteID
}

func (s *Service) target(kind, siteID string) (model.Site, []model.Account, error) {
	if kind == "site" || kind == "newapi" || (kind == "" && siteID != "") {
		if siteID == "" {
			return model.Site{}, nil, errors.New("site id is required")
		}
		sites, err := s.repo.Sites()
		if err != nil {
			return model.Site{}, nil, err
		}
		for _, site := range sites {
			if site.ID == siteID {
				if site.Disabled {
					return site, nil, fmt.Errorf("site %s is disabled", siteID)
				}
				accounts, e := s.repo.Accounts(site)
				return site, active(accounts), e
			}
		}
		return model.Site{}, nil, fmt.Errorf("site %q not found", siteID)
	}
	if kind == "" {
		return model.Site{}, nil, errors.New("check-in kind is required")
	}
	site := model.LegacySite(kind)
	accounts, err := s.repo.Legacy(kind)
	return site, active(accounts), err
}

func active(accounts []model.Account) []model.Account {
	out := make([]model.Account, 0, len(accounts))
	for _, a := range accounts {
		if !a.Disabled {
			out = append(out, a)
		}
	}
	return out
}

func (s *Service) statePath(kind string, site model.Site) string {
	if kind == "site" || kind == "newapi" {
		return s.repo.StateFile(site)
	}
	switch kind {
	case "cookie":
		return "anyrouter_checkin_state.json"
	case "login":
		return "checkin_state.json"
	default:
		return kind + "_checkin_state.json"
	}
}

func blank(site model.Site) map[string]any {
	return map[string]any{"running": false, "date": nil, "started_at": nil, "finished_at": nil, "trigger": nil, "mode": nil, "site_id": site.ID, "total": 0, "done": 0, "signed": 0, "already": 0, "failed": 0, "manual": 0, "accounts": map[string]any{}, "logs": []any{}}
}

func (s *Service) readState(kind string, site model.Site) (map[string]any, error) {
	var disk map[string]any
	err := s.repo.Read(s.statePath(kind, site), &disk)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("read check-in state: %w", err)
	}
	if disk == nil {
		return nil, errors.New("check-in state must be a JSON object")
	}
	if value, exists := disk["accounts"]; exists {
		rows, ok := value.(map[string]any)
		if !ok || rows == nil {
			return nil, errors.New("check-in state accounts must be a JSON object")
		}
		for _, value := range rows {
			if record, ok := value.(map[string]any); !ok || record == nil {
				return nil, errors.New("check-in account result must be a JSON object")
			}
		}
	}
	return disk, nil
}

func (s *Service) loadState(k, kind string, site model.Site) (map[string]any, error) {
	disk, err := s.readState(kind, site)
	if err != nil {
		return nil, err
	}
	if st := s.states[k]; st != nil {
		return st, nil
	}
	st := blank(site)
	if disk != nil {
		for name, value := range disk {
			if name != "task" {
				st[name] = value
			}
		}
	}
	// Running tasks cannot survive a restart. Historical account results do.
	st["running"] = false
	st["current"] = nil
	st["next_at"] = nil
	// Python's dedicated legacy buckets stored results by account name only.
	// Bind that historical record once on load; generic sites require explicit
	// identity fields and never inherit name-only success.
	if kind == "cookie" || kind == "login" || kind == "token" {
		if accounts, err := s.repo.Legacy(kind); err == nil {
			rows, _ := st["accounts"].(map[string]any)
			for _, a := range accounts {
				if rec := accountRecord(rows[a.Name]); rec != nil && rec["auth"] == nil && rec["user_id"] == nil {
					rec["auth"] = a.Auth
					rec["user_id"] = accountIdentity(a)
				}
			}
		}
	}
	s.states[k] = st
	return st, nil
}

func (s *Service) save(kind string, site model.Site, st map[string]any) error {
	if _, err := s.readState(kind, site); err != nil {
		st["persistence_error"] = err.Error()
		return err
	}
	data := cloneMap(st)
	delete(data, "task")
	delete(data, "persistence_error")
	err := s.repo.Write(s.statePath(kind, site), data)
	if err != nil {
		st["persistence_error"] = err.Error()
	} else {
		delete(st, "persistence_error")
	}
	return err
}

func accountRecord(v any) map[string]any {
	if m, ok := v.(map[string]any); ok {
		return m
	}
	return nil
}
func stringAny(v any) string { x, _ := v.(string); return x }
func boolAny(v any) bool     { x, _ := v.(bool); return x }
func accountIdentity(a model.Account) string {
	if strings.EqualFold(a.Auth, "cookie") && a.APIUser != "" {
		return a.APIUser
	}
	if a.UserID != "" {
		return a.UserID
	}
	return a.Username
}
func numberAny(v any) float64 {
	switch x := v.(type) {
	case float64:
		return x
	case int:
		return float64(x)
	case int64:
		return float64(x)
	case jsonNumber:
		return float64(x)
	}
	return 0
}

type jsonNumber float64

func confirmedRecord(previous map[string]any, a model.Account, date string) bool {
	return previous != nil && stringAny(previous["date"]) == "" && (stringAny(previous["status"]) == statusSigned || stringAny(previous["status"]) == statusAlready) && stringAny(previous["auth"]) == a.Auth && stringAny(previous["user_id"]) == accountIdentity(a)
}

func (s *Service) initialize(k, kind string, site model.Site, accounts []model.Account, mode string) (map[string]any, error) {
	st, err := s.loadState(k, kind, site)
	if err != nil {
		return nil, err
	}
	previous, _ := st["accounts"].(map[string]any)
	if previous == nil {
		previous = map[string]any{}
	}
	accts := map[string]any{}
	date := s.today()
	for _, a := range accounts {
		if rec := accountRecord(previous[a.Name]); st["date"] == date && rec != nil && (stringAny(rec["status"]) == statusSigned || stringAny(rec["status"]) == statusAlready) && stringAny(rec["auth"]) == a.Auth && stringAny(rec["user_id"]) == accountIdentity(a) {
			accts[a.Name] = cloneMap(rec)
			continue
		}
		accts[a.Name] = map[string]any{"status": statusPending, "message": "等待签到", "time": nil, "auth": a.Auth, "user_id": accountIdentity(a)}
	}
	st["running"] = true
	st["date"] = date
	st["started_at"] = s.nowString()
	st["finished_at"] = nil
	st["trigger"] = "manual"
	st["mode"] = mode
	st["total"] = len(accounts)
	st["done"] = 0
	st["accounts"] = accts
	st["logs"] = []any{}
	s.recountLocked(st)
	return cloneMap(st), nil
}

func (s *Service) recountLocked(st map[string]any) {
	accounts, _ := st["accounts"].(map[string]any)
	signed, already, failed, manual, done := 0, 0, 0, 0, 0
	for _, value := range accounts {
		rec := accountRecord(value)
		if rec == nil {
			continue
		}
		switch stringAny(rec["status"]) {
		case statusSigned:
			signed++
			done++
		case statusAlready:
			already++
			done++
		case statusFailed:
			failed++
			done++
		case statusManual:
			manual++
			done++
		}
	}
	st["signed"], st["already"], st["failed"], st["manual"], st["done"] = signed+already, already, failed, manual, done
}

func (s *Service) appendLogLocked(st map[string]any, message string) {
	logs, _ := st["logs"].([]any)
	logs = append(logs, map[string]any{"time": s.nowString(), "message": message})
	if len(logs) > 100 {
		logs = logs[len(logs)-100:]
	}
	st["logs"] = logs
}

// Start launches a cancellable check-in run and returns its initial status.
// The preferred form is Start(ctx, kind, siteID, mode). For callers using a
// combined target, Start(ctx, "site:foo", mode) is accepted as well.
func (s *Service) Start(ctx context.Context, kind string, args ...string) (map[string]any, error) {
	return s.start(ctx, kind, "manual", args...)
}

func (s *Service) start(ctx context.Context, kind, trigger string, args ...string) (map[string]any, error) {
	siteID, mode := "", "fast"
	if len(args) >= 2 {
		siteID, mode = args[0], args[1]
	} else if len(args) == 1 {
		if kind == "site" || kind == "newapi" || kind == "cookie" || kind == "login" || kind == "token" {
			siteID = args[0]
		} else {
			parts := strings.SplitN(kind, ":", 2)
			if len(parts) == 2 {
				kind, siteID, mode = parts[0], parts[1], args[0]
			} else {
				mode = args[0]
			}
		}
	} else if strings.Contains(kind, ":") {
		parts := strings.SplitN(kind, ":", 2)
		kind, siteID = parts[0], parts[1]
	}
	site, accounts, err := s.target(kind, siteID)
	if err != nil {
		return nil, err
	}
	k := key(kind, siteID)
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return nil, errors.New("check-in service is closed")
	}
	if st := s.states[k]; st != nil && boolAny(st["running"]) {
		out := cloneMap(st)
		s.mu.Unlock()
		return map[string]any{"success": false, "message": "签到已在运行", "status": out}, nil
	}
	if mode == "" {
		mode = "fast"
	}
	if mode != "fast" && mode != "slow" {
		s.mu.Unlock()
		return nil, errors.New("invalid check-in mode")
	}
	initial, err := s.initialize(k, kind, site, accounts, mode)
	if err != nil {
		s.mu.Unlock()
		return nil, err
	}
	s.states[k]["trigger"] = trigger
	initial["trigger"] = trigger
	if err := s.save(kind, site, s.states[k]); err != nil {
		s.states[k]["running"] = false
		s.mu.Unlock()
		return nil, err
	}
	// A request context ends as soon as the HTTP response is written. The
	// orchestrator must outlive that request; Stop/Close own cancellation.
	runctx, cancel := context.WithCancel(context.Background())
	s.cancels[k] = cancel
	s.dones[k] = make(chan struct{})
	s.mu.Unlock()
	go s.run(runctx, k, kind, site, accounts, mode, stringAny(initial["date"]))
	return map[string]any{"success": true, "message": "签到已启动", "status": initial}, nil
}

// StartSite is a typed convenience wrapper for HTTP and integration callers.
func (s *Service) StartSite(ctx context.Context, siteID, mode string) (map[string]any, error) {
	return s.Start(ctx, "site", siteID, mode)
}

func (s *Service) run(ctx context.Context, k, kind string, site model.Site, accounts []model.Account, mode, date string) {
	defer func() { s.finish(k, kind, site) }()
	if s.upstream == nil {
		s.markAllFailed(k, kind, site, accounts, "上游客户端不可用")
		return
	}
	provider, err := s.provider(site)
	if err != nil {
		s.markAllFailed(k, kind, site, accounts, err.Error())
		return
	}
	if kind == "site" || kind == "newapi" {
		if strings.EqualFold(site.CheckinMode, "browser") {
			s.markManual(k, kind, site, accounts)
			return
		}
		probe, err := provider.Probe(ctx, site)
		if err == nil && boolAny(probe["enabled"]) {
			if !strings.EqualFold(site.CheckinMode, "server") {
				s.markManual(k, kind, site, accounts)
				return
			}
		}
	}
	processed := false
	for _, account := range accounts {
		if s.today() != date {
			return
		}
		select {
		case <-ctx.Done():
			return
		default:
		}
		s.mu.RLock()
		st := s.states[k]
		rec := cloneMap(accountRecord(st["accounts"].(map[string]any)[account.Name]))
		s.mu.RUnlock()
		if rec != nil && (stringAny(rec["status"]) == statusSigned || stringAny(rec["status"]) == statusAlready) {
			continue
		}
		if processed && mode == "slow" {
			delay := s.gapDuration()
			s.mu.Lock()
			st["current"] = nil
			st["next_at"] = s.now().Add(delay).Format("2006-01-02 15:04:05")
			_ = s.save(kind, site, st)
			s.mu.Unlock()
			timer := time.NewTimer(delay)
			select {
			case <-ctx.Done():
				timer.Stop()
				return
			case <-timer.C:
			}
		}
		if !s.matchesCurrentTarget(kind, site, account) {
			continue
		}
		s.mu.Lock()
		st["current"] = account.Name
		st["next_at"] = nil
		s.mu.Unlock()
		result, err := provider.Checkin(ctx, site, account, "")
		if s.today() != date {
			return
		}
		processed = true
		status, message := statusFailed, "签到失败"
		if err != nil {
			message = err.Error()
		} else if boolAny(result["success"]) {
			if boolAny(result["already_signed"]) {
				status = statusAlready
			} else {
				status = statusSigned
			}
			message = stringAny(result["message"])
			if message == "" {
				message = "签到成功"
			}
		} else if stringAny(result["message"]) != "" {
			message = stringAny(result["message"])
		}
		if err == nil && !boolAny(result["success"]) && (result["status"] == statusManual || boolAny(result["requires_browser"]) || boolAny(result["needs_turnstile"]) || boolAny(result["turnstile_blocked"])) {
			status = statusManual
		}
		accepted := s.setResult(k, kind, site, account, status, message, result)
		if accepted && (status == statusSigned || status == statusAlready) {
			s.recordObservation(k, kind, site, account, result)
		}
	}
}

func (s *Service) markAllFailed(k, kind string, site model.Site, accounts []model.Account, msg string) {
	for _, a := range accounts {
		s.setResult(k, kind, site, a, statusFailed, msg, nil)
	}
}
func (s *Service) markManual(k, kind string, site model.Site, accounts []model.Account) {
	for _, a := range accounts {
		s.setResult(k, kind, site, a, statusManual, "Turnstile 人机验证：需要浏览器验证", nil)
	}
}

func (s *Service) setResult(k, kind string, site model.Site, account model.Account, status, message string, result map[string]any) bool {
	if !s.matchesCurrentTarget(kind, site, account) {
		return false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	st := s.states[k]
	if st == nil {
		return false
	}
	accounts, _ := st["accounts"].(map[string]any)
	current := accountRecord(accounts[account.Name])
	if current == nil || stringAny(current["auth"]) != account.Auth || stringAny(current["user_id"]) != accountIdentity(account) {
		return false
	}
	if (current["status"] == statusSigned || current["status"] == statusAlready) && status != statusSigned && status != statusAlready {
		return false
	}
	rec := map[string]any{"status": status, "message": message, "time": s.nowString(), "auth": account.Auth, "user_id": accountIdentity(account)}
	if result != nil {
		if v, ok := result["quota"]; ok {
			rec["quota"] = v
		}
		if v, ok := result["used"]; ok {
			rec["used"] = v
		}
	}
	accounts[account.Name] = rec
	s.recountLocked(st)
	if err := s.save(kind, site, st); err != nil {
		s.appendLogLocked(st, "签到状态保存失败: "+err.Error())
	}
	return true
}

func (s *Service) matchesCurrentTarget(kind string, site model.Site, account model.Account) bool {
	id := ""
	if kind == "site" || kind == "newapi" {
		id = site.ID
	}
	current, accounts, err := s.target(kind, id)
	if err != nil || !reflect.DeepEqual(current, site) {
		return false
	}
	for _, a := range accounts {
		if reflect.DeepEqual(a, account) {
			return true
		}
	}
	return false
}

func (s *Service) recordObservation(k, kind string, site model.Site, account model.Account, result map[string]any) {
	if !hasObservation(result) {
		return
	}
	s.mu.RLock()
	handler := s.observation
	s.mu.RUnlock()
	if handler == nil {
		return
	}
	if err := handler(site, account, cloneMap(result)); err != nil {
		s.mu.Lock()
		if st := s.states[k]; st != nil {
			s.appendLogLocked(st, "余额/用量观测保存失败: "+err.Error())
			_ = s.save(kind, site, st)
		}
		s.mu.Unlock()
	}
}

func hasObservation(result map[string]any) bool {
	for _, key := range []string{"quota", "used"} {
		switch result[key].(type) {
		case float64, float32, int, int64:
		default:
			return false
		}
	}
	return true
}

func (s *Service) finish(k, kind string, site model.Site) {
	_, accounts, err := s.target(kind, site.ID)
	if kind != "site" && kind != "newapi" {
		_, accounts, err = s.target(kind, "")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	st := s.states[k]
	if st == nil {
		return
	}
	if err == nil {
		s.refreshRecordsLocked(st, accounts)
	}
	st["running"] = false
	st["finished_at"] = s.nowString()
	st["current"] = nil
	st["next_at"] = nil
	s.recountLocked(st)
	_ = s.save(kind, site, st)
	delete(s.cancels, k)
	if done := s.dones[k]; done != nil {
		close(done)
		delete(s.dones, k)
	}
}

func (s *Service) markStatus(k, kind string, site model.Site, account model.Account, status, message string, checkedAt float64) {
	s.setResult(k, kind, site, account, status, message, map[string]any{"checked_at": checkedAt})
}

// Stop returns only after the owned worker has persisted its final state.
func (s *Service) Stop(kind, siteID string) error {
	kind, siteID = normalize(kind, siteID)
	k := key(kind, siteID)
	s.mu.Lock()
	cancel := s.cancels[k]
	done := s.dones[k]
	s.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	if done != nil {
		<-done
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	if st := s.states[k]; st != nil {
		if message := stringAny(st["persistence_error"]); message != "" {
			return errors.New(message)
		}
	}
	return nil
}

func (s *Service) Status(kind, siteID string) map[string]any {
	kind, siteID = normalize(kind, siteID)
	k := key(kind, siteID)
	s.mu.Lock()
	defer s.mu.Unlock()
	site, accounts, err := s.target(kind, siteID)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	st, err := s.loadState(k, kind, site)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	s.refreshRecordsLocked(st, accounts)
	return cloneMap(st)
}

func (s *Service) currentSite(siteID string) (model.Site, []model.Account, error) {
	return s.target("site", siteID)
}

func (s *Service) mergeConfirmationLocked(site model.Site, st map[string]any, c model.Confirmation) bool {
	if c.Status != statusSigned && c.Status != statusAlready {
		return false
	}
	if c.CheckedAt <= 0 || math.IsNaN(c.CheckedAt) || math.IsInf(c.CheckedAt, 0) || c.CheckedAt > float64(math.MaxInt64) {
		return false
	}
	checkedAt := time.Unix(int64(c.CheckedAt), 0).In(s.now().Location())
	if checkedAt.Format("2006-01-02") != s.today() {
		return false
	}
	accounts, err := s.repo.Accounts(site)
	if err != nil {
		return false
	}
	for _, a := range accounts {
		if a.Disabled || a.Name != c.Name || a.Auth != c.Auth || accountIdentity(a) != c.UserID {
			continue
		}
		rows, _ := st["accounts"].(map[string]any)
		if previous := accountRecord(rows[a.Name]); previous != nil && previous["status"] == statusSigned {
			return true
		}
		rows[a.Name] = map[string]any{"status": c.Status, "message": "浏览器已确认签到", "time": checkedAt.Format("2006-01-02 15:04:05"), "auth": a.Auth, "user_id": accountIdentity(a), "confirmed_by_frontend": true}
		st["date"] = s.today()
		s.recountLocked(st)
		return true
	}
	return false
}

func (s *Service) Confirm(siteID string, confirmed []model.Confirmation) map[string]any {
	site, _, err := s.currentSite(siteID)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	k := key("site", siteID)
	s.mu.Lock()
	st, err := s.loadState(k, "site", site)
	if err != nil {
		s.mu.Unlock()
		return map[string]any{"success": false, "error": err.Error()}
	}
	s.refreshAccountsLocked(st, site)
	accepted := 0
	for _, c := range confirmed {
		if s.mergeConfirmationLocked(site, st, c) {
			accepted++
		}
	}
	if err := s.save("site", site, st); err != nil {
		s.mu.Unlock()
		return map[string]any{"success": false, "error": err.Error()}
	}
	out := cloneMap(st)
	s.mu.Unlock()
	return map[string]any{"success": true, "accepted": accepted, "status": out}
}

func (s *Service) Sync(ctx context.Context, siteID string, confirmed []model.Confirmation) (map[string]any, error) {
	site, accounts, err := s.currentSite(siteID)
	if err != nil {
		return nil, err
	}
	if out := s.Confirm(siteID, confirmed); out["success"] != true {
		return out, errors.New(stringAny(out["error"]))
	}
	k := key("site", siteID)
	results := make([]map[string]any, 0, len(accounts))
	checked := 0
	provider, err := s.provider(site)
	if err != nil {
		return nil, err
	}
	for _, account := range accounts {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		default:
		}
		// A same-day browser confirmation is authoritative. Do not downgrade it
		// when a later read-only check is delayed or reports an older snapshot.
		s.mu.RLock()
		current := cloneMap(accountRecord(s.states[k]["accounts"].(map[string]any)[account.Name]))
		confirmed := current != nil && s.states[k]["date"] == s.today() && current["auth"] == account.Auth && current["user_id"] == accountIdentity(account) && (stringAny(current["status"]) == statusSigned || stringAny(current["status"]) == statusAlready)
		s.mu.RUnlock()
		if confirmed {
			results = append(results, map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": true, "verified": true, "status": stringAny(current["status"]), "message": "浏览器已确认签到", "already_signed": stringAny(current["status"]) == statusAlready})
			checked++
			continue
		}
		if s.upstream == nil {
			results = append(results, map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": false, "verified": false, "status": statusFailed, "message": "上游客户端不可用"})
			continue
		}
		result, callErr := provider.Info(ctx, site, account)
		row := map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": false, "verified": false, "status": statusPending}
		if callErr != nil {
			row["message"] = callErr.Error()
			row["status"] = statusFailed
		} else if boolAny(result["success"]) {
			row["verified"] = true
			row["checked_in_today"] = result["checked_in_today"]
			if boolAny(result["checked_in_today"]) {
				row["success"] = true
				row["status"] = statusAlready
				row["already_signed"] = true
				row["message"] = "今日已签到"
				checked++
				s.markStatus(k, "site", site, account, statusAlready, "今日已签到", float64(time.Now().Unix()))
			} else {
				row["message"] = "今日未签到"
				s.markStatus(k, "site", site, account, statusPending, "今日未签到", float64(time.Now().Unix()))
			}
		} else {
			row["message"] = stringAny(result["error"])
			if row["message"] == "" {
				row["message"] = "签到状态核对失败"
			}
			row["status"] = statusFailed
		}
		results = append(results, row)
	}
	status := s.Status("site", siteID)
	return map[string]any{"success": true, "results": results, "checked_in": checked, "total": len(accounts), "status": status}, nil
}

func (s *Service) Info(ctx context.Context, siteID string) map[string]any {
	site, accounts, err := s.currentSite(siteID)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	if s.upstream == nil {
		return map[string]any{"success": false, "error": "上游客户端不可用"}
	}
	provider, providerErr := s.provider(site)
	if providerErr != nil {
		return map[string]any{"success": false, "error": providerErr.Error()}
	}
	rows := make([]map[string]any, 0, len(accounts))
	for _, a := range accounts {
		r, e := provider.Info(ctx, site, a)
		if e != nil {
			rows = append(rows, map[string]any{"name": a.Name, "success": false, "error": e.Error()})
			continue
		}
		r["name"] = a.Name
		rows = append(rows, r)
	}
	return map[string]any{"success": true, "accounts": rows}
}

// Close stops all in-process check-in workers and scheduler tasks.
func (s *Service) Close() {
	s.mu.Lock()
	if s.closed {
		done := s.closeDone
		s.mu.Unlock()
		<-done
		return
	}
	s.closed = true
	dones := make([]chan struct{}, 0, len(s.dones))
	for k, cancel := range s.cancels {
		cancel()
		dones = append(dones, s.dones[k])
	}
	s.mu.Unlock()
	if s.sched != nil {
		s.sched.Shutdown()
	}
	for _, done := range dones {
		<-done
	}
	close(s.closeDone)
}

func (s *Service) refreshAccountsLocked(st map[string]any, site model.Site) {
	accounts, err := s.repo.Accounts(site)
	if err != nil {
		return
	}
	s.refreshRecordsLocked(st, active(accounts))
}

func (s *Service) refreshRecordsLocked(st map[string]any, accounts []model.Account) {
	previous, _ := st["accounts"].(map[string]any)
	rows := map[string]any{}
	for _, a := range active(accounts) {
		rec := accountRecord(previous[a.Name])
		if st["date"] == s.today() && rec != nil && rec["auth"] == a.Auth && rec["user_id"] == accountIdentity(a) {
			rows[a.Name] = rec
		} else {
			rows[a.Name] = map[string]any{"status": statusPending, "message": "等待签到", "time": nil, "auth": a.Auth, "user_id": accountIdentity(a)}
		}
	}
	st["accounts"] = rows
	st["date"] = s.today()
	st["total"] = len(rows)
	s.recountLocked(st)
}

// Scheduler exposes the owned scheduler for application-level recurring
// registration while keeping task ownership inside the check-in service.
func (s *Service) Scheduler() *scheduler.Scheduler { return s.sched }
