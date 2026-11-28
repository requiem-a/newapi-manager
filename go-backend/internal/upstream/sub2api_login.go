package upstream

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"math"
	"net/http"
	"strconv"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

const sub2apiLoginChallengeTTL = 5 * time.Minute
const sub2apiLoginMaxAttempts = 5

type Sub2APILoginChallenge struct {
	ID          string `json:"id"`
	Kind        string `json:"kind"`
	MaskedEmail string `json:"masked_email,omitempty"`
	ExpiresAt   int64  `json:"expires_at"`
}

type Sub2APILoginResult struct {
	Authentication  AuthStatus             `json:"authentication"`
	Challenge       *Sub2APILoginChallenge `json:"challenge,omitempty"`
	BrowserRequired bool                   `json:"browser_required,omitempty"`
	ChallengeKind   string                 `json:"challenge_kind,omitempty"`
	FailureKind     string                 `json:"failure_kind,omitempty"`
}

type sub2APILoginChallengeBinding struct {
	site        model.Site
	account     model.Account
	tempToken   string
	maskedEmail string
	expiresAt   time.Time
	inFlight    bool
	attempts    int
}

type sub2APILoginBindingKey struct{}

func WithSub2APILoginBinding(ctx context.Context, site model.Site, account model.Account) context.Context {
	return context.WithValue(ctx, sub2APILoginBindingKey{}, sub2APILoginChallengeBinding{site: site, account: account})
}

// BeginSub2APILogin performs the account-owned Sub2API password login. When
// the site requires TOTP, its short-lived upstream temp token remains in the
// process and only an opaque challenge ID is returned to the browser UI.
func (c *Client) BeginSub2APILogin(ctx context.Context, site model.Site, account model.Account) (Sub2APILoginResult, error) {
	if site.SystemID() != "sub2api" || strings.TrimSpace(account.Email) == "" || account.Password == "" {
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: false, Message: "Sub2API 登录账号缺少邮箱或密码",
		}}, nil
	}
	if c.repo == nil {
		return Sub2APILoginResult{}, errors.New("账号仓库不可用")
	}
	if account.Disabled {
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "已停用账号不能发起登录",
		}}, nil
	}
	if err := c.acquireSubLoginGate(ctx); err != nil {
		return Sub2APILoginResult{}, err
	}
	defer c.releaseSubLoginGate()

	out, statusCode, _, err := c.requestRaw(ctx, site, nil, http.MethodPost, "/api/v1/auth/login", map[string]string{
		"email": account.Email, "password": account.Password,
	})
	if err != nil {
		browserRequired := strings.Contains(err.Error(), "response is not JSON")
		status := AuthStateInvalid
		message := "Sub2API 登录请求未完成，请检查站点连接"
		failureKind := "transport_error"
		if browserRequired {
			status = AuthStateManual
			message = "站点返回了浏览器验证页面，请在隔离的站点浏览器窗口完成登录。"
			failureKind = "browser_challenge"
		}
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: status,
			InteractiveLoginSupported: true, BrowserRequired: browserRequired, Message: message,
		}, BrowserRequired: browserRequired, ChallengeKind: "browser_verification", FailureKind: failureKind}, nil
	}
	data, _ := out["data"].(map[string]any)
	if sub2APIRequiresTwoFactor(out, data) {
		tempToken := stringValue(data["temp_token"])
		if tempToken == "" {
			tempToken = stringValue(out["temp_token"])
		}
		if tempToken == "" {
			return Sub2APILoginResult{Authentication: AuthStatus{
				Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
				InteractiveLoginSupported: true, Message: "站点要求两步验证，但没有返回可用的一次性登录挑战",
			}}, nil
		}
		challengeID, err := randomSub2APILoginChallengeID()
		if err != nil {
			return Sub2APILoginResult{}, err
		}
		maskedEmail := stringValue(data["user_email_masked"])
		if maskedEmail == "" {
			maskedEmail = stringValue(out["user_email_masked"])
		}
		expiresAt := time.Now().Add(sub2apiLoginChallengeTTL)
		binding := sub2APILoginChallengeBinding{
			site: site, account: account, tempToken: tempToken,
			maskedEmail: maskedEmail, expiresAt: expiresAt,
		}
		c.mu.Lock()
		if c.closed {
			c.mu.Unlock()
			return Sub2APILoginResult{}, context.Canceled
		}
		for id, previous := range c.subLoginChallenges {
			if !time.Now().Before(previous.expiresAt) {
				delete(c.subLoginChallenges, id)
			}
		}
		c.subLoginChallenges[challengeID] = binding
		c.mu.Unlock()
		return Sub2APILoginResult{
			Authentication: AuthStatus{
				Type: AuthTypeSub2APIPassword, Status: AuthStateManual,
				InteractiveLoginSupported: true, Message: "输入站点验证器当前显示的 6 位验证码",
			},
			Challenge: &Sub2APILoginChallenge{ID: challengeID, Kind: "totp", MaskedEmail: maskedEmail, ExpiresAt: expiresAt.Unix()},
		}, nil
	}
	if subCaptchaRequired(out, data) {
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateManual,
			InteractiveLoginSupported: true, Message: "需要在站点浏览器窗口完成验证码和登录。",
		}, BrowserRequired: true, ChallengeKind: sub2APILoginChallengeKind(out, data), FailureKind: "browser_challenge"}, nil
	}
	if out["blocked"] == "http" {
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateManual,
			InteractiveLoginSupported: true, BrowserRequired: true, Message: "站点安全策略要求浏览器验证。",
		}, BrowserRequired: true, ChallengeKind: "browser_verification", FailureKind: "browser_challenge"}, nil
	}
	payload, err := subData(out, statusCode)
	if err != nil {
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "Sub2API 登录失败，请检查账号邮箱和密码",
		}, FailureKind: sub2APILoginFailureKind(out, data, statusCode)}, nil
	}
	loginData, _ := payload.(map[string]any)
	loginCtx := WithSub2APILoginBinding(ctx, site, account)
	status, err := c.persistSub2APILogin(loginCtx, site, account, loginData)
	if err != nil {
		return Sub2APILoginResult{Authentication: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: safeAuthError(err),
		}}, nil
	}
	return Sub2APILoginResult{Authentication: status}, nil
}

