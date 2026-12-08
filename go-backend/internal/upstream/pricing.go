package upstream

import (
	"context"
	"crypto/sha256"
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
type PricingTier struct {
	MinTokens            *int64   `json:"min_tokens"`
	MaxTokens            *int64   `json:"max_tokens"`
	Base                 Prices   `json:"base"`
	InputMultiplier      *float64 `json:"input_multiplier,omitempty"`
	OutputMultiplier     *float64 `json:"output_multiplier,omitempty"`
	CacheReadMultiplier  *float64 `json:"cache_read_multiplier,omitempty"`
	CacheWriteMultiplier *float64 `json:"cache_write_multiplier,omitempty"`
}
type PricingModel struct {
	Name               string        `json:"name"`
	Unit               string        `json:"unit"`
	Base               Prices        `json:"base"`
	HasLongContext     bool          `json:"has_long_context"`
	LongContextMode    string        `json:"long_context_mode"`
	Tiers              []PricingTier `json:"tiers,omitempty"`
	DynamicSignature   string        `json:"dynamic_signature,omitempty"`
	TimePricingSummary string        `json:"time_pricing_summary,omitempty"`
	Rows               []PricingRow  `json:"rows"`
	Notes              []string      `json:"notes"`
}
type PricingGroup struct {
	ID                string         `json:"id"`
	Name              string         `json:"name"`
	Description       string         `json:"description"`
	DefaultMultiplier *float64       `json:"default_multiplier"`
	UserMultiplier    *float64       `json:"user_multiplier"`
	Multiplier        *float64       `json:"multiplier"`
	PeakSummary       string         `json:"peak_summary,omitempty"`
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
	sort.SliceStable(p.Groups, func(i, j int) bool {
		if p.Groups[i].Name == p.Groups[j].Name {
			return p.Groups[i].ID < p.Groups[j].ID
		}
		return p.Groups[i].Name < p.Groups[j].Name
	})
	for i := range p.Groups {
		sort.SliceStable(p.Groups[i].Models, func(a, b int) bool { return p.Groups[i].Models[a].Name < p.Groups[i].Models[b].Name })
	}
}

func normalizeNewPricing(out map[string]any) (SitePricing, error) {
	p := emptyPricing()
	if out["success"] != true {
		return p, errors.New("New API 拒绝了报价请求，请到原站查看报价设置")
	}
	items, ok := out["data"].([]any)
	if !ok {
		return p, fmt.Errorf("New API 定价格式无效")
	}
	ratios, ratiosKnown := out["group_ratio"].(map[string]any)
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
		rate := priceNumber(ratios[id])
		g := &PricingGroup{ID: id, Name: name, DefaultMultiplier: rate, Multiplier: rate, Models: []PricingModel{}, Notes: []string{}}
		groups[id] = g
		return g
	}
	for id := range ratios {
		if id != "auto" {
			ensure(id)
		}
	}
	for _, item := range items {
		m, ok := item.(map[string]any)
		if !ok || stringValue(m["model_name"]) == "" {
			return p, errors.New("New API 报价缺少模型名称，请到原站核对")
		}
		pm := PricingModel{Name: stringValue(m["model_name"]), Unit: "million_tokens", Notes: []string{}}
		mode := stringValue(m["billing_mode"])
		expr := strings.TrimSpace(stringValue(m["billing_expr"]))
		variants, _ := m["billing_plugin_variants"].([]any)
		if expr != "" || len(variants) > 0 || (mode != "" && mode != "ratio") {
			pm.Unit = "custom"
			pm.HasLongContext = true
			pm.LongContextMode = "dynamic"
			pm.DynamicSignature = newBillingSignature(mode, expr, variants)
			pm.Notes = append(pm.Notes, "上游使用动态计费，单价请查看原站")
		} else if quota := priceNumber(m["quota_type"]); quota != nil && *quota == 1 {
			pm.Unit = "request"
			pm.Base.PerRequest = priceNumber(m["model_price"])
		} else if quota != nil && *quota == 0 {
			pm.Base.Input = priceProduct(priceNumber(m["model_ratio"]), fixedPrice(2))
			pm.Base.Output = priceProduct(pm.Base.Input, priceNumber(m["completion_ratio"]))
			pm.Base.CacheRead = priceProduct(pm.Base.Input, priceNumber(m["cache_ratio"]))
			pm.Base.CacheWrite = priceProduct(pm.Base.Input, priceNumber(m["create_cache_ratio"]))
			pm.Base.ImageInput = priceProduct(pm.Base.Input, priceNumber(m["image_ratio"]))
			pm.Base.AudioInput = priceProduct(pm.Base.Input, priceNumber(m["audio_ratio"]))
			pm.Base.AudioOutput = priceProduct(pm.Base.AudioInput, priceNumber(m["audio_completion_ratio"]))
		} else {
			pm.Unit = "custom"
			pm.Notes = append(pm.Notes, "未提供可识别的计费方式")
		}
		ids := map[string]bool{}
		enabled, _ := m["enable_groups"].([]any)
		if len(enabled) > 0 {
			for _, value := range enabled {
				id := stringValue(value)
				switch id {
				case "", "auto":
				case "all":
					for group := range ratios {
						if group != "auto" {
							ids[group] = true
						}
					}
				default:
					// The pricing response can list a model's other groups even when the user cannot use them.
					if _, visible := ratios[id]; visible || !ratiosKnown {
						ids[id] = true
					}
				}
			}
			if len(ids) == 0 && ratiosKnown {
				continue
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
			m := pm
			m.Rows = []PricingRow{{Label: "标准价", Base: pm.Base, Price: scalePrices(pm.Base, g.Multiplier), Multiplier: g.Multiplier}}
			g.Models = append(g.Models, m)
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

func newBillingSignature(mode, expr string, variants []any) string {
	type rule struct{ Plugin, Mode, Expression string }
	spec := struct {
		Mode, Expression string
		Variants         []rule
	}{Mode: mode, Expression: expr}
	for _, variant := range variants {
		v, ok := variant.(map[string]any)
		if !ok {
			continue
		}
		spec.Variants = append(spec.Variants, rule{stringValue(v["plugin_key"]), stringValue(v["billing_mode"]), strings.TrimSpace(stringValue(v["billing_expr"]))})
	}
	sort.Slice(spec.Variants, func(i, j int) bool {
		a, b := spec.Variants[i], spec.Variants[j]
		if a.Plugin != b.Plugin {
			return a.Plugin < b.Plugin
		}
		if a.Mode != b.Mode {
			return a.Mode < b.Mode
		}
		return a.Expression < b.Expression
	})
	encoded, _ := json.Marshal(spec)
	return fmt.Sprintf("%x", sha256.Sum256(encoded))
}

func subPriceValues(p map[string]any) Prices {
	get := func(k string) *float64 { return priceProduct(priceNumber(p[k]), fixedPrice(1e6)) }
	return Prices{Input: get("input_price"), Output: get("output_price"), CacheRead: get("cache_read_price"), CacheWrite: get("cache_write_price"), CacheWrite1h: get("cache_write_1h_price"), ImageInput: get("image_input_price"), ImageOutput: get("image_output_price"), PerRequest: priceNumber(p["per_request_price"])}
}
func priceTokens(v any) *int64 {
	n := priceNumber(v)
	if n == nil || math.Trunc(*n) != *n || *n >= 1<<63 {
		return nil
	}
	tokens := int64(*n)
	return &tokens
}

func subPricingTier(iv map[string]any, base Prices) PricingTier {
	tier := PricingTier{
		MinTokens: priceTokens(iv["min_tokens"]), MaxTokens: priceTokens(iv["max_tokens"]), Base: base,
		InputMultiplier: priceNumber(iv["input_multiplier"]), OutputMultiplier: priceNumber(iv["output_multiplier"]),
		CacheReadMultiplier: priceNumber(iv["cache_read_multiplier"]), CacheWriteMultiplier: priceNumber(iv["cache_write_multiplier"]),
	}
	override := subPriceValues(iv)
	value := func(base, price, factor *float64) *float64 {
		if price != nil {
			return price
		}
		if scaled := priceProduct(base, factor); scaled != nil {
			return scaled
		}
		return base
	}
	tier.Base.Input = value(base.Input, override.Input, tier.InputMultiplier)
	tier.Base.Output = value(base.Output, override.Output, tier.OutputMultiplier)
	tier.Base.CacheRead = value(base.CacheRead, override.CacheRead, tier.CacheReadMultiplier)
	tier.Base.CacheWrite = value(base.CacheWrite, override.CacheWrite, tier.CacheWriteMultiplier)
	if override.CacheWrite1h == nil {
		override.CacheWrite1h = override.CacheWrite
	}
	tier.Base.CacheWrite1h = value(base.CacheWrite1h, override.CacheWrite1h, tier.CacheWriteMultiplier)
	tier.Base.PerRequest = value(base.PerRequest, override.PerRequest, nil)
	return tier
}

func normalizeSubPricing(data map[string]any, rates map[string]*float64) (SitePricing, error) {
	p := emptyPricing()
	items, ok := data["groups"].([]any)
	if !ok {
		return p, fmt.Errorf("Sub2API 模型分组价格格式无效")
	}
	for _, item := range items {
		g, ok := item.(map[string]any)
		if !ok {
			return p, errors.New("Sub2API 报价缺少分组信息，请到原站核对")
		}
		group := PricingGroup{ID: priceID(g["id"]), Name: stringValue(g["name"]), Description: stringValue(g["description"]), DefaultMultiplier: priceNumber(g["rate_multiplier"]), Models: []PricingModel{}, Notes: []string{}}
		if group.ID == "" {
			return p, errors.New("Sub2API 报价缺少分组编号，请到原站核对")
		}
		if group.Name == "" {
			group.Name = group.ID
		}
		group.Multiplier = group.DefaultMultiplier
		group.UserMultiplier = priceNumber(g["user_rate_multiplier"])
		if rates != nil {
			group.UserMultiplier = rates[group.ID]
		}
		if group.UserMultiplier != nil {
			group.Multiplier = group.UserMultiplier
			group.Notes = append(group.Notes, "已采用所选账号的专属倍率")
		}
		if group.Multiplier == nil {
			group.Notes = append(group.Notes, "上游未提供倍率，分组价格未知")
		}
		if g["subscription_type"] == "subscription" {
			group.Notes = append(group.Notes, "订阅分组：表格为使用单价，不含套餐费用")
		}
		if g["peak_rate_enabled"] == true {
			group.PeakSummary = "高峰 " + priceWindow(g["peak_start"], g["peak_end"], priceNumber(g["peak_rate_multiplier"]))
			group.Notes = append(group.Notes, group.PeakSummary+"。表格另列标准时段价。")
		}
		models, ok := g["models"].([]any)
		if !ok {
			return p, errors.New("Sub2API 报价缺少分组模型列表，请到原站核对")
		}
		for _, value := range models {
			m, ok := value.(map[string]any)
			if !ok || stringValue(m["name"]) == "" {
				return p, errors.New("Sub2API 报价缺少模型名称，请到原站核对")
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
			base := subPriceValues(pricing)
			if pm.Unit == "custom" {
				base = Prices{}
			}
			pm.Base = base
			add := func(label string, base Prices) {
				pm.Rows = append(pm.Rows, PricingRow{Label: label, Base: base, Price: scalePrices(base, rate), Multiplier: rate})
			}
			intervals, _ := pricing["intervals"].([]any)
			longContextEnabled := g["long_context_pricing_enabled"] != false
			standardMin := int64(math.MaxInt64)
			for _, v := range intervals {
				iv, ok := v.(map[string]any)
				if !ok {
					return p, errors.New("Sub2API 报价的长上下文档位格式有误，请到原站核对")
				}
				tier := subPricingTier(iv, base)
				if tier.MinTokens == nil || (iv["max_tokens"] != nil && tier.MaxTokens == nil) {
					return p, errors.New("Sub2API 报价的长上下文档位缺少有效范围，请到原站核对")
				}
				if pm.Unit == "custom" {
					tier.Base = Prices{}
				}
				if *tier.MinTokens < standardMin {
					standardMin, pm.Base = *tier.MinTokens, tier.Base
				}
				if !longContextEnabled {
					continue
				}
				pm.Tiers = append(pm.Tiers, tier)
				label := stringValue(iv["tier_label"])
				if label == "" {
					label = fmt.Sprintf("输入 %v–%v tokens", iv["min_tokens"], iv["max_tokens"])
					if iv["max_tokens"] == nil {
						label = fmt.Sprintf("输入 ≥%v tokens", iv["min_tokens"])
					}
				}
				add(label, tier.Base)
			}
			if len(pm.Tiers) > 0 {
				sort.SliceStable(pm.Tiers, func(i, j int) bool { return *pm.Tiers[i].MinTokens < *pm.Tiers[j].MinTokens })
				pm.HasLongContext = true
				pm.LongContextMode = "whole_tier"
				if m["long_context_basis"] == "marginal" {
					pm.LongContextMode = "marginal"
					pm.Notes = append(pm.Notes, "阶梯按超出部分计价")
				} else {
					pm.Notes = append(pm.Notes, "整次请求按所在档位计价")
				}
			}
			if len(pm.Rows) == 0 {
				label := "标准价"
				if len(intervals) > 0 {
					label = "标准价（长上下文阶梯关闭）"
				}
				add(label, pm.Base)
			}
			if schedule, ok := m["time_pricing"].(map[string]any); ok {
				periods, _ := schedule["periods"].([]any)
				baseRows := append([]PricingRow{}, pm.Rows...)
				var windows []string
				for _, v := range periods {
					period, ok := v.(map[string]any)
					if !ok {
						continue
					}
					factor := priceNumber(period["multiplier"])
					windows = append(windows, priceWindow(period["start_time"], period["end_time"], factor))
					for _, row := range baseRows {
						row.Label += " · " + stringValue(period["start_time"]) + "–" + stringValue(period["end_time"])
						row.Multiplier = priceProduct(row.Multiplier, factor)
						row.Price = scalePrices(row.Price, factor)
						pm.Rows = append(pm.Rows, row)
					}
				}
				zone := stringValue(schedule["timezone"])
				if zone != "" {
					pm.Notes = append(pm.Notes, "分时价格使用 "+zone+" 时区")
				}
				periodLabel := "分时"
				if schedule["weekdays_only"] == true {
					pm.Notes = append(pm.Notes, "分时倍率仅工作日生效")
					periodLabel = "工作日分时"
				}
				if len(windows) > 0 {
					sort.Strings(windows)
					pm.TimePricingSummary = strings.TrimSpace(periodLabel + " " + strings.Join(windows, "、") + " " + zone)
				}
			}
			group.Models = append(group.Models, pm)
		}
		p.Groups = append(p.Groups, group)
	}
	sortPricing(&p)
	return p, nil
}

func priceWindow(start, end any, factor *float64) string {
	window := strings.Trim(stringValue(start)+"–"+stringValue(end), "–")
	if factor != nil {
		window = strings.TrimSpace(window + " ×" + strconv.FormatFloat(*factor, 'f', -1, 64))
	}
	return window
}

func (c *Client) Pricing(ctx context.Context, site model.Site, account *model.Account) (SitePricing, error) {
	return c.pricing(ctx, site, account, false)
}

var errPricingAccountGroups = errors.New("报价与账号可用分组不一致，请登录原站核对账号报价")
var errPricingUserRates = errors.New("上游没有返回完整的账号专属倍率，请到原站核对报价")
var errPricingGroupRates = errors.New("上游没有返回完整的报价分组倍率，请到原站核对报价")

func (c *Client) PricingForMonitor(ctx context.Context, site model.Site, account *model.Account) (SitePricing, error) {
	p, err := c.pricing(ctx, site, account, true)
	if err == nil {
		return p, nil
	}
	if errors.Is(err, errPricingAccountGroups) || errors.Is(err, errPricingUserRates) || errors.Is(err, errPricingGroupRates) {
		return emptyPricing(), err
	}
	var response *HTTPError
	if errors.As(err, &response) {
		switch response.Status {
		case http.StatusUnauthorized, http.StatusForbidden:
			if account != nil {
				return emptyPricing(), fmt.Errorf("登录已过期或没有报价权限（HTTP %d），请重新登录或更新账号凭据", response.Status)
			}
			return emptyPricing(), fmt.Errorf("公开报价请求被拒绝（HTTP %d），请检查原站设置或添加有效账号", response.Status)
		case http.StatusNotFound, http.StatusMethodNotAllowed, http.StatusNotImplemented:
			return emptyPricing(), errors.New("站点没有开放报价接口，请到原站核对设置")
		default:
			return emptyPricing(), fmt.Errorf("报价接口返回 HTTP %d，请稍后重试", response.Status)
		}
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return emptyPricing(), errors.New("读取报价超时，请检查站点连接后重试")
	}
	if account != nil {
		return emptyPricing(), errors.New("账号报价读取失败，请检查站点连接和账号凭据")
	}
	return emptyPricing(), errors.New("公开报价读取失败，请检查站点连接后重试")
}

func (c *Client) pricing(ctx context.Context, site model.Site, account *model.Account, strict bool) (SitePricing, error) {
	p := emptyPricing()
	if site.Disabled {
		return p, fmt.Errorf("站点已停用，请先启用后读取价格")
	}
	path := "/api/pricing"
	if site.SystemID() == "sub2api" {
		path = "/api/v1/model-plaza"
	}
	out, status, err := c.do(ctx, site, account, http.MethodGet, path, nil)
	if err != nil {
		return p, err
	}
	if (status == 404 || status == 405) && site.SystemID() == "sub2api" && account != nil {
		return c.channelPricing(ctx, site, *account, strict)
	}
	if strict && status != http.StatusOK {
		return p, &HTTPError{Status: status}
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
		var rates map[string]*float64
		if strict && account != nil {
			// The model plaza succeeds with default rates when its account-rate lookup fails.
			rates, err = c.subPricingUserRates(ctx, site, *account)
			if err != nil {
				return p, err
			}
		}
		p, err = normalizeSubPricing(data, rates)
	} else {
		if strict && out["success"] == true {
			ratios, ok := out["group_ratio"].(map[string]any)
			if !ok {
				return p, errPricingGroupRates
			}
			for id, rate := range ratios {
				if id != "auto" && priceNumber(rate) == nil {
					return p, errPricingGroupRates
				}
			}
		}
		p, err = normalizeNewPricing(out)
	}
	if err != nil {
		return p, err
	}
	p.Source = siteURL(site, path)
	p.Scope = "public"
	if account != nil {
		if site.SystemID() != "sub2api" {
			if strict {
				if err := c.verifyNewPricingGroups(ctx, site, *account, p.Groups); err != nil {
					return p, err
				}
			}
			// New API publishes the effective account ratio without its default or override.
			for i := range p.Groups {
				p.Groups[i].DefaultMultiplier = nil
			}
		}
		p.Scope = "account"
	}
	p.FetchedAt = time.Now().Format(time.RFC3339)
	p.Warnings = append(p.Warnings, "价格来自上游，按站点计费币种 USD 展示；不含充值折扣，实际扣费以原站账单为准")
	return p, nil
}

func (c *Client) verifyNewPricingGroups(ctx context.Context, site model.Site, account model.Account, groups []PricingGroup) error {
	// Optional authentication on /api/pricing may silently return public prices.
	out, err := c.Request(ctx, site, account, http.MethodGet, "/api/user/self/groups", nil)
	if err != nil {
		return err
	}
	data, ok := out["data"].(map[string]any)
	if !ok || out["success"] != true {
		return errPricingAccountGroups
	}
	rates := map[string]float64{}
	for id, item := range data {
		if id == "auto" {
			continue
		}
		group, _ := item.(map[string]any)
		rate := priceNumber(group["ratio"])
		if rate == nil {
			return errPricingAccountGroups
		}
		rates[id] = *rate
	}
	if len(groups) != len(rates) {
		return errPricingAccountGroups
	}
	for _, group := range groups {
		rate, ok := rates[group.ID]
		if !ok || group.Multiplier == nil || *group.Multiplier != rate {
			return errPricingAccountGroups
		}
	}
	return nil
}

func (c *Client) subPricingUserRates(ctx context.Context, site model.Site, account model.Account) (map[string]*float64, error) {
	out, status, err := c.do(ctx, site, &account, http.MethodGet, "/api/v1/groups/rates", nil)
	if err != nil {
		return nil, err
	}
	payload, err := subData(out, status)
	if err != nil {
		return nil, err
	}
	rates := map[string]*float64{}
	if value, exists := out["data"]; exists && value == nil {
		return rates, nil
	}
	data, ok := payload.(map[string]any)
	if !ok {
		return nil, errPricingUserRates
	}
	for id, value := range data {
		rate := priceNumber(value)
		if rate == nil {
			return nil, errPricingUserRates
		}
		rates[id] = rate
	}
	return rates, nil
}

func (c *Client) channelPricing(ctx context.Context, site model.Site, a model.Account, strict bool) (SitePricing, error) {
	p := emptyPricing()
	const path = "/api/v1/channels/available"
	out, err := c.Request(ctx, site, a, http.MethodGet, path, nil)
	if err != nil {
		return p, err
	}
	channels, ok := out["data"].([]any)
	if !ok {
		return p, fmt.Errorf("上游未提供可用渠道的模型价格")
	}
	rates, rateErr := c.subPricingUserRates(ctx, site, a)
	if strict && rateErr != nil {
		return p, rateErr
	}
	channelRates := map[string]*float64{}
	groups := []any{}
	for _, v := range channels {
		channel, ok := v.(map[string]any)
		if !ok {
			return p, errors.New("Sub2API 可用渠道格式有误，请到原站核对")
		}
		sections, ok := channel["platforms"].([]any)
		if !ok {
			return p, errors.New("Sub2API 可用渠道缺少平台列表，请到原站核对")
		}
		for _, v := range sections {
			section, ok := v.(map[string]any)
			if !ok {
				return p, errors.New("Sub2API 可用渠道缺少平台信息，请到原站核对")
			}
			items, ok := section["groups"].([]any)
			if !ok {
				return p, errors.New("Sub2API 可用渠道缺少分组列表，请到原站核对")
			}
			for _, v := range items {
				g, ok := v.(map[string]any)
				id := priceID(g["id"])
				if !ok || id == "" {
					return p, errors.New("Sub2API 可用渠道缺少分组编号，请到原站核对")
				}
				copy := map[string]any{}
				for k, v := range g {
					copy[k] = v
				}
				channelID := stringValue(channel["name"]) + ":" + stringValue(section["platform"]) + ":" + id
				copy["id"] = channelID
				copy["name"] = stringValue(g["name"]) + " · " + stringValue(channel["name"])
				copy["models"] = section["supported_models"]
				channelRates[channelID] = rates[id]
				groups = append(groups, copy)
			}
		}
	}
	p, err = normalizeSubPricing(map[string]any{"groups": groups}, channelRates)
	if err != nil {
		return p, err
	}
	p.Source = siteURL(site, path)
	p.Scope = "account"
	p.FetchedAt = time.Now().Format(time.RFC3339)
	p.Warnings = append(p.Warnings, "模型广场未开放，展示当前账号可用渠道的报价；不含充值折扣")
	if rateErr != nil {
		p.Warnings = append(p.Warnings, "专属倍率读取失败，当前按默认分组倍率计算")
	}
	return p, nil
}
