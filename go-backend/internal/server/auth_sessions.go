package server

import (
	"net/http"
	"strings"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type authSessionRequest struct {
	Ref      string  `json:"ref"`
	Identity *string `json:"expected_identity"`
}

func (q authSessionRequest) matches(site model.Site, account model.Account) bool {
	return !site.Disabled && !account.Disabled && (q.Identity == nil || *q.Identity == account.Identity())
}

func (s *Server) registerAuthSessions(m *http.ServeMux) {
	m.HandleFunc("/api/auth/sessions/automatic", func(w http.ResponseWriter, r *http.Request) {
		write(w, map[string]any{"success": true, "automatic": s.Sessions.Snapshot()})
	})
	m.HandleFunc("/api/auth/sessions/login", s.handleSub2APILoginStart)
	m.HandleFunc("/api/auth/sessions/login/2fa", s.handleSub2APILoginTwoFactor)
	m.HandleFunc("/api/auth/sessions/login/browser", s.handleSub2APILoginBrowserStart)
	m.HandleFunc("/api/auth/sessions/login/browser/status", s.handleSub2APILoginBrowserStatus)
	m.HandleFunc("/api/auth/sessions/login/browser/cancel", s.handleSub2APILoginBrowserCancel)
	m.HandleFunc("/api/auth/sessions/validate", func(w http.ResponseWriter, r *http.Request) {
		s.handleAuthSessionAction(w, r, false)
	})
	m.HandleFunc("/api/auth/sessions/refresh", func(w http.ResponseWriter, r *http.Request) {
		s.handleAuthSessionAction(w, r, true)
	})
}

func (s *Server) handleSub2APILoginStart(w http.ResponseWriter, r *http.Request) {
	var request authSessionRequest
	if jsonBody(r, &request) != nil || len(request.Ref) > 180 || strings.TrimSpace(request.Ref) != request.Ref {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "账号引用无效"})
		return
	}
	site, account, err := s.Repo.Resolve(request.Ref)
	if err != nil || site.SystemID() != "sub2api" {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "找不到 Sub2API 登录账号"})
		return
	}
	if !request.matches(site, account) {
		writeStatus(w, http.StatusConflict, map[string]any{"success": false, "error": "账号或站点配置已变化，请重新选择"})
		return
	}
	result, err := s.Upstream.BeginSub2APILogin(r.Context(), site, account)
	if err != nil {
		writeStatus(w, http.StatusBadGateway, map[string]any{"success": false, "error": "Sub2API 登录流程暂不可用"})
		return
	}
	if result.FailureKind == "credentials_rejected" {
		result.Authentication.Message = "站点拒绝了邮箱或密码，请确认账号凭据是否仍有效"
	} else if result.FailureKind == "rate_limited" {
		result.Authentication.Message = "站点暂时限制登录请求，请稍后重试"
	} else if result.FailureKind == "upstream_unavailable" {
		result.Authentication.Message = "站点登录服务暂时不可用，请稍后重试"
	}
	write(w, map[string]any{
		"success": true, "authentication": safeAuthStatus(result.Authentication),
		"challenge": result.Challenge, "browser_required": result.BrowserRequired,
		"challenge_kind": result.ChallengeKind, "failure_kind": result.FailureKind,
	})
}

func (s *Server) handleSub2APILoginTwoFactor(w http.ResponseWriter, r *http.Request) {
	var request struct {
		ChallengeID string `json:"challenge_id"`
		TOTPCode    string `json:"totp_code"`
	}
	if jsonBody(r, &request) != nil || request.ChallengeID == "" || len(request.ChallengeID) > 96 || len(request.TOTPCode) != 6 {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "两步验证信息无效"})
		return
	}
	status, err := s.Upstream.CompleteSub2APILogin(r.Context(), request.ChallengeID, request.TOTPCode)
	if err != nil {
		writeStatus(w, http.StatusBadGateway, map[string]any{"success": false, "error": "Sub2API 两步验证暂不可用"})
		return
	}
	write(w, map[string]any{"success": true, "authentication": safeAuthStatus(status), "browser_required": status.BrowserRequired})
}

