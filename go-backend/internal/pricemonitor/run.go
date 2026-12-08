package pricemonitor

import (
	"context"
	"errors"
	"fmt"
	"log"
	"os"
	"slices"
	"strings"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
)

func (s *Service) run(ctx context.Context, scheduled bool) error {
	sites, err := s.repo.Sites()
	if err != nil {
		return errors.New("站点列表读不了，请检查数据目录")
	}
	s.mu.Lock()
	var scheduledRun uint64
	if scheduled {
		scheduledRun = s.cfg.ScheduledRun + 1
	}
	s.mu.Unlock()

	checks := map[string]siteCheck{}
	values := map[string]any{}
	var changes, notices []Change
	for _, site := range sites {
		if err := ctx.Err(); err != nil {
			return err
		}
		if site.Disabled || !site.PriceMonitor {
			continue
		}
		saved, found, push, err := s.inspect(ctx, site, scheduledRun)
		now := time.Now().UTC()
		check := siteCheck{CheckedAt: &now}
		if err != nil {
			check.Error = err.Error()
		} else {
			values[snapshotFile(site.ID)] = saved
			for i := range found {
				found[i].At, found[i].SiteID, found[i].SiteLabel = now, site.ID, site.Label
			}
			for i := range push {
				push[i].At, push[i].SiteID, push[i].SiteLabel = now, site.ID, site.Label
			}
			changes = append(changes, found...)
			notices = append(notices, push...)
		}
		checks[site.ID] = check
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	if len(changes) > 0 {
		var history []Change
		if err := s.repo.Read(changesFile, &history); err != nil && !errors.Is(err, os.ErrNotExist) {
			return errors.New("价格变动记录读不了，请检查数据目录")
		}
		slices.Reverse(changes)
		history = append(changes, history...)
		values[changesFile] = history[:min(len(history), historyLimit)]
	}

	s.mu.Lock()
	cfg := s.cfg
	now := time.Now().UTC()
	cfg.LastAt, cfg.Checks = &now, checks
	if scheduled {
		cfg.ScheduledRun = scheduledRun
		cfg.LastScheduledAt = &now
	}
	values[settingsFile] = cfg
	err = s.repo.WriteBatch(values)
	if err == nil {
		s.cfg = cfg
	}
	s.mu.Unlock()
	if err != nil {
		return errors.New("价格巡检结果保存失败，请检查数据目录")
	}
	if message := notificationMessage(notices, cfg.Keywords); message.Body != "" {
		if err := s.notify.Notify(ctx, message); err != nil && !errors.Is(err, notify.ErrNotConfigured) && ctx.Err() == nil {
			log.Print("价格变动通知发送失败: ", err)
		}
	}
	return nil
}

func (s *Service) inspect(ctx context.Context, site model.Site, scheduledRun uint64) (snapshot, []Change, []Change, error) {
	previous, err := loadSnapshot(s.repo, site.ID)
	if err != nil {
		return snapshot{}, nil, nil, errors.New("本地价格快照读不了，请检查数据目录")
	}
	accounts, err := s.repo.Accounts(site)
	if err != nil {
		return snapshot{}, nil, nil, errors.New("站点账号读不了，请检查账号配置")
	}
	current := snapshot{Domain: site.Domain, System: site.SystemID()}
	scope := "public"
	var selected *model.Account
	if len(accounts) > 0 {
		scope = "account"
		preferred := ""
		if previous.Domain == current.Domain && previous.System == current.System {
			preferred = previous.Account
		}
		selected = priceAccount(site, accounts, preferred)
		if selected == nil {
			return snapshot{}, nil, nil, errors.New("没有可查价的启用账号，请检查账号凭据")
		}
		current.Account = accountKey(*selected)
	}
	current.SitePricing, err = s.fetch(ctx, site, selected)
	if err != nil {
		return snapshot{}, nil, nil, err
	}
	if current.Scope != scope {
		return snapshot{}, nil, nil, errors.New("上游未返回所需报价，请检查站点的报价和登录状态")
	}
	if previous.Domain != current.Domain || previous.System != current.System ||
		previous.Scope != current.Scope || previous.Source != current.Source || previous.Account != current.Account {
		return current, nil, nil, nil
	}
	changes, notices, missing := diff(previous, current.SitePricing, scheduledRun)
	current.Missing = missing
	return current, changes, notices, nil
}

func priceAccount(site model.Site, accounts []model.Account, preferred string) *model.Account {
	var first *model.Account
	for i := range accounts {
		account := &accounts[i]
		if account.Disabled || !canPrice(site, *account) {
			continue
		}
		if accountKey(*account) == preferred {
			return account
		}
		if first == nil {
			first = account
		}
	}
	return first
}

func canPrice(site model.Site, account model.Account) bool {
	if site.SystemID() == "sub2api" {
		return account.Auth == "session" && account.UpstreamSessionToken != "" ||
			account.Auth == "password" && account.Email != "" && account.Password != ""
	}
	switch account.Auth {
	case "token":
		return account.AccessToken != "" && account.UserID != ""
	case "cookie":
		return len(account.Cookies) > 0 && account.APIUser != ""
	default:
		// AgentRouter 账密登录可能同时签到。
		return false
	}
}

func accountKey(account model.Account) string {
	return account.Auth + ":" + account.Identity()
}

func notificationMessage(changes []Change, keywords []string) notify.Message {
	labels := map[string]string{
		"multiplier_changed": "倍率", "model_added": "上架", "model_removed": "下架",
		"long_context_changed": "长上下文计费", "price_changed": "调价",
	}
	lowerKeywords := make([]string, 0, len(keywords))
	for _, keyword := range keywords {
		lowerKeywords = append(lowerKeywords, strings.ToLower(keyword))
	}
	var body strings.Builder
	for _, change := range changes {
		name := strings.ToLower(change.Model)
		if change.Model != "" && len(lowerKeywords) > 0 && !slices.ContainsFunc(lowerKeywords, func(k string) bool { return strings.Contains(name, k) }) {
			continue
		}
		fmt.Fprintf(&body, "%s · %s", change.SiteLabel, labels[change.Kind])
		if change.Model != "" {
			fmt.Fprintf(&body, " · %s", change.Model)
		}
		if len(change.Groups) > 0 {
			fmt.Fprintf(&body, "（%s）", strings.Join(change.Groups, "、"))
		}
		fmt.Fprintf(&body, "  %s → %s\n", change.Before, change.After)
	}
	return notify.Message{Subject: "上游价格变动", Body: strings.TrimSpace(body.String())}
}
