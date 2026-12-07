package upstream

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/go-rod/rod"
	"github.com/go-rod/rod/lib/launcher"
	"github.com/go-rod/rod/lib/proto"
	"newapi-manager/internal/browserworker"
	"newapi-manager/internal/captchaocr"
	"newapi-manager/internal/model"
)

const sub2apiBrowserLoginTTL = 5 * time.Minute
const sub2apiBrowserLoginMaxConcurrent = 2

var sub2APILoginCaptchaPattern = regexp.MustCompile(`^[A-Za-z0-9]{4,8}$`)
var browserNetworkErrorPattern = regexp.MustCompile(`NET::ERR_[A-Z0-9_]+`)

type sub2APIBrowserLogin struct {
	site              model.Site
	account           model.Account
	credentialBinding string
	expiresAt         time.Time
	status            AuthStatus
	done              bool
	cancel            context.CancelFunc
}

type browserAuthResponse struct {
	kind   string
	status int
}

type browserLoginCaptchaForm struct {
	Ready         bool   `json:"ready"`
	Retry         bool   `json:"retry"`
	Reason        string `json:"reason"`
	Image         string `json:"image"`
	PageURL       string `json:"page_url"`
	FormAction    string `json:"form_action"`
	ImageComplete bool   `json:"image_complete"`
	ImageWidth    int    `json:"image_width"`
}

// SetSub2APILoginCaptchaRecognizer shares the explicitly configured local OCR
// service with the account login flow. Call it before serving requests.
func (c *Client) SetSub2APILoginCaptchaRecognizer(recognizer captchaocr.Recognizer) {
	c.mu.Lock()
	c.sub2APILoginOCR = recognizer
	c.mu.Unlock()
}

// ConfigureBrowserWorker is called before serving requests.
func (c *Client) ConfigureBrowserWorker(endpoint, token string) error {
	if endpoint == "" && token == "" {
		return nil
	}
	worker, err := browserworker.New(endpoint, token)
	if err != nil {
		return err
	}
	c.browserWorker = worker
	return nil
}

