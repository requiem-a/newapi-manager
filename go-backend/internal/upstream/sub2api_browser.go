package upstream

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/go-rod/rod"
	"github.com/go-rod/rod/lib/launcher"
	"github.com/go-rod/rod/lib/proto"
	"newapi-manager/internal/model"
)

const sub2apiBrowserLoginTTL = 5 * time.Minute
const sub2apiBrowserLoginMaxConcurrent = 2

type sub2APIBrowserLogin struct {
	credentialBinding string
	site              model.Site
	account           model.Account
	expiresAt         time.Time
	status            AuthStatus
	done              bool
	cancel            context.CancelFunc
}

type browserAuthResponse struct {
	kind   string
	status int
}

// BeginSub2APIBrowserLogin opens an isolated visible browser for a user to
// complete the site's own CAPTCHA and login flow. The manager captures only
// the configured site's login and identity responses over CDP.
func (c *Client) BeginSub2APIBrowserLogin(ctx context.Context, site model.Site, account model.Account) (Sub2APILoginChallenge, error) {
	binary, found := launcher.LookPath()
	if !found {
		return Sub2APILoginChallenge{}, errors.New("未发现已安装的 Chrome 或 Chromium 浏览器")
	}
	return c.startSub2APIBrowserLogin(ctx, site, account, binary, false)
}

func (c *Client) startSub2APIBrowserLogin(_ context.Context, site model.Site, account model.Account, binary string, headless bool) (Sub2APILoginChallenge, error) {
	if site.SystemID() != "sub2api" || strings.TrimSpace(account.Email) == "" || account.Password == "" {
		return Sub2APILoginChallenge{}, errors.New("Sub2API 浏览器登录账号无效")
	}
	if account.Disabled {
		return Sub2APILoginChallenge{}, errors.New("已停用账号不能发起登录")
	}
	if c.repo == nil {
		return Sub2APILoginChallenge{}, errors.New("账号仓库不可用")
	}
	loginURL, err := sub2APILoginPageURL(site.Domain)
	if err != nil {
		return Sub2APILoginChallenge{}, err
	}
	challengeID, err := randomSub2APILoginChallengeID()
	if err != nil {
		return Sub2APILoginChallenge{}, err
	}
	expiresAt := time.Now().Add(sub2apiBrowserLoginTTL)
	ctx, cancel := context.WithDeadline(c.life, expiresAt)
	login := &sub2APIBrowserLogin{
		site: site, account: account, credentialBinding: subBinding(site, account), expiresAt: expiresAt, cancel: cancel,
		status: AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateManual,
			InteractiveLoginSupported: true,
			Message:                   "请在刚打开的站点浏览器窗口中完成登录和验证，完成后回到这里检查结果",
		},
	}

	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		cancel()
		return Sub2APILoginChallenge{}, context.Canceled
	}
	activeCount := 0
	for id, active := range c.subBrowserLogins {
		if !time.Now().Before(active.expiresAt) {
			delete(c.subBrowserLogins, id)
			continue
		}
		if active.done {
			continue
		}
		activeCount++
		if active.credentialBinding == login.credentialBinding &&
			c.repo.AccountsFile(active.site) == c.repo.AccountsFile(site) &&
			active.account.UpstreamSessionToken == account.UpstreamSessionToken &&
			active.account.UpstreamSessionExpiresAt == account.UpstreamSessionExpiresAt {
			c.mu.Unlock()
			cancel()
			return Sub2APILoginChallenge{ID: id, Kind: "browser", ExpiresAt: active.expiresAt.Unix()}, nil
		}
	}
	if activeCount >= sub2apiBrowserLoginMaxConcurrent {
		c.mu.Unlock()
		cancel()
		return Sub2APILoginChallenge{}, errors.New("隔离浏览器登录数量已达上限，请稍后重试")
	}
	c.subBrowserLogins[challengeID] = login
	c.browserOperations.Add(1)
	c.mu.Unlock()

	go c.runSub2APIBrowserLogin(ctx, challengeID, login, binary, headless, loginURL)
	return Sub2APILoginChallenge{ID: challengeID, Kind: "browser", ExpiresAt: expiresAt.Unix()}, nil
}