func sub2APILoginFailureKind(out, data map[string]any, statusCode int) string {
	if statusCode == http.StatusTooManyRequests || out["blocked"] == "ratelimit" {
		return "rate_limited"
	}
	if subCaptchaRequired(out, data) {
		return "browser_challenge"
	}
	if sub2APIRequiresTwoFactor(out, data) {
		return "two_factor_challenge"
	}
	message := strings.ToLower(strings.Join([]string{
		stringValue(out["message"]), stringValue(out["detail"]),
		stringValue(data["message"]), stringValue(data["detail"]),
	}, " "))
	for _, marker := range []string{"invalid credentials", "invalid password", "incorrect password", "wrong password", "email or password", "账号或密码", "密码错误", "邮箱或密码", "认证失败"} {
		if strings.Contains(message, marker) {
			return "credentials_rejected"
		}
	}
	code := scalarErrorCode(out["code"])
	if strings.Contains(code, "invalid_credentials") || strings.Contains(code, "invalid_password") || strings.Contains(code, "wrong_password") {
		return "credentials_rejected"
	}
	if statusCode == http.StatusUnauthorized || statusCode == http.StatusForbidden {
		return "authentication_rejected"
	}
	if statusCode >= 500 {
		return "upstream_unavailable"
	}
	if code := scalarErrorCode(out["code"]); code != "" {
		return "upstream_error_" + code
	}
	return "login_rejected"
}

func scalarErrorCode(value any) string {
	var code string
	switch current := value.(type) {
	case string:
		code = strings.ToLower(strings.TrimSpace(current))
	case float64:
		if math.Trunc(current) == current && current >= 0 && current <= 999999 {
			code = strconv.FormatInt(int64(current), 10)
		}
	case int:
		if current >= 0 && current <= 999999 {
			code = strconv.Itoa(current)
		}
	}
	if len(code) > 24 {
		return ""
	}
	for _, char := range code {
		if !(char >= 'a' && char <= 'z') && !(char >= '0' && char <= '9') && char != '_' && char != '-' {
			return ""
		}
	}
	return code
}

