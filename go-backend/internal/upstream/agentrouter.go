package upstream

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

type sessionEntry struct {
	account model.Account
	login   map[string]any
	expires time.Time
}

type scheduledCheckinKey struct{}

// WithoutCheckinExitChange keeps the configured route through a scheduled check-in.
func WithoutCheckinExitChange(ctx context.Context) context.Context {
	return context.WithValue(ctx, scheduledCheckinKey{}, true)
}

// QueryLogin keeps live=true explicit: login itself can check in upstream, but
// the query response only reports the independently observed /api/user/self.
func (c *Client) QueryLogin(ctx context.Context, s model.Site, a model.Account, force bool) (map[string]any, error) {
	a.Auth = "login"
	if !force {
		return c.Query(ctx, s, a)
	}
	if c.rotation != nil && s.UseProxy {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope == nil || scope.gate != c.rotation {
			var result map[string]any
			err := c.WithRotation(ctx, func(scoped context.Context) error {
				var err error
				result, err = c.QueryLogin(scoped, s, a, true)
				return err
			})
			return result, err
		}
	}
	entry, err := c.agentSession(ctx, s, a, true)
	if err != nil {
		return map[string]any{"name": a.Name, "success": false, "error": err.Error()}, nil
	}
	s, _ = loginEndpoint(s, a)
	return c.Query(ctx, s, entry.account)
}

func isAgentLogin(s model.Site, a model.Account) bool {
	return strings.EqualFold(a.Auth, "login") || (s.CheckinProviderID() == "agentrouter" && !strings.EqualFold(a.Auth, "cookie") && !strings.EqualFold(a.Auth, "token"))
}

func loginEndpoint(s model.Site, a model.Account) (model.Site, string) {
	if a.Domain != "" {
		s.Domain = a.Domain
	}
	path := a.LoginPath
	if path == "" {
		path = "/api/user/login?turnstile="
	}
	return s, path
}

