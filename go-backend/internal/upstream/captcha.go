package upstream

import (
	"context"
	"fmt"
	"net/http"
	"strings"

	"newapi-manager/internal/model"
)

type CaptchaChallenge struct {
	ID        string `json:"captcha_id"`
	Image     string `json:"image"`
	ExpiresIn int    `json:"expires_in"`
}

type CaptchaProof struct {
	ID   string `json:"captcha_id"`
	Code string `json:"captcha_code"`
}

func (c *Client) Captcha(ctx context.Context, site model.Site, account model.Account) (CaptchaChallenge, error) {
	if site.SystemID() != "newapi" || account.Auth != "token" {
		return CaptchaChallenge{}, fmt.Errorf("图形验证码签到当前只支持 New API 的 PAT 账号")
	}
	probe, err := c.Probe(ctx, site)
	if err != nil {
		return CaptchaChallenge{}, err
	}
	if probe["checkin_captcha_enabled"] != true || probe["enabled"] != false {
		return CaptchaChallenge{}, fmt.Errorf("此站点未提供已支持的独立图形验证码签到，请在原站验证")
	}
	out, status, err := c.do(ctx, site, nil, http.MethodGet, "/api/captcha?scene=checkin", nil)
	if err != nil {
		return CaptchaChallenge{}, err
	}
	if status != http.StatusOK || out["success"] != true {
		return CaptchaChallenge{}, fmt.Errorf("读取图形验证码失败（HTTP %d）：%s", status, stringValue(out["message"]))
	}
	data, _ := out["data"].(map[string]any)
	challenge := CaptchaChallenge{ID: stringValue(data["captcha_id"]), Image: stringValue(data["image"]), ExpiresIn: int(number(data["expires_in"]))}
	if challenge.ID == "" || len(challenge.ID) > 256 || !strings.HasPrefix(challenge.Image, "data:image/png;base64,") || len(challenge.Image) > 1<<20 || challenge.ExpiresIn < 1 || challenge.ExpiresIn > 3600 {
		return CaptchaChallenge{}, fmt.Errorf("图形验证码响应格式无效")
	}
	return challenge, nil
}

func (c *Client) CheckinCaptcha(ctx context.Context, site model.Site, account model.Account, proof CaptchaProof) (map[string]any, error) {
	if site.SystemID() != "newapi" || account.Auth != "token" || proof.ID == "" || strings.TrimSpace(proof.Code) == "" {
		return nil, fmt.Errorf("图形验证码或 PAT 账号无效")
	}
	// An uncertain previous submission must be checked before any further POST.
	info, err := c.Info(ctx, site, account)
	if err != nil {
		return nil, err
	}
	if info["success"] != true {
		return nil, fmt.Errorf("签到状态尚未确认：%s", stringValue(info["error"]))
	}
	if info["checked_in_today"] == true {
		return map[string]any{"name": account.Name, "success": true, "already_signed": true, "message": "今日已签到"}, nil
	}
	path := site.SignInPath
	if path == "" {
		path = "/api/user/checkin"
	}
	proof.Code = strings.TrimSpace(proof.Code)
	out, status, _, err := c.requestRawWithOptions(ctx, site, &account, http.MethodPost, path, proof, rawRequestOptions{checkin: true})
	return checkinResult(account, out, status, err), nil
}
