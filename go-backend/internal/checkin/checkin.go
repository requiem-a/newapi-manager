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

	"newapi-manager/internal/captchaocr"
	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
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
	observation func(model.Site, model.Account, float64, float64) error
	providers   *Registry
	captchas    map[string]captchaBinding
	captchaOCR  captchaocr.Recognizer
	retryDelays [3]time.Duration
	notifier    notify.Notifier
	notifyCtx   context.Context
	notifyStop  context.CancelFunc
	notifyTasks sync.WaitGroup
}

// New accepts an optional scheduler to keep the constructor source-compatible
// with both the first Go integration and callers that do not need scheduling.
func New(repo *store.Repository, client *upstream.Client, extras ...*scheduler.Scheduler) *Service {
	s := scheduler.New()
	if len(extras) > 0 && extras[0] != nil {
		s = extras[0]
	}
	return &Service{repo: repo, upstream: client, sched: s, providers: NewRegistry(), states: make(map[string]map[string]any), cancels: make(map[string]context.CancelFunc), dones: make(map[string]chan struct{}), closeDone: make(chan struct{}), now: time.Now, retryDelays: defaultRetryDelays}
}

func (s *Service) Providers() *Registry { return s.providers }
func (s *Service) provider(site model.Site) (Provider, error) {
	return s.providers.Resolve(site)
}
func (s *Service) CheckinAccount(ctx context.Context, site model.Site, account model.Account, token string) (map[string]any, error) {
	p, e := s.provider(site)
	if e != nil {
		return nil, e
	}
	if token == "" {
		return s.checkinAccount(ctx, site, account, func(runctx context.Context) (Result, error) {
			return p.Checkin(runctx, site, account)
		})
	}
	turnstile, ok := p.(turnstileProvider)
	if !ok {
		return nil, errors.New("此站点不支持内嵌验证，请到原站签到")
	}
	return s.checkinAccount(ctx, site, account, func(runctx context.Context) (Result, error) {
		return turnstile.CheckinTurnstile(runctx, site, account, token)
	})
}

func (s *Service) checkinAccount(ctx context.Context, site model.Site, account model.Account, execute func(context.Context) (Result, error)) (map[string]any, error) {
	if !s.matchesCurrentTarget(site, account) {
		return nil, errors.New("账号或站点配置已变化")
	}
	k := site.ID
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return nil, errors.New("check-in service is closed")
	}
	st, err := s.loadState(k, site)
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
		return (Result{Status: statusAlready, Message: "今日已签到"}).response(account.Name), nil
	}
	date := s.today()
	runctx, cancel := context.WithCancel(ctx)
	s.cancels[k] = cancel
	s.dones[k] = make(chan struct{})
	st["running"] = true
	st["current"] = account.Name
	st["trigger"] = "manual"
	st["started_at"] = s.nowString()
	if err := s.save(site, st); err != nil {
		st["running"] = false
		delete(s.cancels, k)
		delete(s.dones, k)
		cancel()
		s.mu.Unlock()
		return nil, err
	}
	s.mu.Unlock()
	defer cancel()
	defer s.finish(k, site)
	result, err := execute(runctx)
	if s.today() != date || !s.matchesCurrentTarget(site, account) {
		return map[string]any{"success": false, "message": "签到返回时日期或账号配置已变化，请重新核对"}, nil
	}
	result = checkinResult(result, err)
	if s.setResult(k, site, account, result) && (result.Status == statusSigned || result.Status == statusAlready) {
		s.recordObservation(k, site, account, result)
	}
	return result.response(account.Name), err
}
func (s *Service) ProbeSite(ctx context.Context, site model.Site) (map[string]any, error) {
	p, e := s.provider(site)
	if e != nil {
		return nil, e
	}
	return s.probe(ctx, site, p)
}

