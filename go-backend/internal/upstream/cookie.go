package upstream

import (
	"context"
	"encoding/base64"
	"fmt"
	"math"
	"net/http"
	"strconv"
	"strings"
	"time"

	"newapi-manager/internal/model"
)

// CookieStatus only decodes unsigned metadata. It does not assert that a cookie
// is authentic or that the upstream still accepts it.
func CookieStatus(accounts []model.Account) map[string]any {
	rows := make([]map[string]any, 0, len(accounts))
	for _, a := range accounts {
		expires, days := sessionExpiry(a.Cookies["session"])
		rows = append(rows, map[string]any{"name": a.Name, "api_user": a.APIUser, "expires_at": expires, "days_left": days})
	}
	return map[string]any{"success": true, "accounts": rows}
}

func sessionExpiry(session string) (any, any) {
	expires, ok := sessionExpiresAt(session)
	if !ok {
		return nil, nil
	}
	return expires.Local().Format("2006-01-02 15:04:05"), math.Round(time.Until(expires).Hours()/24*10) / 10
}

func sessionExpiresAt(session string) (time.Time, bool) {
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimRight(session, "="))
	if err != nil {
		return time.Time{}, false
	}
	stamp, err := strconv.ParseInt(strings.SplitN(string(raw), "|", 2)[0], 10, 64)
	if err != nil || stamp < 1_000_000_000 || stamp > 253402300799-2592000 {
		return time.Time{}, false
	}
	return time.Unix(stamp+2592000, 0), true
}

func (c *Client) Renew(ctx context.Context, a model.Account) (map[string]any, error) {
	return c.RenewAt(ctx, model.LegacySite("cookie"), a)
}

// RenewAt implements the existing AnyRouter /api/oauth/state renewal protocol.
// The new session is returned only after /api/user/self confirms the configured
// principal. Callers persist it and remove new_session from the API response.
func (c *Client) RenewAt(ctx context.Context, s model.Site, a model.Account) (map[string]any, error) {
	r := map[string]any{"name": a.Name, "success": false}
	if a.Auth != "cookie" || a.Cookies["session"] == "" || a.APIUser == "" {
		r["message"] = "Cookie renewal requires a configured cookie account"
		return r, nil
	}
	if s.ID != "anyrouter" {
		r["message"] = "Cookie renewal is only defined for the AnyRouter protocol"
		return r, nil
	}
	response, status, cookies, err := c.requestRaw(ctx, s, &a, http.MethodGet, "/api/oauth/state", nil)
	if err != nil {
		r["message"] = err.Error()
		return r, nil
	}
	if status != http.StatusOK {
		r["message"] = fmt.Sprintf("续期失败: HTTP %d", status)
		if status == 429 {
			r["blocked"] = "ratelimit"
		}
		if response["blocked"] != nil {
			r["blocked"] = response["blocked"]
			r["message"] = response["message"]
		}
		return r, nil
	}
	next := ""
	for _, cookie := range cookies {
		if cookie.Name == "session" && cookie.MaxAge >= 0 {
			next = cookie.Value
		}
	}
	if next == "" {
		r["message"] = "续期接口未下发新 cookie（接口可能已变更）"
		return r, nil
	}
	verified := a
	verified.Cookies = map[string]string{"session": next}
	out, status, _, err := c.requestRaw(ctx, s, &verified, http.MethodGet, "/api/user/self", nil)
	if err != nil {
		r["message"] = "新 cookie 无法核实: " + err.Error()
		return r, nil
	}
	if status != 200 {
		r["message"] = fmt.Sprintf("新 cookie 无法核实: HTTP %d", status)
		if status == 429 {
			r["blocked"] = "ratelimit"
		}
		if out["blocked"] != nil {
			r["blocked"] = out["blocked"]
			r["message"] = out["message"]
		}
		return r, nil
	}
	data, _ := out["data"].(map[string]any)
	id := ""
	switch v := data["id"].(type) {
	case string:
		id = v
	case float64:
		if v > 0 && v == float64(int64(v)) {
			id = strconv.FormatInt(int64(v), 10)
		}
	}
	if !boolValue(out["success"]) || id == "" || id != a.APIUser {
		r["message"] = "cookie 已失效或身份不匹配，无法续期，请重新登录"
		return r, nil
	}
	r["success"], r["message"], r["new_session"] = true, "续期成功", next
	r["expires_at"], r["days_left"] = sessionExpiry(next)
	return r, nil
}
