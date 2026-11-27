package server

import (
	"encoding/json"
	"net/http"
	"strings"

	"newapi-manager/internal/model"
)

func (s *Server) sitePricing(w http.ResponseWriter, r *http.Request, site model.Site) {
	if site.Disabled {
		write(w, map[string]any{"success": false, "error": "站点已停用，请先启用后读取价格"})
		return
	}
	ref := r.URL.Query().Get("ref")
	var account *model.Account
	var original []byte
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
		site = resolved
		account = &a
		original, _ = json.Marshal([]any{site, a})
	}
	pricing, err := s.Upstream.Pricing(r.Context(), site, account)
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	if account != nil {
		nowSite, nowAccount, e := s.Repo.Resolve(ref)
		current, _ := json.Marshal([]any{nowSite, nowAccount})
		if e != nil || string(original) != string(current) {
			write(w, map[string]any{"success": false, "error": "账号或站点配置已变化，请刷新价格"})
			return
		}
	}
	w.Header().Set("Cache-Control", "no-store")
	write(w, map[string]any{"success": true, "pricing": pricing})
}
