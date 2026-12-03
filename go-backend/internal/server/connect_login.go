package server

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"

	"newapi-manager/internal/model"
)

func (s *Server) siteConnectLogin(w http.ResponseWriter, r *http.Request, site model.Site) {
	w.Header().Set("Cache-Control", "no-store")
	if !method(w, r, http.MethodPost) {
		return
	}
	var input struct {
		Username       string `json:"username"`
		Password       string `json:"password"`
		Name           string `json:"name"`
		ExpectedDomain string `json:"expected_domain"`
	}
	if r.Body == nil {
		write(w, map[string]any{"success": false, "error": "请输入有效的用户名和密码"})
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 32<<10)
	decoder := json.NewDecoder(r.Body)
	if decoder.Decode(&input) != nil || decoder.Decode(new(any)) != io.EOF || strings.TrimSpace(input.Username) == "" || len(input.Username) > 200 || input.Password == "" || len(input.Password) > 4096 {
		write(w, map[string]any{"success": false, "error": "请输入有效的用户名和密码"})
		return
	}
	if site.Disabled || site.SystemID() != "newapi" || input.ExpectedDomain == "" || input.ExpectedDomain != site.Domain {
		write(w, map[string]any{"success": false, "error": "站点配置已变化，请重新识别站点"})
		return
	}
	input.Name = strings.TrimSpace(input.Name)
	if input.Name == "" {
		input.Name = strings.TrimSpace(input.Username)
	}
	if len([]rune(input.Name)) > 100 {
		write(w, map[string]any{"success": false, "error": "账号名称不能超过 100 个字符"})
		return
	}
	account, err := s.Upstream.LoginNewAPICookie(r.Context(), site, input.Username, input.Password, input.Name)
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	ref, err := s.appendConnectedAccount(site, account)
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	write(w, map[string]any{"success": true, "ref": ref, "expected_name": account.Name, "expected_identity": account.Identity()})
}
