package upstream

import (
	"context"
	"fmt"
	"math"
	"net/http"
	"sort"
	"strconv"
	"time"

	"newapi-manager/internal/model"
)

// Prices are USD per million tokens, except PerRequest (USD per declared unit).
// Nil means the upstream did not publish this price; a non-nil zero is free.
type Prices struct {
	Input        *float64 `json:"input"`
	Output       *float64 `json:"output"`
	CacheRead    *float64 `json:"cache_read"`
	CacheWrite   *float64 `json:"cache_write"`
	CacheWrite1h *float64 `json:"cache_write_1h"`
	ImageInput   *float64 `json:"image_input"`
	ImageOutput  *float64 `json:"image_output"`
	AudioInput   *float64 `json:"audio_input"`
	AudioOutput  *float64 `json:"audio_output"`
	PerRequest   *float64 `json:"per_request"`
}
type PricingRow struct {
	Label      string   `json:"label"`
	Base       Prices   `json:"base"`
	Price      Prices   `json:"price"`
	Multiplier *float64 `json:"multiplier"`
}
type PricingModel struct {
	Name  string       `json:"name"`
	Unit  string       `json:"unit"`
	Rows  []PricingRow `json:"rows"`
	Notes []string     `json:"notes"`
}
type PricingGroup struct {
	ID                string         `json:"id"`
	Name              string         `json:"name"`
	Description       string         `json:"description"`
	DefaultMultiplier *float64       `json:"default_multiplier"`
	Multiplier        *float64       `json:"multiplier"`
	Models            []PricingModel `json:"models"`
	Notes             []string       `json:"notes"`
}
type SitePricing struct {
	Groups    []PricingGroup `json:"groups"`
	Source    string         `json:"source"`
	Scope     string         `json:"scope"`
	FetchedAt string         `json:"fetched_at"`
	Warnings  []string       `json:"warnings"`
}

func priceNumber(v any) *float64 {
	n, ok := v.(float64)
	if !ok || math.IsNaN(n) || math.IsInf(n, 0) || n < 0 {
		return nil
	}
	return &n
}
func priceProduct(a, b *float64) *float64 {
	if a == nil || b == nil {
		return nil
	}
	v := *a * *b
	if math.IsInf(v, 0) || math.IsNaN(v) {
		return nil
	}
	return &v
}
func fixedPrice(n float64) *float64 { return &n }
func scalePrices(p Prices, n *float64) Prices {
	return Prices{Input: priceProduct(p.Input, n), Output: priceProduct(p.Output, n), CacheRead: priceProduct(p.CacheRead, n), CacheWrite: priceProduct(p.CacheWrite, n), CacheWrite1h: priceProduct(p.CacheWrite1h, n), ImageInput: priceProduct(p.ImageInput, n), ImageOutput: priceProduct(p.ImageOutput, n), AudioInput: priceProduct(p.AudioInput, n), AudioOutput: priceProduct(p.AudioOutput, n), PerRequest: priceProduct(p.PerRequest, n)}
}
func priceID(v any) string {
	if n, ok := v.(float64); ok {
		return strconv.FormatFloat(n, 'f', -1, 64)
	}
	return stringValue(v)
}
func emptyPricing() SitePricing { return SitePricing{Groups: []PricingGroup{}, Warnings: []string{}} }
func sortPricing(p *SitePricing) {
	sort.SliceStable(p.Groups, func(i, j int) bool { return p.Groups[i].Name < p.Groups[j].Name })
	for i := range p.Groups {
		sort.SliceStable(p.Groups[i].Models, func(a, b int) bool { return p.Groups[i].Models[a].Name < p.Groups[i].Models[b].Name })
	}
}

