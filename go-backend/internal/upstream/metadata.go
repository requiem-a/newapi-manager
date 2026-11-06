package upstream

import (
	"context"
	"fmt"
	"net/http"

	"newapi-manager/internal/model"
)

func (c *Client) ProbeSiteMetadata(ctx context.Context, s model.Site) (map[string]any, error) {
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
