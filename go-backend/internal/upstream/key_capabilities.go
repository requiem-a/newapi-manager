package upstream

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"
	"unicode"

	"newapi-manager/internal/model"
)

type KeyCapabilities struct {
	State   string      `json:"state"`
	KeyName string      `json:"key_name,omitempty"`
	Billing *KeyBilling `json:"billing,omitempty"`
	Models  *KeyModels  `json:"models,omitempty"`
	Error   string      `json:"error,omitempty"`
}

type KeyBilling struct {
	EffectiveRate *float64 `json:"effective_rate_multiplier,omitempty"`
	ResolvedRate  *float64 `json:"resolved_rate_multiplier,omitempty"`
	GroupRate     *float64 `json:"group_rate_multiplier,omitempty"`
	PeakEnabled   *bool    `json:"peak_rate_enabled,omitempty"`
	Error         string   `json:"error,omitempty"`
}

type KeyModels struct {
	IDs   []string `json:"ids"`
	Error string   `json:"error,omitempty"`
}

// ProbeSub2APIKey reads capabilities for the first usable key in the fresh
// list returned for this account. It does not reveal, cache or return the key.
func (c *Client) ProbeSub2APIKey(ctx context.Context, site model.Site, list KeyList) KeyCapabilities {
	base, err := url.Parse(strings.TrimSpace(site.Domain))
	if site.SystemID() != "sub2api" || site.Disabled || err != nil || base.Hostname() == "" ||
		(base.Scheme != "https" && base.Scheme != "http") || base.User != nil || base.ForceQuery || base.RawQuery != "" || base.Fragment != "" {
		return KeyCapabilities{State: "unavailable", Error: "该站点无法读取调用密钥能力"}
	}
	key, name := selectProbeKey(list, time.Now().Unix())
	if key == "" {
		message := "当前列表没有启用且具有完整值的调用密钥"
		if list.Truncated {
			message = "已读取的密钥列表不完整，当前页没有可用于查询的调用密钥"
		}
		return KeyCapabilities{State: "no_usable_key", Error: message}
	}

	billing := c.probeKeyBilling(ctx, site, key)
	models := c.probeKeyModels(ctx, site, key)
	state := "available"
	switch {
	case billing.Error != "" && models.Error != "":
		state = "unavailable"
	case billing.Error != "" || models.Error != "":
		state = "partial"
	}
	return KeyCapabilities{State: state, KeyName: name, Billing: &billing, Models: &models}
}

func selectProbeKey(list KeyList, now int64) (key, name string) {
	for _, raw := range list.Rows {
		row, _ := raw.(map[string]any)
		expires := number(row["expired_time"])
		if number(row["status"]) != 1 || boolValue(row["masked"]) || (expires > 0 && expires <= float64(now)) {
			continue
		}
		key := stringValue(row["key"])
		if key == "" || strings.ContainsRune(key, '*') || strings.IndexFunc(key, func(r rune) bool { return r < 0x21 || r > 0x7e }) >= 0 {
			continue
		}
		name := stringValue(row["name"])
		if strings.Contains(name, key) {
			name = ""
		}
		return key, name
	}
	return "", ""
}

func (c *Client) probeKeyBilling(ctx context.Context, site model.Site, key string) KeyBilling {
	data, err := c.readKeyProbe(ctx, site, key, "/v1/sub2api/billing?include=group")
	if err != nil {
		return KeyBilling{Error: err.Error()}
	}
	rate := priceNumber(data["effective_rate_multiplier"])
	if data["object"] != "sub2api.key_billing" || data["schema_version"] != float64(1) || data["billing_scope"] != "token" || rate == nil {
		return KeyBilling{Error: "上游返回的计费倍率格式不受支持"}
	}
	result := KeyBilling{EffectiveRate: rate, ResolvedRate: priceNumber(data["resolved_rate_multiplier"]), GroupRate: priceNumber(data["group_rate_multiplier"])}
	if peak, ok := data["peak_rate_enabled"].(bool); ok {
		result.PeakEnabled = &peak
	}
	return result
}

func (c *Client) probeKeyModels(ctx context.Context, site model.Site, key string) KeyModels {
	data, err := c.readKeyProbe(ctx, site, key, "/v1/models")
	if err != nil {
		return KeyModels{Error: err.Error()}
	}
	items, ok := data["data"].([]any)
	if !ok || (data["object"] != nil && data["object"] != "list") {
		return KeyModels{Error: "上游返回的模型列表格式不受支持"}
	}
	ids := make([]string, 0, len(items))
	seen := make(map[string]bool, len(items))
	for _, raw := range items {
		model, _ := raw.(map[string]any)
		id := stringValue(model["id"])
		if id == "" || len(id) > 256 || strings.Contains(id, key) || strings.IndexFunc(id, func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) }) >= 0 {
			return KeyModels{Error: "上游返回的模型标识格式不受支持"}
		}
		if !seen[id] {
			ids = append(ids, id)
			seen[id] = true
		}
	}
	return KeyModels{IDs: ids}
}

func (c *Client) readKeyProbe(ctx context.Context, site model.Site, key, path string) (map[string]any, error) {
	ctx, cancel := context.WithTimeout(ctx, 7*time.Second)
	defer cancel()
	out, status, _, err := c.requestRawWithOptions(ctx, site, nil, http.MethodGet, path, nil, rawRequestOptions{inferenceKey: key})
	switch {
	case status == http.StatusUnauthorized || status == http.StatusForbidden:
		return nil, fmt.Errorf("所选调用密钥无法访问该接口（HTTP %d）", status)
	case status == http.StatusNotFound || status == http.StatusMethodNotAllowed:
		return nil, fmt.Errorf("上游未开放该接口（HTTP %d）", status)
	case status != 0 && status != http.StatusOK:
		return nil, fmt.Errorf("上游查询未成功（HTTP %d）", status)
	case err != nil || out == nil:
		return nil, errors.New("上游查询失败或响应不可读取")
	}
	return out, nil
}
