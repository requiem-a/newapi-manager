package pricemonitor

import (
	"cmp"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"

	"newapi-manager/internal/upstream"
)

type Change struct {
	At             time.Time `json:"at"`
	SiteID         string    `json:"site_id"`
	SiteLabel      string    `json:"site_label"`
	Kind           string    `json:"kind"`
	Model          string    `json:"model,omitempty"`
	Groups         []string  `json:"groups"`
	HasLongContext bool      `json:"has_long_context"`
	Before         string    `json:"before"`
	After          string    `json:"after"`
}

type modelKey struct {
	group string
	model string
}

type modelQuote struct {
	group string
	upstream.PricingModel
}

type missingModel struct {
	GroupID        string `json:"group_id"`
	Group          string `json:"group"`
	Model          string `json:"model"`
	HasLongContext bool   `json:"has_long_context"`
	MissingCount   int    `json:"missing_count"`
	LastScheduled  uint64 `json:"last_scheduled,omitempty"`
}

func diff(previous snapshot, current upstream.SitePricing, scheduledRun uint64) ([]Change, []Change, []missingModel) {
	var changes, notices []Change
	record := func(change Change, push bool) {
		changes = append(changes, change)
		if push {
			notices = append(notices, change)
		}
	}

	priorGroups := map[string]upstream.PricingGroup{}
	for _, group := range previous.Groups {
		priorGroups[group.ID] = group
	}
	for _, group := range current.Groups {
		if before, ok := priorGroups[group.ID]; ok {
			if old, now := groupDiff(before, group); old != "" {
				record(Change{Kind: "multiplier_changed", Groups: []string{group.Name}, Before: old, After: now}, true)
			}
		}
	}

	oldModels, newModels := indexModels(previous.Groups), indexModels(current.Groups)
	pending := map[modelKey]missingModel{}
	for _, missing := range previous.Missing {
		pending[modelKey{missing.GroupID, missing.Model}] = missing
	}
	for key, quote := range newModels {
		if old, exists := oldModels[key]; exists {
			if old.TimePricingSummary != quote.TimePricingSummary {
				record(quote.change("multiplier_changed", shown(old.TimePricingSummary), shown(quote.TimePricingSummary)), true)
			}
			if longContextChanged(old.PricingModel, quote.PricingModel) {
				before, after := longContextText(old.PricingModel), longContextText(quote.PricingModel)
				if before == after {
					after += "规则已改"
				}
				record(quote.change("long_context_changed", before, after), true)
			}
			if before, after := baseDiff(old.PricingModel, quote.PricingModel); before != "" {
				record(quote.change("price_changed", before, after), true)
			}
			continue
		}
		if _, wasMissing := pending[key]; wasMissing {
			delete(pending, key)
			record(quote.change("model_added", "上次未看到报价", "恢复报价"), false)
		} else {
			record(quote.change("model_added", "无报价", "有报价"), true)
		}
	}
	for key, old := range oldModels {
		if _, exists := newModels[key]; !exists {
			pending[key] = missingModel{GroupID: key.group, Group: old.group, Model: key.model, HasLongContext: old.HasLongContext}
			record(old.change("model_removed", "有报价", "本轮未看到报价"), false)
		}
	}
	var missing []missingModel
	for _, item := range pending {
		if scheduledRun > 0 {
			if item.MissingCount == 1 && item.LastScheduled+1 == scheduledRun {
				notices = append(notices, Change{
					Kind: "model_removed", Model: item.Model, Groups: []string{item.Group},
					HasLongContext: item.HasLongContext, Before: "有报价", After: "连续两次定时巡检未看到报价",
				})
				continue
			}
			item.MissingCount, item.LastScheduled = 1, scheduledRun
		}
		missing = append(missing, item)
	}
	slices.SortFunc(missing, func(a, b missingModel) int {
		return cmp.Or(cmp.Compare(a.GroupID, b.GroupID), cmp.Compare(a.Model, b.Model))
	})
	return mergeChanges(changes), mergeChanges(notices), missing
}

func indexModels(groups []upstream.PricingGroup) map[modelKey]modelQuote {
	out := map[modelKey]modelQuote{}
	for _, group := range groups {
		for _, model := range group.Models {
			out[modelKey{group.ID, model.Name}] = modelQuote{group.Name, model}
		}
	}
	return out
}

func (q modelQuote) change(kind, before, after string) Change {
	return Change{Kind: kind, Model: q.Name, Groups: []string{q.group}, HasLongContext: q.HasLongContext, Before: before, After: after}
}

func mergeChanges(changes []Change) []Change {
	type key struct{ kind, model, before, after string }
	index := map[key]int{}
	merged := make([]Change, 0, len(changes))
	for _, change := range changes {
		if change.Model != "" {
			k := key{change.Kind, change.Model, change.Before, change.After}
			if i, ok := index[k]; ok {
				merged[i].Groups = append(merged[i].Groups, change.Groups...)
				merged[i].HasLongContext = merged[i].HasLongContext || change.HasLongContext
				continue
			}
			index[k] = len(merged)
		}
		merged = append(merged, change)
	}
	for i := range merged {
		slices.Sort(merged[i].Groups)
		merged[i].Groups = slices.Compact(merged[i].Groups)
	}
	slices.SortFunc(merged, func(a, b Change) int {
		return cmp.Or(cmp.Compare(a.Kind, b.Kind), cmp.Compare(a.Model, b.Model),
			slices.Compare(a.Groups, b.Groups), cmp.Compare(a.Before, b.Before), cmp.Compare(a.After, b.After))
	})
	return merged
}

