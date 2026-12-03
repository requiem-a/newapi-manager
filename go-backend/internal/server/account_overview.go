package server

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

// Overview reads share the saved account's authentication flow, while returning
// only account and gateway metadata to the site connection screen.
func (s *Server) siteAccountOverview(w http.ResponseWriter, r *http.Request, site model.Site) {
	w.Header().Set("Cache-Control", "no-store")
	var request authSessionRequest
	if jsonBody(r, &request) != nil || !strings.HasPrefix(request.Ref, "site:"+site.ID+":") {
		write(w, map[string]any{"success": false, "error": "请选择当前站点的账号"})
		return
	}
	resolvedSite, account, err := s.Repo.Resolve(request.Ref)
	if err != nil || resolvedSite.ID != site.ID || resolvedSite.Disabled || account.Disabled {
		write(w, map[string]any{"success": false, "error": "账号或站点不存在或已停用"})
		return
	}
	site = resolvedSite
	if !request.matches(site, account) {
		write(w, map[string]any{"success": false, "error": "账号配置已变化，请重新选择"})
		return
	}
	result := map[string]any{"success": true, "ref": request.Ref}
	sections := []string{"balance", "groups", "keys", "pricing"}
	var keyList upstream.KeyList
	var keyListOK bool
	if site.SystemID() == "sub2api" {
		sections = append(sections, "key_capabilities")
	}
	for _, section := range sections {
		current, valid := s.currentOverviewAccount(request.Ref, site, account)
		if !valid {
			write(w, map[string]any{"success": false, "error": "账号或站点配置已变化，请重新读取概况"})
			return
		}
		account = current
		ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
		switch section {
		case "balance":
			out, readErr := s.Upstream.Query(ctx, site, account)
			if readErr != nil || out["success"] != true {
				result[section] = map[string]any{"error": "余额读取失败，请核验认证或稍后重试"}
			} else {
				result[section] = map[string]any{"value": out["quota"], "used": out["used"], "currency": "USD"}
			}
		case "groups":
			groups, readErr := s.Upstream.KeyGroups(ctx, site, account)
			if readErr != nil {
				result[section] = map[string]any{"error": "可绑定分组读取失败，请核验权限或稍后重试"}
			} else {
				items := make([]map[string]any, 0, len(groups))
				for _, group := range groups {
					if !group.Selectable {
						continue
					}
					item := map[string]any{"name": group.Name}
					if group.System == "newapi" && group.Ratio != nil {
						item["multiplier"] = group.Ratio
					} else if group.System == "sub2api" && group.RateMultiplier != nil {
						item["multiplier"] = *group.RateMultiplier
					}
					items = append(items, item)
				}
				result[section] = map[string]any{"count": len(items), "items": items}
			}
		case "keys":
			list, readErr := s.Upstream.ListKeys(ctx, site, account)
			if readErr != nil {
				result[section] = map[string]any{"error": "密钥数量读取失败，请核验权限或稍后重试"}
			} else {
				keyList, keyListOK = list, true
				result[section] = map[string]any{"count": list.Total, "exact": list.TotalKnown || !list.Truncated, "loaded": len(list.Rows)}
			}
		case "pricing":
			pricing, readErr := s.Upstream.Pricing(ctx, site, &account)
			if readErr != nil {
				result[section] = map[string]any{"error": "模型价格读取失败，可到原站核对"}
			} else {
				result[section] = pricing
			}
		case "key_capabilities":
			if keyListOK {
				result[section] = s.Upstream.ProbeSub2APIKey(ctx, site, keyList)
			} else {
				result[section] = upstream.KeyCapabilities{State: "unavailable", Error: "调用密钥列表读取失败"}
			}
		}
		cancel()
	}
	if _, valid := s.currentOverviewAccount(request.Ref, site, account); !valid {
		write(w, map[string]any{"success": false, "error": "账号或站点配置已变化，请重新读取概况"})
		return
	}
	result["fetched_at"] = time.Now().Format(time.RFC3339)
	write(w, result)
}

func (s *Server) currentOverviewAccount(ref string, site model.Site, expected model.Account) (model.Account, bool) {
	currentSite, current, err := s.Repo.Resolve(ref)
	if err != nil || currentSite != site || current.Disabled {
		return model.Account{}, false
	}
	original, _ := json.Marshal(expected)
	actual, _ := json.Marshal(current)
	if string(original) == string(actual) {
		return current, true
	}
	if !s.Upstream.VerifiedKeyRotation(site, expected, current) {
		return model.Account{}, false
	}
	// A verified refresh may update only the credential pair and expiry.
	next := current
	next.UpstreamSessionToken = expected.UpstreamSessionToken
	next.UpstreamRefreshToken = expected.UpstreamRefreshToken
	next.UpstreamSessionExpiresAt = expected.UpstreamSessionExpiresAt
	actual, _ = json.Marshal(next)
	return current, string(original) == string(actual)
}
