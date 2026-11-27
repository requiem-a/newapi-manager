package upstream

import (
	"context"
	"fmt"
	"net/http"

	"newapi-manager/internal/model"
)

func (c *Client) ProbeSiteMetadata(ctx context.Context, s model.Site) (map[string]any, error) {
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
		return map[string]any{"success": true, "info": map[string]any{"system": "sub2api", "system_name": name, "version": "", "checkin_enabled": false, "turnstile_check": false, "quota_per_unit": 1}}, nil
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
	if version == "" {
		return map[string]any{"success": false, "error": "未识别为 new-api 站点（/api/status 里没有 version）"}, nil
	}
	unit := number(data["quota_per_unit"])
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	return map[string]any{"success": true, "info": map[string]any{"version": version, "system_name": stringValue(data["system_name"]), "checkin_enabled": boolValue(data["checkin_enabled"]), "turnstile_check": boolValue(data["turnstile_check"]), "quota_per_unit": unit}}, nil
}
