package checkin

import (
	"context"
	"errors"

	"newapi-manager/internal/model"
)

// Batch implements the synchronous legacy HTTP endpoints. Explicit account
// payloads are request-local; they do not replace saved account configuration.
func (s *Service) Batch(ctx context.Context, kind string, provided []model.Account) (out map[string]any, err error) {
	if kind != "cookie" && kind != "token" && kind != "login" {
		return nil, errors.New("unsupported batch account kind")
	}
	site, saved, err := s.target(kind, "")
	if err != nil {
		return nil, err
	}
	accounts := provided
	if accounts == nil {
		accounts = saved
	}
	accounts = active(accounts)
	if len(accounts) == 0 {
		return map[string]any{"success": false, "error": "没有账号可签到"}, nil
	}
	for i := range accounts {
		accounts[i].Auth = kind
	}
	provider, err := s.provider(site)
	if err != nil {
		return nil, err
	}
	k := key(kind, "")
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return nil, errors.New("check-in service is closed")
	}
	if st := s.states[k]; st != nil && boolAny(st["running"]) {
		s.mu.Unlock()
		return map[string]any{"success": false, "error": "签到已在运行"}, nil
	}
	// Only saved identities participate in persistent state. Ad-hoc payloads
	// still own the same lifecycle slot to prevent overlapping upstream writes.
	if _, err = s.initialize(k, kind, site, saved, "fast"); err != nil {
		s.mu.Unlock()
		return nil, err
	}
	runctx, cancel := context.WithCancel(ctx)
	s.cancels[k] = cancel
	s.dones[k] = make(chan struct{})
	date := s.today()
	if err = s.save(kind, site, s.states[k]); err != nil {
		s.states[k]["running"] = false
		delete(s.cancels, k)
		delete(s.dones, k)
		cancel()
		s.mu.Unlock()
		return nil, err
	}
	s.mu.Unlock()
	defer cancel()
	defer func() {
		s.finish(k, kind, site)
		if kind == "login" && out != nil {
			out["status"] = s.Status(kind, "")
		}
	}()
	results := make([]map[string]any, 0, len(accounts))
	run := func(scope context.Context) error {
		for _, account := range accounts {
			if err := scope.Err(); err != nil {
				return err
			}
			if s.today() != date {
				return errors.New("签到日期已变化，请重新核对")
			}
			if provided == nil && !s.matchesCurrentTarget(kind, site, account) {
				results = append(results, map[string]any{"name": account.Name, "success": false, "message": "账号配置已变化"})
				continue
			}
			s.mu.RLock()
			rec := cloneMap(accountRecord(s.states[k]["accounts"].(map[string]any)[account.Name]))
			s.mu.RUnlock()
			if rec["auth"] == account.Auth && rec["user_id"] == accountIdentity(account) && (rec["status"] == statusSigned || rec["status"] == statusAlready) {
				results = append(results, map[string]any{"name": account.Name, "success": true, "already_signed": true, "message": "今日已签到"})
				continue
			}
			result, callErr := provider.Checkin(scope, site, account, "")
			if result == nil {
				result = map[string]any{}
			}
			result["name"] = account.Name
			if callErr != nil {
				result["success"] = false
				result["message"] = callErr.Error()
			}
			status := statusFailed
			if boolAny(result["success"]) {
				status = statusSigned
				if boolAny(result["already_signed"]) {
					status = statusAlready
				}
			} else if boolAny(result["turnstile_blocked"]) || result["status"] == statusManual {
				status = statusManual
			}
			if s.today() == date && s.matchesCurrentTarget(kind, site, account) {
				if s.setResult(k, kind, site, account, status, stringAny(result["message"]), result) && (status == statusSigned || status == statusAlready) {
					s.recordObservation(k, kind, site, account, result)
				}
			}
			results = append(results, cloneMap(result))
		}
		return nil
	}
	// AgentRouter's explicit login-is-checkin operation uses one bounded exit
	// scope for the batch. Other legacy paths do not gain extra retries.
	if kind == "login" && site.UseProxy && s.upstream != nil {
		err = s.upstream.WithRotation(runctx, run)
	} else {
		err = run(runctx)
	}
	success, already := 0, 0
	for _, result := range results {
		if boolAny(result["success"]) {
			success++
			if boolAny(result["already_signed"]) {
				already++
			}
		}
	}
	out = map[string]any{"success": err == nil, "results": results, "summary": map[string]any{"total": len(accounts), "success": success, "new_signed": success - already}}
	if kind == "login" {
		out["summary"] = map[string]any{"total": len(accounts), "new_signed": success - already, "already": already, "failed": len(results) - success, "aborted": err != nil}
	}
	if err != nil {
		out["error"] = err.Error()
	}
	return out, err
}
