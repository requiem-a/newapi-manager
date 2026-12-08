package store

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"newapi-manager/internal/model"
)

const legacyAgentRouter = "agentrouter_accounts.json"
const archivedAgentRouter = "legacy-agentrouter.bak.json"

// MigrateAccounts runs before the server starts, while it owns the data lock.
func (r *Repository) MigrateAccounts() error {
	var sites []model.Site
	var rows []map[string]json.RawMessage
	err := r.Read("newapi_sites.json", &rows)
	if errors.Is(err, os.ErrNotExist) {
		for _, site := range defaultSites() {
			if _, err := os.Stat(r.path(site.ID + "_accounts.json")); err == nil {
				sites, err = r.Sites()
				if err != nil {
					return err
				}
				if err := r.Read("newapi_sites.json", &rows); err != nil {
					return err
				}
				break
			} else if !errors.Is(err, os.ErrNotExist) {
				return err
			}
		}
	} else if err != nil {
		return err
	} else if err := r.Read("newapi_sites.json", &sites); err != nil {
		return err
	}
	legacy, err := r.readLegacyAgentRouter()
	if err != nil {
		return err
	}
	changed := false
	agentRouterIndex := -1
	for i, site := range sites {
		canonical := SiteAccountsFile(site.ID)
		old := site.AccountsFile
		if old == "" {
			old = site.ID + "_accounts.json"
		}
		if site.ID == "agentrouter" {
			agentRouterIndex = i
		}
		if filepath.Clean(old) != filepath.Clean(canonical) {
			if err := r.copySiteAccounts(old, canonical); err != nil {
				return fmt.Errorf("迁移 %s 的账号失败: %w", site.Label, err)
			}
		}
		if site.AccountsFile != canonical {
			rows[i]["accounts_file"] = jsonString(canonical)
			changed = true
		}
	}

	if len(legacy) > 0 {
		if err := r.mergeAgentRouter(legacy); err != nil {
			return err
		}
		if agentRouterIndex < 0 {
			site, err := r.newAgentRouterSite()
			if err != nil {
				return err
			}
			rows = append(rows, site)
		} else {
			rows[agentRouterIndex]["checkin_provider"] = jsonString("agentrouter")
		}
		changed = true
	}
	if changed {
		if err := r.Write("newapi_sites.json", rows); err != nil {
			return err
		}
	}
	if len(legacy) > 0 {
		// Keep the original available for a restart until all writes succeeded.
		return os.Remove(r.path(legacyAgentRouter))
	}
	return nil
}

func (r *Repository) copySiteAccounts(old, canonical string) error {
	if _, err := os.Stat(r.path(canonical)); !errors.Is(err, os.ErrNotExist) {
		return err
	}
	var accounts []json.RawMessage
	if err := r.Read(old, &accounts); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return err
	}
	return r.Write(canonical, accounts)
}

