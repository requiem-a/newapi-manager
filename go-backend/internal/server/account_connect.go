package server

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strings"

	"newapi-manager/internal/model"
)

func (s *Server) addConnectedAccount(w http.ResponseWriter, r *http.Request, site model.Site) {
	var request struct {
		Domain  string        `json:"expected_domain"`
		System  string        `json:"expected_system"`
		Account model.Account `json:"account"`
	}
	if jsonBody(r, &request) != nil || request.Domain != site.Domain || request.System != site.SystemID() {
		write(w, map[string]any{"success": false, "error": "站点配置已变化或请求无效，请重新选择"})
		return
	}
	ref, err := s.appendConnectedAccount(site, request.Account)
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	write(w, map[string]any{"success": true, "ref": ref, "expected_name": request.Account.Name, "expected_identity": request.Account.Identity()})
}

func (s *Server) appendConnectedAccount(site model.Site, account model.Account) (string, error) {
	if site.Disabled || account.Disabled {
		return "", errors.New("站点或账号已停用")
	}
	if err := validateSiteAccounts(site, []model.Account{account}); err != nil {
		return "", err
	}
	version := s.Repo.Version()
	sites, err := s.Repo.Sites()
	if err != nil {
		return "", errors.New("读取站点配置失败")
	}
	found := false
	for _, current := range sites {
		if current == site {
			found = true
			break
		}
	}
	if !found {
		return "", errors.New("站点配置已变化，请重新选择")
	}
	// Append to the original JSON array to preserve extension fields and concurrent session rotations.
	file := s.Repo.AccountsFile(site)
	var rows []json.RawMessage
	if err := s.Repo.Read(file, &rows); err != nil && !errors.Is(err, os.ErrNotExist) {
		return "", errors.New("读取已有账号失败")
	}
	for _, row := range rows {
		var existing model.Account
		if json.Unmarshal(row, &existing) != nil {
			return "", errors.New("已有账号格式无效")
		}
		if existing.Name == account.Name || (existing.Identity() != "" && existing.Identity() == account.Identity()) ||
			(account.Email != "" && strings.EqualFold(existing.Email, account.Email)) {
			return "", errors.New("该名称或身份的账号已存在，请选择已有账号")
		}
	}
	raw, err := json.Marshal(account)
	if err != nil {
		return "", err
	}
	if err := s.Repo.WriteBatchAtVersion(version, map[string]any{file: append(rows, raw)}); err != nil {
		return "", errors.New("账号保存失败，请刷新后检查现有账号")
	}
	return fmt.Sprintf("site:%s:%d", site.ID, len(rows)), nil
}
