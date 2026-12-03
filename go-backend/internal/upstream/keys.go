package upstream

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

type KeyList struct {
	Rows       []any
	Total      int
	TotalKnown bool
	Truncated  bool
}
type KeyMutation struct {
	Method, Path string
	Body         any
}

type KeyGroup struct {
	System           string   `json:"system"`
	Value            string   `json:"value"`
	GroupID          int64    `json:"group_id,omitempty"`
	Name             string   `json:"name"`
	Description      string   `json:"description,omitempty"`
	Ratio            any      `json:"ratio,omitempty"`
	Platform         string   `json:"platform,omitempty"`
	RateMultiplier   *float64 `json:"rate_multiplier,omitempty"`
	SubscriptionType string   `json:"subscription_type,omitempty"`
	Selectable       bool     `json:"selectable"`
	DisabledReason   string   `json:"disabled_reason,omitempty"`
}

const maxSafeGroupID = int64(1<<53 - 1)

var ErrKeyGroupsUnsupported = errors.New("key group directory unsupported")

// NotSentError identifies a failure before the key mutation is dispatched.
type NotSentError struct{ Err error }

func (e *NotSentError) Error() string { return e.Err.Error() }
func (e *NotSentError) Unwrap() error { return e.Err }

// CreateKey prepares authentication before the service invalidates its cache
// and checks the current account. The actual mutation is dispatched once.
func (c *Client) CreateKey(ctx context.Context, site model.Site, account model.Account, plan KeyMutation, idempotencyKey string, authorize func(model.Account) error) (map[string]any, error) {
	if plan.Method != http.MethodPost || (site.SystemID() == "sub2api" && plan.Path != "/api/v1/keys") || (site.SystemID() != "sub2api" && plan.Path != "/api/token/") {
		return nil, &NotSentError{Err: errors.New("invalid key creation endpoint")}
	}
	if site.UseProxy && c.rotation != nil {
		if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope == nil || scope.gate != c.rotation {
			var result map[string]any
			err := c.WithRotation(ctx, func(scoped context.Context) error {
				var err error
				result, err = c.CreateKey(scoped, site, account, plan, idempotencyKey, authorize)
				return err
			})
			if err != nil && result["success"] == true {
				result["warning"] = "已确认创建，但原代理出口恢复未完成，请检查代理状态"
				return result, nil
			}
			return result, err
		}
	}
	var out map[string]any
	var status int
	var err error
	if site.SystemID() == "sub2api" {
		if err := validateKeyIdempotencyKey(idempotencyKey); err != nil {
			return nil, &NotSentError{Err: err}
		}
		out, status, err = c.subRequestAuthorized(ctx, site, account, plan.Method, plan.Path, plan.Body, idempotencyKey, authorize)
	} else {
		credential := account
		if isAgentLogin(site, account) {
			entry, prepareErr := c.agentSession(ctx, site, account, false)
			if prepareErr != nil {
				return nil, &NotSentError{Err: prepareErr}
			}
			credential = entry.account
			site, _ = loginEndpoint(site, account)
		}
		if authorize != nil {
			if err := authorize(credential); err != nil {
				return nil, &NotSentError{Err: err}
			}
		}
		out, status, _, err = c.requestRaw(ctx, site, &credential, plan.Method, plan.Path, plan.Body)
	}
	if err != nil {
		return nil, err
	}
	if status < 200 || status >= 300 {
		return nil, &HTTPError{Status: status}
	}
	if site.SystemID() == "sub2api" {
		if _, ok := out["code"].(float64); !ok {
			return nil, errors.New("Sub2API 未返回明确的创建结果")
		}
		data, err := subData(out, status)
		if err != nil {
			return nil, err
		}
		return map[string]any{"success": true, "data": data}, nil
	}
	if success, explicit := out["success"].(bool); explicit {
		if success {
			return out, nil
		}
		return nil, &BusinessError{Message: "上游拒绝创建密钥"}
	}
	return nil, errors.New("上游未返回明确的创建结果")
}