func normalizeNewPricing(out map[string]any) (SitePricing, error) {
	p := emptyPricing()
	if out["success"] != true {
		return p, fmt.Errorf("New API 定价查询失败：%s", stringValue(out["message"]))
	}
	items, ok := out["data"].([]any)
	if !ok {
		return p, fmt.Errorf("New API 定价格式无效")
	}
	ratios, _ := out["group_ratio"].(map[string]any)
	labels, _ := out["usable_group"].(map[string]any)
	groups := map[string]*PricingGroup{}
	ensure := func(id string) *PricingGroup {
		if g := groups[id]; g != nil {
			return g
		}
		name := id
		if s := stringValue(labels[id]); s != "" && s != id {
			name = id + " · " + s
		}
		g := &PricingGroup{ID: id, Name: name, Multiplier: priceNumber(ratios[id]), Models: []PricingModel{}, Notes: []string{}}
		groups[id] = g
		return g
	}
	for id := range ratios {
		ensure(id)
	}
	for _, item := range items {
		m, ok := item.(map[string]any)
		if !ok || stringValue(m["model_name"]) == "" {
			continue
		}
		pm := PricingModel{Name: stringValue(m["model_name"]), Unit: "million_tokens", Notes: []string{}}
		base := Prices{}
		if stringValue(m["billing_expr"]) != "" || lenAny(m["billing_plugin_variants"]) > 0 || (stringValue(m["billing_mode"]) != "" && m["billing_mode"] != "ratio") {
			pm.Unit = "custom"
			pm.Notes = append(pm.Notes, "上游使用动态计费，单价请查看原站")
		} else if quota := priceNumber(m["quota_type"]); quota != nil && *quota == 1 {
			pm.Unit = "request"
			base.PerRequest = priceNumber(m["model_price"])
		} else if quota != nil && *quota == 0 {
			base.Input = priceProduct(priceNumber(m["model_ratio"]), fixedPrice(2))
			base.Output = priceProduct(base.Input, priceNumber(m["completion_ratio"]))
			base.CacheRead = priceProduct(base.Input, priceNumber(m["cache_ratio"]))
			base.CacheWrite = priceProduct(base.Input, priceNumber(m["create_cache_ratio"]))
			base.ImageInput = priceProduct(base.Input, priceNumber(m["image_ratio"]))
			base.AudioInput = priceProduct(base.Input, priceNumber(m["audio_ratio"]))
			base.AudioOutput = priceProduct(base.AudioInput, priceNumber(m["audio_completion_ratio"]))
		} else {
			pm.Unit = "custom"
			pm.Notes = append(pm.Notes, "未提供可识别的计费方式")
		}
		ids := map[string]bool{}
		if enabled, ok := m["enable_groups"].([]any); ok {
			for _, value := range enabled {
				if id, ok := value.(string); ok {
					if id == "all" {
						for group := range ratios {
							ids[group] = true
						}
					} else {
						ids[id] = true
					}
				}
			}
		}
		if len(ids) == 0 {
			ids["__unspecified__"] = true
		}
		for id := range ids {
			g := ensure(id)
			if id == "__unspecified__" {
				g.Name = "分组未公布"
			}
			row := pm
			row.Rows = []PricingRow{{Label: "标准价", Base: base, Price: scalePrices(base, g.Multiplier), Multiplier: g.Multiplier}}
			g.Models = append(g.Models, row)
		}
	}
	for _, g := range groups {
		if g.Multiplier == nil {
			g.Notes = append(g.Notes, "上游未提供该组倍率，分组价格未知")
		}
		p.Groups = append(p.Groups, *g)
	}
	sortPricing(&p)
	return p, nil
}

func lenAny(v any) int { a, _ := v.([]any); return len(a) }
func subPriceValues(p map[string]any) Prices {
	get := func(k string) *float64 { return priceProduct(priceNumber(p[k]), fixedPrice(1e6)) }
	return Prices{Input: get("input_price"), Output: get("output_price"), CacheRead: get("cache_read_price"), CacheWrite: get("cache_write_price"), CacheWrite1h: get("cache_write_1h_price"), ImageInput: get("image_input_price"), ImageOutput: get("image_output_price"), PerRequest: priceNumber(p["per_request_price"])}
}
func intervalPrices(iv, base map[string]any) map[string]any {
	out := map[string]any{}
	for k, v := range base {
		out[k] = v
	}
	for _, k := range []string{"input", "output", "cache_read", "cache_write"} {
		if n := priceNumber(iv[k+"_price"]); n != nil {
			out[k+"_price"] = *n
		} else if factor := priceNumber(iv[k+"_multiplier"]); factor != nil {
			if n := priceProduct(priceNumber(base[k+"_price"]), factor); n != nil {
				out[k+"_price"] = *n
			}
		}
	}
	if n := priceNumber(iv["cache_write_1h_price"]); n != nil {
		out["cache_write_1h_price"] = *n
	} else if n := priceNumber(iv["cache_write_price"]); n != nil {
		out["cache_write_1h_price"] = *n
	} else if n := priceProduct(priceNumber(base["cache_write_1h_price"]), priceNumber(iv["cache_write_multiplier"])); n != nil {
		out["cache_write_1h_price"] = *n
	}
	if n := priceNumber(iv["per_request_price"]); n != nil {
		out["per_request_price"] = *n
	}
	return out
}

