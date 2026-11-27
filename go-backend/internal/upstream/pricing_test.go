package upstream

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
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
	p, err := normalizeSubPricing(decodePriceFixture(t, `{"groups":[{"id":1,"name":"g","rate_multiplier":0.5,"models":[{"name":"text","pricing":{"billing_mode":"token","input_price":0.000002},"time_pricing":{"timezone":"Asia/Shanghai","weekdays_only":true,"periods":[{"start_time":"08:00","end_time":"12:00","multiplier":2}]}}]}]}`))
	if err != nil {
		t.Fatal(err)
	}
	rows := p.Groups[0].Models[0].Rows
	if len(rows) != 2 || *rows[0].Price.Input != 1 || *rows[1].Price.Input != 2 || *rows[1].Base.Input != 2 {
		t.Fatal(rows)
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
	if len(vip.Models) != 2 {
		t.Fatal(vip)
	}
	row := vip.Models[1].Rows[0]
	if vip.Models[1].Name != "text" {
		t.Fatal(vip.Models)
	}
	if row.Base.Input == nil || *row.Base.Input != 3 || row.Price.Input == nil || *row.Price.Input != 1.5 || *row.Price.Output != 6 {
		t.Fatal(row)
	}
	if row.Price.CacheRead == nil || *row.Price.CacheRead != 0 || row.Price.CacheWrite != nil {
		t.Fatal("missing and zero conflated")
	}
}

func TestSubPricingUsesUserRateIntervalsAndIndependentImageRate(t *testing.T) {
	out := decodePriceFixture(t, `{"groups":[{"id":5,"name":"VIP","rate_multiplier":2,"user_rate_multiplier":0.5,"image_rate_independent":true,"image_rate_multiplier":0.2,"long_context_pricing_enabled":true,"models":[{"name":"text","pricing":{"billing_mode":"token","input_price":0.000002,"output_price":0.000006,"intervals":[{"min_tokens":0,"max_tokens":1000},{"min_tokens":1000,"input_multiplier":2,"output_multiplier":3}]}},{"name":"image","pricing":{"billing_mode":"image","per_request_price":0.1}}]}]}`)
	price, err := normalizeSubPricing(out)
	if err != nil {
		t.Fatal(err)
	}
	g := price.Groups[0]
	if *g.Multiplier != 0.5 || *g.DefaultMultiplier != 2 {
		t.Fatal(g)
	}
	for _, m := range g.Models {
		if m.Name == "text" {
			if len(m.Rows) != 2 || *m.Rows[1].Price.Input != 2 || *m.Rows[1].Price.Output != 9 {
				t.Fatal(m)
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
	if p.Groups[0].Models[0].Rows[0].Price.Input != nil {
		t.Fatal("dynamic price guessed")
	}
}
