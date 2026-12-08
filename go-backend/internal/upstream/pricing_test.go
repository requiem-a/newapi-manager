package upstream

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func decodePriceFixture(t *testing.T, raw string) map[string]any {
	t.Helper()
	var out map[string]any
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestSubPricingPublicAndAccountFallback(t *testing.T) {
	var modelPlazaCalls, channelCalls int
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" {
			t.Fatal("pricing must not write upstream")
		}
		switch r.URL.Path {
		case "/api/v1/model-plaza":
			modelPlazaCalls++
			w.WriteHeader(404)
		case "/api/v1/auth/me":
			if r.Header.Get("Authorization") != "Bearer session" || r.Header.Get("New-Api-User") != "" {
				t.Error("wrong credential")
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{"id": 7}})
		case "/api/v1/channels/available":
			channelCalls++
			w.Header().Set("Content-Type", "application/json")
			w.Write([]byte(`{"code":0,"data":[{"name":"channel","platforms":[{"platform":"openai","groups":[{"id":4,"name":"VIP","rate_multiplier":2}],"supported_models":[{"name":"text","pricing":{"billing_mode":"token","input_price":0.000002}}]}]}]}`))
		case "/api/v1/groups/rates":
			w.Write([]byte(`{"code":0,"data":{"4":0.25}}`))
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
	}))
	defer fake.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: fake.URL}
	if _, err := c.Pricing(context.Background(), site, nil); err == nil {
		t.Fatal("missing public API should be explicit")
	}
	if channelCalls != 0 {
		t.Fatal("public request used private fallback")
	}
	a := model.Account{Auth: "session", UserID: "7", UpstreamSessionToken: "session"}
	p, err := c.Pricing(context.Background(), site, &a)
	if err != nil {
		t.Fatal(err)
	}
	if p.Scope != "account" || len(p.Groups) != 1 || *p.Groups[0].Models[0].Rows[0].Price.Input != 0.5 || modelPlazaCalls != 2 || channelCalls != 1 {
		t.Fatalf("unexpected pricing %+v", p)
	}
}

func TestSubPricingTimeWindowsKeepBaseAndApplyTimeFactor(t *testing.T) {
	p, err := normalizeSubPricing(decodePriceFixture(t, `{"groups":[{"id":1,"name":"g","rate_multiplier":0.5,"peak_rate_enabled":true,"peak_start":"18:00","peak_end":"22:00","peak_rate_multiplier":1.25,"models":[{"name":"text","pricing":{"billing_mode":"token","input_price":0.000002},"time_pricing":{"timezone":"Asia/Shanghai","weekdays_only":true,"periods":[{"start_time":"08:00","end_time":"12:00","multiplier":2}]}}]}]}`), nil)
	if err != nil {
		t.Fatal(err)
	}
	rows := p.Groups[0].Models[0].Rows
	if len(rows) != 2 || *rows[0].Price.Input != 1 || *rows[1].Price.Input != 2 || *rows[1].Base.Input != 2 {
		t.Fatal(rows)
	}
	if group, model := p.Groups[0], p.Groups[0].Models[0]; group.PeakSummary != "高峰 18:00–22:00 ×1.25" || model.TimePricingSummary != "工作日分时 08:00–12:00 ×2 Asia/Shanghai" {
		t.Fatal(group.PeakSummary, model.TimePricingSummary)
	}
}