func normalizeSubPricing(data map[string]any) (SitePricing, error) {
	p := emptyPricing()
	items, ok := data["groups"].([]any)
	if !ok {
		return p, fmt.Errorf("Sub2API 模型分组价格格式无效")
	}
	for _, item := range items {
		g, ok := item.(map[string]any)
		if !ok {
			continue
		}
		group := PricingGroup{ID: priceID(g["id"]), Name: stringValue(g["name"]), Description: stringValue(g["description"]), DefaultMultiplier: priceNumber(g["rate_multiplier"]), Multiplier: priceNumber(g["rate_multiplier"]), Models: []PricingModel{}, Notes: []string{}}
		if group.ID == "" {
			continue
		}
		if group.Name == "" {
			group.Name = group.ID
		}
		if user := priceNumber(g["user_rate_multiplier"]); user != nil {
			group.Multiplier = user
			group.Notes = append(group.Notes, "已采用所选账号的专属倍率")
		}
		if group.Multiplier == nil {
			group.Notes = append(group.Notes, "上游未提供倍率，分组价格未知")
		}
		if g["subscription_type"] == "subscription" {
			group.Notes = append(group.Notes, "订阅分组：表格为使用单价，不含套餐费用")
		}
		if g["peak_rate_enabled"] == true {
			group.Notes = append(group.Notes, fmt.Sprintf("高峰 %s–%s 额外倍率 %v；下表为标准时段价", stringValue(g["peak_start"]), stringValue(g["peak_end"]), g["peak_rate_multiplier"]))
		}
		models, _ := g["models"].([]any)
		for _, value := range models {
			m, ok := value.(map[string]any)
			if !ok || stringValue(m["name"]) == "" {
				continue
			}
			pm := PricingModel{Name: stringValue(m["name"]), Unit: "million_tokens", Notes: []string{}, Rows: []PricingRow{}}
			pricing, _ := m["pricing"].(map[string]any)
			rate := group.Multiplier
			mode := stringValue(pricing["billing_mode"])
			switch mode {
			case "token":
			case "image":
				pm.Unit = "image"
				if g["image_rate_independent"] == true {
					rate = priceNumber(g["image_rate_multiplier"])
					pm.Notes = append(pm.Notes, "使用图片独立倍率")
				}
			case "per_request":
				pm.Unit = "request"
			case "video":
				pm.Unit = "request"
				if g["video_rate_independent"] == true {
					rate = priceNumber(g["video_rate_multiplier"])
					pm.Notes = append(pm.Notes, "使用视频独立倍率")
				}
			default:
				pm.Unit = "custom"
				pm.Notes = append(pm.Notes, "上游未提供可识别的站点价格")
			}
			if m["long_context_basis"] == "marginal" {
				pm.Notes = append(pm.Notes, "阶梯按超出部分计价")
			} else if lenAny(pricing["intervals"]) > 0 {
				pm.Notes = append(pm.Notes, "整次请求按所在档位计价")
			}
			if effort, ok := pricing["reasoning_effort_multipliers"].(map[string]any); ok {
				keys := make([]string, 0, len(effort))
				for k := range effort {
					keys = append(keys, k)
				}
				sort.Strings(keys)
				for _, k := range keys {
					pm.Notes = append(pm.Notes, fmt.Sprintf("推理 %s 额外倍率 %v", k, effort[k]))
				}
			}
			add := func(label string, values map[string]any) {
				base := subPriceValues(values)
				if pm.Unit == "custom" {
					base = Prices{}
				}
				pm.Rows = append(pm.Rows, PricingRow{Label: label, Base: base, Price: scalePrices(base, rate), Multiplier: rate})
			}
			intervals, _ := pricing["intervals"].([]any)
			if g["long_context_pricing_enabled"] != false && len(intervals) > 0 {
				for _, v := range intervals {
					iv, ok := v.(map[string]any)
					if !ok {
						continue
					}
					label := stringValue(iv["tier_label"])
					if label == "" {
						label = fmt.Sprintf("输入 %v–%v tokens", iv["min_tokens"], iv["max_tokens"])
						if iv["max_tokens"] == nil {
							label = fmt.Sprintf("输入 ≥%v tokens", iv["min_tokens"])
						}
					}
					add(label, intervalPrices(iv, pricing))
				}
			} else if len(intervals) > 0 {
				if iv, ok := intervals[0].(map[string]any); ok {
					add("标准价（长上下文阶梯关闭）", intervalPrices(iv, pricing))
				}
			}
			if len(pm.Rows) == 0 {
				add("标准价", pricing)
			}
			if schedule, ok := m["time_pricing"].(map[string]any); ok {
				periods, _ := schedule["periods"].([]any)
				baseRows := append([]PricingRow{}, pm.Rows...)
				for _, v := range periods {
					period, ok := v.(map[string]any)
					if !ok {
						continue
					}
					factor := priceNumber(period["multiplier"])
					for _, row := range baseRows {
						row.Label += " · " + stringValue(period["start_time"]) + "–" + stringValue(period["end_time"])
						row.Multiplier = priceProduct(row.Multiplier, factor)
						row.Price = scalePrices(row.Price, factor)
						pm.Rows = append(pm.Rows, row)
					}
				}
				pm.Notes = append(pm.Notes, "分时价格时区："+stringValue(schedule["timezone"]))
				if schedule["weekdays_only"] == true {
					pm.Notes = append(pm.Notes, "分时倍率仅工作日生效")
				}
			}
			group.Models = append(group.Models, pm)
		}
		p.Groups = append(p.Groups, group)
	}
	sortPricing(&p)
	return p, nil
}