func (s *Service) probe(ctx context.Context, site model.Site, p Provider) (map[string]any, error) {
	if reader, ok := p.(probeProvider); ok {
		return reader.Probe(ctx, site)
	}
	return map[string]any{"enabled": false, "site_key": "", "probed": true, "manual": site.ManualCheckin(), "checkin_url": site.CheckinURL}, nil
}

func (s *Service) today() string     { return s.now().Format("2006-01-02") }
func (s *Service) nowString() string { return s.now().Format("2006-01-02 15:04:05") }

// SetObservationHandler is called by the application before Init. A successful
// result is persisted before any observation callback; callback failures never
// downgrade that result and are exposed in the run log.
func (s *Service) SetObservationHandler(fn func(model.Site, model.Account, float64, float64) error) {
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

func (s *Service) currentSite(siteID string) (model.Site, []model.Account, error) {
	sites, err := s.repo.Sites()
	if err != nil {
		return model.Site{}, nil, err
	}
	for _, site := range sites {
		if site.ID == siteID {
			if site.Disabled {
				return site, nil, fmt.Errorf("站点已停用，请先启用再签到")
			}
			accounts, err := s.repo.Accounts(site)
			return site, active(accounts), err
		}
	}
	return model.Site{}, nil, fmt.Errorf("找不到站点 %q，请刷新后重试", siteID)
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

func blank(site model.Site) map[string]any {
	return map[string]any{"running": false, "date": nil, "started_at": nil, "finished_at": nil, "trigger": nil, "mode": nil, "site_id": site.ID, "total": 0, "done": 0, "signed": 0, "already": 0, "failed": 0, "manual": 0, "accounts": map[string]any{}, "logs": []any{}}
}

func (s *Service) readState(site model.Site) (map[string]any, error) {
	var disk map[string]any
	err := s.repo.Read(s.repo.StateFile(site), &disk)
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

func (s *Service) loadState(k string, site model.Site) (map[string]any, error) {
	disk, err := s.readState(site)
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
	s.states[k] = st
	return st, nil
}

func (s *Service) save(site model.Site, st map[string]any) error {
	if _, err := s.readState(site); err != nil {
		st["persistence_error"] = err.Error()
		return err
	}
	data := cloneMap(st)
	delete(data, "task")
	delete(data, "persistence_error")
	err := s.repo.Write(s.repo.StateFile(site), data)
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
	if a.Email != "" && a.UserID == "" {
		return a.Identity()
	}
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

func (s *Service) initialize(k string, site model.Site, accounts []model.Account, mode string) (map[string]any, error) {
	st, err := s.loadState(k, site)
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
func (s *Service) Start(siteID, mode string) (map[string]any, error) {
	status, _, err := s.start(siteID, mode, "manual")
	return status, err
}

func (s *Service) start(siteID, mode, trigger string) (map[string]any, <-chan []Failure, error) {
	site, accounts, err := s.currentSite(siteID)
	if err != nil {
		return nil, nil, err
	}
	if !site.HasCheckin() {
		return nil, nil, errors.New("此站点尚未配置签到入口")
	}
	automatic := trigger == "auto"
	if automatic && !site.AutoCheckin {
		return nil, nil, nil
	}
	k := siteID
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return nil, nil, errors.New("check-in service is closed")
	}
	if st := s.states[k]; st != nil && boolAny(st["running"]) {
		out := cloneMap(st)
		s.mu.Unlock()
		return map[string]any{"success": false, "message": "签到已在运行", "status": out}, nil, nil
	}
	if mode == "" {
		mode = "fast"
	}
	if mode != "fast" && mode != "slow" {
		s.mu.Unlock()
		return nil, nil, errors.New("签到模式无效，请刷新页面")
	}
	initial, err := s.initialize(k, site, accounts, mode)
	if err != nil {
		s.mu.Unlock()
		return nil, nil, err
	}
	s.states[k]["trigger"] = trigger
	initial["trigger"] = trigger
	if err := s.save(site, s.states[k]); err != nil {
		s.states[k]["running"] = false
		s.mu.Unlock()
		return nil, nil, err
	}
	// A request context ends as soon as the HTTP response is written. The
	// orchestrator must outlive that request; Stop/Close own cancellation.
	runctx, cancel := context.WithCancel(context.Background())
	s.cancels[k] = cancel
	s.dones[k] = make(chan struct{})
	s.mu.Unlock()
	var completed chan []Failure
	if automatic {
		completed = make(chan []Failure, 1)
	}
	go func() {
		defer cancel()
		failures := s.run(runctx, site, accounts, mode, stringAny(initial["date"]), automatic)
		if completed != nil {
			completed <- failures
		}
	}()
	return map[string]any{"success": true, "message": "签到已启动", "status": initial}, completed, nil
}

func (s *Service) run(ctx context.Context, site model.Site, accounts []model.Account, mode, date string, automatic bool) []Failure {
	k := site.ID
	defer s.finish(k, site)
	if automatic {
		ctx = upstream.WithoutCheckinExitChange(ctx)
	}
	provider, err := s.provider(site)
	if err != nil {
		for _, account := range accounts {
			s.setResult(k, site, account, Result{Status: statusFailed, Message: "签到方式不可用，请在站点设置里重新选择"})
		}
		return nil
	}
	processed := false
	var failures []Failure
	for _, account := range accounts {
		if ctx.Err() != nil || s.today() != date {
			return nil
		}
		if s.alreadyChecked(k, account.Name) {
			continue
		}
		if processed && mode == "slow" && !s.waitForNext(ctx, site, s.gapDuration(), "") {
			return nil
		}
		result, exhausted := s.attempt(ctx, provider, site, account, date, automatic)
		if result.Status == "" {
			continue
		}
		processed = true
		if s.setResult(k, site, account, result) {
			if isChecked(result.Status) {
				s.recordObservation(k, site, account, result)
			} else if exhausted {
				failures = append(failures, Failure{Site: site.Label, Account: account.Name})
			}
		}
	}
	if ctx.Err() != nil {
		return nil
	}
	return failures
}

func isChecked(status string) bool {
	return status == statusSigned || status == statusAlready
}

func (s *Service) setResult(k string, site model.Site, account model.Account, result Result) bool {
	if !s.matchesCurrentTarget(site, account) {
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
	if isChecked(stringAny(current["status"])) && !isChecked(result.Status) {
		return false
	}
	rec := map[string]any{"status": result.Status, "message": result.Message, "time": s.nowString(), "auth": account.Auth, "user_id": accountIdentity(account)}
	if result.Quota != nil {
		rec["quota"] = *result.Quota
	}
	if result.Used != nil {
		rec["used"] = *result.Used
	}
	accounts[account.Name] = rec
	s.recountLocked(st)
	if err := s.save(site, st); err != nil {
		s.appendLogLocked(st, "签到状态保存失败: "+err.Error())
	}
	return true
}

func (s *Service) matchesCurrentTarget(site model.Site, account model.Account) bool {
	current, accounts, err := s.currentSite(site.ID)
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

func (s *Service) recordObservation(k string, site model.Site, account model.Account, result Result) {
	if result.Quota == nil || result.Used == nil {
		return
	}
	s.mu.RLock()
	handler := s.observation
	s.mu.RUnlock()
	if handler == nil {
		return
	}
	if err := handler(site, account, *result.Quota, *result.Used); err != nil {
		s.mu.Lock()
		if st := s.states[k]; st != nil {
			s.appendLogLocked(st, "余额/用量观测保存失败: "+err.Error())
			_ = s.save(site, st)
		}
		s.mu.Unlock()
	}
}

func (s *Service) finish(k string, site model.Site) {
	_, accounts, err := s.currentSite(site.ID)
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
	_ = s.save(site, st)
	delete(s.cancels, k)
	if done := s.dones[k]; done != nil {
		close(done)
		delete(s.dones, k)
	}
}

func (s *Service) markStatus(k string, site model.Site, account model.Account, status, message string) {
	s.setResult(k, site, account, Result{Status: status, Message: message})
}

// Stop returns only after the owned worker has persisted its final state.
func (s *Service) Stop(siteID string) error {
	k := siteID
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

func (s *Service) Status(siteID string) map[string]any {
	k := siteID
	s.mu.Lock()
	defer s.mu.Unlock()
	site, accounts, err := s.currentSite(siteID)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	st, err := s.loadState(k, site)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	s.refreshRecordsLocked(st, accounts)
	return cloneMap(st)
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
		message, source := "浏览器已确认签到", "browser"
		if site.ManualCheckin() || c.Source == "user" {
			message, source = "已手动标记为今日已签", "user"
		}
		rows[a.Name] = map[string]any{"status": c.Status, "message": message, "time": checkedAt.Format("2006-01-02 15:04:05"), "auth": a.Auth, "user_id": accountIdentity(a), "confirmed_by_frontend": true, "confirmation_source": source}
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
	if !site.HasCheckin() {
		return map[string]any{"success": false, "error": "此站点尚未配置签到入口"}
	}
	k := siteID
	s.mu.Lock()
	st, err := s.loadState(k, site)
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
	if err := s.save(site, st); err != nil {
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
	k := siteID
	results := make([]map[string]any, 0, len(accounts))
	checked := 0
	provider, err := s.provider(site)
	if err != nil {
		return nil, err
	}
	reader, canRead := provider.(infoProvider)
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
			message := "浏览器已确认签到"
			userConfirmed := site.ManualCheckin() || current["confirmation_source"] == "user"
			if userConfirmed {
				message = "已手动标记为今日已签"
			}
			results = append(results, map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": true, "verified": !userConfirmed, "status": stringAny(current["status"]), "message": message, "confirmation_source": current["confirmation_source"], "already_signed": stringAny(current["status"]) == statusAlready})
			checked++
			continue
		}
		if site.ManualCheckin() {
			results = append(results, map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": false, "verified": false, "status": statusManual, "message": "请在原站完成签到后确认"})
			continue
		}
		if account.Auth == "login" {
			results = append(results, map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": false, "verified": false, "status": statusPending, "message": "AgentRouter 不提供单独的签到查询，请点击签到"})
			continue
		}
		if !canRead {
			results = append(results, map[string]any{"name": account.Name, "auth": account.Auth, "user_id": accountIdentity(account), "success": false, "verified": false, "status": statusPending, "message": "此签到方式无法查询状态，请在原站核对"})
			continue
		}
		result, callErr := reader.Info(ctx, site, account)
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
				s.markStatus(k, site, account, statusAlready, "今日已签到")
			} else {
				row["message"] = "今日未签到"
				s.markStatus(k, site, account, statusPending, "今日未签到")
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
	status := s.Status(siteID)
	return map[string]any{"success": true, "results": results, "checked_in": checked, "total": len(accounts), "status": status}, nil
}

func (s *Service) Info(ctx context.Context, siteID string) map[string]any {
	site, accounts, err := s.currentSite(siteID)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	provider, providerErr := s.provider(site)
	if providerErr != nil {
		return map[string]any{"success": false, "error": providerErr.Error()}
	}
	reader, canRead := provider.(infoProvider)
	rows := make([]map[string]any, 0, len(accounts))
	for _, a := range accounts {
		if !canRead {
			rows = append(rows, map[string]any{"name": a.Name, "success": false, "error": "此签到方式无法查询状态，请在原站核对"})
			continue
		}
		r, e := reader.Info(ctx, site, a)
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
	s.captchas = nil
	if s.notifyStop != nil {
		s.notifyStop()
	}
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
	s.notifyTasks.Wait()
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
