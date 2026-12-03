package upstream

import (
	"context"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strings"

	"newapi-manager/internal/model"
)

func (c *Client) ProbeSiteMetadata(ctx context.Context, s model.Site) (map[string]any, error) {
	if s.System == "auto" {
		s.System = "newapi"
		result, err := c.ProbeSiteMetadata(ctx, s)
		if err != nil || result["success"] == true || ctx.Err() != nil {
			return result, err
		}
		s.System = "sub2api"
		result, err = c.ProbeSiteMetadata(ctx, s)
		if err == nil && result["success"] != true {
			return map[string]any{"success": false, "error": "未识别到 New API 或 Sub2API，请检查网址或手动选择系统"}, nil
		}
		return result, err
	}
	if s.SystemID() == "sub2api" {
		out, status, _, err := c.requestRaw(ctx, s, nil, http.MethodGet, "/api/v1/settings/public", nil)
		if err != nil {
			return map[string]any{"success": false, "error": err.Error()}, nil
		}
		payload, err := subData(out, status)
		if err != nil {
			return map[string]any{"success": false, "error": err.Error()}, nil
		}
		data, ok := payload.(map[string]any)
		if !ok {
			return map[string]any{"success": false, "error": "Sub2API 公开设置格式无效"}, nil
		}
		if _, ok := data["registration_enabled"].(bool); !ok {
			return map[string]any{"success": false, "error": "未识别到 Sub2API 公开设置"}, nil
		}
		name := stringValue(data["site_name"])
		if name == "" {
			name = "Sub2API"
		}
		discovery := discoverSubCheckin(s, data)
		return map[string]any{"success": true, "info": map[string]any{"system": "sub2api", "system_name": name, "version": "", "checkin_enabled": discovery["state"] == "found", "turnstile_check": false, "quota_per_unit": 1, "checkin_discovery": discovery}}, nil
	}
	path := s.StatusPath
	if path == "" {
		path = "/api/status"
	}
	out, status, err := c.do(ctx, s, nil, http.MethodGet, path, nil)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}, nil
	}
	if status != 200 {
		return map[string]any{"success": false, "error": fmt.Sprintf("HTTP %d", status)}, nil
	}
	data, _ := out["data"].(map[string]any)
	version := stringValue(data["version"])
	if out["success"] != true || version == "" {
		return map[string]any{"success": false, "error": "未识别为 new-api 站点（/api/status 里没有 version）"}, nil
	}
	unit := number(data["quota_per_unit"])
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	discovery := map[string]any{"state": "unknown", "provider": "none", "source": "status", "message": "站点未声明签到能力，可手动配置"}
	if enabled, ok := data["checkin_enabled"].(bool); ok {
		discovery["state"], discovery["message"] = "not_found", "站点未开启内置签到，可手动填写原站签到页"
		if enabled {
			discovery["state"], discovery["provider"], discovery["message"] = "found", "newapi", "已发现 New API 内置签到"
		}
	}
	return map[string]any{"success": true, "info": map[string]any{"system": "newapi", "version": version, "system_name": stringValue(data["system_name"]), "checkin_enabled": boolValue(data["checkin_enabled"]), "turnstile_check": boolValue(data["turnstile_check"]), "quota_per_unit": unit, "checkin_discovery": discovery}}, nil
}

var customMenuID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$`)

func discoverSubCheckin(s model.Site, data map[string]any) map[string]any {
	result := map[string]any{"state": "not_found", "provider": "none", "source": "custom_menu_items", "message": "公开菜单未发现签到入口，可手动填写原站签到页"}
	raw, exists := data["custom_menu_items"]
	if !exists || raw == nil {
		return result
	}
	items, ok := raw.([]any)
	if !ok || len(items) > 100 {
		result["state"], result["message"] = "unknown", "公开菜单格式无法识别，可手动填写原站签到页"
		return result
	}
	base, err := url.Parse(s.Domain)
	if err != nil || base.Host == "" || (base.Scheme != "http" && base.Scheme != "https") || base.User != nil {
		result["state"], result["message"] = "unknown", "站点地址无法用于发现签到页"
		return result
	}
	candidates := map[string]bool{}
	for _, item := range items {
		entry, ok := item.(map[string]any)
		if !ok || entry["visibility"] == "admin" || entry["enabled"] == false {
			continue
		}
		id := stringValue(entry["id"])
		label := strings.ToLower(id + " " + stringValue(entry["label"]))
		if !customMenuID.MatchString(id) || !(strings.Contains(label, "checkin") || strings.Contains(label, "check-in") || strings.Contains(label, "check_in") || strings.Contains(label, "签到")) {
			continue
		}
		// Sub2API custom menus use the panel route, which embeds the menu's
		// configured content. Do not fetch or return that content's target URL.
		page := *base
		page.Path = strings.TrimRight(base.Path, "/") + "/custom/" + id
		page.RawPath, page.RawQuery, page.Fragment = "", "", ""
		candidates[page.String()] = true
	}
	if len(candidates) > 1 {
		result["state"], result["message"] = "unknown", "公开菜单有多个签到入口，请手动选择签到页"
		return result
	}
	for page := range candidates {
		result["state"], result["provider"], result["url"], result["message"] = "found", "manual", page, "已从站点公开菜单发现原站签到页"
	}
	return result
}