// BeginSub2APIBrowserLogin opens an isolated visible browser for a user to
// complete the site's own CAPTCHA and login flow. The manager captures only
// the configured site's login and identity responses over CDP.
func (c *Client) BeginSub2APIBrowserLogin(ctx context.Context, site model.Site, account model.Account) (Sub2APILoginChallenge, error) {
	if c.browserWorker != nil {
		return c.startSub2APIBrowserLogin(ctx, site, account, "", false)
	}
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
	browser, closeBrowser, err := c.openSub2APIBrowser(ctx, login.site, binary, headless)
	if err != nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: err.Error(),
		})
		return
	}
	defer closeBrowser()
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
	bufferedEvents := make(chan *rod.Message, 256)
	go func() {
		defer close(bufferedEvents)
		for {
			select {
			case <-ctx.Done():
				return
			case event, ok := <-events:
				if !ok {
					return
				}
				select {
				case bufferedEvents <- event:
				case <-ctx.Done():
					return
				}
			}
		}
	}()
	captureDone := make(chan bool, 1)
	captureFinished := make(chan struct{})
	go func() {
		defer close(captureFinished)
		captureDone <- captureSub2APIBrowserLogin(ctx, page, bufferedEvents, login.site.Domain, func(message string) {
			c.updateSub2APIBrowserLoginStatus(challengeID, message)
		}, func(loginData, profileUser map[string]any) {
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
	}()
	navigationResult := make(chan error, 1)
	c.updateSub2APIBrowserLoginStatus(challengeID, "正在通过站点代理打开登录页")
	go func() {
		navigationResult <- page.Timeout(25 * time.Second).Navigate(loginURL)
	}()
	message, submitted := c.prepareSub2APILoginPage(ctx, page, login, captureFinished, navigationResult, func(message string) {
		c.updateSub2APIBrowserLoginStatus(challengeID, message)
	})
	if submitted {
		message = "本机 OCR 已识别并提交图形验证码，正在核对登录身份"
	}
	if ctx.Err() == nil {
		c.updateSub2APIBrowserLoginStatus(challengeID, message)
	}
	captured := <-captureDone
	if !captured && ctx.Err() == nil {
		c.finishSub2APIBrowserLogin(challengeID, AuthStatus{
			Type: AuthTypeSub2APIPassword, Status: AuthStateInvalid,
			InteractiveLoginSupported: true, Message: "站点浏览器已关闭，登录未完成",
		})
	}
}

func (c *Client) openSub2APIBrowser(ctx context.Context, site model.Site, binary string, headless bool) (*rod.Browser, func(), error) {
	browser := rod.New().Context(ctx)
	if binary == "" && c.browserWorker != nil {
		client, closeWorker, err := c.browserWorker.Connect(ctx, site.UseProxy)
		if err != nil {
			return nil, nil, errors.New("无法启动服务端站点浏览器，请检查浏览器服务状态")
		}
		browser.Client(client)
		if err := browser.Connect(); err != nil {
			closeWorker()
			return nil, nil, errors.New("无法连接服务端站点浏览器")
		}
		return browser, closeWorker, nil
	}

	profileDir, err := os.MkdirTemp("", "api-manager-sub2api-login-")
	if err != nil {
		return nil, nil, errors.New("无法建立隔离的站点浏览器配置")
	}
	browserLauncher := launcher.New().Context(ctx).Bin(binary).Headless(headless).UserDataDir(profileDir).
		Set("no-first-run", "").Set("no-default-browser-check", "")
	if proxy := sub2APIBrowserProxy(site, c.proxy); proxy != "" {
		browserLauncher.Proxy(proxy)
	}
	closeLocal := func() {
		browserLauncher.Kill()
		browserLauncher.Cleanup()
		_ = os.RemoveAll(profileDir)
	}
	controlURL, err := browserLauncher.Launch()
	if err != nil {
		// The launcher handles a partially started process on failure.
		browserLauncher.Cleanup()
		_ = os.RemoveAll(profileDir)
		return nil, nil, errors.New("无法启动站点浏览器，请检查本机浏览器状态")
	}
	if err := browser.ControlURL(controlURL).Connect(); err != nil {
		closeLocal()
		return nil, nil, errors.New("无法连接站点浏览器")
	}
	return browser, func() {
		_ = browser.Close()
		closeLocal()
	}, nil
}

func browserNavigationErrorKind(err error) string {
	if err == nil {
		return "unknown"
	}
	message := strings.ToLower(err.Error())
	if match := browserNetworkErrorPattern.FindString(strings.ToUpper(err.Error())); match != "" {
		return strings.TrimPrefix(strings.ToLower(match), "net::")
	}
	if strings.Contains(message, "timeout") || strings.Contains(message, "deadline exceeded") {
		return "navigation_timeout"
	}
	if strings.Contains(message, "context canceled") || strings.Contains(message, "context cancelled") {
		return "navigation_canceled"
	}
	for _, marker := range []string{
		"net::err_name_not_resolved", "net::err_connection_refused", "net::err_connection_timed_out",
		"net::err_proxy_connection_failed", "net::err_tunnel_connection_failed", "net::err_cert_authority_invalid",
		"net::err_cert_common_name_invalid", "net::err_ssl_protocol_error", "net::err_internet_disconnected",
	} {
		if strings.Contains(message, marker) {
			return marker
		}
	}
	var networkError net.Error
	if errors.As(err, &networkError) && networkError.Timeout() {
		return "network_timeout"
	}
	return "browser_navigation_error"
}

const sub2APILoginCaptchaReadScript = `() => {
  const captcha = document.querySelector('#login-captcha') || document.querySelector('input[name="captcha_code"]');
  const form = captcha && captcha.form ? captcha.form : document.querySelector('form');
  if (!form) return { ready: false, retry: true, reason: 'form_missing', page_url: location.href, form_action: location.href };
  const email = form.querySelector('input[type="email"], input[name="email"], input[autocomplete="email"]');
  const password = form.querySelector('input[type="password"], input[name="password"]');
  const code = form.querySelector('#login-captcha, input[name="captcha_code"]');
  let image = document.querySelector('#login-captcha-image');
  if (image && image.tagName !== 'IMG') image = image.querySelector('img');
  if (!image) image = document.querySelector('img[alt*="验证码"], img[alt*="captcha" i]');
  if (!email || !password || !code || !image || !image.complete || image.naturalWidth < 1) {
    return { ready: false, retry: true, reason: !email ? 'email_missing' : !password ? 'password_missing' : !code ? 'code_missing' : !image ? 'image_missing' : 'image_loading', page_url: location.href, form_action: form.action || location.href };
  }
  try {
    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    canvas.getContext('2d').drawImage(image, 0, 0);
    return { ready: true, image: canvas.toDataURL('image/png'), page_url: location.href, form_action: form.action || location.href };
  } catch (_) {
    return { ready: false, retry: false, reason: 'image_unreadable', page_url: location.href, form_action: form.action || location.href };
  }
}`

func readSub2APILoginCaptchaPage(page *rod.Page) (browserLoginCaptchaForm, bool, error) {
	result, err := page.Eval(sub2APILoginCaptchaReadScript)
	if err != nil || result == nil {
		return browserLoginCaptchaForm{}, true, err
	}
	encoded, err := result.Value.MarshalJSON()
	if err != nil {
		return browserLoginCaptchaForm{}, false, err
	}
	var form browserLoginCaptchaForm
	if err := json.Unmarshal(encoded, &form); err != nil {
		return browserLoginCaptchaForm{}, false, err
	}
	return form, form.Retry, nil
}

func sub2APIBrowserLoginPageAllowed(domain, expectedURL, currentURL string) bool {
	return sub2APIBrowserLoginPageReason(domain, expectedURL, currentURL) == "ready"
}

func sub2APIBrowserLoginPageReason(domain, expectedURL, currentURL string) string {
	configured, err := url.Parse(domain)
	if err != nil {
		return "invalid_site_url"
	}
	expected, err := url.Parse(expectedURL)
	if err != nil {
		return "invalid_login_url"
	}
	current, err := url.Parse(currentURL)
	if err != nil || current.Host == "" {
		return "page_loading"
	}
	if !sameBrowserOrigin(configured, current) {
		return "site_verification_pending"
	}
	if current.Path != expected.Path {
		return "waiting_for_login_form"
	}
	return "ready"
}

func waitSub2APILoginPoll(ctx context.Context, browserDone <-chan struct{}) bool {
	timer := time.NewTimer(300 * time.Millisecond)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-browserDone:
		return false
	case <-timer.C:
		return true
	}
}

