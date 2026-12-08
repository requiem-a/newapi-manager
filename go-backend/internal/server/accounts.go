package server

import (
	"net/http"
	"newapi-manager/internal/model"
	"strings"
)

func (s *Server) registerAccounts(m *http.ServeMux) {
	m.HandleFunc("/api/site/", func(w http.ResponseWriter, r *http.Request) {
		p := strings.TrimPrefix(r.URL.Path, "/api/site/")
		parts := strings.Split(p, "/")
		if len(parts) < 2 {
			http.NotFound(w, r)
			return
		}
		id, action := parts[0], parts[1]
		sites, _ := s.Repo.Sites()
		var site model.Site
		for _, x := range sites {
			if x.ID == id {
				site = x
			}
		}
		if site.ID == "" {
			write(w, map[string]any{"success": false, "error": "站点不存在"})
			return
		}
		switch action {
		case "connect-login":
			s.siteConnectLogin(w, r, site)
			return
		case "account-overview":
			s.siteAccountOverview(w, r, site)
			return
		case "pricing":
			s.sitePricing(w, r, site)
			return
		case "accounts":
			if len(parts) == 3 && parts[2] == "add" {
				s.addConnectedAccount(w, r, site)
				return
			}
			if r.Method == "GET" {
				a, e := s.Repo.Accounts(site)
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					write(w, map[string]any{"success": true, "accounts": a})
				}
				return
			}
			if r.Method == "POST" {
				var body struct {
					Accounts []model.Account `json:"accounts"`
				}
				if jsonBody(r, &body) != nil || body.Accounts == nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
				if err := validateSiteAccounts(site, body.Accounts); err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				if e := s.Repo.Write(s.Repo.AccountsFile(site), body.Accounts); e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					write(w, map[string]any{"success": true})
				}
				return
			}
		case "checkin":
			sub := ""
			if len(parts) > 2 {
				sub = parts[2]
			}
			switch sub {
			case "start":
				var req struct {
					Mode string `json:"mode"`
				}
				if r.ContentLength != 0 && jsonBody(r, &req) != nil {
					write(w, map[string]any{"success": false, "error": "签到请求格式有误，请刷新后再试"})
					return
				}
				out, e := s.Checkin.Start(id, req.Mode)
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					s.writeCheckinResponse(w, out, id)
				}
			case "status":
				s.writeCheckinStatus(w, id)
			case "stop":
				if err := s.Checkin.Stop(id); err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				write(w, map[string]any{"success": true, "message": "签到已停止"})
			case "confirm":
				var req struct {
					Confirmed []model.Confirmation `json:"confirmed"`
				}
				if err := jsonBody(r, &req); err != nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
				s.writeCheckinResponse(w, s.Checkin.Confirm(id, req.Confirmed), id)
			case "sync":
				var req struct {
					Confirmed []model.Confirmation `json:"confirmed"`
				}
				_ = jsonBody(r, &req)
				out, e := s.Checkin.Sync(r.Context(), id, req.Confirmed)
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					s.writeCheckinResponse(w, out, id)
				}
			case "info":
				write(w, s.Checkin.Info(r.Context(), id))
			case "captcha":
				s.siteCheckinCaptcha(w, r, id)
			case "browser":
				s.siteCheckinBrowser(w, r, site)
			case "cookie":
				var req struct {
					authSessionRequest
					Turnstile string `json:"turnstile"`
				}
				if jsonBody(r, &req) != nil || req.Identity == nil || req.Turnstile == "" {
					write(w, map[string]any{"success": false, "error": "请重新选择账号并完成人机验证"})
					return
				}
				current, account, err := s.Repo.Resolve(req.Ref)
				if err != nil || current.ID != id || account.Auth != "cookie" || !req.matches(current, account) {
					write(w, map[string]any{"success": false, "error": "Cookie 账号已变化或停用，请刷新后重新选择"})
					return
				}
				out, err := s.Checkin.CheckinAccount(r.Context(), current, account, req.Turnstile)
				if err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				write(w, map[string]any{"success": true, "result": out})
			default:
				write(w, map[string]any{"success": false, "error": "unknown check-in action"})
			}
			return
		case "query":
			var req struct {
				Names []string `json:"names"`
			}
			if r.Body != nil && r.ContentLength != 0 {
				if err := jsonBody(r, &req); err != nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
			}
			out := s.Query.SiteSelected(r.Context(), id, req.Names)
			write(w, out)
			return
		case "turnstile":
			out, e := s.Checkin.ProbeSite(r.Context(), site)
			write(w, map[string]any{"success": e == nil, "turnstile": out})
			return
		}
		http.NotFound(w, r)
	})
}
func (s *Server) writeCheckinStatus(w http.ResponseWriter, id string) {
	status := s.Checkin.Status(id)
	if status["success"] == false {
		write(w, status)
		return
	}
	s.writeCheckinResponse(w, map[string]any{"success": true, "status": status}, id)
}
