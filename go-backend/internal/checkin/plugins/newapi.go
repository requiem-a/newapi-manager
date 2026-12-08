package plugins

import (
	"context"
	"strings"

	"newapi-manager/internal/checkin"
	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type newAPI struct{ client *upstream.Client }

func (newAPI) Name() string { return "newapi" }

func (p newAPI) Checkin(ctx context.Context, site model.Site, account model.Account) (checkin.Result, error) {
	if strings.EqualFold(site.CheckinMode, "browser") {
		return checkin.Result{Status: "manual", Message: "此站点设为手动验证，请在签到页打开验证窗口"}, nil
	}
	if account.Auth != "login" {
		probe, _ := p.Probe(ctx, site)
		if probe["requires_browser"] == true {
			return checkin.Result{Status: "manual", Message: "站点要求浏览器验证，请在签到页打开远程浏览器"}, nil
		}
		if probe["checkin_captcha_enabled"] == true {
			return checkin.Result{Status: "manual", Message: "站点需要图形验证码，请在签到页填写后提交"}, nil
		}
		if probe["probed"] == true && probe["enabled"] == true {
			return checkin.Result{Status: "manual", Message: "站点要求人机验证，请在签到页完成验证"}, nil
		}
	}
	return p.CheckinTurnstile(ctx, site, account, "")
}

func (p newAPI) CheckinTurnstile(ctx context.Context, site model.Site, account model.Account, token string) (checkin.Result, error) {
	raw, err := p.client.Checkin(ctx, site, account, token)
	return p.resolveResult(ctx, site, account, raw, err)
}

func (p newAPI) Info(ctx context.Context, site model.Site, account model.Account) (map[string]any, error) {
	return p.client.Info(ctx, site, account)
}

func (p newAPI) Probe(ctx context.Context, site model.Site) (map[string]any, error) {
	return p.client.Probe(ctx, site)
}

func (p newAPI) Captcha(ctx context.Context, site model.Site, account model.Account) (upstream.CaptchaChallenge, error) {
	return p.client.Captcha(ctx, site, account)
}

func (p newAPI) CheckinCaptcha(ctx context.Context, site model.Site, account model.Account, proof upstream.CaptchaProof) (checkin.Result, error) {
	raw, err := p.client.CheckinCaptcha(ctx, site, account, proof)
	return p.resolveResult(ctx, site, account, raw, err)
}

func (p newAPI) resolveResult(ctx context.Context, site model.Site, account model.Account, raw map[string]any, err error) (checkin.Result, error) {
	if err != nil || raw["outcome_unknown"] != true {
		return checkin.ResultFromHTTP(raw, err)
	}
	info, readErr := p.Info(ctx, site, account)
	if readErr == nil && info["success"] == true {
		switch info["checked_in_today"] {
		case true:
			return checkin.Result{Status: "already", Message: "已核对，今天已签到"}, nil
		case false:
			return checkin.Result{Status: "failed", Message: "已核对，今天还没签到，请稍后再试"}, nil
		}
	}
	return checkin.Result{Status: "manual", Message: "站点未返回明确结果，请点同步状态或到原站核对"}, nil
}