func (c *Client) Pricing(ctx context.Context, site model.Site, account *model.Account) (SitePricing, error) {
	p := emptyPricing()
	if site.Disabled {
		return p, fmt.Errorf("站点已停用，请先启用后读取价格")
	}
	path := "/api/pricing"
	if site.SystemID() == "sub2api" {
		path = "/api/v1/model-plaza"
	}
	get := func(path string) (map[string]any, int, error) {
		return c.do(ctx, site, account, http.MethodGet, path, nil)
	}
	out, status, err := get(path)
	if err != nil {
		return p, err
	}
	if (status == 404 || status == 405) && site.SystemID() == "sub2api" && account != nil {
		return c.channelPricing(ctx, site, *account)
	}
	if status == 401 || status == 403 {
		return p, fmt.Errorf("上游价格需登录或凭据已失效，请选择有效账号；HTTP %d", status)
	}
	if status == 404 || status == 405 {
		return p, fmt.Errorf("上游未开放该价格接口；可选择账号重试，或到原站查看")
	}
	if status != 200 {
		return p, &HTTPError{Status: status}
	}
	if site.SystemID() == "sub2api" {
		payload, e := subData(out, status)
		if e != nil {
			return p, e
		}
		data, _ := payload.(map[string]any)
		p, err = normalizeSubPricing(data)
	} else {
		p, err = normalizeNewPricing(out)
	}
	if err != nil {
		return p, err
	}
	p.Source = siteURL(site, path)
	p.Scope = "public"
	if account != nil {
		p.Scope = "account"
	}
	p.FetchedAt = time.Now().Format(time.RFC3339)
	p.Warnings = append(p.Warnings, "价格来自上游，按站点计费币种 USD 展示；不含充值折扣，实际扣费以原站账单为准")
	return p, nil
}

func (c *Client) channelPricing(ctx context.Context, site model.Site, a model.Account) (SitePricing, error) {
	p := emptyPricing()
	out, err := c.Request(ctx, site, a, http.MethodGet, "/api/v1/channels/available", nil)
	if err != nil {
		return p, err
	}
	channels, ok := out["data"].([]any)
	if !ok {
		return p, fmt.Errorf("上游未提供可用渠道的模型价格")
	}
	rates := map[string]any{}
	rateResponse, rateErr := c.Request(ctx, site, a, http.MethodGet, "/api/v1/groups/rates", nil)
	if rateErr == nil {
		rates, _ = rateResponse["data"].(map[string]any)
	}
	groups := []any{}
	for _, v := range channels {
		channel, ok := v.(map[string]any)
		if !ok {
			continue
		}
		sections, _ := channel["platforms"].([]any)
		for _, v := range sections {
			section, ok := v.(map[string]any)
			if !ok {
				continue
			}
			items, _ := section["groups"].([]any)
			for _, v := range items {
				g, ok := v.(map[string]any)
				if !ok {
					continue
				}
				copy := map[string]any{}
				for k, v := range g {
					copy[k] = v
				}
				copy["id"] = stringValue(channel["name"]) + ":" + stringValue(section["platform"]) + ":" + priceID(g["id"])
				copy["name"] = stringValue(g["name"]) + " · " + stringValue(channel["name"])
				copy["models"] = section["supported_models"]
				if rate := rates[priceID(g["id"])]; rate != nil {
					copy["user_rate_multiplier"] = rate
				}
				groups = append(groups, copy)
			}
		}
	}
	p, err = normalizeSubPricing(map[string]any{"groups": groups})
	if err != nil {
		return p, err
	}
	p.Source = siteURL(site, "/api/v1/channels/available")
	p.Scope = "account"
	p.FetchedAt = time.Now().Format(time.RFC3339)
	p.Warnings = append(p.Warnings, "模型广场未开放，展示当前账号可用渠道的报价；不含充值折扣")
	if rateErr != nil {
		p.Warnings = append(p.Warnings, "专属倍率读取失败，当前按默认分组倍率计算")
	}
	return p, nil
}
