package server

import (
	"net/http"
	"sort"

	"newapi-manager/internal/model"
)

// Check-in persistence uses a name-indexed object; the React/Python HTTP
// contract uses an array. Keep this conversion at the transport boundary.
func (s *Server) writeCheckinResponse(w http.ResponseWriter, value map[string]any, kind, id string) {
	state, ok := value["status"].(map[string]any)
	if !ok {
		write(w, value)
		return
	}
	rows, ok := state["accounts"].(map[string]any)
	if !ok {
		write(w, value)
		return
	}
	var configured []model.Account
	if kind == "site" {
		sites, err := s.Repo.Sites()
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		for _, site := range sites {
			if site.ID == id {
				configured, err = s.Repo.Accounts(site)
				if err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				break
			}
		}
	} else {
		var err error
		configured, err = s.Repo.Legacy(kind)
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
	}
	order := make([]string, 0, len(rows))
	seen := map[string]bool{}
	add := func(name string) {
		if _, exists := rows[name]; exists && !seen[name] {
			order = append(order, name)
			seen[name] = true
		}
	}
	switch names := state["order"].(type) {
	case []string:
		for _, name := range names {
			add(name)
		}
	case []any:
		for _, value := range names {
			if name, ok := value.(string); ok {
				add(name)
			}
		}
	}
	for _, account := range configured {
		add(account.Name)
	}
	remaining := make([]string, 0)
	for name := range rows {
		if !seen[name] {
			remaining = append(remaining, name)
		}
	}
	sort.Strings(remaining)
	for _, name := range remaining {
		add(name)
	}
	accounts := make([]map[string]any, 0, len(rows))
	for _, name := range order {
		record, ok := rows[name].(map[string]any)
		if !ok {
			continue
		}
		row := map[string]any{"name": name, "status": "pending", "message": "", "time": nil}
		for key, val := range record {
			row[key] = val
		}
		row["name"] = name
		accounts = append(accounts, row)
	}
	outState := make(map[string]any, len(state))
	for key, val := range state {
		outState[key] = val
	}
	outState["accounts"] = accounts
	if logs, ok := state["logs"].([]any); ok && len(logs) > 30 {
		outState["logs"] = append([]any(nil), logs[len(logs)-30:]...)
	}
	if kind == "login" && (outState["mode"] == nil || outState["mode"] == "") {
		outState["mode"] = "slow"
	}
	out := make(map[string]any, len(value))
	for key, val := range value {
		out[key] = val
	}
	out["status"] = outState
	write(w, out)
}
