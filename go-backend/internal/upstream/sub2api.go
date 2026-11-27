package upstream

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"strconv"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

// Sub2API panel sessions are not New API management PATs or inference keys.
type subSession struct {
	token   string
	expires time.Time
}

func subData(out map[string]any, status int) (any, error) {
	if status < 200 || status >= 300 {
		return nil, &HTTPError{Status: status}
	}
	code, ok := out["code"].(float64)
	if !ok || code != 0 {
		message := stringValue(out["message"])
		if message == "" {
			message = "Sub2API 响应缺少明确的成功结果"
		}
		return nil, fmt.Errorf("%s", message)
	}
	return out["data"], nil
}

func subBinding(site model.Site, a model.Account) string {
	data, _ := json.Marshal([]string{site.ID, site.Domain, fmt.Sprint(site.UseProxy), a.Name, a.Auth, a.Email, a.UserID, a.Password})
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func subPrincipal(user map[string]any, a model.Account) error {
	id, ok := user["id"].(float64)
	if !ok || id <= 0 || math.Trunc(id) != id || (a.UserID != "" && strconv.FormatFloat(id, 'f', -1, 64) != a.UserID) {
		return fmt.Errorf("Sub2API 会话与配置的用户 ID 不一致")
	}
	if a.Email != "" && !strings.EqualFold(stringValue(user["email"]), strings.TrimSpace(a.Email)) {
		return fmt.Errorf("Sub2API 会话与配置的邮箱不一致")
	}
	return nil
}

func (c *Client) subCredential(ctx context.Context, site model.Site, a model.Account) (model.Account, error) {
	if a.Auth == "session" {
		if a.UpstreamSessionToken == "" || a.UserID == "" {
			return a, fmt.Errorf("Sub2API 需要上游会话和用户 ID")
		}
		return a, nil
	}
	if a.Auth != "password" || a.Email == "" || a.Password == "" {
		return a, fmt.Errorf("Sub2API 需要邮箱/密码或上游会话认证")
	}
	// One login per credential binding; never log in again to replay a failed write.
	select {
	case c.subLoginGate <- struct{}{}:
	case <-ctx.Done():
		return a, ctx.Err()
	case <-c.life.Done():
		return a, context.Canceled
	}
	defer func() { <-c.subLoginGate }()
	key := subBinding(site, a)
	c.mu.Lock()
	session, found := c.subSessions[key]
	c.mu.Unlock()
	if found && time.Now().Before(session.expires) {
		a.UpstreamSessionToken = session.token
		return a, nil
	}
	out, status, _, err := c.requestRaw(ctx, site, nil, http.MethodPost, "/api/v1/auth/login", map[string]string{"email": a.Email, "password": a.Password})
	if err != nil {
		return a, err
	}
	payload, err := subData(out, status)
	if err != nil {
		return a, fmt.Errorf("Sub2API 登录失败，请在原站完成验证码/两步验证后配置会话：%w", err)
	}
	data, ok := payload.(map[string]any)
	if !ok {
		return a, fmt.Errorf("Sub2API 登录响应无效")
	}
	if boolValue(data["requires_2fa"]) {
		return a, fmt.Errorf("Sub2API 需要两步验证，请在原站登录后配置上游会话")
	}
	user, _ := data["user"].(map[string]any)
	if err := subPrincipal(user, a); err != nil {
		return a, err
	}
	token := stringValue(data["access_token"])
	if token == "" {
		return a, fmt.Errorf("Sub2API 登录未返回会话")
	}
	seconds := number(data["expires_in"])
	if seconds <= 0 || seconds > 3600 {
		seconds = 3600
	}
	ttl := time.Duration(seconds) * time.Second
	if ttl > 30*time.Second {
		ttl -= 30 * time.Second
	}
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return a, context.Canceled
	}
	c.subSessions[key] = subSession{token: token, expires: time.Now().Add(ttl)}
	c.mu.Unlock()
	a.UpstreamSessionToken = token
	return a, nil
}

func (c *Client) subRequest(ctx context.Context, site model.Site, a model.Account, method, path string, body any) (map[string]any, int, error) {
	ctx, done, err := c.beginOperation(ctx)
	if err != nil {
		return nil, 0, err
	}
	defer done()
	// Acquire the proxy scope before the login gate; all nested requests reuse it.
	if c.rotation != nil && site.UseProxy {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope == nil || scope.gate != c.rotation {
			var out map[string]any
			var status int
			err := c.WithRotation(ctx, func(scope context.Context) error {
				var callErr error
				out, status, callErr = c.subRequest(scope, site, a, method, path, body)
				return callErr
			})
			return out, status, err
		}
	}
	credential, err := c.subCredential(ctx, site, a)
	if err != nil {
		return nil, 0, err
	}
	// Verify an imported session before it can list or mutate another user's keys.
	if path != "/api/v1/auth/me" {
		profile, status, _, err := c.requestRaw(ctx, site, &credential, http.MethodGet, "/api/v1/auth/me", nil)
		if status == http.StatusUnauthorized && a.Auth == "password" {
			c.mu.Lock()
			delete(c.subSessions, subBinding(site, a))
			c.mu.Unlock()
		}
		if err != nil {
			return nil, status, err
		}
		payload, err := subData(profile, status)
		if err != nil {
			return nil, status, err
		}
		user, _ := payload.(map[string]any)
		if err := subPrincipal(user, a); err != nil {
			return nil, status, err
		}
	}
	out, status, _, err := c.requestRaw(ctx, site, &credential, method, path, body)
	if status == http.StatusUnauthorized && a.Auth == "password" {
		c.mu.Lock()
		delete(c.subSessions, subBinding(site, a))
		c.mu.Unlock()
	}
	return out, status, err
}

func (c *Client) subQuery(ctx context.Context, site model.Site, a model.Account) (map[string]any, error) {
	result := map[string]any{"name": a.Name, "success": false}
	fail := func(err error) (map[string]any, error) {
		result["error"] = err.Error()
		result["reason"] = "api_error"
		var h *HTTPError
		if errors.As(err, &h) {
			result["reason"] = classify(h.Status)
		}
		return result, nil
	}
	out, err := c.Request(ctx, site, a, http.MethodGet, "/api/v1/auth/me", nil)
	if err != nil {
		return fail(err)
	}
	profile, _ := out["data"].(map[string]any)
	if err := subPrincipal(profile, a); err != nil {
		return fail(err)
	}
	balance, valid := profile["balance"].(float64)
	if !valid {
		return fail(fmt.Errorf("Sub2API 响应缺少余额"))
	}
	out, err = c.Request(ctx, site, a, http.MethodGet, "/api/v1/usage/dashboard/stats", nil)
	if err != nil {
		return fail(fmt.Errorf("Sub2API 用量读取失败：%w", err))
	}
	stats, _ := out["data"].(map[string]any)
	used, valid := stats["total_actual_cost"].(float64)
	if !valid {
		return fail(fmt.Errorf("Sub2API 响应缺少累计实际消耗"))
	}
	result["success"], result["quota"], result["used"] = true, balance, used
	result["username"] = stringValue(profile["username"])
	result["usage_source"] = "sub2api_actual_cost"
	return result, nil
}