func captureSub2APIBrowserLogin(ctx context.Context, page *rod.Page, events <-chan *rod.Message, domain string, rejected func(string), complete func(map[string]any, map[string]any)) bool {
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
				if received.Response == nil {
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
					rejected("站点已收到登录请求，正在核验会话")
				} else {
					rejected("站点未接受本次登录，请查看浏览器提示并检查图形验证码或账号凭据")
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

func (c *Client) prepareSub2APILoginPage(ctx context.Context, page *rod.Page, login *sub2APIBrowserLogin, browserDone <-chan struct{}, navigationResult <-chan error, report func(string)) (string, bool) {
	loginURL, err := sub2APILoginPageURL(login.site.Domain)
	if err != nil {
		return "站点登录地址无效，请检查站点配置", false
	}
	var form browserLoginCaptchaForm
	var navigationErr error
	navigationPending := true
	for {
		select {
		case <-ctx.Done():
			return "浏览器登录已结束", false
		case <-browserDone:
			return "浏览器登录已结束", false
		case navigationErr = <-navigationResult:
			navigationPending = false
			navigationResult = nil
			if navigationErr != nil {
				report("站点页面导航遇到网络问题（" + browserNavigationErrorKind(navigationErr) + "），仍在等待页面可用")
			}
		default:
		}
		pageURLResult, infoErr := page.Eval(`() => location.href`)
		if infoErr != nil || pageURLResult == nil {
			report("正在等待站点页面加载")
			if !waitSub2APILoginPoll(ctx, browserDone) {
				return "浏览器登录已结束", false
			}
			continue
		}
		if pageReason := sub2APIBrowserLoginPageReason(login.site.Domain, loginURL, pageURLResult.Value.Str()); pageReason != "ready" {
			if navigationPending && pageReason == "page_loading" {
				report("正在通过站点代理加载登录页面")
			}
			report("请在隔离浏览器中完成站点安全验证，登录表单出现后会自动继续（" + pageReason + "）")
			if !waitSub2APILoginPoll(ctx, browserDone) {
				return "浏览器登录已结束", false
			}
			continue
		}
		var retry bool
		var readErr error
		form, retry, readErr = readSub2APILoginCaptchaPage(page)
		if readErr == nil && form.Ready {
			break
		}
		if retry {
			report("站点登录表单或验证码正在加载，等待页面就绪")
			if !waitSub2APILoginPoll(ctx, browserDone) {
				return "浏览器登录已结束", false
			}
			continue
		}
		if readErr != nil {
			return "站点登录页面结构无法读取，请在浏览器窗口完成登录", false
		}
		switch form.Reason {
		case "image_unreadable":
			return "站点图形验证码禁止读取，请在浏览器窗口完成登录", false
		case "image_missing":
			return "站点登录页未提供图形验证码图片，请在浏览器窗口完成登录", false
		case "form_missing", "email_missing", "password_missing", "code_missing":
			return "站点登录表单与已支持的邮箱、密码或验证码字段不匹配，请在浏览器窗口完成登录", false
		default:
			return "站点登录页无法提供可识别的验证码图片，请在浏览器窗口完成登录", false
		}
	}
	if !sub2APIBrowserLoginFormAllowed(login.site.Domain, loginURL, form.PageURL, form.FormAction) {
		return "站点登录页跳转到其他地址，未自动填写登录信息", false
	}

	c.mu.Lock()
	recognizer := c.sub2APILoginOCR
	c.mu.Unlock()
	if recognizer == nil {
		return "本机图形验证码识别服务未配置，请在站点浏览器窗口完成登录", false
	}
	ocrCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	recognition, err := recognizer.Recognize(ocrCtx, form.Image)
	cancel()
	if ctx.Err() != nil {
		return "浏览器登录已取消", false
	}
	if err != nil {
		return "本机图形验证码识别暂不可用，请在站点浏览器窗口完成登录", false
	}
	if !sub2APILoginCaptchaPattern.MatchString(recognition.Text) || (recognition.Status != "recognized" && recognition.Status != "needs_review") {
		return "未能识别图形验证码，请在站点浏览器窗口输入后登录", false
	}
	if recognition.Status != "recognized" || recognition.Confidence < 0.7 {
		if err := fillSub2APILoginForm(page, login.account, recognition.Text, false); err != nil {
			return fmt.Sprintf("OCR 已生成候选，但%v，请在站点浏览器窗口完成登录", sub2APILoginFormFailureMessage(err)), false
		}
		return fmt.Sprintf("OCR 候选需要核对（模型评分 %.0f/100，不等同正确率），已填入浏览器验证码框，请确认后登录", recognition.Confidence*100), false
	}
	if err := fillSub2APILoginForm(page, login.account, recognition.Text, true); err != nil {
		return fmt.Sprintf("OCR 已识别验证码，但%v，请在站点浏览器窗口登录", sub2APILoginFormFailureMessage(err)), false
	}
	return "本机 OCR 已识别图形验证码，正在提交登录", true
}

func sub2APILoginFormFailureMessage(err error) string {
	if err == nil {
		return "登录表单自动填写未完成"
	}
	switch err.Error() {
	case "browser_script_failed":
		return "浏览器页面脚本执行失败"
	case "form_missing":
		return "未找到站点登录表单"
	case "form_fields_missing":
		return "站点登录表单缺少已支持的邮箱、密码或验证码字段"
	case "submit_button_missing":
		return "未找到站点登录按钮"
	case "submit_button_disabled":
		return "站点登录按钮仍处于禁用状态"
	default:
		return "站点登录表单未能自动填写"
	}
}

func sub2APIBrowserLoginFormAllowed(domain, loginURL, pageURL, formAction string) bool {
	configured, err := url.Parse(domain)
	if err != nil || configured == nil {
		return false
	}
	expected, err := url.Parse(loginURL)
	if err != nil || expected == nil {
		return false
	}
	page, err := url.Parse(pageURL)
	if err != nil || !sameBrowserOrigin(configured, page) || page.Path != expected.Path {
		return false
	}
	action, err := url.Parse(formAction)
	if err != nil || !sameBrowserOrigin(configured, action) {
		return false
	}
	return action.Path == expected.Path || action.Path == browserLoginAPIPath(configured.Path)
}

func sub2APIBrowserProxy(site model.Site, configuredProxy string) string {
	if !site.UseProxy {
		return ""
	}
	return strings.TrimSpace(configuredProxy)
}

func sameBrowserOrigin(configured, candidate *url.URL) bool {
	return configured != nil && candidate != nil &&
		strings.EqualFold(configured.Scheme, candidate.Scheme) &&
		strings.EqualFold(configured.Host, candidate.Host)
}

func browserLoginAPIPath(sitePath string) string {
	basePath := strings.TrimRight(sitePath, "/")
	if basePath == "/" {
		basePath = ""
	}
	return basePath + "/api/v1/auth/login"
}

func fillSub2APILoginForm(page *rod.Page, account model.Account, captchaCode string, submit bool) error {
	result, err := page.Eval(`async (emailValue, passwordValue, captchaValue, submitForm) => {
  const captcha = document.querySelector('#login-captcha') || document.querySelector('input[name="captcha_code"]');
  const form = captcha && captcha.form ? captcha.form : document.querySelector('form');
  if (!form) return 'form_missing';
  const email = form.querySelector('input[type="email"], input[name="email"], input[autocomplete="email"]');
  const password = form.querySelector('input[type="password"], input[name="password"]');
  const code = form.querySelector('#login-captcha, input[name="captcha_code"]');
  if (!email || !password || !code) return 'form_fields_missing';
  const setValue = (element, value) => {
    const prototype = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(prototype, 'value').set;
    setter.call(element, value);
    element.dispatchEvent(new Event('input', { bubbles: true }));
    element.dispatchEvent(new Event('change', { bubbles: true }));
  };
  setValue(email, emailValue);
  setValue(password, passwordValue);
  setValue(code, captchaValue);
  if (submitForm) {
    const button = form.querySelector('button[type="submit"], input[type="submit"], button');
    if (!button) return 'submit_button_missing';
    for (let attempt = 0; attempt < 30; attempt++) {
      if (!button.disabled) {
        button.click();
        return 'submitted';
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    return 'submit_button_disabled';
  }
  return 'filled';
}`, account.Email, account.Password, captchaCode, submit)
	if err != nil || result == nil {
		return errors.New("browser_script_failed")
	}
	if result.Value.Str() != "filled" && result.Value.Str() != "submitted" {
		return errors.New(result.Value.Str())
	}
	return nil
}

func (c *Client) updateSub2APIBrowserLoginStatus(challengeID, message string) {
	c.mu.Lock()
	if login, ok := c.subBrowserLogins[challengeID]; ok && !login.done {
		login.status.Message = message
	}
	c.mu.Unlock()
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
