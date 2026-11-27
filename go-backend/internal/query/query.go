package query

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
	"newapi-manager/internal/usage"
)

type Service struct {
	Repo     *store.Repository
	Upstream *upstream.Client
	Usage    *usage.Service
	mu       sync.Mutex
	active   map[string]bool
}

func New(repo *store.Repository, u *upstream.Client, us *usage.Service) *Service {
	return &Service{Repo: repo, Upstream: u, Usage: us, active: map[string]bool{}}
}
func summary(rows []map[string]any) map[string]any {
	var q, used float64
	ok := 0
	for _, r := range rows {
		if b, _ := r["success"].(bool); b {
			ok++
			q += num(r["quota"])
			used += num(r["used"])
		}
	}
	return map[string]any{"total_quota": q, "total_used": used, "account_count": len(rows), "success_count": ok}
}
func num(v any) float64 {
	switch x := v.(type) {
	case float64:
		return x
	case float32:
		return float64(x)
	case int:
		return float64(x)
	case int64:
		return float64(x)
	}
	return 0
}
func (s *Service) run(ctx context.Context, site model.Site, accounts []model.Account, current func(model.Account) bool, fetch func(context.Context, model.Site, model.Account) (map[string]any, error), partial ...bool) map[string]any {
	if fetch == nil {
		fetch = s.Upstream.Query
	}
	s.mu.Lock()
	if s.active[site.ID] {
		s.mu.Unlock()
		return map[string]any{"success": false, "error": "该站点正在查询"}
	}
	s.active[site.ID] = true
	s.mu.Unlock()
	defer func() { s.mu.Lock(); delete(s.active, site.ID); s.mu.Unlock() }()
	active := make([]model.Account, 0, len(accounts))
	for _, a := range accounts {
		if !a.Disabled {
			active = append(active, a)
		}
	}
	accounts = active
	// A selected-account query cannot replace the health snapshot for the rest
	// of the site. The returned rows and usage observations still cover selection.
	record := func(rows []map[string]any, running bool) error {
		if len(partial) > 0 && partial[0] {
			return nil
		}
		return s.recordHealth(site, rows, running, len(accounts))
	}
	rows := make([]map[string]any, len(accounts))
	var wg sync.WaitGroup
	limit := site.Concurrency
	if limit <= 0 {
		limit = 10
	}
	if limit > 100 {
		limit = 100
	}
	sem := make(chan struct{}, limit)
	var resultMu sync.Mutex
	var persistenceErr error
	if err := record(nil, true); err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	for i, a := range accounts {
		if a.Disabled {
			continue
		}
		wg.Add(1)
		go func(i int, a model.Account) {
			defer wg.Done()
			select {
			case sem <- struct{}{}:
			case <-ctx.Done():
				return
			}
			defer func() { <-sem }()
			if ctx.Err() != nil {
				return
			}
			if current != nil && !current(a) {
				resultMu.Lock()
				rows[i] = map[string]any{"name": a.Name, "success": false, "error": "账号配置已变化，请刷新后重试"}
				resultMu.Unlock()
				return
			}
			r, e := fetch(ctx, site, a)
			if e != nil {
				r = map[string]any{"name": a.Name, "success": false, "error": e.Error()}
			}
			if current != nil && !current(a) {
				r = map[string]any{"name": a.Name, "success": false, "error": "账号配置已变化，请刷新后重试"}
			}
			resultMu.Lock()
			defer resultMu.Unlock()
			rows[i] = r
			if err := s.RecordObservation(site, a, r); err != nil {
				persistenceErr = errors.Join(persistenceErr, err)
			}
			if err := record(rows, true); err != nil {
				persistenceErr = errors.Join(persistenceErr, err)
			}
		}(i, a)
	}
	wg.Wait()
	out := make([]map[string]any, 0, len(rows))
	for _, r := range rows {
		if r != nil {
			out = append(out, r)
		}
	}
	if s.Usage != nil {
		persistenceErr = errors.Join(persistenceErr, s.Usage.Flush())
	}
	persistenceErr = errors.Join(persistenceErr, record(out, false))
	result := map[string]any{"success": true, "results": out, "summary": summary(out)}
	if persistenceErr != nil {
		result["success"] = false
		result["error"] = "保存观测失败: " + persistenceErr.Error()
	}
	if ctx.Err() != nil {
		result["success"] = false
		result["error"] = ctx.Err().Error()
	}
	return result
}
func (s *Service) Legacy(ctx context.Context, kind string, provided []model.Account) map[string]any {
	a := append([]model.Account(nil), provided...)
	var current func(model.Account) bool
	if provided == nil {
		var err error
		a, err = s.Repo.Legacy(kind)
		if err != nil {
			return map[string]any{"success": false, "error": err.Error()}
		}
		current = func(account model.Account) bool {
			now, err := s.Repo.Legacy(kind)
			if err != nil {
				return false
			}
			for _, candidate := range now {
				if sameAccount(candidate, account) && !candidate.Disabled {
					return true
				}
			}
			return false
		}
	}
	for i := range a {
		a[i].Auth = kind
	}
	site := model.LegacySite(kind)
	if kind == "login" {
		var out map[string]any
		err := s.Upstream.WithRotation(ctx, func(scope context.Context) error { out = s.run(scope, site, a, current, nil); return nil })
		if err != nil {
			if out == nil {
				out = map[string]any{}
			}
			out["success"] = false
			out["error"] = err.Error()
		}
		return out
	}
	return s.run(ctx, site, a, current, nil)
}

