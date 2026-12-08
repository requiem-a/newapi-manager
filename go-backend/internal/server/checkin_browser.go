package server

import (
	"fmt"
	"net/http"
	"net/url"

	"newapi-manager/internal/model"
)

func (s *Server) ConfigureBrowserDesktop(raw string) error {
	if raw == "" {
		return nil
	}
	desktop, err := url.Parse(raw)
	if err != nil || desktop.Hostname() == "" || desktop.User != nil || (desktop.Scheme != "http" && desktop.Scheme != "https") {
		return fmt.Errorf("BROWSER_DESKTOP_URL 需要可访问的 HTTP(S) 远程桌面地址")
	}
	s.browserDesktopURL = desktop.String()
	return nil
}

func (s *Server) siteCheckinBrowser(w http.ResponseWriter, r *http.Request, site model.Site) {
	w.Header().Set("Cache-Control", "no-store")
	var request authSessionRequest
	if jsonBody(r, &request) != nil || request.Identity == nil {
		write(w, map[string]any{"success": false, "error": "请选择需要签到的账号"})
		return
	}
	current, account, err := s.Repo.Resolve(request.Ref)
	if err != nil || current.ID != site.ID || !request.matches(current, account) {
		write(w, map[string]any{"success": false, "error": "账号已变化或停用，请刷新后重新选择"})
		return
	}
	if s.browserDesktopURL == "" {
		write(w, map[string]any{"success": false, "error": "远程桌面未配置，请检查浏览器服务设置"})
		return
	}
	if err := s.Upstream.OpenCheckinBrowser(r.Context(), current); err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	write(w, map[string]any{"success": true, "desktop_url": s.browserDesktopURL})
}