// CompleteSub2APILogin consumes one TOTP challenge and stores the verified
// Sub2API access/refresh pair without returning either token to the UI.
func (c *Client) CompleteSub2APILogin(ctx context.Context, challengeID, totpCode string) (AuthStatus, error) {
	if len(totpCode) != 6 || !asciiDigits(totpCode) {
		return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, Message: "验证码必须是 6 位数字"}, nil
	}
	if err := c.acquireSubLoginGate(ctx); err != nil {
		return AuthStatus{}, err
	}
	defer c.releaseSubLoginGate()
	c.mu.Lock()
	challenge, ok := c.subLoginChallenges[challengeID]
	if !ok || !time.Now().Before(challenge.expiresAt) {
		delete(c.subLoginChallenges, challengeID)
		c.mu.Unlock()
		return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, Message: "登录验证已过期，请重新发起登录"}, nil
	}
	if challenge.inFlight {
		c.mu.Unlock()
		return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, Message: "登录验证正在处理中"}, nil
	}
	challenge.inFlight = true
	c.subLoginChallenges[challengeID] = challenge
	c.mu.Unlock()

	out, statusCode, _, err := c.requestRaw(ctx, challenge.site, nil, http.MethodPost, "/api/v1/auth/login/2fa", map[string]string{
		"temp_token": challenge.tempToken, "totp_code": totpCode,
	})
	if err != nil {
		c.deleteSub2APILoginChallenge(challengeID)
		return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, InteractiveLoginSupported: true, Message: "两步验证请求未能确认，请重新发起登录"}, nil
	}
	data, _ := out["data"].(map[string]any)
	if subCaptchaRequired(out, data) {
		c.deleteSub2APILoginChallenge(challengeID)
		return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateManual, InteractiveLoginSupported: true, BrowserRequired: true, Message: "站点还要求浏览器验证码，请在站点浏览器窗口继续登录"}, nil
	}
	payload, err := subData(out, statusCode)
	if err != nil {
		if !time.Now().Before(challenge.expiresAt) {
			c.deleteSub2APILoginChallenge(challengeID)
			return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, InteractiveLoginSupported: true, Message: "登录验证已过期，请重新发起登录"}, nil
		}
		if c.recordSub2APILoginFailure(challengeID) {
			return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, InteractiveLoginSupported: true, Message: "两步验证码无效，请检查后重试"}, nil
		}
		return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, InteractiveLoginSupported: true, Message: "两步验证码尝试次数过多，验证已结束，请重新发起登录"}, nil
	}
	loginData, _ := payload.(map[string]any)
	c.deleteSub2APILoginChallenge(challengeID)
	loginCtx := WithSub2APILoginBinding(ctx, challenge.site, challenge.account)
	return c.persistSub2APILogin(loginCtx, challenge.site, challenge.account, loginData)
}

func (c *Client) persistSub2APILogin(ctx context.Context, site model.Site, original model.Account, loginData map[string]any) (AuthStatus, error) {
	accessToken := strings.TrimSpace(stringValue(loginData["access_token"]))
	if accessToken == "" {
		return AuthStatus{}, errors.New("Sub2API 登录没有返回访问会话")
	}
	next := original
	next.Auth = "session"
	next.UpstreamSessionToken = accessToken
	profile, profileStatus, _, err := c.requestRaw(ctx, site, &next, http.MethodGet, "/api/v1/auth/me", nil)
	if err != nil {
		return AuthStatus{}, errors.New("Sub2API 新登录会话核验失败")
	}
	profileData, err := subData(profile, profileStatus)
	if err != nil {
		return AuthStatus{}, errors.New("Sub2API 新登录会话核验失败")
	}
	profileUser, _ := profileData.(map[string]any)
	return c.persistSub2APILoginWithProfile(ctx, site, original, loginData, profileUser)
}