func (s *Service) LoginBalances(ctx context.Context, live bool, names string) map[string]any {
	accounts, err := s.Repo.Legacy("login")
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	if names != "" {
		wanted := map[string]bool{}
		for _, name := range strings.Split(names, ",") {
			wanted[strings.TrimSpace(name)] = true
		}
		selected := make([]model.Account, 0)
		for _, account := range accounts {
			if wanted[account.Name] {
				selected = append(selected, account)
			}
		}
		accounts = selected
	}
	current := func(account model.Account) bool {
		now, err := s.Repo.Legacy("login")
		if err != nil {
			return false
		}
		for _, a := range now {
			if !a.Disabled && sameAccount(a, account) {
				return true
			}
		}
		return false
	}
	var out map[string]any
	err = s.Upstream.WithRotation(ctx, func(scope context.Context) error {
		out = s.run(scope, model.LegacySite("login"), accounts, current, func(ctx context.Context, site model.Site, account model.Account) (map[string]any, error) {
			return s.Upstream.QueryLogin(ctx, site, account, live)
		})
		return nil
	})
	if err != nil {
		if out == nil {
			out = map[string]any{}
		}
		out["success"] = false
		out["error"] = err.Error()
	}
	return out
}

func sameAccount(a, b model.Account) bool {
	left, _ := json.Marshal(a)
	right, _ := json.Marshal(b)
	return string(left) == string(right)
}

func (s *Service) currentSite(site model.Site, account model.Account) bool {
	sites, err := s.Repo.Sites()
	if err != nil {
		return false
	}
	for _, candidate := range sites {
		if candidate.ID != site.ID {
			continue
		}
		left, _ := json.Marshal(candidate)
		right, _ := json.Marshal(site)
		if candidate.Disabled || string(left) != string(right) {
			return false
		}
		accounts, err := s.Repo.Accounts(candidate)
		if err != nil {
			return false
		}
		for _, a := range accounts {
			if !a.Disabled && sameAccount(a, account) {
				return true
			}
		}
	}
	return false
}

func (s *Service) RecordObservation(site model.Site, a model.Account, result map[string]any) error {
	if result["success"] != true || s.Usage == nil || site.Disabled || a.Disabled {
		return nil
	}
	used, hasUsed := result["used"]
	quota, hasQuota := result["quota"]
	if !hasUsed || !hasQuota || used == nil || quota == nil {
		return nil
	}
	s.Usage.Record(site.ID, a.Name, num(result["used"]), num(result["quota"]), site.Tier)
	return s.Usage.Flush()
}