func (c *Client) Sub2APIBrowserLoginStatus(challengeID string) (AuthStatus, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	login, ok := c.subBrowserLogins[challengeID]
	if !ok {
		return AuthStatus{}, false
	}
	if !login.done && !time.Now().Before(login.expiresAt) {
		login.done = true
		login.status = AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "浏览器登录已超时，请重新发起登录",
		}
		login.cancel()
	}
	return login.status, true
}

func (c *Client) CancelSub2APIBrowserLogin(challengeID string) bool {
	c.mu.Lock()
	login, ok := c.subBrowserLogins[challengeID]
	if ok {
		delete(c.subBrowserLogins, challengeID)
	}
	c.mu.Unlock()
	if ok {
		login.cancel()
	}
	return ok
}

func (c *Client) runSub2APIBrowserLogin(ctx context.Context, challengeID string, login *sub2APIBrowserLogin, binary string, headless bool, loginURL string) {
	defer c.browserOperations.Done()
	profileDir, err := os.MkdirTemp("", "api-manager-sub2api-login-")
	if err != nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "无法建立隔离的站点浏览器配置",
		})
		return
	}
	defer os.RemoveAll(profileDir)

	browserLauncher := launcher.New().Bin(binary).Headless(headless).UserDataDir(profileDir).
		Set("no-first-run", "").Set("no-default-browser-check", "")
	if browserProxy := sub2APIBrowserProxy(login.site, c.proxy); browserProxy != "" {
		browserLauncher.Proxy(browserProxy)
	}
	controlURL, err := browserLauncher.Launch()
	if err != nil {
		browserLauncher.Cleanup()
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "无法启动站点浏览器，请检查本机浏览器状态",
		})
		return
	}
	browser := rod.New().Context(ctx).ControlURL(controlURL)
	if err := browser.Connect(); err != nil {
		browserLauncher.Kill()
		browserLauncher.Cleanup()
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "无法连接站点浏览器",
		})
		return
	}
	defer func() {
		_ = browser.Close()
		browserLauncher.Kill()
		browserLauncher.Cleanup()
	}()
	page, err := browser.Page(proto.TargetCreateTarget{URL: "about:blank"})
	if err != nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "无法打开站点登录页面",
		})
		return
	}
	if err := (proto.NetworkEnable{}).Call(page); err != nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "站点浏览器登录监听无法启动",
		})
		return
	}
	events := page.Event()
	if err := page.Navigate(loginURL); err != nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "无法打开配置的 Sub2API 登录站点",
		})
		return
	}
	captured := captureSub2APIBrowserLogin(ctx, page, events, login.site.Domain, func(loginData, profileUser map[string]any) {
		if err := c.acquireSubLoginGate(ctx); err != nil {
			c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
				Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
				InteractiveLoginSupported: true, Message: "Sub2API 登录状态无法保存，请重新发起登录",
			})
			return
		}
		loginCtx := WithSub2APILoginBinding(ctx, login.site, login.account)
		status, err := c.persistSub2APILoginWithProfile(loginCtx, login.site, login.account, loginData, profileUser)
		c.releaseSubLoginGate()
		if err != nil {
			c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
				Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
				InteractiveLoginSupported: true, Message: "Sub2API 会话核验或保存失败，请重新发起登录",
			})
			return
		}
		c.finishSub2APIBrowserLogin(challengeID, status)
	})
	if !captured && ctx.Err() == nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "站点浏览器已关闭，登录未完成",
		})
	}
}

