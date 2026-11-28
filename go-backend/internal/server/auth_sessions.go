package server

import (
	"errors"
	"net/http"
	"reflect"
	"strings"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type authSessionRequest struct {
	Ref string `json:"ref"`
}

func (s *Server) registerAuthSessions(m *http.ServeMux) {
	m.HandleFunc("/api/auth/sessions/automatic", s.handleSessionMaintenanceStatus)
	m.HandleFunc("/api/auth/sessions/validate", func(w http.ResponseWriter, r *http.Request) {
		s.handleAuthSessionAction(w, r, false)
	})
	m.HandleFunc("/api/auth/sessions/refresh", func(w http.ResponseWriter, r *http.Request) {
		s.handleAuthSessionAction(w, r, true)
	})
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
	var status upstream.AuthStatus
	if refresh {
		if status, err = s.Upstream.ValidateAuthentication(r.Context(), site, account); err != nil {
			writeStatus(w, http.StatusBadGateway, map[string]any{"success": false, "error": "上游认证管理暂不可用"})
			return
		}
		if status.Type == upstream.AuthTypeNewAPICookie && site.ID == "anyrouter" && account.Auth == "cookie" {
			status, err = s.refreshCookieAuthentication(r, request.Ref, site, account)
		} else if status.RefreshSupported {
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

func (s *Server) refreshCookieAuthentication(r *http.Request, ref string, site model.Site, account model.Account) (upstream.AuthStatus, error) {
	result, err := s.Upstream.RenewAt(r.Context(), site, account)
	if err != nil || result["success"] != true {
		return upstream.AuthStatus{
			Type: upstream.AuthTypeNewAPICookie, Status: upstream.AuthStateInvalid,
			RefreshSupported: true, Message: "Cookie 会话续期失败，请重新登录或在原站完成验证",
		}, nil
	}
	nextSession, _ := result["new_session"].(string)
	if nextSession == "" {
		return upstream.AuthStatus{
			Type: upstream.AuthTypeNewAPICookie, Status: upstream.AuthStateInvalid,
			RefreshSupported: true, Message: "续期响应缺少新 Cookie 会话",
		}, nil
	}
	if strings.HasPrefix(ref, "site:") {
		if err := s.saveRenewedSiteCookie(site, account, nextSession); err != nil {
			return upstream.AuthStatus{
				Type: upstream.AuthTypeNewAPICookie, Status: upstream.AuthStateInvalid,
				RefreshSupported: true, Message: "新 Cookie 已核验，但账号配置已变化，未保存旧会话",
			}, nil
		}
	} else if err := s.saveRenewedAccount(account, nextSession); err != nil {
		return upstream.AuthStatus{
			Type: upstream.AuthTypeNewAPICookie, Status: upstream.AuthStateInvalid,
			RefreshSupported: true, Message: "新 Cookie 已核验，但账号配置已变化，未保存旧会话",
		}, nil
	}
	cookies := make(map[string]string, len(account.Cookies)+1)
	for key, value := range account.Cookies {
		cookies[key] = value
	}
	account.Cookies = cookies
	account.Cookies["session"] = nextSession
	status, err := s.Upstream.ValidateAuthentication(r.Context(), site, account)
	status.RefreshSupported = true
	return status, err
}

func (s *Server) saveRenewedSiteCookie(site model.Site, original model.Account, next string) error {
	return s.Repo.UpdateAccounts(site, func(accounts []model.Account) error {
		for index := range accounts {
			current := &accounts[index]
			if current.Name != original.Name || current.Auth != "cookie" || current.APIUser != original.APIUser {
				continue
			}
			if !reflect.DeepEqual(current.Cookies, original.Cookies) {
				return errors.New("cookie account changed during renewal")
			}
			cookies := make(map[string]string, len(current.Cookies)+1)
			for key, value := range current.Cookies {
				cookies[key] = value
			}
			cookies["session"] = next
			current.Cookies = cookies
			return nil
		}
		return errors.New("cookie account removed during renewal")
	})
}

func safeAuthStatus(status upstream.AuthStatus) map[string]any {
	result := map[string]any{
		"type": status.Type, "status": status.Status, "valid": status.Valid,
		"refresh_supported": status.RefreshSupported,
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
