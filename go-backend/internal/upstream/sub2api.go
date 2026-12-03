package upstream

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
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
	token        string
	refreshToken string
	expires      time.Time
}

type manualActionError struct{ message string }

func (e manualActionError) Error() string { return e.message }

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
		return nil, &BusinessError{Message: message}
	}
	return out["data"], nil
}

func subBinding(site model.Site, a model.Account) string {
	data, _ := json.Marshal([]string{site.ID, site.Domain, fmt.Sprint(site.UseProxy), a.Name, a.Auth, a.Email, a.UserID, a.Password, a.UpstreamRefreshToken})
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

func subChallengeRequired(out map[string]any) bool {
	if boolValue(out["requires_2fa"]) || boolValue(out["requires_captcha"]) || boolValue(out["captcha_required"]) {
		return true
	}
	data, _ := out["data"].(map[string]any)
	if boolValue(data["requires_2fa"]) || boolValue(data["requires_captcha"]) || boolValue(data["captcha_required"]) {
		return true
	}
	message := strings.ToLower(stringValue(out["message"]))
	return strings.Contains(message, "captcha") || strings.Contains(message, "验证码") || strings.Contains(message, "two-factor") || strings.Contains(message, "2fa") || strings.Contains(message, "两步验证")
}

func (c *Client) subCredential(ctx context.Context, site model.Site, a model.Account) (model.Account, error) {
	if a.Auth == "session" {
		if a.UpstreamSessionToken == "" || a.UserID == "" {
			return a, fmt.Errorf("Sub2API 需要上游会话和用户 ID")
		}
		if a.UpstreamRefreshToken != "" {
			key := subBinding(site, a)
			c.mu.Lock()
			cached, found := c.subSessions[key]
			c.mu.Unlock()
			if found && time.Now().Add(sub2apiRefreshBuffer).Before(cached.expires) && cached.refreshToken != "" {
				a.UpstreamSessionToken = cached.token
				a.UpstreamRefreshToken = cached.refreshToken
				a.UpstreamSessionExpiresAt = cached.expires.Unix()
				return a, nil
			}
			if subSessionNeedsRefresh(a) {
				return c.refreshSubSession(ctx, site, a)
			}
		}
		return a, nil
	}
	if a.Auth != "password" || a.Email == "" || a.Password == "" {
		return a, fmt.Errorf("Sub2API 需要邮箱/密码或上游会话认证")
	}
	// One login per credential binding; never log in again to replay a failed write.
	if err := c.acquireSubLoginGate(ctx); err != nil {
		return a, err
	}
	defer c.releaseSubLoginGate()
	key := subBinding(site, a)
	c.mu.Lock()
	session, found := c.subSessions[key]
	c.mu.Unlock()
	if found && time.Now().Before(session.expires) {
		a.UpstreamSessionToken = session.token
		if session.refreshToken != "" {
			a.UpstreamRefreshToken = session.refreshToken
			a.UpstreamSessionExpiresAt = session.expires.Unix()
		}
		return a, nil
	}
	out, status, _, err := c.requestRaw(ctx, site, nil, http.MethodPost, "/api/v1/auth/login", map[string]string{"email": a.Email, "password": a.Password})
	if err != nil {
		return a, err
	}
	payload, err := subData(out, status)
	if err != nil {
		if subChallengeRequired(out) {
			return a, manualActionError{message: "Sub2API 需要在原站完成验证码或两步验证后配置上游会话"}
		}
		return a, fmt.Errorf("Sub2API 登录失败，请检查账号密码或在原站完成验证")
	}
	data, ok := payload.(map[string]any)
	if !ok {
		return a, fmt.Errorf("Sub2API 登录响应无效")
	}
	if subChallengeRequired(out) {
		return a, manualActionError{message: "Sub2API 需要在原站完成验证码或两步验证后配置上游会话"}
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

const sub2apiRefreshBuffer = 2 * time.Minute

func jwtExpiry(token string) (time.Time, bool) {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return time.Time{}, false
	}
	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return time.Time{}, false
	}
	var claims map[string]any
	if err := json.Unmarshal(payload, &claims); err != nil {
		return time.Time{}, false
	}
	exp, ok := claims["exp"].(float64)
	if !ok || exp <= 0 || math.Trunc(exp) != exp || exp > float64(math.MaxInt64) {
		return time.Time{}, false
	}
	return time.Unix(int64(exp), 0), true
}

func subSessionExpiry(a model.Account) time.Time {
	var expires time.Time
	if a.UpstreamSessionExpiresAt > 0 {
		expires = time.Unix(a.UpstreamSessionExpiresAt, 0)
	}
	if jwtExpires, ok := jwtExpiry(a.UpstreamSessionToken); ok && (expires.IsZero() || jwtExpires.Before(expires)) {
		expires = jwtExpires
	}
	return expires
}

// Sub2APISessionExpiry returns the earliest explicit or JWT-encoded access
// session expiry. The JWT claims are scheduling hints and are still verified
// against the upstream identity endpoint before renewal is persisted.
func Sub2APISessionExpiry(account model.Account) (time.Time, bool) {
	expires := subSessionExpiry(account)
	return expires, !expires.IsZero()
}

func subSessionNeedsRefresh(a model.Account) bool {
	expires := subSessionExpiry(a)
	return !expires.IsZero() && time.Until(expires) <= sub2apiRefreshBuffer
}

func (c *Client) acquireSubLoginGate(ctx context.Context) error {
	select {
	case c.subLoginGate <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	case <-c.life.Done():
		return context.Canceled
	}
}

func (c *Client) releaseSubLoginGate() {
	<-c.subLoginGate
}

func (c *Client) refreshSubSession(ctx context.Context, site model.Site, account model.Account) (model.Account, error) {
	if err := c.acquireSubLoginGate(ctx); err != nil {
		return account, err
	}
	defer c.releaseSubLoginGate()
	return c.refreshSubSessionLocked(ctx, site, account)
}

func (c *Client) refreshSubSessionLocked(ctx context.Context, site model.Site, account model.Account) (model.Account, error) {
	if c.repo == nil || account.UpstreamRefreshToken == "" || account.UpstreamSessionToken == "" || account.UserID == "" {
		return account, fmt.Errorf("Sub2API 会话刷新需要已保存的会话凭据")
	}
	oldKey := subBinding(site, account)
	c.mu.Lock()
	cached, found := c.subSessions[oldKey]
	c.mu.Unlock()
	if found && time.Now().Before(cached.expires) && cached.refreshToken != "" && (cached.token != account.UpstreamSessionToken || cached.refreshToken != account.UpstreamRefreshToken) {
		account.UpstreamSessionToken = cached.token
		account.UpstreamRefreshToken = cached.refreshToken
		account.UpstreamSessionExpiresAt = cached.expires.Unix()
		return account, nil
	}

	out, status, _, err := c.requestRaw(ctx, site, &account, http.MethodPost, "/api/v1/auth/refresh", map[string]string{"refresh_token": account.UpstreamRefreshToken})
	if err != nil {
		return account, fmt.Errorf("Sub2API 会话续期结果无法确认，请在原站重新登录后更新会话")
	}
	code, codeOK := out["code"].(float64)
	if status < 200 || status >= 300 || !codeOK || code != 0 {
		if subChallengeRequired(out) {
			return account, manualActionError{message: "Sub2API 续期需要在原站完成验证码或两步验证"}
		}
		return account, fmt.Errorf("Sub2API 会话续期被拒绝，请在原站重新登录后更新会话")
	}
	data, ok := out["data"].(map[string]any)
	if !ok {
		return account, fmt.Errorf("Sub2API 会话续期结果无效，请在原站重新登录后更新会话")
	}
	accessToken := stringValue(data["access_token"])
	refreshToken := stringValue(data["refresh_token"])
	seconds := number(data["expires_in"])
	if accessToken == "" || refreshToken == "" || seconds <= 0 || math.Trunc(seconds) != seconds || seconds > float64(math.MaxInt64/int64(time.Second)) {
		return account, fmt.Errorf("Sub2API 会话续期结果不完整，请在原站重新登录后更新会话")
	}

	next := account
	next.UpstreamSessionToken = accessToken
	next.UpstreamRefreshToken = refreshToken
	next.UpstreamSessionExpiresAt = time.Now().Add(time.Duration(seconds) * time.Second).Unix()
	profileOut, profileStatus, _, err := c.requestRaw(ctx, site, &next, http.MethodGet, "/api/v1/auth/me", nil)
	if err != nil || profileStatus < 200 || profileStatus >= 300 || number(profileOut["code"]) != 0 {
		return account, fmt.Errorf("Sub2API 新会话身份核验失败，请在原站重新登录后更新会话")
	}
	profile, _ := profileOut["data"].(map[string]any)
	if err := subPrincipal(profile, next); err != nil {
		return account, fmt.Errorf("Sub2API 新会话与账号身份不匹配，请在原站重新登录后更新会话")
	}
	if err := c.repo.UpdateAccounts(site, func(accounts []model.Account) error {
		for i := range accounts {
			current := &accounts[i]
			if current.Name != account.Name || current.Auth != "session" || current.UserID != account.UserID || current.Email != account.Email {
				continue
			}
			if current.UpstreamSessionToken != account.UpstreamSessionToken || current.UpstreamRefreshToken != account.UpstreamRefreshToken {
				return fmt.Errorf("Sub2API 会话配置在续期期间已更新，请重新核验")
			}
			current.UpstreamSessionToken = next.UpstreamSessionToken
			current.UpstreamRefreshToken = next.UpstreamRefreshToken
			current.UpstreamSessionExpiresAt = next.UpstreamSessionExpiresAt
			return nil
		}
		return fmt.Errorf("Sub2API 账号在续期期间已移除，请重新核验")
	}); err != nil {
		return account, fmt.Errorf("Sub2API 会话已轮换但未能安全保存，请在原站重新登录后更新会话")
	}

	if c.life.Err() != nil {
		return account, context.Canceled
	}
	if c.mu.TryLock() {
		if !c.closed {
			session := subSession{token: next.UpstreamSessionToken, refreshToken: next.UpstreamRefreshToken, expires: time.Unix(next.UpstreamSessionExpiresAt, 0)}
			c.subSessions[oldKey] = session
			c.subSessions[subBinding(site, next)] = session
		}
		c.mu.Unlock()
	}
	return next, nil
}

func (c *Client) subRequest(ctx context.Context, site model.Site, a model.Account, method, path string, body any) (map[string]any, int, error) {
	return c.subRequestWithIdempotencyKey(ctx, site, a, method, path, body, "")
}

func (c *Client) subRequestWithIdempotencyKey(ctx context.Context, site model.Site, a model.Account, method, path string, body any, idempotencyKey string) (map[string]any, int, error) {
	return c.subRequestAuthorized(ctx, site, a, method, path, body, idempotencyKey, nil)
}

func (c *Client) subRequestAuthorized(ctx context.Context, site model.Site, a model.Account, method, path string, body any, idempotencyKey string, authorize func(model.Account) error) (map[string]any, int, error) {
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
				out, status, callErr = c.subRequestAuthorized(scope, site, a, method, path, body, idempotencyKey, authorize)
				return callErr
			})
			return out, status, err
		}
	}
	credential, err := c.subCredential(ctx, site, a)
	if err != nil {
		return nil, 0, &NotSentError{Err: err}
	}
	// Verify an imported session before it can list or mutate another user's keys.
	credentialWasRefreshed := a.Auth == "session" && a.UpstreamRefreshToken != "" && credential.UpstreamSessionToken != a.UpstreamSessionToken
	if path != "/api/v1/auth/me" && !credentialWasRefreshed {
		credential, err = c.validateSubCredential(ctx, site, a, credential)
		if err != nil {
			var status int
			var h *HTTPError
			if errors.As(err, &h) {
				status = h.Status
			}
			return nil, status, &NotSentError{Err: err}
		}
	}
	if authorize != nil {
		if err := authorize(credential); err != nil {
			return nil, 0, &NotSentError{Err: err}
		}
	}
	out, status, _, err := c.requestRawWithIdempotencyKey(ctx, site, &credential, method, path, body, idempotencyKey)
	if status == http.StatusUnauthorized && a.Auth == "password" {
		c.mu.Lock()
		delete(c.subSessions, subBinding(site, a))
		c.mu.Unlock()
	}
	if status == http.StatusUnauthorized && credential.Auth == "session" && credential.UpstreamRefreshToken != "" && strings.EqualFold(method, http.MethodGet) {
		credential, err = c.refreshSubSession(ctx, site, credential)
		if err != nil {
			return nil, status, err
		}
		out, status, _, err = c.requestRaw(ctx, site, &credential, method, path, body)
	}
	return out, status, err
}