func (r *Repository) readLegacyAgentRouter() ([]model.Account, error) {
	raw, err := os.ReadFile(r.path(legacyAgentRouter))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var accounts []model.Account
	if err := json.Unmarshal(raw, &accounts); err != nil {
		return nil, fmt.Errorf("AgentRouter 账号文件损坏，请先修复: %w", err)
	}
	var valid []model.Account
	for _, account := range accounts {
		if strings.TrimSpace(account.Name) != "" && strings.TrimSpace(account.Username) != "" && account.Password != "" {
			account.Auth = "login"
			valid = append(valid, account)
		}
	}
	if len(valid) == 0 {
		return nil, nil
	}
	backup := r.path(archivedAgentRouter)
	if archived, err := os.ReadFile(backup); err == nil {
		if !bytes.Equal(archived, raw) {
			return nil, errors.New("AgentRouter 的旧账号文件与备份不同，请保留两份并核对")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	} else {
		tmp := backup + ".tmp"
		if err := os.WriteFile(tmp, raw, 0600); err != nil {
			return nil, err
		}
		if err := os.Rename(tmp, backup); err != nil {
			_ = os.Remove(tmp)
			return nil, err
		}
	}
	return valid, nil
}

func (r *Repository) mergeAgentRouter(legacy []model.Account) error {
	name := SiteAccountsFile("agentrouter")
	var rows []json.RawMessage
	if err := r.Read(name, &rows); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	names, usernames := make(map[string]bool, len(rows)), make(map[string]bool, len(rows))
	legacyUsers := make(map[string]bool, len(legacy))
	for _, account := range legacy {
		legacyUsers[account.Username] = true
	}
	changed := false
	for index, row := range rows {
		var account model.Account
		if err := json.Unmarshal(row, &account); err != nil {
			return err
		}
		names[account.Name] = true
		usernames[account.Username] = true
		if account.Auth == "" && legacyUsers[account.Username] && account.Password != "" {
			var fields map[string]json.RawMessage
			if err := json.Unmarshal(row, &fields); err != nil {
				return err
			}
			fields["auth"] = jsonString("login")
			updated, err := json.Marshal(fields)
			if err != nil {
				return err
			}
			rows[index] = updated
			changed = true
		}
	}
	for _, account := range legacy {
		if usernames[account.Username] {
			continue
		}
		if names[account.Name] {
			return fmt.Errorf("AgentRouter 账号名 %s 重复，请修改 accounts/agentrouter.json 中的同名账号", account.Name)
		}
		row, err := json.Marshal(account)
		if err != nil {
			return err
		}
		rows = append(rows, row)
		names[account.Name], usernames[account.Username] = true, true
		changed = true
	}
	if changed {
		if err := r.Write(name, rows); err != nil {
			return err
		}
	}
	return r.copyAgentRouterCheckinState(legacy)
}

func (r *Repository) copyAgentRouterCheckinState(legacy []model.Account) error {
	name := r.StateFile(model.Site{ID: "agentrouter"})
	if _, err := os.Stat(name); !errors.Is(err, os.ErrNotExist) {
		return err
	}
	var state struct {
		Accounts map[string]map[string]json.RawMessage `json:"accounts"`
	}
	var raw map[string]json.RawMessage
	if err := r.Read("checkin_state.json", &raw); errors.Is(err, os.ErrNotExist) {
		return nil
	} else if err != nil {
		return err
	}
	if raw == nil {
		return nil
	}
	if encoded := raw["accounts"]; len(encoded) != 0 {
		if err := json.Unmarshal(encoded, &state.Accounts); err != nil {
			return err
		}
	}
	for _, account := range legacy {
		if row := state.Accounts[account.Name]; row != nil {
			var identity string
			if json.Unmarshal(row["user_id"], &identity) == nil && identity == account.Identity() {
				row["auth"] = jsonString("login")
			}
		}
	}
	accounts, err := json.Marshal(state.Accounts)
	if err != nil {
		return err
	}
	if state.Accounts != nil {
		raw["accounts"] = accounts
	}
	raw["running"] = json.RawMessage("false")
	raw["current"], raw["next_at"] = json.RawMessage("null"), json.RawMessage("null")
	raw["site_id"] = jsonString("agentrouter")
	return r.Write(name, raw)
}

func (r *Repository) newAgentRouterSite() (map[string]json.RawMessage, error) {
	settings := struct {
		Enabled bool `json:"agentrouter_auto"`
	}{Enabled: true}
	if err := r.Read("checkin_settings.json", &settings); err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	return map[string]json.RawMessage{
		"id": jsonString("agentrouter"), "label": jsonString("AgentRouter"),
		"domain": jsonString("https://agentrouter.org"), "system": jsonString("newapi"),
		"checkin_provider": jsonString("agentrouter"), "use_proxy": json.RawMessage("true"),
		"tier": jsonString("public"), "concurrency": json.RawMessage("1"),
		"quota_per_unit": json.RawMessage("500000"), "user_info_path": jsonString("/api/user/self"),
		"auto_checkin":  json.RawMessage(fmt.Sprint(settings.Enabled)),
		"accounts_file": jsonString(SiteAccountsFile("agentrouter")),
	}, nil
}

func jsonString(value string) json.RawMessage {
	raw, _ := json.Marshal(value)
	return raw
}