func (c *Client) persistSub2APILoginWithProfile(ctx context.Context, site model.Site, original model.Account, loginData, profileUser map[string]any) (AuthStatus, error) {
	accessToken := strings.TrimSpace(stringValue(loginData["access_token"]))
	refreshToken := strings.TrimSpace(stringValue(loginData["refresh_token"]))
	expiresIn := number(loginData["expires_in"])
	if accessToken == "" {
		return AuthStatus{}, errors.New("Sub2API 登录没有返回访问会话")
	}
	user, _ := loginData["user"].(map[string]any)
	if err := subPrincipal(user, original); err != nil {
		return AuthStatus{}, err
	}
	userID := upstreamIdentity(user["id"])
	if userID == "" {
		return AuthStatus{}, errors.New("Sub2API 登录没有返回用户 ID")
	}
	if expiresIn <= 0 || math.Trunc(expiresIn) != expiresIn || expiresIn > float64(math.MaxInt64/int64(time.Second)) {
		if expiry, ok := jwtExpiry(accessToken); ok {
			expiresIn = time.Until(expiry).Seconds()
		}
	}
	if expiresIn <= 0 {
		return AuthStatus{}, errors.New("Sub2API 登录没有返回有效会话过期时间")
	}
	next := original
	next.Auth = "session"
	next.UserID = userID
	next.UpstreamSessionToken = accessToken
	next.UpstreamRefreshToken = refreshToken
	next.UpstreamSessionExpiresAt = time.Now().Add(time.Duration(expiresIn) * time.Second).Unix()
	if original.Email == "" {
		next.Email = strings.TrimSpace(stringValue(user["email"]))
	}
	if err := subPrincipal(profileUser, next); err != nil {
		return AuthStatus{}, errors.New("Sub2API 新登录会话身份与账号不匹配")
	}
	binding, ok := ctx.Value(sub2APILoginBindingKey{}).(sub2APILoginChallengeBinding)
	if !ok || binding.site.ID != site.ID || binding.site.Domain != site.Domain || binding.account.Name != original.Name || binding.account.Email != original.Email || binding.account.Password != original.Password {
		return AuthStatus{}, errors.New("Sub2API 登录没有绑定本地账号身份")
	}
	if err := c.persistSub2APISessionAccount(site, original, next); err != nil {
		return AuthStatus{}, err
	}
	if refreshToken != "" {
		key := subBinding(site, next)
		expires := time.Unix(next.UpstreamSessionExpiresAt, 0)
		c.mu.Lock()
		if !c.closed {
			c.subSessions[key] = subSession{token: accessToken, refreshToken: refreshToken, expires: expires}
		}
		c.mu.Unlock()
	}
	status := AuthStatus{
		Type: AuthTypeSub2APIRefresh, Status: AuthStateValid, Valid: true,
		Identity: next.UserID, ExpiresAt: &next.UpstreamSessionExpiresAt,
		RefreshSupported: refreshToken != "", InteractiveLoginSupported: original.Email != "" && original.Password != "",
		Message: "Sub2API 登录成功并已保存会话",
	}
	if refreshToken == "" {
		status.Type = AuthTypeSub2APISession
		status.Message = "登录成功，但站点未返回 refresh token，无法自动续期"
	}
	return status, nil
}

func (c *Client) persistSub2APISessionAccount(site model.Site, original, next model.Account) error {
	return c.repo.UpdateAccounts(site, func(accounts []model.Account) error {
		for index := range accounts {
			current := &accounts[index]
			if current.Name != original.Name || current.Email != original.Email || current.Password != original.Password {
				continue
			}
			if current.Auth != original.Auth || current.UserID != original.UserID || current.UpstreamSessionToken != original.UpstreamSessionToken || current.UpstreamRefreshToken != original.UpstreamRefreshToken {
				return errors.New("Sub2API 账号配置在登录期间已更新，请重新核验")
			}
			if current.Disabled {
				return errors.New("已停用账号不能保存登录会话")
			}
			current.Auth = "session"
			current.UserID = next.UserID
			current.Email = next.Email
			current.UpstreamSessionToken = next.UpstreamSessionToken
			current.UpstreamRefreshToken = next.UpstreamRefreshToken
			current.UpstreamSessionExpiresAt = next.UpstreamSessionExpiresAt
			return nil
		}
		return errors.New("Sub2API 账号在登录期间已移除或变化")
	})
}

