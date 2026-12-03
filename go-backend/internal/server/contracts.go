package server

import (
	"fmt"
	"net/http"
	"net/mail"
	"net/url"
	"newapi-manager/internal/model"
	"regexp"
	"strings"
)

var siteIDPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]*$`)

func validateSites(sites []model.Site) error {
	seen := map[string]bool{}
	for i := range sites {
		s := &sites[i]
		if s.SystemID() != "newapi" && s.SystemID() != "sub2api" {
			return fmt.Errorf("不支持的站点系统")
		}
		if len(s.CheckinNotes) > 2000 {
			return fmt.Errorf("签到说明不能超过 2000 字节")
		}
		if !siteIDPattern.MatchString(s.ID) || seen[s.ID] || strings.TrimSpace(s.Label) == "" {
			return fmt.Errorf("站点 ID 必须唯一且仅含字母、数字、下划线或短横线，名称不能为空")
		}
		seen[s.ID] = true
		value := strings.TrimSpace(s.Domain)
		if !strings.Contains(value, "://") {
			value = "https://" + value
		}
		u, err := url.Parse(value)
		if err != nil || u.Hostname() == "" || (u.Scheme != "http" && u.Scheme != "https") || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
			return fmt.Errorf("站点地址无效")
		}
		s.Domain = strings.TrimRight(u.String(), "/")
		if s.ManualCheckin() {
			link, err := url.Parse(strings.TrimSpace(s.CheckinURL))
			if err != nil || link.Hostname() == "" || link.User != nil || (link.Scheme != "http" && link.Scheme != "https") {
				return fmt.Errorf("原站签到需要有效的 HTTP(S) 页面地址")
			}
			s.CheckinURL = link.String()
		}
		if s.CheckinProviderID() == "hubway" {
			return fmt.Errorf("该站点仍配置了已移除的 Hubway 专用签到，请改为原站手动签到或关闭签到")
		}
		if s.SystemID() == "sub2api" && s.CheckinProviderID() != "manual" && s.CheckinProviderID() != "none" {
			return fmt.Errorf("Sub2API 站点支持原站手动签到或关闭签到")
		}
		if !s.HasCheckin() || s.ManualCheckin() {
			s.AutoCheckin = false
		}
		if s.Tier != "public" && s.Tier != "paid" {
			return fmt.Errorf("站点分区无效")
		}
		if s.Concurrency < 1 || s.Concurrency > 100 || s.QuotaPerUnit <= 0 {
			return fmt.Errorf("并发数或额度单位无效")
		}
		if s.CheckinMode != "" && s.CheckinMode != "auto" && s.CheckinMode != "server" && s.CheckinMode != "browser" {
			return fmt.Errorf("签到模式无效")
		}
	}
	return nil
}

func validateSiteAccounts(site model.Site, accounts []model.Account) error {
	if site.SystemID() == "newapi" {
		for _, a := range accounts {
			if a.Auth != "" && a.Auth != "token" && a.Auth != "cookie" {
				return fmt.Errorf("New API 站点支持 PAT 或 Cookie 认证")
			}
		}
		return validateAccounts("site", accounts)
	}
	names := map[string]bool{}
	for _, a := range accounts {
		if strings.TrimSpace(a.Name) == "" || names[a.Name] {
			return fmt.Errorf("账号名称不能为空且不得重复")
		}
		names[a.Name] = true
		switch a.Auth {
		case "session":
			if strings.TrimSpace(a.UpstreamSessionToken) == "" || strings.TrimSpace(a.UserID) == "" {
				return fmt.Errorf("Sub2API 会话账号需要上游会话和用户 ID")
			}
		case "password":
			if address, err := mail.ParseAddress(a.Email); err != nil || address.Address != a.Email || a.Password == "" {
				return fmt.Errorf("Sub2API 登录账号需要有效邮箱和密码")
			}
		default:
			return fmt.Errorf("Sub2API 需要上游会话或邮箱/密码，不能将 PAT 或调用密钥当作面板凭据")
		}
	}
	return nil
}

func validateAccounts(kind string, accounts []model.Account) error {
	names := map[string]bool{}
	for _, a := range accounts {
		if strings.TrimSpace(a.Name) == "" || names[a.Name] {
			return fmt.Errorf("账号名称不能为空且不得重复")
		}
		names[a.Name] = true
		auth := a.Auth
		if kind != "site" {
			auth = kind
		}
		if auth == "" {
			auth = "token"
		}
		switch auth {
		case "token":
			if a.AccessToken == "" || a.UserID == "" {
				return fmt.Errorf("PAT 账号需要 access_token 和 user_id")
			}
		case "cookie":
			if len(a.Cookies) == 0 || a.APIUser == "" {
				return fmt.Errorf("Cookie 账号需要 cookies 和 api_user")
			}
		case "login":
			if a.Username == "" || a.Password == "" {
				return fmt.Errorf("登录账号需要 username 和 password")
			}
		default:
			return fmt.Errorf("不支持的认证方式")
		}
	}
	return nil
}

// Match the existing HTTP contract before dispatch, so an incorrect method
// cannot start work or write data even when a route has a shared handler.
func enforceMethods(next http.Handler) http.Handler {
	fixed := map[string]string{
		"/api/login": "POST", "/api/logout": "POST", "/api/check-auth": "GET",
		"/api/auth/sessions/validate": "POST", "/api/auth/sessions/refresh": "POST",
		"/api/auth/sessions/login": "POST", "/api/auth/sessions/login/2fa": "POST",
		"/api/auth/sessions/login/browser": "POST", "/api/auth/sessions/login/browser/status": "GET",
		"/api/auth/sessions/login/browser/cancel": "POST",
		"/api/auth/sessions/automatic":            "GET",
		"/api/import/all-api-hub/preview":         "POST", "/api/import/all-api-hub/apply": "POST",
		"/api/config": "GET,POST", "/api/sites": "GET,POST", "/api/sites/probe": "POST", "/api/sites/health": "GET",
		"/api/token/accounts": "GET,POST", "/api/login-accounts/accounts": "GET,POST",
		"/api/query": "POST", "/api/token/query": "POST", "/api/login-accounts/balances": "GET", "/api/login-accounts/query": "POST",
		"/api/keys/groups": "POST", "/api/keys/list": "POST", "/api/keys/create": "POST", "/api/keys/delete": "POST",
		"/api/checkin": "POST", "/api/token/checkin": "POST", "/api/checkin/settings": "GET,POST", "/api/checkin/providers": "GET",
		"/api/login-accounts/checkin/fast": "POST", "/api/login-accounts/checkin/start": "POST", "/api/login-accounts/checkin/stop": "POST", "/api/login-accounts/checkin/status": "GET",
		"/api/anyrouter/checkin/start": "POST", "/api/anyrouter/checkin/status": "GET", "/api/anyrouter/cookie-status": "GET", "/api/anyrouter/renew": "POST",
		"/api/monitor/start": "POST", "/api/monitor/stop": "POST", "/api/monitor/status": "GET",
		"/api/usage/today": "GET", "/api/usage/history": "GET", "/api/usage/snapshot": "POST",
		"/api/waf/warmup": "GET", "/api/system/proxy-info": "GET",
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/site" {
			http.NotFound(w, r)
			return
		}
		allowed := fixed[r.URL.Path]
		if strings.HasPrefix(r.URL.Path, "/api/site/") {
			parts := strings.Split(strings.TrimPrefix(r.URL.Path, "/api/site/"), "/")
			if len(parts) == 2 {
				switch parts[1] {
				case "accounts":
					allowed = "GET,POST"
				case "query", "account-overview", "connect-login":
					allowed = "POST"
				case "turnstile", "pricing":
					allowed = "GET"
				}
			}
			if len(parts) == 3 && parts[1] == "accounts" && parts[2] == "add" {
				allowed = "POST"
			}
			if len(parts) == 3 && parts[1] == "checkin" {
				switch parts[2] {
				case "start", "stop", "confirm", "sync", "cookie", "captcha":
					allowed = "POST"
				case "script":
					allowed = "GET,POST"
				case "status", "info":
					allowed = "GET"
				}
			}
			if allowed == "" {
				http.NotFound(w, r)
				return
			}
		}
		if allowed != "" {
			valid := false
			for _, m := range strings.Split(allowed, ",") {
				if r.Method == m {
					valid = true
				}
			}
			if !valid {
				w.Header().Set("Allow", strings.ReplaceAll(allowed, ",", ", "))
				w.WriteHeader(405)
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}
