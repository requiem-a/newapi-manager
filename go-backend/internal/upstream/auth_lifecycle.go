package upstream

import (
	"context"
	"encoding/base64"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

// AuthType identifies the source and purpose of the credential used by one
// site account. Values are deliberately distinct from the legacy JSON `auth`
// field and from inference-key types.
type AuthType string

const (
	AuthTypeManagementPAT       AuthType = "management_pat"
	AuthTypeNewAPICookie        AuthType = "newapi_cookie"
	AuthTypeAgentRouterPassword AuthType = "agentrouter_password"
	AuthTypeSub2APIPassword     AuthType = "sub2api_password"
	AuthTypeSub2APISession      AuthType = "sub2api_session"
	AuthTypeSub2APIRefresh      AuthType = "sub2api_refresh_session"
)

type AuthState string

const (
	AuthStateValid   AuthState = "valid"
	AuthStateInvalid AuthState = "invalid"
	AuthStateManual  AuthState = "manual_action_required"
)

// AuthStatus contains only safe account/session facts. It never includes
// credential values or raw upstream response bodies.
type AuthStatus struct {
	Type                      AuthType  `json:"type"`
	Status                    AuthState `json:"status"`
	Valid                     bool      `json:"valid"`
	Identity                  string    `json:"identity,omitempty"`
	ExpiresAt                 *int64    `json:"expires_at,omitempty"`
	RefreshSupported          bool      `json:"refresh_supported"`
	InteractiveLoginSupported bool      `json:"interactive_login_supported"`
	BrowserRequired           bool      `json:"browser_required,omitempty"`
	Message                   string    `json:"message,omitempty"`
}

// SessionLifecycle keeps authentication-specific validation and renewal
// behavior behind one entry point while each upstream protocol owns its flow.
type SessionLifecycle interface {
	Type(model.Site, model.Account) AuthType
	Validate(context.Context, model.Site, model.Account) (AuthStatus, error)
	Refresh(context.Context, model.Site, model.Account) (AuthStatus, error)
}

type staticAuthLifecycle struct {
	client           *Client
	typeID           AuthType
	refreshSupported bool
}

func (l staticAuthLifecycle) Type(model.Site, model.Account) AuthType { return l.typeID }

func (l staticAuthLifecycle) Validate(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	status := AuthStatus{Type: l.typeID, Status: AuthStateInvalid, RefreshSupported: l.refreshSupported}
	path := site.UserInfoPath
	if path == "" {
		path = "/api/user/self"
	}
	result, code, _, err := l.client.requestRaw(ctx, site, &account, "GET", path, nil)
	if err != nil {
		status.Message = "站点认证核验失败"
		return status, nil
	}
	if code != http.StatusOK || !boolValue(result["success"]) {
		status.Message = safeAuthMessage(map[string]any{"reason": classify(code)})
		return status, nil
	}
	data, _ := result["data"].(map[string]any)
	observedID := upstreamIdentity(data["id"])
	expectedID := account.UserID
	if strings.EqualFold(account.Auth, "cookie") {
		expectedID = account.APIUser
	}
	if observedID == "" || expectedID == "" {
		status.Message = "上游响应未提供可核对的用户身份"
		return status, nil
	}
	if observedID != expectedID {
		status.Message = "上游认证身份与账号配置不匹配"
		return status, nil
	}
	status.Status, status.Valid, status.Identity, status.Message = AuthStateValid, true, observedID, "认证可用"
	if expiry, ok := sessionExpiresAt(account.Cookies["session"]); ok {
		expiresAt := expiry.Unix()
		status.ExpiresAt = &expiresAt
	}
	return status, nil
}

func (l staticAuthLifecycle) Refresh(context.Context, model.Site, model.Account) (AuthStatus, error) {
	return AuthStatus{
		Type: l.typeID, Status: AuthStateInvalid,
		RefreshSupported: l.refreshSupported, Message: "会话续期需要通过认证管理入口执行",
	}, nil
}

type agentRouterAuthLifecycle struct{ client *Client }

func (agentRouterAuthLifecycle) Type(model.Site, model.Account) AuthType {
	return AuthTypeAgentRouterPassword
}

func (l agentRouterAuthLifecycle) Validate(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	status := AuthStatus{Type: AuthTypeAgentRouterPassword, Status: AuthStateInvalid, RefreshSupported: true}
	entry, err := l.client.agentSession(ctx, site, account, false)
	if err != nil {
		var manual manualActionError
		if errors.As(err, &manual) {
			status.Status = AuthStateManual
			status.Message = manual.message
		} else {
			status.Message = "AgentRouter 登录状态核验失败，请检查账号密码或在原站完成验证"
		}
		return status, nil
	}
	site, _ = loginEndpoint(site, account)
	path := site.UserInfoPath
	if path == "" {
		path = "/api/user/self"
	}
	result, code, err := l.client.do(ctx, site, &entry.account, "GET", path, nil)
	if err != nil || code != http.StatusOK || !boolValue(result["success"]) {
		status.Message = "AgentRouter 会话核验失败"
		return status, nil
	}
	data, _ := result["data"].(map[string]any)
	observedID := upstreamIdentity(data["id"])
	if observedID == "" || observedID != entry.account.APIUser {
		status.Message = "AgentRouter 会话身份与登录账号不匹配"
		return status, nil
	}
	status.Status, status.Valid, status.Identity = AuthStateValid, true, observedID
	l.client.mu.Lock()
	entry, found := l.client.sessions[loginBinding(site, account)]
	l.client.mu.Unlock()
	if found && !entry.expires.IsZero() {
		expiresAt := entry.expires.Unix()
		status.ExpiresAt = &expiresAt
	}
	status.Message = "AgentRouter 会话可用"
	return status, nil
}

func (l agentRouterAuthLifecycle) Refresh(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	if !isAgentLogin(site, account) {
		return AuthStatus{Type: AuthTypeAgentRouterPassword, Status: AuthStateInvalid, RefreshSupported: false, Message: "账号认证类型不匹配"}, nil
	}
	_, err := l.client.agentSession(ctx, site, account, true)
	if err != nil {
		var manual manualActionError
		if errors.As(err, &manual) {
			return AuthStatus{Type: AuthTypeAgentRouterPassword, Status: AuthStateManual, RefreshSupported: true, Message: manual.message}, nil
		}
		return AuthStatus{Type: AuthTypeAgentRouterPassword, Status: AuthStateInvalid, RefreshSupported: true, Message: "AgentRouter 登录失败，请检查账号密码或在原站完成验证"}, nil
	}
	return l.Validate(ctx, site, account)
}

type sub2APISessionLifecycle struct{ client *Client }

func (sub2APISessionLifecycle) Type(_ model.Site, account model.Account) AuthType {
	if account.Auth == "password" {
		return AuthTypeSub2APIPassword
	}
	if account.UpstreamRefreshToken != "" {
		return AuthTypeSub2APIRefresh
	}
	return AuthTypeSub2APISession
}

func (l sub2APISessionLifecycle) Validate(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	credential, err := l.client.subCredential(ctx, site, account)
	status := AuthStatus{Type: l.Type(site, account), Status: AuthStateInvalid, RefreshSupported: account.Auth == "password" || account.UpstreamRefreshToken != "", InteractiveLoginSupported: account.Email != "" && account.Password != ""}
	if err != nil {
		status.Status = AuthStateInvalid
		var manual manualActionError
		if errors.As(err, &manual) {
			status.Status = AuthStateManual
			status.Message = manual.message
		} else {
			status.Message = safeAuthError(err)
		}
		return status, nil
	}
	credential, err = l.client.validateSubCredential(ctx, site, account, credential)
	if err != nil {
		status.Status = AuthStateInvalid
		status.Message = safeAuthError(err)
		return status, nil
	}
	status.Status, status.Valid = AuthStateValid, true
	status.Identity = credential.Identity()
	status.Message = "Sub2API 会话可用"
	if credential.UpstreamSessionExpiresAt > 0 {
		expiresAt := credential.UpstreamSessionExpiresAt
		status.ExpiresAt = &expiresAt
	} else if expiresAt, ok := jwtExpiry(credential.UpstreamSessionToken); ok {
		expiresUnix := expiresAt.Unix()
		status.ExpiresAt = &expiresUnix
	} else if account.Auth == "password" {
		l.client.mu.Lock()
		cached, found := l.client.subSessions[subBinding(site, account)]
		l.client.mu.Unlock()
		if found {
			expiresAt := cached.expires.Unix()
			status.ExpiresAt = &expiresAt
		}
	}
	return status, nil
}

func (l sub2APISessionLifecycle) Refresh(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	if account.Auth == "password" {
		key := subBinding(site, account)
		l.client.mu.Lock()
		delete(l.client.subSessions, key)
		l.client.mu.Unlock()
		if _, err := l.client.subCredential(ctx, site, account); err != nil {
			var manual manualActionError
			if errors.As(err, &manual) {
				return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateManual, RefreshSupported: true, Message: manual.message}, nil
			}
			return AuthStatus{Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid, RefreshSupported: true, Message: "Sub2API 登录失败，请检查账号配置或在原站完成验证"}, nil
		}
		return l.Validate(ctx, site, account)
	}
	if account.Auth != "session" || account.UpstreamRefreshToken == "" {
		return AuthStatus{Type: l.Type(site, account), Status: AuthStateInvalid, RefreshSupported: false, Message: "此 Sub2API 会话没有可用的刷新凭据"}, nil
	}
	_, err := l.client.refreshSubSession(ctx, site, account)
	if err != nil {
		var manual manualActionError
		if errors.As(err, &manual) {
			return AuthStatus{Type: AuthTypeSub2APIRefresh, Status: AuthStateManual, RefreshSupported: true, Message: manual.message}, nil
		}
		return AuthStatus{Type: AuthTypeSub2APIRefresh, Status: AuthStateInvalid, RefreshSupported: true, Message: safeAuthError(err)}, nil
	}
	return l.Validate(ctx, site, account)
}