func TestNewAPIPricingAppliesGroupAndPreservesMissingAndZero(t *testing.T) {
	out := decodePriceFixture(t, `{"success":true,"group_ratio":{"default":1,"vip":0.5},"usable_group":{"default":"普通","vip":"VIP"},"data":[{"model_name":"text","quota_type":0,"model_ratio":1.5,"completion_ratio":4,"cache_ratio":0,"enable_groups":["vip"]},{"model_name":"image","quota_type":1,"model_price":0.04,"enable_groups":["all"]}]}`)
	price, err := normalizeNewPricing(out)
	if err != nil {
		t.Fatal(err)
	}
	if len(price.Groups) != 2 {
		t.Fatal(price)
	}
	var vip PricingGroup
	for _, g := range price.Groups {
		if g.ID == "vip" {
			vip = g
		}
	}
	if len(vip.Models) != 2 || vip.DefaultMultiplier == nil || *vip.DefaultMultiplier != 0.5 || vip.UserMultiplier != nil {
		t.Fatal(vip)
	}
	row := vip.Models[1].Rows[0]
	if vip.Models[1].Name != "text" {
		t.Fatal(vip.Models)
	}
	if row.Base.Input == nil || *row.Base.Input != 3 || row.Price.Input == nil || *row.Price.Input != 1.5 || *row.Price.Output != 6 {
		t.Fatal(row)
	}
	if model := vip.Models[1]; model.Base.Input == nil || *model.Base.Input != 3 || model.HasLongContext {
		t.Fatal(model)
	}
	if row.Price.CacheRead == nil || *row.Price.CacheRead != 0 || row.Price.CacheWrite != nil {
		t.Fatal("missing and zero conflated")
	}
}

func TestSubPricingUsesUserRateIntervalsAndIndependentImageRate(t *testing.T) {
	out := decodePriceFixture(t, `{"groups":[{"id":5,"name":"VIP","rate_multiplier":2,"user_rate_multiplier":0.5,"image_rate_independent":true,"image_rate_multiplier":0.2,"long_context_pricing_enabled":true,"models":[{"name":"text","pricing":{"billing_mode":"token","input_price":0.000002,"output_price":0.000006,"intervals":[{"min_tokens":0,"max_tokens":1000},{"min_tokens":1000,"input_multiplier":2,"output_multiplier":3}]}},{"name":"image","pricing":{"billing_mode":"image","per_request_price":0.1}}]}]}`)
	price, err := normalizeSubPricing(out, nil)
	if err != nil {
		t.Fatal(err)
	}
	g := price.Groups[0]
	if *g.Multiplier != 0.5 || *g.DefaultMultiplier != 2 || g.UserMultiplier == nil || *g.UserMultiplier != 0.5 {
		t.Fatal(g)
	}
	for _, m := range g.Models {
		if m.Name == "text" {
			if len(m.Rows) != 2 || *m.Rows[1].Price.Input != 2 || *m.Rows[1].Price.Output != 9 {
				t.Fatal(m)
			}
			if !m.HasLongContext || m.LongContextMode != "whole_tier" || len(m.Tiers) != 2 || *m.Base.Input != 2 {
				t.Fatal(m)
			}
			if tier := m.Tiers[1]; *tier.MinTokens != 1000 || tier.MaxTokens != nil || *tier.InputMultiplier != 2 || *tier.Base.Output != 18 {
				t.Fatal(tier)
			}
		} else if m.Rows[0].Price.PerRequest == nil || *m.Rows[0].Price.PerRequest < 0.019999 || *m.Rows[0].Price.PerRequest > 0.020001 {
			t.Fatal(m)
		}
	}
}

func TestPricingRejectsWrongEnvelopeAndDoesNotInventDynamicPrices(t *testing.T) {
	if _, err := normalizeNewPricing(decodePriceFixture(t, `{"success":"true","data":[]}`)); err == nil {
		t.Fatal("string success accepted")
	}
	p, err := normalizeNewPricing(decodePriceFixture(t, `{"success":true,"group_ratio":{"default":1},"data":[{"model_name":"dynamic","billing_expr":"custom()","model_ratio":1,"completion_ratio":2,"enable_groups":["default"]}]}`))
	if err != nil {
		t.Fatal(err)
	}
	m := p.Groups[0].Models[0]
	if m.Rows[0].Price.Input != nil || !m.HasLongContext || m.LongContextMode != "dynamic" || m.DynamicSignature == "" {
		t.Fatal("dynamic price guessed")
	}
}