// VerifiedKeyRotation proves that this client validated and saved the new
// credential pair while processing the expected previous account binding.
func (c *Client) VerifiedKeyRotation(site model.Site, previous, current model.Account) bool {
	if site.SystemID() != "sub2api" || previous.Auth != "session" || previous.UpstreamRefreshToken == "" {
		return false
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	rotated, ok := c.subSessions[subBinding(site, previous)]
	return ok && rotated.token == current.UpstreamSessionToken && rotated.refreshToken == current.UpstreamRefreshToken && time.Now().Before(rotated.expires)
}

func (c *Client) validateSubCredential(ctx context.Context, site model.Site, expected, credential model.Account) (model.Account, error) {
	profile, status, _, err := c.requestRaw(ctx, site, &credential, http.MethodGet, "/api/v1/auth/me", nil)
	if err != nil {
		return credential, err
	}
	if status == http.StatusUnauthorized && credential.Auth == "password" {
		c.mu.Lock()
		delete(c.subSessions, subBinding(site, expected))
		c.mu.Unlock()
	}
	if status == http.StatusUnauthorized && credential.Auth == "session" && credential.UpstreamRefreshToken != "" {
		credential, err = c.refreshSubSession(ctx, site, credential)
		if err != nil {
			return credential, err
		}
		profile, status, _, err = c.requestRaw(ctx, site, &credential, http.MethodGet, "/api/v1/auth/me", nil)
	}
	if err != nil {
		return credential, err
	}
	payload, err := subData(profile, status)
	if err != nil {
		return credential, err
	}
	user, _ := payload.(map[string]any)
	if err := subPrincipal(user, expected); err != nil {
		return credential, err
	}
	return credential, nil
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
