package upstream

import (
	"context"
	"errors"
	"net/url"
	"strings"
	"sync/atomic"
	"time"

	"github.com/go-rod/rod"
	"github.com/go-rod/rod/lib/proto"

	"newapi-manager/internal/model"
)

const browserCheckinTimeout = 45 * time.Second

const browserCheckinUnconfirmed = "已点击签到，页面还没有确认结果，请在原站查看"

func (c *Client) ClickCheckinPage(ctx context.Context, site model.Site, account model.Account) (status, message string, err error) {
	origin := browserCheckinURL(site.Domain)
	destination := browserCheckinURL(site.CheckinURL)
	selector := strings.TrimSpace(site.CheckinSelector)
	if origin == nil || destination == nil || !sameBrowserOrigin(origin, destination) || selector == "" {
		return "manual", "请在站点设置中填写与站点同源的签到网址和按钮", nil
	}
	session := account.Cookies["session"]
	if account.Auth != "cookie" || session == "" {
		return "manual", "此账号缺少网页会话，请更新 Session Cookie 或在原站签到", nil
	}
	if !c.HasBrowserWorker() {
		return "manual", "远程浏览器未配置，请启动浏览器服务或在原站签到", nil
	}

	ctx, done, err := c.beginOperation(ctx)
	if err != nil {
		return "failed", "", err
	}
	defer done()
	ctx, cancel := context.WithTimeout(ctx, browserCheckinTimeout)
	defer cancel()

	browser, closeWorker, err := c.openSub2APIBrowser(ctx, site, "", false)
	if err != nil {
		return "failed", "", err
	}
	defer closeWorker()
	page, err := browser.Page(proto.TargetCreateTarget{})
	if err != nil {
		return "failed", "", errors.New("签到页面没能打开，请检查浏览器服务")
	}
	defer func() {
		cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Second)
		defer cancel()
		_ = page.Context(cleanup).Close()
	}()

	redirected := new(atomic.Bool)
	watch := page.EachEvent(func(event *proto.FetchRequestPaused) {
		if event.FrameID == page.FrameID && !sameBrowserOrigin(origin, browserCheckinURL(event.Request.URL)) {
			redirected.Store(true)
			_ = (proto.FetchFailRequest{RequestID: event.RequestID, ErrorReason: proto.NetworkErrorReasonBlockedByClient}).Call(page)
			return
		}
		_ = (proto.FetchContinueRequest{RequestID: event.RequestID}).Call(page)
	})
	if err := (proto.FetchEnable{Patterns: []*proto.FetchRequestPattern{{ResourceType: proto.NetworkResourceTypeDocument}}}).Call(page); err != nil {
		return "failed", "", errors.New("签到页面没能初始化，请检查浏览器服务")
	}
	go watch()

	// A Cookie is scoped to a host, so the top-level redirect check also covers a change of port.
	if err := page.SetCookies([]*proto.NetworkCookieParam{{
		Name: "session", Value: session, URL: origin.Scheme + "://" + origin.Host,
		Path: "/", Secure: origin.Scheme == "https", HTTPOnly: true,
	}}); err != nil {
		return "manual", "网页会话无法载入，请更新 Session Cookie", nil
	}
	if err := page.Navigate(destination.String()); err != nil {
		if redirected.Load() {
			return "manual", "签到页跳到了其他站点，请检查签到网址或在原站操作", nil
		}
		return "failed", "", errors.New("签到页面没能打开，请检查站点地址或代理")
	}

	state, err := waitBrowserCheckin(page, destination.String(), selector, "find", redirected, 12*time.Second)
	if err != nil {
		return "failed", "", errors.New("读取签到页面超时或浏览器断开，请检查浏览器服务")
	}
	if state != "ready" {
		return browserCheckinResult(state, false)
	}

	// Pin the click to this document. Rod may retry read-only evaluation after navigation.
	document, err := page.Evaluate(rod.Eval(`() => document.documentElement`).ByObject())
	if err != nil {
		return "failed", "", errors.New("签到页面已变化，请重新打开原站检查")
	}
	if redirected.Load() {
		return browserCheckinResult("redirected", false)
	}
	click, err := page.Evaluate(rod.Eval(inspectBrowserCheckin, destination.String(), selector, "click").This(document))
	if err != nil {
		return "manual", browserCheckinUnconfirmed, nil
	}
	if state = click.Value.Str(); state != "clicked" {
		return browserCheckinResult(state, false)
	}
	state, err = waitBrowserCheckin(page, destination.String(), selector, "confirm", redirected, 8*time.Second)
	if err != nil {
		return "manual", browserCheckinUnconfirmed, nil
	}
	return browserCheckinResult(state, true)
}

func browserCheckinURL(raw string) *url.URL {
	parsed, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || parsed.User != nil || parsed.Hostname() == "" || (parsed.Scheme != "http" && parsed.Scheme != "https") {
		return nil
	}
	port := parsed.Port()
	if (parsed.Scheme == "http" && port == "80") || (parsed.Scheme == "https" && port == "443") {
		parsed.Host = strings.TrimSuffix(parsed.Host, ":"+port)
	}
	return parsed
}

