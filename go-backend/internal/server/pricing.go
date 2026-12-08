package server

import (
	"net/http"
	"reflect"
	"strings"

	"newapi-manager/internal/model"
	"newapi-manager/internal/pricemonitor"
)

func (s *Server) registerPriceMonitor(m *http.ServeMux) {
	m.HandleFunc("/api/pricing/monitor", func(w http.ResponseWriter, r *http.Request) {
		status, err := s.PriceMonitor.Status()
		if err != nil {
			write(w, map[string]any{"success": false, "error": "价格监控数据读不了，请检查数据目录"})
			return
		}
		w.Header().Set("Cache-Control", "no-store")
		write(w, map[string]any{"success": true, "data": status})
	})
	m.HandleFunc("/api/pricing/monitor/settings", func(w http.ResponseWriter, r *http.Request) {
		var settings pricemonitor.Settings
		if jsonBody(r, &settings) != nil {
			write(w, map[string]any{"success": false, "error": "请填写巡检间隔和关注模型"})
			return
		}
		if err := s.PriceMonitor.UpdateSettings(settings); err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{"success": true})
	})
	m.HandleFunc("/api/pricing/monitor/run", func(w http.ResponseWriter, r *http.Request) {
		write(w, map[string]any{"success": true, "started": s.PriceMonitor.RunNow()})
	})
	m.HandleFunc("/api/pricing/monitor/site", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			SiteID  string `json:"site_id"`
			Enabled *bool  `json:"enabled"`
		}
		if jsonBody(r, &req) != nil || req.Enabled == nil {
			write(w, map[string]any{"success": false, "error": "请选择站点并填写价格监控开关"})
			return
		}
		if err := s.PriceMonitor.SetEnabled(req.SiteID, *req.Enabled); err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{"success": true})
	})
}

func (s *Server) sitePricing(w http.ResponseWriter, r *http.Request, site model.Site) {
	if site.Disabled {
		write(w, map[string]any{"success": false, "error": "站点已停用，请先启用后读取价格"})
		return
	}
	ref := r.URL.Query().Get("ref")
	var account *model.Account
	if ref != "" {
		if !strings.HasPrefix(ref, "site:"+site.ID+":") {
			write(w, map[string]any{"success": false, "error": "请选择当前站点的账号"})
			return
		}
		resolved, a, err := s.Repo.Resolve(ref)
		if err != nil || resolved.ID != site.ID || a.Disabled {
			write(w, map[string]any{"success": false, "error": "账号不存在或已停用"})
			return
		}
		if identity := r.URL.Query().Get("expected_identity"); identity != "" && identity != a.Identity() {
			write(w, map[string]any{"success": false, "error": "账号已变化，请刷新后重新选择"})
			return
		}
		site = resolved
		account = &a
	}
	pricing, err := s.Upstream.Pricing(r.Context(), site, account)
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	if account != nil {
		nowSite, nowAccount, e := s.Repo.Resolve(ref)
		if e != nil || nowSite != site || !reflect.DeepEqual(*account, nowAccount) {
			write(w, map[string]any{"success": false, "error": "账号或站点配置已变化，请刷新价格"})
			return
		}
	}
	w.Header().Set("Cache-Control", "no-store")
	write(w, map[string]any{"success": true, "pricing": pricing})
}