func positiveGroupID(value any) (int64, bool) {
	var id int64
	switch number := value.(type) {
	case float64:
		if math.IsNaN(number) || math.IsInf(number, 0) || math.Trunc(number) != number || number <= 0 || number > float64(maxSafeGroupID) {
			return 0, false
		}
		id = int64(number)
	case float32:
		if math.IsNaN(float64(number)) || math.IsInf(float64(number), 0) || math.Trunc(float64(number)) != float64(number) || number <= 0 || float64(number) > float64(maxSafeGroupID) {
			return 0, false
		}
		id = int64(number)
	case int:
		id = int64(number)
	case int64:
		id = number
	case json.Number:
		parsed, err := strconv.ParseInt(string(number), 10, 64)
		if err != nil {
			return 0, false
		}
		id = parsed
	default:
		return 0, false
	}
	if id <= 0 || id > maxSafeGroupID {
		return 0, false
	}
	return id, true
}

func ParseKeyGroupID(value any) (int64, bool) {
	return positiveGroupID(value)
}

// KeyGroups reads only the user-bindable directory exposed by the active protocol.
func (c *Client) KeyGroups(ctx context.Context, site model.Site, account model.Account) ([]KeyGroup, error) {
	if site.SystemID() == "sub2api" {
		out, err := c.Request(ctx, site, account, http.MethodGet, "/api/v1/groups/available", nil)
		if err != nil {
			var preflight *NotSentError
			var status *HTTPError
			if !errors.As(err, &preflight) && errors.As(err, &status) && (status.Status == 404 || status.Status == 405 || status.Status == 501) {
				return nil, ErrKeyGroupsUnsupported
			}
			return nil, err
		}
		items, ok := out["data"].([]any)
		if !ok {
			return nil, fmt.Errorf("Sub2API 分组目录格式无效")
		}
		groups := make([]KeyGroup, 0, len(items))
		for _, item := range items {
			group, ok := item.(map[string]any)
			if !ok {
				return nil, fmt.Errorf("Sub2API 分组目录项格式无效")
			}
			id, ok := positiveGroupID(group["id"])
			if !ok {
				return nil, fmt.Errorf("Sub2API 分组目录包含无效 ID")
			}
			name := stringValue(group["name"])
			if name == "" {
				return nil, fmt.Errorf("Sub2API 分组目录缺少名称")
			}
			groups = append(groups, KeyGroup{
				System: "sub2api", Value: strconv.FormatInt(id, 10), GroupID: id, Name: name,
				Description: stringValue(group["description"]), Platform: stringValue(group["platform"]),
				RateMultiplier: priceNumber(group["rate_multiplier"]), SubscriptionType: stringValue(group["subscription_type"]),
				Selectable: true,
			})
		}
		sort.Slice(groups, func(i, j int) bool { return groups[i].GroupID < groups[j].GroupID })
		return groups, nil
	}

	out, err := c.Request(ctx, site, account, http.MethodGet, "/api/user/self/groups", nil)
	if err != nil {
		var status *HTTPError
		if errors.As(err, &status) && (status.Status == 404 || status.Status == 405 || status.Status == 501) {
			return nil, ErrKeyGroupsUnsupported
		}
		return nil, err
	}
	if out["success"] != true {
		message := stringValue(out["message"])
		if message == "" {
			message = "New API 分组目录读取失败"
		}
		return nil, &BusinessError{Message: message}
	}
	items, ok := out["data"].(map[string]any)
	if !ok {
		return nil, fmt.Errorf("New API 分组目录格式无效")
	}
	groups := make([]KeyGroup, 0, len(items))
	for value, raw := range items {
		group, ok := raw.(map[string]any)
		if !ok || value == "" {
			return nil, fmt.Errorf("New API 分组目录项格式无效")
		}
		description, _ := group["desc"].(string)
		var ratio any
		if rawRatio, exists := group["ratio"]; exists {
			switch value := rawRatio.(type) {
			case float64:
				if math.IsNaN(value) || math.IsInf(value, 0) {
					return nil, fmt.Errorf("New API 分组倍率无效")
				}
				ratio = value
			case string:
				if value != "auto" {
					return nil, fmt.Errorf("New API 分组倍率无效")
				}
				ratio = value
			default:
				return nil, fmt.Errorf("New API 分组倍率无效")
			}
		}
		name := description
		if name == "" {
			name = value
		}
		groups = append(groups, KeyGroup{System: "newapi", Value: value, Name: name, Description: description, Ratio: ratio, Selectable: true})
	}
	sort.Slice(groups, func(i, j int) bool { return groups[i].Value < groups[j].Value })
	return groups, nil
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
		if math.IsNaN(total) || math.IsInf(total, 0) || total < 0 || math.Trunc(total) != total || total > float64(maxSafeGroupID) {
			return KeyList{}, fmt.Errorf("密钥列表总数无效")
		}
		list.Total = int(total)
		list.TotalKnown = true
	}
	list.Truncated = list.Total > len(arr) || (!list.TotalKnown && len(arr) >= 100)
	for _, value := range arr {
		if item, ok := value.(map[string]any); ok {
			list.Rows = append(list.Rows, keyRow(site, item))
		}
	}
	return list, nil
}

