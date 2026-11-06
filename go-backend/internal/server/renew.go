package server

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"newapi-manager/internal/model"
	"reflect"
)

func (s *Server) renewCookies(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Names []string `json:"names"`
	}
	if r.Body != nil && r.ContentLength != 0 {
		if err := jsonBody(r, &req); err != nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
	}
	accounts, err := s.Repo.Legacy("cookie")
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	wanted := map[string]bool{}
	for _, name := range req.Names {
		wanted[name] = true
	}
	results := []map[string]any{}
	renewed, skipped := 0, 0
	limited := false
	for _, a := range accounts {
		if a.Disabled || (len(wanted) > 0 && !wanted[a.Name]) {
			continue
		}
		if limited {
			results = append(results, map[string]any{"name": a.Name, "success": false, "message": "已跳过：站点正在限流", "skipped": true})
			skipped++
			continue
		}
		result, err := s.Upstream.RenewAt(r.Context(), model.LegacySite("cookie"), a)
		if err != nil {
			result = map[string]any{"name": a.Name, "success": false, "message": err.Error()}
		}
		if result["success"] == true {
			next, _ := result["new_session"].(string)
			if next == "" {
				err = errors.New("续期未返回新会话")
			} else {
				err = s.saveRenewedAccount(a, next)
			}
			if err != nil {
				result["success"] = false
				result["message"] = err.Error()
			} else {
				renewed++
			}
		}
		delete(result, "new_session")
		if result["blocked"] == "ratelimit" {
			limited = true
		}
		results = append(results, result)
	}
	if len(results) == 0 {
		write(w, map[string]any{"success": false, "error": "没有匹配的 Cookie 账号"})
		return
	}
	write(w, map[string]any{"success": true, "results": results, "summary": map[string]any{"total": len(results), "renewed": renewed, "failed": len(results) - renewed, "skipped": skipped}})
}
func (s *Server) saveRenewedAccount(original model.Account, next string) error {
	return s.Repo.Update("saved_config.json", func(raw map[string]any) error {
		rows, ok := raw["accounts"].([]any)
		if !ok {
			return errors.New("账号配置已变化")
		}
		for _, item := range rows {
			row, ok := item.(map[string]any)
			if !ok {
				continue
			}
			data, _ := json.Marshal(row)
			var current model.Account
			if err := json.Unmarshal(data, &current); err != nil {
				return err
			}
			if current.Name != original.Name {
				continue
			}
			if current.APIUser != original.APIUser || !reflect.DeepEqual(current.Cookies, original.Cookies) {
				return errors.New("账号配置已变化，未保存旧会话")
			}
			cookies := map[string]string{}
			for k, v := range current.Cookies {
				cookies[k] = v
			}
			cookies["session"] = next
			row["cookies"] = cookies
			return nil
		}
		return fmt.Errorf("账号已删除，未保存旧会话")
	})
}
