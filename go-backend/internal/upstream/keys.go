package upstream

import (
	"context"
	"fmt"
	"math"
	"net/http"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

type KeyList struct {
	Rows  []any
	Total int
}
type KeyMutation struct {
	Method, Path string
	Body         any
}

// ListKeys normalizes only the supported protocols; cache ownership stays in keys.Service.
func (c *Client) ListKeys(ctx context.Context, site model.Site, a model.Account) (KeyList, error) {
	path := "/api/token/?p=1&page_size=100"
	if site.SystemID() == "sub2api" {
		path = "/api/v1/keys?page=1&page_size=100"
	}
	out, err := c.Request(ctx, site, a, http.MethodGet, path, nil)
	if err != nil {
		return KeyList{}, err
	}
	if out["success"] != true {
		return KeyList{}, fmt.Errorf("%s", stringValue(out["message"]))
	}
	payload, _ := out["data"].(map[string]any)
	items := payload["items"]
	if items == nil {
		items = out["data"]
	}
	arr, ok := items.([]any)
	if !ok {
		return KeyList{}, fmt.Errorf("密钥列表格式无效")
	}
	list := KeyList{Rows: make([]any, 0, len(arr)), Total: len(arr)}
	if total, ok := payload["total"].(float64); ok {
		list.Total = int(total)
	}
	for _, value := range arr {
		if item, ok := value.(map[string]any); ok {
			list.Rows = append(list.Rows, keyRow(site, item))
		}
	}
	return list, nil
}

func keyRow(site model.Site, t map[string]any) map[string]any {
	key := stringValue(t["key"])
	r := map[string]any{"id": t["id"], "name": stringValue(t["name"]), "key": key, "masked": key == "" || strings.Contains(key, "*"), "status": t["status"], "group": stringValue(t["group"]), "model_limits_enabled": boolValue(t["model_limits_enabled"]), "model_limits": stringValue(t["model_limits"]), "allow_ips": stringValue(t["allow_ips"])}
	if site.SystemID() == "sub2api" {
		quota, used := number(t["quota"]), number(t["quota_used"])
		r["unlimited_quota"], r["remain_quota"], r["used_quota"] = quota == 0, math.Max(0, quota-used), used
		status := map[string]int{"active": 1, "inactive": 2, "expired": 3, "quota_exhausted": 4}[stringValue(t["status"])]
		if status == 0 {
			status = 2
		}
		r["status"] = status
		for dest, src := range map[string]string{"expired_time": "expires_at", "created_time": "created_at", "accessed_time": "last_used_at"} {
			value := int64(-1)
			if when, err := time.Parse(time.RFC3339, stringValue(t[src])); err == nil {
				value = when.Unix()
			}
			r[dest] = value
		}
		if group, ok := t["group"].(map[string]any); ok {
			r["group"] = stringValue(group["name"])
		}
		if ips, ok := t["ip_whitelist"].([]any); ok {
			parts := []string{}
			for _, ip := range ips {
				if v, ok := ip.(string); ok {
					parts = append(parts, v)
				}
			}
			r["allow_ips"] = strings.Join(parts, ",")
		}
		return r
	}
	unit := site.QuotaPerUnit
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	r["unlimited_quota"], r["remain_quota"], r["used_quota"] = boolValue(t["unlimited_quota"]), round(number(t["remain_quota"])/float64(unit)), round(number(t["used_quota"])/float64(unit))
	r["expired_time"], r["created_time"], r["accessed_time"] = t["expired_time"], t["created_time"], t["accessed_time"]
	return r
}

func PlanKeyMutation(site model.Site, create bool, req map[string]any) (KeyMutation, error) {
	base := "/api/token/"
	if site.SystemID() == "sub2api" {
		base = "/api/v1/keys"
	}
	if !create {
		id := fmt.Sprint(req["id"])
		if id == "" || req["id"] == nil {
			return KeyMutation{}, fmt.Errorf("没有指定密钥 id")
		}
		for _, c := range id {
			if c < '0' || c > '9' {
				return KeyMutation{}, fmt.Errorf("密钥 id 无效")
			}
		}
		return KeyMutation{Method: http.MethodDelete, Path: strings.TrimRight(base, "/") + "/" + id}, nil
	}
	name := strings.TrimSpace(stringValue(req["name"]))
	if name == "" || len([]rune(name)) > 50 {
		return KeyMutation{}, fmt.Errorf("密钥名称应为 1–50 个字符")
	}
	unlimited := true
	if v, ok := req["unlimited_quota"].(bool); ok {
		unlimited = v
	}
	quota := number(req["remain_quota"])
	if math.IsNaN(quota) || math.IsInf(quota, 0) || quota < 0 {
		return KeyMutation{}, fmt.Errorf("额度必须是非负数")
	}
	expired := number(req["expired_time"])
	if site.SystemID() == "sub2api" {
		body := map[string]any{"name": name}
		if !unlimited {
			if quota <= 0 {
				return KeyMutation{}, fmt.Errorf("Sub2API 的限额须大于 0，留空表示不限额度")
			}
			body["quota"] = quota
		}
		if expired > 0 {
			days := math.Ceil((expired - float64(time.Now().Unix())) / 86400)
			if days < 1 || days > 36500 {
				return KeyMutation{}, fmt.Errorf("有效期无效")
			}
			body["expires_in_days"] = int(days)
		}
		if group := number(req["group_id"]); group > 0 {
			body["group_id"] = int64(group)
		}
		return KeyMutation{Method: http.MethodPost, Path: base, Body: body}, nil
	}
	unit := site.QuotaPerUnit
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	body := map[string]any{"name": name, "remain_quota": 0, "expired_time": -1, "unlimited_quota": unlimited, "model_limits_enabled": false, "model_limits": "", "allow_ips": "", "group": stringValue(req["group"])}
	if !unlimited {
		body["remain_quota"] = int(quota * float64(unit))
	}
	if v, ok := req["expired_time"].(float64); ok {
		body["expired_time"] = int(v)
	}
	return KeyMutation{Method: http.MethodPost, Path: base, Body: body}, nil
}