func TestNewPricingPluginRuleChangesHaveStableSignatures(t *testing.T) {
	parse := func(variants string) PricingModel {
		t.Helper()
		raw := `{"success":true,"group_ratio":{"default":1},"data":[{"model_name":"plugin","enable_groups":["default"],"billing_plugin_variants":` + variants + `}]}`
		p, err := normalizeNewPricing(decodePriceFixture(t, raw))
		if err != nil {
			t.Fatal(err)
		}
		return p.Groups[0].Models[0]
	}
	first := parse(`[{"plugin_key":"a","billing_mode":"tiered_expr","billing_expr":"x*2"},{"plugin_key":"b","billing_mode":"ratio"}]`)
	same := parse(`[{"plugin_key":"b","billing_mode":"ratio"},{"plugin_key":"a","billing_mode":"tiered_expr","billing_expr":"x*2","icon":"updated"}]`)
	changed := parse(`[{"plugin_key":"a","billing_mode":"tiered_expr","billing_expr":"x*3"},{"plugin_key":"b","billing_mode":"ratio"}]`)
	if !first.HasLongContext || first.LongContextMode != "dynamic" || first.DynamicSignature == "" || first.DynamicSignature != same.DynamicSignature || first.DynamicSignature == changed.DynamicSignature {
		t.Fatalf("unexpected billing rule signatures: %q, %q, %q", first.DynamicSignature, same.DynamicSignature, changed.DynamicSignature)
	}
}

func TestSubPricingLongContextToggleKeepsStandardPrice(t *testing.T) {
	fixture := `{"groups":[{"id":1,"rate_multiplier":1,"long_context_pricing_enabled":%s,"models":[{"name":"test-model","long_context_basis":"marginal","pricing":{"billing_mode":"token","intervals":[{"min_tokens":1000,"input_price":0.000005},{"min_tokens":0,"max_tokens":1000,"input_price":0.000001}]}}]}]}`
	for _, enabled := range []bool{true, false} {
		t.Run(strconv.FormatBool(enabled), func(t *testing.T) {
			p, err := normalizeSubPricing(decodePriceFixture(t, fmt.Sprintf(fixture, strconv.FormatBool(enabled))), nil)
			if err != nil {
				t.Fatal(err)
			}
			m := p.Groups[0].Models[0]
			if m.Base.Input == nil || *m.Base.Input != 1 || m.HasLongContext != enabled {
				t.Fatal(m)
			}
			if enabled {
				if m.LongContextMode != "marginal" || *m.Tiers[0].MaxTokens != 1000 {
					t.Fatal(m)
				}
			} else if m.LongContextMode != "" || len(m.Tiers) != 0 || len(m.Rows) != 1 || *m.Rows[0].Base.Input != 1 {
				t.Fatal(m)
			}
		})
	}
}

