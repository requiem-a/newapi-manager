package checkin

import (
	"context"
	"errors"
	"fmt"
	"math"
	"net/http"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

// Hubway's daily-benefits API is a site extension, not a generic Sub2API API.
// Authentication and transport remain owned by the existing Sub2API client.
type hubwayProvider struct {
	client *upstream.Client
	now    func() time.Time
}

func (hubwayProvider) Name() string { return "hubway" }

func (p hubwayProvider) today() string {
	now := time.Now()
	if p.now != nil {
		now = p.now()
	}
	return now.In(time.FixedZone("Asia/Shanghai", 8*60*60)).Format("2006-01-02")
}

func (p hubwayProvider) Probe(_ context.Context, site model.Site) (map[string]any, error) {
	if site.SystemID() != "sub2api" {
		return nil, errors.New("Hubway 签到需要 Sub2API 站点配置")
	}
	return map[string]any{"enabled": false, "probed": true, "site_key": ""}, nil
}

func (p hubwayProvider) request(ctx context.Context, site model.Site, account model.Account, method, path string, body any) (map[string]any, error) {
	if _, err := p.Probe(ctx, site); err != nil {
		return nil, err
	}
	if p.client == nil {
		return nil, errors.New("上游客户端不可用")
	}
	out, err := p.client.Request(ctx, site, account, method, path, body)
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		var status *upstream.HTTPError
		if errors.As(err, &status) {
			if status.Status == 401 || status.Status == 403 {
				return nil, errors.New("Hubway 会话过期或被拒，请检查上游会话与用户 ID")
			}
			return nil, fmt.Errorf("Hubway 请求失败：HTTP %d", status.Status)
		}
		// Neither raw upstream messages nor transport errors may expose a JWT.
		return nil, errors.New("Hubway 请求或账号身份核对失败，请检查会话、用户 ID 与站点响应")
	}
	data, ok := out["data"].(map[string]any)
	if !ok {
		return nil, errors.New("Hubway 响应数据格式无效")
	}
	return data, nil
}

func (p hubwayProvider) Info(ctx context.Context, site model.Site, account model.Account) (map[string]any, error) {
	data, err := p.request(ctx, site, account, http.MethodGet, "/api/v1/checkins/overview", nil)
	if err != nil {
		return nil, err
	}
	if sandbox, ok := data["sandbox"].(bool); !ok || sandbox {
		return nil, errors.New("Hubway 未返回正式签到活动状态")
	}
	today := p.today()
	if data["today"] != today {
		return nil, errors.New("Hubway 签到记录日期不是北京时间今日，请重新核对")
	}
	state, _ := data["state"].(map[string]any)
	portal, _ := data["portal"].(map[string]any)
	rules, _ := portal["rules"].(map[string]any)
	enabled, valid := rules["enabled"].(bool)
	records, validRecords := state["checkins"].([]any)
	if !valid || !validRecords {
		return nil, errors.New("Hubway 签到规则或记录格式无效")
	}
	checked := false
	for _, item := range records {
		record, ok := item.(map[string]any)
		date, validDate := record["date"].(string)
		if _, err := time.Parse("2006-01-02", date); !ok || !validDate || err != nil {
			return nil, errors.New("Hubway 签到记录缺少有效日期")
		}
		checked = checked || date == today
	}
	return map[string]any{"name": account.Name, "success": true, "enabled": enabled && state["scenario"] != "paused",
		"checked_in_today": checked, "total_checkins": len(records)}, nil
}

func (p hubwayProvider) Checkin(ctx context.Context, site model.Site, account model.Account, token string) (map[string]any, error) {
	if token != "" {
		return nil, errors.New("Hubway 每日福利不接受 New API 验证令牌")
	}
	date := p.today()
	before, err := p.Info(ctx, site, account)
	if err != nil {
		return nil, err
	}
	if before["checked_in_today"] == true {
		return map[string]any{"name": account.Name, "success": true, "already_signed": true, "message": "今日已签到"}, nil
	}
	if before["enabled"] != true {
		return nil, errors.New("Hubway 签到活动未开启")
	}
	if p.today() != date {
		return nil, errors.New("签到日期已变化，请重新核对")
	}
	// One write only. A missing/invalid response is followed by a read, never a replay.
	data, callErr := p.request(ctx, site, account, http.MethodPost, "/api/v1/checkins/claim", map[string]any{})
	if p.today() != date {
		return nil, errors.New("签到返回时日期已变化，请重新核对")
	}
	if callErr == nil {
		already, validAlready := data["alreadyClaimed"].(bool)
		cents, validCents := data["awardedCents"].(float64)
		sandbox, validSandbox := data["sandbox"].(bool)
		if validAlready && validCents && math.IsInf(cents, 0) == false && !math.IsNaN(cents) && cents >= 0 && math.Trunc(cents) == cents && validSandbox && !sandbox {
			message := fmt.Sprintf("签到成功，获得 $%.2f", cents/100)
			if already {
				message = "今日已签到"
			}
			result := map[string]any{"name": account.Name, "success": true, "already_signed": already, "message": message}
			// Failed balance observation cannot downgrade the confirmed check-in.
			if balance, err := p.client.Query(ctx, site, account); err == nil && balance["success"] == true {
				result["quota"], result["used"] = balance["quota"], balance["used"]
			}
			return result, nil
		}
		callErr = errors.New("Hubway 未返回明确的正式签到成功结果")
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	if after, err := p.Info(ctx, site, account); err == nil && after["checked_in_today"] == true && p.today() == date {
		return map[string]any{"name": account.Name, "success": true, "already_signed": true, "message": "已向上游核对今日签到成功"}, nil
	}
	return nil, callErr
}
