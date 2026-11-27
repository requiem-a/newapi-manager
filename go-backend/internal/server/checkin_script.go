package server

import (
	"encoding/json"
	"net/http"

	"newapi-manager/internal/model"
)

func (s *Server) siteCheckinScript(w http.ResponseWriter, r *http.Request, site model.Site) {
	w.Header().Set("Cache-Control", "no-store")
	version := r.URL.Query().Get("version")
	if version == "" {
		version = site.CheckinScriptVersion
	}
	manifest, script, err := s.Scripts.Resolve(site.ID, version, site.CheckinProviderID() == "newapi")
	if err != nil {
		writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
		return
	}
	if r.Method == http.MethodGet {
		write(w, map[string]any{"success": true, "manifest": manifest, "script": script})
		return
	}
	var req struct {
		Accounts []struct {
			Name   string `json:"name"`
			UserID string `json:"user_id"`
		} `json:"accounts"`
		SiteKey string `json:"site_key"`
	}
	if jsonBody(r, &req) != nil || len(req.Accounts) == 0 || site.Disabled {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "请选择启用站点的待签 PAT 账号"})
		return
	}
	accounts, err := s.Repo.Accounts(site)
	if err != nil {
		writeStatus(w, http.StatusInternalServerError, map[string]any{"success": false, "error": err.Error()})
		return
	}
	selected := make([]map[string]string, 0, len(req.Accounts))
	seen := map[string]bool{}
	for _, expected := range req.Accounts {
		name := expected.Name
		found := false
		for _, account := range accounts {
			if account.Name == name && account.UserID == expected.UserID && !seen[name] && !account.Disabled && account.Auth == "token" && account.AccessToken != "" {
				selected = append(selected, map[string]string{"name": name, "management_pat": account.AccessToken, "user_id": account.UserID})
				seen[name], found = true, true
				break
			}
		}
		if !found {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "账号已变化或不支持 PAT 脚本，请重新核对"})
			return
		}
	}
	// Bind request-local data without modifying or executing the verified asset.
	// Uploaded scripts may read checkinContext; entrypoint remains metadata only.
	data, _ := json.Marshal(map[string]any{
		"site":     map[string]string{"id": site.ID, "domain": site.Domain, "sign_in_path": site.SignInPath, "api_user_key": site.APIUserKey},
		"accounts": selected, "turnstile": map[string]string{"site_key": req.SiteKey},
	})
	bound := "(async () => {\nconst checkinContext = " + string(data) + ";\n" + script + "\n})();"
	write(w, map[string]any{"success": true, "manifest": manifest, "script": bound, "pending": len(selected)})
}