type numberPair struct {
	label         string
	before, after *float64
}

func groupDiff(before, after upstream.PricingGroup) (string, string) {
	vals := []numberPair{
		{"默认倍率", before.DefaultMultiplier, after.DefaultMultiplier},
		{"专属倍率", before.UserMultiplier, after.UserMultiplier},
	}
	old, now := changedNumbers(vals)
	if len(old) == 0 {
		old, now = changedNumbers([]numberPair{{"当前倍率", before.Multiplier, after.Multiplier}})
	}
	if before.PeakSummary != after.PeakSummary {
		old = append(old, "分时 "+shown(before.PeakSummary))
		now = append(now, "分时 "+shown(after.PeakSummary))
	}
	return strings.Join(old, "、"), strings.Join(now, "、")
}

func baseDiff(before, after upstream.PricingModel) (string, string) {
	old, now := changedNumbers(pricePairs(before.Base, after.Base))
	if before.Unit != after.Unit {
		old = append(old, "计价单位 "+unitText(before.Unit))
		now = append(now, "计价单位 "+unitText(after.Unit))
	}
	return strings.Join(old, "、"), strings.Join(now, "、")
}

func pricePairs(before, after upstream.Prices) []numberPair {
	return []numberPair{
		{"输入", before.Input, after.Input}, {"输出", before.Output, after.Output},
		{"缓存读", before.CacheRead, after.CacheRead}, {"缓存写", before.CacheWrite, after.CacheWrite},
		{"缓存写（1 小时）", before.CacheWrite1h, after.CacheWrite1h},
		{"图片输入", before.ImageInput, after.ImageInput}, {"图片输出", before.ImageOutput, after.ImageOutput},
		{"音频输入", before.AudioInput, after.AudioInput}, {"音频输出", before.AudioOutput, after.AudioOutput},
		{"按次", before.PerRequest, after.PerRequest},
	}
}

func changedNumbers(pairs []numberPair) ([]string, []string) {
	var old, now []string
	for _, p := range pairs {
		if numberChanged(p.before, p.after) {
			old = append(old, p.label+" "+showNumber(p.before))
			now = append(now, p.label+" "+showNumber(p.after))
		}
	}
	return old, now
}

func numberChanged(before, after *float64) bool {
	if before == nil || after == nil {
		return before != after
	}
	return math.Abs(*before-*after) >= 1e-6
}

func showNumber(value *float64) string {
	if value == nil {
		return "未公布"
	}
	return strconv.FormatFloat(*value, 'f', -1, 64)
}

func shown(value string) string {
	if value == "" {
		return "无"
	}
	return value
}

func unitText(unit string) string {
	switch unit {
	case "million_tokens":
		return "美元 / 百万 token"
	case "request":
		return "美元 / 次"
	case "custom":
		return "按上游规则"
	default:
		return shown(unit)
	}
}

func longContextChanged(before, after upstream.PricingModel) bool {
	return before.HasLongContext != after.HasLongContext ||
		before.LongContextMode != after.LongContextMode ||
		before.DynamicSignature != after.DynamicSignature ||
		!slices.EqualFunc(before.Tiers, after.Tiers, sameTier)
}

func tierRates(before, after upstream.PricingTier) []numberPair {
	return []numberPair{
		{"输入倍率", before.InputMultiplier, after.InputMultiplier},
		{"输出倍率", before.OutputMultiplier, after.OutputMultiplier},
		{"缓存读倍率", before.CacheReadMultiplier, after.CacheReadMultiplier},
		{"缓存写倍率", before.CacheWriteMultiplier, after.CacheWriteMultiplier},
	}
}

func sameTier(a, b upstream.PricingTier) bool {
	return sameLimit(a.MinTokens, b.MinTokens) && sameLimit(a.MaxTokens, b.MaxTokens) &&
		!slices.ContainsFunc(pricePairs(a.Base, b.Base), func(p numberPair) bool { return numberChanged(p.before, p.after) }) &&
		!slices.ContainsFunc(tierRates(a, b), func(p numberPair) bool { return numberChanged(p.before, p.after) })
}

func sameLimit(a, b *int64) bool {
	if a == nil || b == nil {
		return a == b
	}
	return *a == *b
}

func longContextText(model upstream.PricingModel) string {
	if !model.HasLongContext {
		return "未开启长上下文计费"
	}
	mode := "长上下文阶梯"
	switch model.LongContextMode {
	case "marginal":
		mode = "超出部分按档计费"
	case "whole_tier":
		mode = "整次请求按档计费"
	case "dynamic":
		mode = "动态计费"
	}
	parts := []string{mode}
	for _, tier := range model.Tiers {
		minimum, maximum := "不限", "不限"
		if tier.MinTokens != nil {
			minimum = strconv.FormatInt(*tier.MinTokens, 10)
		}
		if tier.MaxTokens != nil {
			maximum = strconv.FormatInt(*tier.MaxTokens, 10)
		}
		values := []string{minimum + "–" + maximum + " token"}
		for _, p := range append(pricePairs(tier.Base, upstream.Prices{}), tierRates(tier, upstream.PricingTier{})...) {
			if p.before != nil {
				values = append(values, p.label+" "+showNumber(p.before))
			}
		}
		parts = append(parts, strings.Join(values, "，"))
	}
	return strings.Join(parts, " · ")
}