func loginBinding(s model.Site, a model.Account) string {
	s, path := loginEndpoint(s, a)
	b, _ := json.Marshal([]string{s.Domain, path, a.Username, a.Password, fmt.Sprint(s.UseProxy)})
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

func (c *Client) agentSession(ctx context.Context, s model.Site, a model.Account, force bool) (sessionEntry, error) {
	// Acquire the shared proxy-group scope before the per-client login gate.
	// Consistent lock order prevents a login waiting on another task's exit
	// from blocking that task's own next login.
	if c.rotation != nil && s.UseProxy {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope == nil || scope.gate != c.rotation {
			var result sessionEntry
			err := c.WithRotation(ctx, func(scoped context.Context) error {
				var err error
				result, err = c.agentSession(scoped, s, a, force)
				return err
			})
			return result, err
		}
	}
	if a.Username == "" || a.Password == "" {
		return sessionEntry{}, fmt.Errorf("AgentRouter login requires username and password")
	}
	select {
	case c.loginGate <- struct{}{}:
	case <-ctx.Done():
		return sessionEntry{}, ctx.Err()
	case <-c.life.Done():
		return sessionEntry{}, context.Canceled
	}
	defer func() { <-c.loginGate }()
	key := loginBinding(s, a)
	c.mu.Lock()
	entry, ok := c.sessions[key]
	c.mu.Unlock()
	if !force && ok && time.Now().Before(entry.expires) {
		return entry, nil
	}
	if delay := time.Until(c.lastLogin.Add(c.loginGap)); delay > 0 {
		timer := time.NewTimer(delay)
		defer timer.Stop()
		select {
		case <-timer.C:
		case <-ctx.Done():
			return sessionEntry{}, ctx.Err()
		case <-c.life.Done():
			return sessionEntry{}, context.Canceled
		}
	}
	s, path := loginEndpoint(s, a)
	body := map[string]string{"username": a.Username, "password": a.Password}
	protection := rawRequestOptions{checkin: true}
	scheduled := ctx.Value(scheduledCheckinKey{}) != nil
	out, status, cookies, err := c.requestRawWithOptions(ctx, s, nil, http.MethodPost, path, body, protection)
	c.lastLogin = time.Now()
	if status == 429 && err == nil && !scheduled {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope != nil && scope.gate == c.rotation {
			if rotateErr := c.NextExit(ctx); rotateErr != nil {
				return sessionEntry{}, rotateErr
			}
			out, status, cookies, err = c.requestRawWithOptions(ctx, s, nil, http.MethodPost, path, body, protection)
			c.lastLogin = time.Now()
		}
	}
	if err != nil {
		if errors.Is(err, errCheckinVerification) {
			return sessionEntry{}, manualActionError{message: errCheckinVerification.Error()}
		}
		if scheduled {
			return sessionEntry{}, manualActionError{message: "登录签到结果不确定，请到原站核对今天是否已签到"}
		}
		return sessionEntry{}, err
	}
	if status == 429 {
		return sessionEntry{}, fmt.Errorf("登录被站点限流（429），请等几分钟再试")
	}
	if status != 200 {
		if scheduled && (status >= 500 || status == http.StatusRequestTimeout || (status > 200 && status < 400)) {
			return sessionEntry{}, manualActionError{message: "站点没确认登录签到结果，请到原站核对"}
		}
		if agentLoginNeedsManualAction(out) {
			return sessionEntry{}, manualActionError{message: "AgentRouter 需要在原站完成验证码或两步验证后重试"}
		}
		if scheduled && (status == http.StatusUnauthorized || status == http.StatusForbidden) {
			return sessionEntry{}, manualActionError{message: fmt.Sprintf("站点拒绝登录（HTTP %d），请核对账密并在原站完成验证", status)}
		}
		return sessionEntry{}, fmt.Errorf("登录失败: HTTP %d", status)
	}
	if !boolValue(out["success"]) {
		if agentLoginNeedsManualAction(out) {
			return sessionEntry{}, manualActionError{message: "AgentRouter 需要在原站完成验证码或两步验证后重试"}
		}
		if scheduled {
			return sessionEntry{}, manualActionError{message: "AgentRouter 登录失败，请检查账号密码或到原站核对签到"}
		}
		return sessionEntry{}, fmt.Errorf("AgentRouter 登录失败，请检查账号密码")
	}
	data, ok := out["data"].(map[string]any)
	if !ok {
		if scheduled {
			return sessionEntry{}, manualActionError{message: "站点登录响应缺少用户信息，请到原站核对签到"}
		}
		return sessionEntry{}, fmt.Errorf("登录成功但缺少用户信息")
	}
	id := ""
	switch v := data["id"].(type) {
	case string:
		id = v
	case float64:
		if v > 0 && v == float64(int64(v)) {
			id = fmt.Sprint(int64(v))
		}
	}
	jar := map[string]string{}
	for _, cookie := range cookies {
		if cookie.Value != "" && cookie.MaxAge >= 0 {
			jar[cookie.Name] = cookie.Value
		}
	}
	if id == "" || jar["session"] == "" {
		if scheduled {
			return sessionEntry{}, manualActionError{message: "登录响应缺少会话或身份，请到原站核对签到"}
		}
		return sessionEntry{}, fmt.Errorf("登录成功但未取得 user id 和 session cookie")
	}
	expectedID := a.UserID
	if expectedID == "" {
		expectedID = a.APIUser
	}
	if expectedID != "" && expectedID != id {
		if scheduled {
			return sessionEntry{}, manualActionError{message: "登录身份和账号配置不一致，请检查填写的账号"}
		}
		return sessionEntry{}, fmt.Errorf("AgentRouter 登录身份与账号配置不一致")
	}
	authenticated := model.Account{Name: a.Name, Auth: "cookie", APIUser: id, Cookies: jar}
	entry = sessionEntry{account: authenticated, login: clone(data), expires: time.Now().Add(6 * time.Hour)}
	if ctx.Err() != nil {
		return sessionEntry{}, ctx.Err()
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return sessionEntry{}, context.Canceled
	}
	c.sessions[key] = entry
	return entry, nil
}

func agentLoginNeedsManualAction(response map[string]any) bool {
	if subChallengeRequired(response) || boolValue(response["requires_browser"]) || boolValue(response["requires_verification"]) || boolValue(response["turnstile_required"]) {
		return true
	}
	data, _ := response["data"].(map[string]any)
	return boolValue(data["requires_browser"]) || boolValue(data["requires_verification"]) || boolValue(data["turnstile_required"])
}

func (c *Client) agentRequest(ctx context.Context, s model.Site, a model.Account, method, path string, body any) (map[string]any, int, error) {
	if c.rotation != nil && s.UseProxy {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope == nil || scope.gate != c.rotation {
			var out map[string]any
			var status int
			err := c.WithRotation(ctx, func(scoped context.Context) error {
				var err error
				out, status, err = c.agentRequest(scoped, s, a, method, path, body)
				return err
			})
			return out, status, err
		}
	}
	entry, err := c.agentSession(ctx, s, a, false)
	if err != nil {
		return nil, 0, err
	}
	s, _ = loginEndpoint(s, a)
	out, status, _, err := c.requestRaw(ctx, s, &entry.account, method, path, body)
	if status == http.StatusUnauthorized {
		c.mu.Lock()
		delete(c.sessions, loginBinding(s, a))
		c.mu.Unlock()
		// Only an explicitly rejected read is safe to repeat. Never replay a write.
		if strings.EqualFold(method, http.MethodGet) && ctx.Err() == nil {
			entry, e := c.agentSession(ctx, s, a, false)
			if e != nil {
				return nil, 0, e
			}
			out, status, _, err = c.requestRaw(ctx, s, &entry.account, method, path, body)
		}
	}
	return out, status, err
}

func (c *Client) agentCheckin(ctx context.Context, s model.Site, a model.Account) (map[string]any, error) {
	if c.rotation != nil && s.UseProxy {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope == nil || scope.gate != c.rotation {
			var out map[string]any
			err := c.WithRotation(ctx, func(scoped context.Context) error { var err error; out, err = c.agentCheckin(scoped, s, a); return err })
			return out, err
		}
	}
	r := map[string]any{"name": a.Name, "success": false}
	entry, err := c.agentSession(ctx, s, a, true)
	if err != nil {
		var manual manualActionError
		if errors.As(err, &manual) {
			r["status"] = "manual"
		}
		r["message"] = err.Error()
		return r, nil
	}
	checked, ok := entry.login["checked_in"].(bool)
	if !ok {
		r["status"], r["message"] = "manual", "登录响应没有明确的签到结果，请到原站核对"
		return r, nil
	}
	r["success"], r["already_signed"], r["quota"], r["used"] = true, checked, nil, nil
	r["message"] = "签到成功"
	if checked {
		r["message"] = "今日已签到"
	}
	s, _ = loginEndpoint(s, a)
	balance, _ := c.Query(ctx, s, entry.account)
	if boolValue(balance["success"]) {
		r["quota"], r["used"] = balance["quota"], balance["used"]
	} else {
		r["balance_error"] = balance["error"]
	}
	return r, nil
}