func keyRow(site model.Site, t map[string]any) map[string]any {
	key := stringValue(t["key"])
	r := map[string]any{"id": t["id"], "name": stringValue(t["name"]), "key": key, "masked": key == "" || strings.Contains(key, "*"), "status": t["status"], "model_limits_enabled": boolValue(t["model_limits_enabled"]), "model_limits": stringValue(t["model_limits"]), "allow_ips": stringValue(t["allow_ips"])}
	if site.SystemID() == "sub2api" {
		if raw, exists := t["group_id"]; exists {
			if raw == nil {
				r["group_id"] = nil
			} else if id, ok := positiveGroupID(raw); ok {
				r["group_id"] = id
			}
		} else if group, ok := t["group"].(map[string]any); ok {
			if id, ok := positiveGroupID(group["id"]); ok {
				r["group_id"] = id
			}
		}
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
	if group, ok := t["group"].(string); ok {
		r["group"], r["group_key"] = group, group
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
	_, hasGroup := req["group"]
	rawGroupID, hasGroupID := req["group_id"]
	if hasGroup && hasGroupID {
		return KeyMutation{}, fmt.Errorf("不能同时提交 group 和 group_id")
	}
	unlimited := true
	if raw, exists := req["unlimited_quota"]; exists {
		var ok bool
		unlimited, ok = raw.(bool)
		if !ok {
			return KeyMutation{}, fmt.Errorf("unlimited_quota 必须是布尔值")
		}
	}
	quota, validQuota := keyRequestNumber(req, "remain_quota", 0)
	if !validQuota || quota < 0 {
		return KeyMutation{}, fmt.Errorf("额度必须是非负数")
	}
	expired, validExpiry := keyRequestNumber(req, "expired_time", -1)
	if !validExpiry || math.Trunc(expired) != expired || expired < -1 || expired > float64(maxSafeGroupID) {
		return KeyMutation{}, fmt.Errorf("有效期必须是有效的整数时间戳")
	}
	if site.SystemID() == "sub2api" {
		if hasGroup {
			return KeyMutation{}, fmt.Errorf("Sub2API 创建只能使用 group_id")
		}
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
		if hasGroupID && rawGroupID != nil {
			groupID, ok := positiveGroupID(rawGroupID)
			if !ok {
				return KeyMutation{}, fmt.Errorf("Sub2API group_id 必须是正整数且处于安全整数范围")
			}
			body["group_id"] = groupID
		}
		return KeyMutation{Method: http.MethodPost, Path: base, Body: body}, nil
	}
	if hasGroupID {
		return KeyMutation{}, fmt.Errorf("New API 创建只能使用 group")
	}
	group, hasGroup := req["group"]
	if hasGroup {
		if _, ok := group.(string); !ok {
			return KeyMutation{}, fmt.Errorf("New API group 必须是字符串")
		}
	}
	unit := site.QuotaPerUnit
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	body := map[string]any{"name": name, "remain_quota": 0, "expired_time": -1, "unlimited_quota": unlimited, "model_limits_enabled": false, "model_limits": "", "allow_ips": "", "group": stringValue(group)}
	if !unlimited {
		converted := quota * float64(unit)
		if math.IsInf(converted, 0) || converted >= float64(math.MaxInt64) {
			return KeyMutation{}, fmt.Errorf("额度超出支持范围")
		}
		body["remain_quota"] = int64(converted)
	}
	body["expired_time"] = int64(expired)
	return KeyMutation{Method: http.MethodPost, Path: base, Body: body}, nil
}

func keyRequestNumber(req map[string]any, field string, fallback float64) (float64, bool) {
	raw, exists := req[field]
	if !exists {
		return fallback, true
	}
	var value float64
	switch n := raw.(type) {
	case float64:
		value = n
	case float32:
		value = float64(n)
	case int:
		value = float64(n)
	case int64:
		value = float64(n)
	case json.Number:
		var err error
		value, err = n.Float64()
		if err != nil {
			return 0, false
		}
	default:
		return 0, false
	}
	return value, !math.IsNaN(value) && !math.IsInf(value, 0)
}