func captureSub2APIBrowserLogin(ctx context.Context, page *rod.Page, events <-chan *rod.Message, domain string, complete func(map[string]any, map[string]any)) bool {
	configured, err := url.Parse(domain)
	if err != nil {
		return false
	}
	pending := make(map[proto.NetworkRequestID]browserAuthResponse)
	var loginData map[string]any
	for {
		select {
		case <-ctx.Done():
			return false
		case message, ok := <-events:
			if !ok {
				return false
			}
			var received proto.NetworkResponseReceived
			if message.Load(&received) {
				if received.Response == nil || received.Response.Status < 200 || received.Response.Status >= 300 {
					continue
				}
				kind, matches := sub2APIBrowserResponseKindForOrigin(configured, received.Response.URL)
				if matches {
					pending[received.RequestID] = browserAuthResponse{kind: kind, status: received.Response.Status}
				}
				continue
			}
			var finished proto.NetworkLoadingFinished
			if !message.Load(&finished) {
				continue
			}
			response, exists := pending[finished.RequestID]
			if !exists {
				continue
			}
			delete(pending, finished.RequestID)
			body, err := proto.NetworkGetResponseBody{RequestID: finished.RequestID}.Call(page)
			if err != nil || body == nil {
				continue
			}
			payload := []byte(body.Body)
			if body.Base64Encoded {
				payload, err = base64.StdEncoding.DecodeString(body.Body)
				if err != nil {
					continue
				}
			}
			if len(payload) > 1<<20 {
				continue
			}
			if response.kind == "login" {
				if captured, valid := parseSub2APIBrowserLoginResponse(response.status, payload); valid {
					loginData = captured
				}
				continue
			}
			if loginData == nil {
				continue
			}
			if profileUser, valid := parseSub2APIBrowserMeResponse(response.status, payload); valid {
				complete(loginData, profileUser)
				return true
			}
		}
	}
}

func sub2APIBrowserProxy(site model.Site, configuredProxy string) string {
	if !site.UseProxy {
		return ""
	}
	return strings.TrimSpace(configuredProxy)
}

func sub2APIBrowserResponseKind(site model.Site, rawURL string) (string, bool) {
	configured, err := url.Parse(site.Domain)
	if err != nil {
		return "", false
	}
	return sub2APIBrowserResponseKindForOrigin(configured, rawURL)
}

func sub2APIBrowserResponseKindForOrigin(configured *url.URL, rawURL string) (string, bool) {
	response, err := url.Parse(rawURL)
	if err != nil || configured == nil || response.Scheme != configured.Scheme || !strings.EqualFold(response.Host, configured.Host) {
		return "", false
	}
	basePath := strings.TrimRight(configured.Path, "/")
	if basePath == "/" {
		basePath = ""
	}
	switch response.Path {
	case basePath + "/api/v1/auth/login", basePath + "/api/v1/auth/login/2fa":
		return "login", true
	case basePath + "/api/v1/auth/me":
		return "me", true
	default:
		return "", false
	}
}

func parseSub2APIBrowserLoginResponse(status int, body []byte) (map[string]any, bool) {
	if status < 200 || status >= 300 {
		return nil, false
	}
	var result map[string]any
	if json.Unmarshal(body, &result) != nil || number(result["code"]) != 0 {
		return nil, false
	}
	data, ok := result["data"].(map[string]any)
	if !ok || strings.TrimSpace(stringValue(data["access_token"])) == "" {
		return nil, false
	}
	user, ok := data["user"].(map[string]any)
	if !ok || upstreamIdentity(user["id"]) == "" {
		return nil, false
	}
	return data, true
}

func parseSub2APIBrowserMeResponse(status int, body []byte) (map[string]any, bool) {
	if status < 200 || status >= 300 {
		return nil, false
	}
	var result map[string]any
	if json.Unmarshal(body, &result) != nil || number(result["code"]) != 0 {
		return nil, false
	}
	user, ok := result["data"].(map[string]any)
	if !ok || upstreamIdentity(user["id"]) == "" {
		return nil, false
	}
	return user, true
}

func sub2APILoginPageURL(domain string) (string, error) {
	parsed, err := url.Parse(strings.TrimSpace(domain))
	if err != nil || (parsed.Scheme != "https" && parsed.Scheme != "http") || parsed.Host == "" || parsed.User != nil {
		return "", fmt.Errorf("Sub2API 站点地址无效")
	}
	parsed.Path = strings.TrimRight(parsed.Path, "/") + "/login"
	parsed.RawQuery = ""
	parsed.Fragment = ""
	return parsed.String(), nil
}

func (c *Client) finishSub2APIBrowserLogin(challengeID string, status AuthStatus) {
	c.mu.Lock()
	login, ok := c.subBrowserLogins[challengeID]
	if ok {
		login.status = status
		login.done = true
		login.cancel()
	}
	c.mu.Unlock()
}