func waitBrowserCheckin(page *rod.Page, destination, selector, action string, redirected *atomic.Bool, budget time.Duration) (string, error) {
	ctx, cancel := context.WithTimeout(page.GetContext(), budget)
	defer cancel()
	ticker := time.NewTicker(200 * time.Millisecond)
	defer ticker.Stop()
	for {
		if redirected.Load() {
			return "redirected", nil
		}
		state, err := page.Context(ctx).Eval(inspectBrowserCheckin, destination, selector, action)
		if err != nil {
			if errors.Is(ctx.Err(), context.DeadlineExceeded) && page.GetContext().Err() == nil {
				return "waiting", nil
			}
			return "", err
		}
		if state.Value.Str() != "waiting" {
			return state.Value.Str(), nil
		}
		select {
		case <-ctx.Done():
			return "waiting", nil
		case <-ticker.C:
		}
	}
}

func browserCheckinResult(state string, afterClick bool) (string, string, error) {
	switch state {
	case "signed":
		return "signed", "网页显示签到成功", nil
	case "already":
		return "already", "网页显示今日已签到", nil
	case "verification":
		return "manual", "原站要求完成人机验证，请打开远程浏览器手动签到", nil
	case "login":
		return "manual", "原站登录已失效，请更新 Session Cookie 或手动签到", nil
	case "rate_limited":
		return "manual", "原站限制了请求次数（HTTP 429），请稍后在原站签到", nil
	case "redirected":
		return "manual", "签到页跳到了其他站点，请检查签到网址或在原站操作", nil
	case "selector", "multiple":
		return "manual", "无法确定签到按钮，请在站点设置用 css: 指定一个按钮", nil
	case "unclear":
		return "manual", "页面已有签到提示，请在原站核对今日状态", nil
	case "unavailable":
		if !afterClick {
			return "failed", "", errors.New("原站暂时无法访问，请检查站点或代理")
		}
	}
	if afterClick {
		return "manual", browserCheckinUnconfirmed, nil
	}
	return "manual", "没找到可点击的签到按钮，请检查签到页面和按钮设置", nil
}

const inspectBrowserCheckin = `function (destination, selector, action) {
	const origin = new URL(destination).origin;
	if (location.href === "about:blank") return "waiting";
	if (location.origin !== origin) return "redirected";
	if (document.readyState === "loading" || !document.body) return "waiting";
	const visible = el => el.getClientRects().length > 0
		&& getComputedStyle(el).visibility === "visible"
		&& (el.checkVisibility?.({opacityProperty: true, visibilityProperty: true}) ?? true)
		&& !el.closest('[inert],[aria-hidden="true"]');
	const has = css => Array.from(document.querySelectorAll(css)).some(visible);
	const label = el => (el.innerText || el.value || "").trim().replace(/\s+/g, " ").replace(/[。！!.]+$/, "");
	if (/^(just a moment|attention required|verify you are human)/i.test(document.title)
		|| has('input[name*="captcha" i], input[id*="captcha" i], .cf-turnstile, .g-recaptcha, .h-captcha, #challenge-form, iframe[src*="challenges.cloudflare.com"], iframe[src*="recaptcha"], iframe[src*="hcaptcha.com"]')) return "verification";
	const statusCode = performance.getEntriesByType("navigation")[0]?.responseStatus;
	if (has('input[type="password"]') || /(?:^|\/)(?:login|signin|sign-in)(?:\/|$)/i.test(location.pathname) || statusCode === 401) return "login";
	if (statusCode === 403) return "verification";
	if (statusCode === 429) return "rate_limited";
	if (statusCode >= 400) return "unavailable";

	const buttonSelector = 'button, input[type="button"], input[type="submit"], [role="button"]';
	const noticeSelector = '[role="status"], [role="alert"], [aria-live], output';
	const isDisabled = el => el.matches(':disabled,[aria-disabled="true"]');
	const receipts = Array.from(document.querySelectorAll(noticeSelector + ', p, span, div, ' + buttonSelector))
		.filter(el => visible(el) && (el.matches(noticeSelector + ',' + buttonSelector) || el.childElementCount === 0));
	const already = receipts.some(el => /^(今日已签(?:到)?|今天已签到|今日已经签到|already checked in today)$/i.test(label(el))
		|| (el.matches(noticeSelector) && /^(已签到|已经签到|already checked in)$/i.test(label(el))));
	const doneButton = receipts.some(el => el.matches(buttonSelector) && isDisabled(el) && /^(已签到|已领取|checked in)$/i.test(label(el)));
	const success = receipts.some(el => /^(签到成功|领取成功|check-in successful|checked in successfully)$/i.test(label(el)));
	if (action === "confirm") return success || doneButton ? "signed" : already ? "already" : "waiting";
	if (already || doneButton) return "already";
	if (success) return "unclear";

	let matches;
	try {
		matches = selector.startsWith("css:")
			? Array.from(document.querySelectorAll(selector.slice(4))).filter(el => el.matches(buttonSelector))
			: Array.from(document.querySelectorAll(buttonSelector)).filter(el => label(el) === selector.replace(/\s+/g, " "));
	} catch {
		return "selector";
	}
	matches = matches.filter(visible);
	if (matches.length > 1) return "multiple";
	const button = matches[0];
	if (!button || isDisabled(button)) return "waiting";
	if (action === "find") return "ready";
	if (this !== document.documentElement) return "waiting";

	const link = button.closest("a[href]");
	const form = button.form && button.type === "submit" ? button.form : null;
	const target = link?.target || (form && (button.getAttribute("formtarget") ?? form.target));
	const address = link?.href || (form && (button.getAttribute("formaction") ?? form.action));
	if ((target && target !== "_self") || (address && new URL(address, location.href).origin !== origin)) return "redirected";

	button.scrollIntoView({block: "center", inline: "center"});
	const box = button.getBoundingClientRect();
	const atPoint = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
	if (!atPoint || !button.contains(atPoint)) return "waiting";
	button.click();
	return "clicked";
}`