func (s *Service) recordHealth(site model.Site, rows []map[string]any, running bool, total int) error {
	clean := make([]map[string]any, 0, len(rows))
	for _, r := range rows {
		if r == nil {
			continue
		}
		row := map[string]any{}
		for _, k := range []string{"name", "success", "error", "reason", "quota", "used"} {
			row[k] = r[k]
		}
		clean = append(clean, row)
	}
	return s.Repo.Update("newapi_health.json", func(raw map[string]any) error {
		raw[site.ID] = map[string]any{"time": time.Now().Format("2006-01-02 15:04:05"), "use_proxy": site.UseProxy, "running": running, "total": total, "results": clean}
		return nil
	})
}

func (s *Service) Health() map[string]any {
	var raw map[string]any
	err := s.Repo.Read("newapi_health.json", &raw)
	if err != nil && !os.IsNotExist(err) {
		return map[string]any{"success": false, "error": err.Error()}
	}
	if raw == nil {
		raw = map[string]any{}
	}
	return map[string]any{"success": true, "health": raw}
}
func (s *Service) Site(ctx context.Context, id string) map[string]any {
	return s.SiteSelected(ctx, id, nil)
}

func (s *Service) SiteSelected(ctx context.Context, id string, names []string) map[string]any {
	sites, e := s.Repo.Sites()
	if e != nil {
		return map[string]any{"success": false, "error": e.Error()}
	}
	for _, site := range sites {
		if site.ID == id {
			a, e := s.Repo.Accounts(site)
			if e != nil {
				return map[string]any{"success": false, "error": e.Error()}
			}
			if site.Disabled {
				return map[string]any{"success": false, "error": fmt.Sprintf("%s 已禁用", site.Label)}
			}
			if names != nil {
				wanted := map[string]bool{}
				for _, name := range names {
					wanted[name] = true
				}
				selected := make([]model.Account, 0, len(names))
				for _, account := range a {
					if wanted[account.Name] {
						selected = append(selected, account)
					}
				}
				a = selected
			}
			return s.run(ctx, site, a, func(account model.Account) bool { return s.currentSite(site, account) }, nil, names != nil)
		}
	}
	return map[string]any{"success": false, "error": "站点不存在"}
}

// Snapshot follows Python's read-only daily scope: Cookie, PAT and enabled
// configured sites. AgentRouter login can sign in, so its existing entries are
// preserved without initiating login as a snapshot side effect.
func (s *Service) Snapshot(ctx context.Context) map[string]any {
	results := map[string]any{}
	var failures []string
	collect := func(key string, out map[string]any) {
		results[key] = out
		if out["success"] != true {
			failures = append(failures, key+": "+fmt.Sprint(out["error"]))
		}
		if rows, ok := out["results"].([]map[string]any); ok {
			for _, row := range rows {
				if row["success"] != true {
					failures = append(failures, key+": "+fmt.Sprint(row["error"]))
				}
			}
		}
	}
	for _, kind := range []string{"cookie", "token"} {
		if ctx.Err() != nil {
			break
		}
		accounts, err := s.Repo.Legacy(kind)
		if err != nil {
			failures = append(failures, kind+": "+err.Error())
			continue
		}
		if len(accounts) == 0 {
			continue
		}
		collect(kind, s.Legacy(ctx, kind, nil))
	}
	var sites []model.Site
	if err := s.Repo.Read("newapi_sites.json", &sites); err != nil && !os.IsNotExist(err) {
		failures = append(failures, err.Error())
	}
	for _, site := range sites {
		if ctx.Err() != nil {
			break
		}
		if site.Disabled {
			continue
		}
		collect(site.ID, s.Site(ctx, site.ID))
	}
	if s.Usage != nil {
		if err := s.Usage.Flush(); err != nil {
			failures = append(failures, err.Error())
		}
	}
	if ctx.Err() != nil {
		failures = append(failures, ctx.Err().Error())
	}
	out := map[string]any{"success": len(failures) == 0, "message": "快照已执行", "results": results}
	if len(failures) > 0 {
		out["error"] = strings.Join(failures, "; ")
	}
	return out
}