// ValidateAuthentication resolves the site's protocol adapter and returns a
// credential-free state summary for the unified authentication management UI.
func (c *Client) ValidateAuthentication(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	return c.authLifecycle(site, account).Validate(ctx, site, account)
}

// RefreshAuthentication invokes only the selected protocol adapter's explicit
// renewal operation. Stateless New API credentials report unsupported renewal.
func (c *Client) RefreshAuthentication(ctx context.Context, site model.Site, account model.Account) (AuthStatus, error) {
	return c.authLifecycle(site, account).Refresh(ctx, site, account)
}

func (c *Client) authLifecycle(site model.Site, account model.Account) SessionLifecycle {
	if site.SystemID() == "sub2api" {
		return sub2APISessionLifecycle{client: c}
	}
	if isAgentLogin(site, account) {
		return agentRouterAuthLifecycle{client: c}
	}
	if strings.EqualFold(account.Auth, "cookie") {
		return staticAuthLifecycle{client: c, typeID: AuthTypeNewAPICookie, refreshSupported: false}
	}
	return staticAuthLifecycle{client: c, typeID: AuthTypeManagementPAT}
}

func safeAuthMessage(result map[string]any) string {
	if result["reason"] == "auth_rejected" {
		return "上游拒绝了认证凭据"
	}
	return "认证核验未成功"
}

func safeAuthError(err error) string {
	if err == nil {
		return "认证核验未成功"
	}
	var manual manualActionError
	if errors.As(err, &manual) {
		return manual.message
	}
	return "认证核验未成功，请检查账号配置或在原站完成验证"
}

func sessionExpiresAt(session string) (time.Time, bool) {
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(session, "="))
	if err != nil {
		return time.Time{}, false
	}
	stamp, err := strconv.ParseInt(strings.SplitN(string(raw), "|", 2)[0], 10, 64)
	if err != nil || stamp < 1_000_000_000 || stamp > 253402300799-2592000 {
		return time.Time{}, false
	}
	return time.Unix(stamp+2592000, 0), true
}