func TestPricingForMonitorChecksNewAPIAccountScope(t *testing.T) {
	const public = `{"success":true,"group_ratio":{"default":1},"data":[{"model_name":"public","enable_groups":["default"],"quota_type":0,"model_ratio":1}]}`
	const account = `{"success":true,"group_ratio":{"vip":0.5,"auto":1},"data":[{"model_name":"vip","enable_groups":["vip","default","auto"],"quota_type":0,"model_ratio":1}]}`
	const vipGroups = `{"success":true,"data":{"vip":{"ratio":0.5},"auto":{"ratio":"自动"}}}`
	const autoGroup = `{"success":true,"data":{"auto":{"ratio":"自动"}}}`
	for _, test := range []struct {
		name, catalog, groups string
		groupsStatus          int
		wantGroups            int
		wantError             string
	}{
		{name: "account", catalog: account, groups: vipGroups, groupsStatus: http.StatusOK, wantGroups: 1},
		{name: "anonymous prices despite credentials", catalog: public, groups: vipGroups, groupsStatus: http.StatusOK, wantError: "账号可用分组不一致"},
		{name: "expired credentials return public prices", catalog: public, groups: vipGroups, groupsStatus: http.StatusUnauthorized, wantError: "HTTP 401"},
		{name: "no billable account groups", catalog: `{"success":true,"group_ratio":{},"data":[]}`, groups: autoGroup, groupsStatus: http.StatusOK},
		{name: "empty catalog without group ratios", catalog: `{"success":true,"data":[]}`, groups: autoGroup, groupsStatus: http.StatusOK, wantError: "上游没有返回完整的报价分组倍率"},
	} {
		t.Run(test.name, func(t *testing.T) {
			var priceCalls atomic.Int32
			fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				if r.Method != http.MethodGet || r.Header.Get("Authorization") != "Bearer fake-PAT" || r.Header.Get("New-Api-User") != "7" {
					t.Error("pricing request used incorrect authentication")
				}
				switch r.URL.Path {
				case "/api/pricing":
					priceCalls.Add(1)
					w.Write([]byte(test.catalog))
				case "/api/user/self/groups":
					w.WriteHeader(test.groupsStatus)
					w.Write([]byte(test.groups))
				default:
					t.Errorf("unexpected endpoint %s", r.URL.Path)
				}
			}))
			defer fake.Close()
			c := New(nil, "")
			defer c.Close()
			p, err := c.PricingForMonitor(context.Background(), model.Site{Domain: fake.URL}, &model.Account{Auth: "token", AccessToken: "fake-PAT", UserID: "7"})
			if priceCalls.Load() != 1 {
				t.Fatalf("pricing calls = %d", priceCalls.Load())
			}
			if test.wantError != "" {
				if err == nil || !strings.Contains(err.Error(), test.wantError) || p.Scope != "" || len(p.Groups) != 0 {
					t.Fatalf("ambiguous quote accepted: %+v, %v", p, err)
				}
				return
			}
			if err != nil || p.Scope != "account" || len(p.Groups) != test.wantGroups {
				t.Fatalf("account pricing = %+v, %v", p, err)
			}
			if test.wantGroups > 0 && (p.Groups[0].ID != "vip" || len(p.Groups[0].Models) != 1 || *p.Groups[0].Multiplier != 0.5 || p.Groups[0].DefaultMultiplier != nil) {
				t.Fatalf("unexpected account group %+v", p.Groups[0])
			}
		})
	}
}

func TestPricingForMonitorRequiresCompleteSub2APIRates(t *testing.T) {
	var ratesFail atomic.Bool
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Method != http.MethodGet || r.Header.Get("Authorization") != "Bearer fake-session" {
			t.Error("pricing request used incorrect authentication")
		}
		switch r.URL.Path {
		case "/api/v1/auth/me":
			w.Write([]byte(`{"code":0,"data":{"id":4}}`))
		case "/api/v1/model-plaza":
			w.Write([]byte(`{"code":0,"data":{"groups":[{"id":11,"name":"VIP","rate_multiplier":2,"models":[{"name":"model","pricing":{"billing_mode":"token","input_price":0.000001}}]}]}}`))
		case "/api/v1/groups/rates":
			if ratesFail.Load() {
				w.Write([]byte(`{"code":10,"message":"untrusted fake-session"}`))
				return
			}
			w.Write([]byte(`{"code":0,"data":{"11":0}}`))
		default:
			t.Errorf("unexpected endpoint %s", r.URL.Path)
		}
	}))
	defer fake.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "sub", System: "sub2api", Domain: fake.URL}
	account := model.Account{Auth: "session", UserID: "4", UpstreamSessionToken: "fake-session"}
	p, err := c.PricingForMonitor(context.Background(), site, &account)
	if err != nil || len(p.Groups) != 1 || p.Groups[0].UserMultiplier == nil || *p.Groups[0].UserMultiplier != 0 || *p.Groups[0].DefaultMultiplier != 2 || *p.Groups[0].Models[0].Rows[0].Price.Input != 0 {
		t.Fatalf("account pricing = %+v, %v", p, err)
	}
	ratesFail.Store(true)
	p, err = c.PricingForMonitor(context.Background(), site, &account)
	if err == nil || strings.Contains(err.Error(), "fake-session") || p.Scope != "" || len(p.Groups) != 0 {
		t.Fatalf("failed rate was returned or leaked: %+v, %v", p, err)
	}
}
