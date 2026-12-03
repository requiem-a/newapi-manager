package upstream

import (
	"context"
	"errors"
	"net/http"
	"strconv"
	"strings"

	"newapi-manager/internal/model"
)

// LoginNewAPICookie accepts the established New API session-cookie response.
// Newer JWT login responses need their own lifecycle and are not treated as PATs.
func (c *Client) LoginNewAPICookie(ctx context.Context, site model.Site, username, password, name string) (model.Account, error) {
	if site.SystemID() != "newapi" || site.Disabled || strings.TrimSpace(username) == "" || password == "" {
		return model.Account{}, errors.New("站点或登录信息无效")
	}
	out, status, cookies, err := c.requestRaw(ctx, site, nil, http.MethodPost, "/api/user/login", map[string]string{"username": username, "password": password})
	if err != nil {
		return model.Account{}, errors.New("登录响应无法确认，请在原站核对后再试")
	}
	if agentLoginNeedsManualAction(out) || status >= 300 && status < 400 || out["blocked"] != nil {
		return model.Account{}, errors.New("站点需要原站验证，请在原站登录后使用 PAT 或 Cookie 添加账号")
	}
	if status != http.StatusOK || out["success"] != true {
		return model.Account{}, errors.New("站点未接受登录，请核对账号密码或使用原站登录")
	}
	data, _ := out["data"].(map[string]any)
	id := newAPIUserID(data["id"])
	session := ""
	for _, cookie := range cookies {
		if cookie.Name == "session" && cookie.Value != "" && cookie.MaxAge >= 0 {
			session = cookie.Value
		}
	}
	if id == "" || session == "" {
		return model.Account{}, errors.New("站点未提供兼容的用户 ID 和会话 Cookie，请使用原站取得的 PAT 或 Cookie 添加账号")
	}
	account := model.Account{Name: name, Auth: "cookie", APIUser: id, Cookies: map[string]string{"session": session}}
	selfPath := site.UserInfoPath
	if selfPath == "" {
		selfPath = "/api/user/self"
	}
	profile, status, _, err := c.requestRaw(ctx, site, &account, http.MethodGet, selfPath, nil)
	if err != nil || status != http.StatusOK || profile["success"] != true {
		return model.Account{}, errors.New("登录会话未通过用户身份核验，账号尚未保存")
	}
	verified, _ := profile["data"].(map[string]any)
	if newAPIUserID(verified["id"]) != id || ctx.Err() != nil {
		return model.Account{}, errors.New("登录与用户信息身份不一致，账号尚未保存")
	}
	return account, nil
}

func newAPIUserID(value any) string {
	if id, ok := positiveGroupID(value); ok {
		return strconv.FormatInt(id, 10)
	}
	if raw, ok := value.(string); ok {
		id, err := strconv.ParseInt(raw, 10, 64)
		if err == nil && id > 0 && id <= maxSafeGroupID && strconv.FormatInt(id, 10) == raw {
			return raw
		}
	}
	return ""
}