func (s *Server) handleSub2APILoginBrowserStart(w http.ResponseWriter, r *http.Request) {
	var request authSessionRequest
	if jsonBody(r, &request) != nil || len(request.Ref) > 180 || strings.TrimSpace(request.Ref) != request.Ref {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "账号引用无效"})
		return
	}
	site, account, err := s.Repo.Resolve(request.Ref)
	if err != nil || site.SystemID() != "sub2api" {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "找不到 Sub2API 登录账号"})
		return
	}
	if !request.matches(site, account) {
		writeStatus(w, http.StatusConflict, map[string]any{"success": false, "error": "账号或站点配置已变化，请重新选择"})
		return
	}
	challenge, err := s.Upstream.BeginSub2APIBrowserLogin(r.Context(), site, account)
	if err != nil {
		writeStatus(w, http.StatusServiceUnavailable, map[string]any{"success": false, "error": "无法启动隔离的 Sub2API 站点浏览器"})
		return
	}
	out := map[string]any{
		"success":   true,
		"challenge": challenge,
		"authentication": safeAuthStatus(upstream.AuthStatus{
			Type: upstream.AuthTypeSub2APIPassword, Status: upstream.AuthStateManual,
			InteractiveLoginSupported: true,
			Message:                   "请在刚打开的站点浏览器窗口中完成登录和验证，完成后回到这里检查结果",
		}),
	}
	if s.browserDesktopURL != "" && s.Upstream.HasBrowserWorker() {
		out["desktop_url"] = s.browserDesktopURL
	}
	write(w, out)
}

func (s *Server) handleSub2APILoginBrowserStatus(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeStatus(w, http.StatusMethodNotAllowed, map[string]any{"success": false, "error": "仅支持 GET"})
		return
	}
	challengeID := strings.TrimSpace(r.URL.Query().Get("challenge_id"))
	if challengeID == "" || len(challengeID) > 96 {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "浏览器挑战无效"})
		return
	}
	status, ok := s.Upstream.Sub2APIBrowserLoginStatus(challengeID)
	if !ok {
		writeStatus(w, http.StatusNotFound, map[string]any{"success": false, "error": "浏览器挑战已失效"})
		return
	}
	write(w, map[string]any{"success": true, "authentication": safeAuthStatus(status)})
}

func (s *Server) handleSub2APILoginBrowserCancel(w http.ResponseWriter, r *http.Request) {
	var request struct {
		ChallengeID string `json:"challenge_id"`
	}
	if jsonBody(r, &request) != nil || request.ChallengeID == "" || len(request.ChallengeID) > 96 {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "浏览器挑战无效"})
		return
	}
	if !s.Upstream.CancelSub2APIBrowserLogin(request.ChallengeID) {
		writeStatus(w, http.StatusNotFound, map[string]any{"success": false, "error": "浏览器挑战已失效"})
		return
	}
	write(w, map[string]any{"success": true})
}

func (s *Server) handleAuthSessionAction(w http.ResponseWriter, r *http.Request, refresh bool) {
	var request authSessionRequest
	if jsonBody(r, &request) != nil || len(request.Ref) > 180 || strings.TrimSpace(request.Ref) != request.Ref {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "账号引用无效"})
		return
	}
	site, account, err := s.Repo.Resolve(request.Ref)
	if err != nil {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "找不到对应账号"})
		return
	}
	if !request.matches(site, account) {
		writeStatus(w, http.StatusConflict, map[string]any{"success": false, "error": "账号或站点配置已变化，请重新选择"})
		return
	}
	var status upstream.AuthStatus
	if refresh {
		if status, err = s.Upstream.ValidateAuthentication(r.Context(), site, account); err != nil {
			writeStatus(w, http.StatusBadGateway, map[string]any{"success": false, "error": "上游认证管理暂不可用"})
			return
		}
		if status.RefreshSupported {
			status, err = s.Upstream.RefreshAuthentication(r.Context(), site, account)
		} else {
			status.Message = "此认证类型不支持会话续期"
		}
	} else {
		status, err = s.Upstream.ValidateAuthentication(r.Context(), site, account)
	}
	if err != nil {
		writeStatus(w, http.StatusBadGateway, map[string]any{"success": false, "error": "上游认证管理暂不可用"})
		return
	}
	write(w, map[string]any{"success": true, "authentication": safeAuthStatus(status)})
}

func safeAuthStatus(status upstream.AuthStatus) map[string]any {
	result := map[string]any{
		"type": status.Type, "status": status.Status, "valid": status.Valid,
		"refresh_supported": status.RefreshSupported, "interactive_login_supported": status.InteractiveLoginSupported,
	}
	if status.BrowserRequired {
		result["browser_required"] = true
	}
	if status.Identity != "" {
		result["identity"] = status.Identity
	}
	if status.ExpiresAt != nil && *status.ExpiresAt > 0 {
		result["expires_at"] = *status.ExpiresAt
	}
	if status.Message != "" {
		result["message"] = status.Message
	}
	return result
}