func sub2APIRequiresTwoFactor(out, data map[string]any) bool {
	if boolValue(out["requires_2fa"]) || boolValue(data["requires_2fa"]) || boolValue(out["totp_required"]) || boolValue(data["totp_required"]) {
		return true
	}
	if stringValue(data["temp_token"]) != "" || stringValue(out["temp_token"]) != "" {
		if stringValue(data["user_email_masked"]) != "" || stringValue(out["user_email_masked"]) != "" {
			return true
		}
	}
	message := strings.ToLower(strings.Join([]string{
		stringValue(out["message"]), stringValue(out["detail"]),
		stringValue(data["message"]), stringValue(data["detail"]),
	}, " "))
	for _, marker := range []string{"two-factor", "two factor", "2fa", "totp", "authenticator code", "两步验证", "双重验证", "身份验证器"} {
		if strings.Contains(message, marker) {
			return true
		}
	}
	return false
}

func subCaptchaRequired(out, data map[string]any) bool {
	if boolValue(out["requires_captcha"]) || boolValue(out["captcha_required"]) || boolValue(data["requires_captcha"]) || boolValue(data["captcha_required"]) {
		return true
	}
	message := strings.ToLower(strings.Join([]string{
		stringValue(out["message"]), stringValue(out["detail"]),
		stringValue(data["message"]), stringValue(data["detail"]),
	}, " "))
	for _, marker := range []string{"captcha", "turnstile", "cloudflare", "验证码", "人机验证", "滑块验证"} {
		if strings.Contains(message, marker) {
			return true
		}
	}
	return false
}

func sub2APILoginChallengeKind(out, data map[string]any) string {
	if boolValue(out["requires_captcha"]) || boolValue(out["captcha_required"]) || boolValue(data["requires_captcha"]) || boolValue(data["captcha_required"]) {
		return "captcha_flag"
	}
	message := strings.ToLower(strings.Join([]string{
		stringValue(out["message"]), stringValue(out["detail"]),
		stringValue(data["message"]), stringValue(data["detail"]),
	}, " "))
	switch {
	case strings.Contains(message, "cloudflare"):
		return "cloudflare"
	case strings.Contains(message, "turnstile"):
		return "turnstile"
	case strings.Contains(message, "captcha"), strings.Contains(message, "验证码"), strings.Contains(message, "人机验证"), strings.Contains(message, "滑块验证"):
		return "captcha_message"
	default:
		return "browser_verification"
	}
}

func randomSub2APILoginChallengeID() (string, error) {
	var value [24]byte
	if _, err := rand.Read(value[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(value[:]), nil
}

func asciiDigits(value string) bool {
	for _, char := range value {
		if char < '0' || char > '9' {
			return false
		}
	}
	return true
}

func (c *Client) deleteSub2APILoginChallenge(id string) {
	c.mu.Lock()
	delete(c.subLoginChallenges, id)
	c.mu.Unlock()
}

func (c *Client) resetSub2APILoginChallenge(id string) {
	c.mu.Lock()
	if challenge, ok := c.subLoginChallenges[id]; ok {
		challenge.inFlight = false
		c.subLoginChallenges[id] = challenge
	}
	c.mu.Unlock()
}

func (c *Client) recordSub2APILoginFailure(id string) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	challenge, ok := c.subLoginChallenges[id]
	if !ok {
		return false
	}
	challenge.attempts++
	if challenge.attempts >= sub2apiLoginMaxAttempts {
		delete(c.subLoginChallenges, id)
		return false
	}
	challenge.inFlight = false
	c.subLoginChallenges[id] = challenge
	return true
}
