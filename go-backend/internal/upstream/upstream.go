package upstream

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/browserworker"
	"newapi-manager/internal/captchaocr"
	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

const defaultQuotaUnit = 500000

type HTTPError struct{ Status int }

func (e *HTTPError) Error() string   { return fmt.Sprintf("HTTP %d", e.Status) }
func (e *HTTPError) StatusCode() int { return e.Status }

type BusinessError struct{ Message string }

func (e *BusinessError) Error() string { return e.Message }

// Client implements the supported New API protocol. HTTP transport is kept on
// the client so tests can provide an httptest transport without any global hook.
type Client struct {
	repo               *store.Repository
	proxy              string
	http               *http.Client
	direct             *http.Client
	mu                 sync.Mutex
	cache              map[string]probeEntry
	sessions           map[string]sessionEntry
	subSessions        map[string]subSession
	subLoginChallenges map[string]sub2APILoginChallengeBinding
	subBrowserLogins   map[string]*sub2APIBrowserLogin
	sub2APILoginOCR    captchaocr.Recognizer
	browserWorker      *browserworker.Client
	subLoginGate       chan struct{}
	loginGate          chan struct{}
	loginGap           time.Duration
	lastLogin          time.Time
	owned              []*http.Transport
	closed             bool
	life               context.Context
	cancel             context.CancelFunc
	operations         sync.WaitGroup
	browserOperations  sync.WaitGroup
	rotationConfig     RotationConfig
	rotation           *rotationGate
}

type probeEntry struct {
	value   map[string]any
	expires time.Time
}

func New(repo *store.Repository, proxy string) *Client {
	base, ok := http.DefaultTransport.(*http.Transport)
	if !ok {
		base = &http.Transport{}
	}
	direct, proxied := base.Clone(), base.Clone()
	direct.Proxy, proxied.Proxy = nil, nil
	if proxy != "" {
		proxied.Proxy = func(*http.Request) (*url.URL, error) { return url.Parse(proxy) }
	}
	newHTTP := func(t *http.Transport) *http.Client {
		return &http.Client{Transport: t, Timeout: 20 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	}
	life, cancel := context.WithCancel(context.Background())
	return &Client{repo: repo, proxy: proxy, http: newHTTP(proxied), direct: newHTTP(direct), cache: make(map[string]probeEntry), sessions: make(map[string]sessionEntry), subSessions: make(map[string]subSession), subLoginChallenges: make(map[string]sub2APILoginChallengeBinding), subBrowserLogins: make(map[string]*sub2APIBrowserLogin), subLoginGate: make(chan struct{}, 1), loginGate: make(chan struct{}, 1), loginGap: 1500 * time.Millisecond, owned: []*http.Transport{direct, proxied}, life: life, cancel: cancel}
}

// SetHTTPClient borrows a caller-owned transport for tests. Configure it before
// starting requests; Close never closes the injected transport. Nil is a no-op.
func (c *Client) SetHTTPClient(h *http.Client) {
	if h != nil {
		c.http = h
		c.direct = h
	}
}

func (c *Client) Close() {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		c.operations.Wait()
		return
	}
	c.closed = true
	c.sessions = make(map[string]sessionEntry)
	c.subSessions = make(map[string]subSession)
	c.subLoginChallenges = make(map[string]sub2APILoginChallengeBinding)
	for _, login := range c.subBrowserLogins {
		login.cancel()
	}
	c.subBrowserLogins = make(map[string]*sub2APIBrowserLogin)
	c.cancel()
	c.mu.Unlock()
	c.operations.Wait()
	c.browserOperations.Wait()
	for _, t := range c.owned {
		t.CloseIdleConnections()
	}
}

func siteURL(s model.Site, path string) string {
	base := strings.TrimRight(strings.TrimSpace(s.Domain), "/")
	if path == "" {
		return base
	}
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	return base + path
}

func accountIdentity(a model.Account) string {
	if strings.EqualFold(a.Auth, "cookie") {
		if a.APIUser != "" {
			return a.APIUser
		}
	}
	if a.UserID != "" {
		return a.UserID
	}
	return a.Username
}

func headers(s model.Site, a *model.Account) http.Header {
	h := make(http.Header)
	h.Set("User-Agent", "newapi-manager-go")
	h.Set("Accept", "application/json, text/plain, */*")
	h.Set("Accept-Language", "zh-CN,zh;q=0.9,en;q=0.8")
	h.Set("Referer", siteURL(s, "/console"))
	h.Set("Origin", strings.TrimRight(s.Domain, "/"))
	h.Set("Cache-Control", "no-store")
	if s.SystemID() == "sub2api" {
		h.Set("Referer", siteURL(s, "/dashboard"))
		if a.UpstreamSessionToken != "" {
			h.Set("Authorization", "Bearer "+a.UpstreamSessionToken)
		}
		return h
	}
	key := s.APIUserKey
	if key == "" {
		key = "new-api-user"
	}
	h.Set(key, accountIdentity(*a))
	if strings.EqualFold(a.Auth, "cookie") {
		parts := make([]string, 0, len(a.Cookies))
		for k, v := range a.Cookies {
			if k != "" && v != "" {
				parts = append(parts, k+"="+v)
			}
		}
		if len(parts) > 0 {
			h.Set("Cookie", strings.Join(parts, "; "))
		}
	} else if a.AccessToken != "" {
		h.Set("Authorization", "Bearer "+a.AccessToken)
	}
	return h
}

func (c *Client) do(ctx context.Context, s model.Site, a *model.Account, method, path string, body any) (map[string]any, int, error) {
	if s.SystemID() == "sub2api" && a != nil {
		return c.subRequest(ctx, s, *a, method, path, body)
	}
	if a != nil && isAgentLogin(s, *a) {
		return c.agentRequest(ctx, s, *a, method, path, body)
	}
	out, status, _, err := c.requestRaw(ctx, s, a, method, path, body)
	return out, status, err
}

func (c *Client) requestRaw(ctx context.Context, s model.Site, a *model.Account, method, path string, body any) (map[string]any, int, []*http.Cookie, error) {
	return c.requestRawWithIdempotencyKey(ctx, s, a, method, path, body, "")
}

func (c *Client) requestRawWithIdempotencyKey(ctx context.Context, s model.Site, a *model.Account, method, path string, body any, idempotencyKey string) (map[string]any, int, []*http.Cookie, error) {
	return c.requestRawWithOptions(ctx, s, a, method, path, body, rawRequestOptions{idempotencyKey: idempotencyKey})
}

type rawRequestOptions struct {
	idempotencyKey string
	inferenceKey   string
}

func (c *Client) requestRawWithOptions(ctx context.Context, s model.Site, a *model.Account, method, path string, body any, options rawRequestOptions) (map[string]any, int, []*http.Cookie, error) {
	ctx, done, err := c.beginOperation(ctx)
	if err != nil {
		return nil, 0, nil, err
	}
	defer done()
	unlock, err := c.lockProxyRequest(ctx, s.UseProxy)
	if err != nil {
		return nil, 0, nil, err
	}
	defer unlock()
	var rd io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return nil, 0, nil, err
		}
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, strings.ToUpper(method), siteURL(s, path), rd)
	if err != nil {
		return nil, 0, nil, err
	}
	if a != nil {
		req.Header = headers(s, a)
	} else {
		req.Header.Set("User-Agent", "newapi-manager-go")
		req.Header.Set("Accept", "application/json")
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if strings.EqualFold(method, http.MethodPost) && (path == "/api/v1/keys" || path == "/api/token/") {
		// Idempotency-Key makes net/http treat a request as replayable. Keep
		// creation single-dispatch even when a reused connection breaks.
		req.GetBody = nil
		if req.Body == nil || req.Body == http.NoBody {
			req.Body = io.NopCloser(bytes.NewReader(nil))
			req.ContentLength = -1
		}
	}
	if options.idempotencyKey != "" {
		req.Header.Set("Idempotency-Key", options.idempotencyKey)
	}
	httpClient := c.http
	if !s.UseProxy && c.direct != nil {
		httpClient = c.direct
	}
	if options.inferenceKey != "" {
		req.Header.Set("Authorization", "Bearer "+options.inferenceKey)
		// Gateway requests use only the selected inference credential.
		keyClient := *httpClient
		keyClient.Jar = nil
		keyClient.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
		httpClient = &keyClient
	}
	var resp *http.Response
	var raw []byte
	for attempt := 0; attempt < 2; attempt++ {
		resp, err = httpClient.Do(req)
		if err != nil {
			return nil, 0, nil, err
		}
		raw, err = io.ReadAll(io.LimitReader(resp.Body, (4<<20)+1))
		resp.Body.Close()
		if err != nil {
			return nil, resp.StatusCode, nil, err
		}
		if len(raw) > 4<<20 {
			return nil, resp.StatusCode, nil, fmt.Errorf("upstream response exceeds 4 MiB")
		}
		if blocked := blockedResponse(resp.StatusCode, raw); blocked != nil {
			return blocked, resp.StatusCode, resp.Cookies(), nil
		}
		if strings.EqualFold(method, http.MethodPost) && (path == "/api/v1/keys" || path == "/api/token/" || path == "/api/user/login") {
			break
		}
		if s.SystemID() != "newapi" || s.ID != "anyrouter" || resp.StatusCode != 200 {
			break
		}
		match := wafChallenge.FindSubmatch(raw)
		if len(match) < 2 {
			break
		}
		if attempt != 0 {
			return map[string]any{"success": false, "blocked": "challenge", "message": "WAF 挑战未通过，需要兼容的浏览器 TLS 传输"}, resp.StatusCode, nil, nil
		}
		proof, solveErr := solveChallenge(string(match[1]))
		if solveErr != nil {
			break
		}
		// Only the known edge challenge permits one repeat; application errors
		// and uncertain POST responses never enter this branch.
		addWAFProof(req, resp, proof)
		if req.GetBody != nil {
			req.Body, err = req.GetBody()
			if err != nil {
				return nil, 0, nil, err
			}
		}
	}
	var out map[string]any
	if len(bytes.TrimSpace(raw)) > 0 {
		if err := json.Unmarshal(raw, &out); err != nil {
			if resp.StatusCode != 200 {
				return map[string]any{}, resp.StatusCode, resp.Cookies(), nil
			}
			return nil, resp.StatusCode, nil, fmt.Errorf("response is not JSON (browser/WAF verification may be required)")
		}
	} else {
		out = map[string]any{}
	}
	return out, resp.StatusCode, resp.Cookies(), nil
}

func (c *Client) Request(ctx context.Context, s model.Site, a model.Account, method, path string, body any) (map[string]any, error) {
	return c.request(ctx, s, a, method, path, body, "")
}

// RequestWithIdempotencyKey is intentionally limited to the Sub2API key-create
// endpoint so callers cannot attach arbitrary upstream headers.
func (c *Client) RequestWithIdempotencyKey(ctx context.Context, s model.Site, a model.Account, method, path string, body any, idempotencyKey string) (map[string]any, error) {
	if s.SystemID() != "sub2api" || !strings.EqualFold(method, http.MethodPost) || path != "/api/v1/keys" {
		return nil, fmt.Errorf("idempotency key is limited to Sub2API key creation")
	}
	if err := validateKeyIdempotencyKey(idempotencyKey); err != nil {
		return nil, err
	}
	return c.request(ctx, s, a, method, path, body, idempotencyKey)
}

func validateKeyIdempotencyKey(idempotencyKey string) error {
	if idempotencyKey == "" || len(idempotencyKey) > 128 || strings.TrimSpace(idempotencyKey) != idempotencyKey {
		return fmt.Errorf("invalid idempotency key")
	}
	for _, char := range idempotencyKey {
		if char < 0x21 || char > 0x7e {
			return fmt.Errorf("invalid idempotency key")
		}
	}
	return nil
}

func (c *Client) request(ctx context.Context, s model.Site, a model.Account, method, path string, body any, idempotencyKey string) (map[string]any, error) {
	var out map[string]any
	var status int
	var err error
	if idempotencyKey != "" {
		out, status, err = c.subRequestWithIdempotencyKey(ctx, s, a, method, path, body, idempotencyKey)
	} else {
		out, status, err = c.do(ctx, s, &a, method, path, body)
	}
	if err != nil {
		return nil, err
	}
	if status < 200 || status >= 300 {
		return out, &HTTPError{Status: status}
	}
	if s.SystemID() == "sub2api" {
		data, err := subData(out, status)
		if err != nil {
			return nil, err
		}
		return map[string]any{"success": true, "data": data}, nil
	}
	return out, nil
}

func (c *Client) Query(ctx context.Context, s model.Site, a model.Account) (map[string]any, error) {
	if s.SystemID() == "sub2api" {
		return c.subQuery(ctx, s, a)
	}
	path := s.UserInfoPath
	if path == "" {
		path = "/api/user/self"
	}
	out, status, err := c.do(ctx, s, &a, http.MethodGet, path, nil)
	result := map[string]any{"name": a.Name, "success": false}
	if err != nil {
		result["error"] = err.Error()
		result["reason"] = "site_down"
		return result, nil
	}
	if status != http.StatusOK {
		result["error"] = fmt.Sprintf("HTTP %d", status)
		result["reason"] = classify(status)
		if out["blocked"] != nil {
			result["blocked"] = out["blocked"]
			result["error"] = out["message"]
		}
		return result, nil
	}
	if ok, _ := out["success"].(bool); !ok {
		msg := stringValue(out["message"])
		if msg == "" {
			msg = "Unknown"
		}
		result["error"] = "API returned failure: " + msg
		result["reason"] = "api_error"
		return result, nil
	}
	data, _ := out["data"].(map[string]any)
	expectedID := ""
	switch strings.ToLower(a.Auth) {
	case "cookie":
		expectedID = a.APIUser
	case "token":
		expectedID = a.UserID
	default:
		if a.UserID != "" {
			expectedID = a.UserID
		} else if a.APIUser != "" {
			expectedID = a.APIUser
		}
	}
	if observedID := upstreamIdentity(data["id"]); observedID != "" {
		if expectedID != "" && observedID != expectedID {
			result["error"] = "上游会话与账号配置的用户身份不一致"
			result["reason"] = "auth_rejected"
			return result, nil
		}
		result["user_id"] = observedID
	} else if expectedID != "" {
		result["user_id"] = expectedID
	}
	quota, validQuota := data["quota"].(float64)
	if !validQuota {
		result["error"] = "upstream response is missing a numeric quota"
		result["reason"] = "api_error"
		return result, nil
	}
	unit := s.QuotaPerUnit
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	result["success"] = true
	result["quota"] = round(quota / float64(unit))
	result["used"] = round(number(data["used_quota"]) / float64(unit))
	result["username"] = stringValue(data["username"])
	return result, nil
}

func upstreamIdentity(value any) string {
	switch id := value.(type) {
	case string:
		return strings.TrimSpace(id)
	case float64:
		if id > 0 && id == float64(int64(id)) {
			return fmt.Sprint(int64(id))
		}
	case json.Number:
		if parsed, err := id.Int64(); err == nil && parsed > 0 {
			return fmt.Sprint(parsed)
		}
	case int:
		if id > 0 {
			return fmt.Sprint(id)
		}
	case int64:
		if id > 0 {
			return fmt.Sprint(id)
		}
	}
	return ""
}

func classify(status int) string {
	switch status {
	case 401, 403:
		return "auth_rejected"
	case 429:
		return "rate_limited"
	default:
		if status >= 500 {
			return "site_down"
		}
		return "unknown"
	}
}
func number(v any) float64 {
	switch x := v.(type) {
	case float64:
		return x
	case float32:
		return float64(x)
	case int:
		return float64(x)
	case int64:
		return float64(x)
	case json.Number:
		n, _ := x.Float64()
		return n
	}
	return 0
}
func stringValue(v any) string { s, _ := v.(string); return s }
func round(v float64) float64  { return float64(int64(v*100+0.5)) / 100 }

func (c *Client) Checkin(ctx context.Context, s model.Site, a model.Account, turnstile string) (map[string]any, error) {
	if s.SystemID() == "sub2api" {
		return nil, fmt.Errorf("此站点签到需使用单独配置的原站入口")
	}
	if isAgentLogin(s, a) {
		return c.agentCheckin(ctx, s, a)
	}
	path := s.SignInPath
	if path == "" {
		path = "/api/user/checkin"
	}
	if turnstile != "" {
		sep := "?"
		if strings.Contains(path, "?") {
			sep = "&"
		}
		encoded := strings.ReplaceAll(url.QueryEscape(turnstile), "+", "%20")
		path += sep + "turnstile=" + encoded
	}
	out, status, err := c.do(ctx, s, &a, http.MethodPost, path, nil)
	return checkinResult(a, out, status, err), nil
}

func checkinResult(a model.Account, out map[string]any, status int, err error) map[string]any {
	r := map[string]any{"name": a.Name, "success": false}
	if err != nil {
		r["message"] = err.Error()
		return r
	}
	if status != http.StatusOK {
		r["message"] = fmt.Sprintf("HTTP %d", status)
		if out["blocked"] != nil {
			r["blocked"] = out["blocked"]
			r["message"] = out["message"]
		}
		return r
	}
	success, validSuccess := out["success"].(bool)
	msg := stringValue(out["message"])
	if success {
		r["success"] = true
		if msg == "" {
			msg = "签到成功"
		}
		r["message"] = msg
		r["already_signed"] = false
		return r
	}
	if strings.Contains(msg, "图形验证码") {
		r["message"], r["status"], r["requires_browser"] = msg, "manual", true
		return r
	}
	if strings.Contains(strings.ToLower(msg), "turnstile") {
		r["message"] = msg
		r["turnstile_blocked"] = true
		return r
	}
	if validSuccess && !success && msg == "今日已签到" {
		r["success"] = true
		r["message"] = msg
		r["already_signed"] = true
		return r
	}
	r["message"] = msg
	if msg == "" {
		r["message"] = "签到失败"
	}
	return r
}

func (c *Client) Info(ctx context.Context, s model.Site, a model.Account) (map[string]any, error) {
	if s.SystemID() == "sub2api" {
		return nil, fmt.Errorf("此站点没有已接入的签到核对协议")
	}
	if isAgentLogin(s, a) {
		return map[string]any{"name": a.Name, "success": false, "error": "AgentRouter does not expose a supported read-only daily check-in status protocol"}, nil
	}
	path := s.SignInPath
	if path == "" {
		path = "/api/user/checkin"
	}
	out, status, err := c.do(ctx, s, &a, http.MethodGet, path, nil)
	r := map[string]any{"name": a.Name, "success": false}
	if err != nil {
		r["error"] = err.Error()
		return r, nil
	}
	if status != 200 {
		r["error"] = fmt.Sprintf("HTTP %d", status)
		return r, nil
	}
	if ok, _ := out["success"].(bool); !ok {
		r["error"] = stringValue(out["message"])
		if r["error"] == "" {
			r["error"] = "签到状态核对失败"
		}
		return r, nil
	}
	d, _ := out["data"].(map[string]any)
	stats, _ := d["stats"].(map[string]any)
	checked, validChecked := stats["checked_in_today"].(bool)
	if !validChecked {
		r["error"] = "签到状态缺少明确的布尔结果"
		return r, nil
	}
	unit := s.QuotaPerUnit
	if unit <= 0 {
		unit = defaultQuotaUnit
	}
	r["success"] = true
	r["enabled"] = d["enabled"]
	r["min_reward"] = round(number(d["min_quota"]) / float64(unit))
	r["max_reward"] = round(number(d["max_quota"]) / float64(unit))
	r["checked_in_today"] = checked
	r["total_checkins"] = stats["total_checkins"]
	r["total_reward"] = round(number(stats["total_quota"]) / float64(unit))
	return r, nil
}

func (c *Client) Probe(ctx context.Context, s model.Site) (map[string]any, error) {
	if s.ManualCheckin() || !s.HasCheckin() {
		return map[string]any{"enabled": false, "site_key": "", "probed": true, "manual": s.ManualCheckin(), "checkin_url": s.CheckinURL}, nil
	}
	if s.ID == "agentrouter" {
		return map[string]any{"enabled": false, "site_key": "", "probed": true}, nil
	}
	mode := "direct"
	if s.UseProxy {
		mode = "proxy"
	}
	key := "turnstile:" + s.ID + ":" + s.Domain + ":" + s.StatusPath + ":" + mode
	c.mu.Lock()
	if x, ok := c.cache[key]; ok && time.Now().Before(x.expires) {
		v := clone(x.value)
		c.mu.Unlock()
		return v, nil
	}
	c.mu.Unlock()
	path := s.StatusPath
	if path == "" {
		path = "/api/status"
	}
	out, status, err := c.do(ctx, s, nil, http.MethodGet, path, nil)
	value := map[string]any{"enabled": true, "site_key": "", "probed": false}
	if err == nil && status == 200 && boolValue(out["success"]) {
		d, _ := out["data"].(map[string]any)
		if enabled, ok := d["turnstile_check"].(bool); ok {
			value = map[string]any{"enabled": enabled, "site_key": stringValue(d["turnstile_site_key"]), "probed": true, "checkin_captcha_enabled": boolValue(d["checkin_captcha_enabled"])}
		}
	}
	c.mu.Lock()
	c.cache[key] = probeEntry{value: clone(value), expires: time.Now().Add(5 * time.Minute)}
	c.mu.Unlock()
	// Probe is intentionally conservative on transport/HTTP failures, matching
	// the Python provider: callers receive enabled=true and can choose manual
	// verification; a failed probe is not an application-level error.
	return value, nil
}
func (c *Client) Turnstile(ctx context.Context, s model.Site) (map[string]any, error) {
	return c.Probe(ctx, s)
}
func boolValue(v any) bool { b, _ := v.(bool); return b }
func clone(v map[string]any) map[string]any {
	b, _ := json.Marshal(v)
	var o map[string]any
	_ = json.Unmarshal(b, &o)
	return o
}

func (c *Client) Warmup(ctx context.Context) (map[string]any, error) {
	if c.repo == nil {
		return map[string]any{"success": true, "sites": 0}, nil
	}
	sites, err := c.repo.Sites()
	if err != nil {
		return nil, err
	}
	n := 0
	for _, s := range sites {
		if s.Disabled {
			continue
		}
		_, _ = c.Probe(ctx, s)
		n++
	}
	return map[string]any{"success": true, "sites": n, "message": "上游状态已预热"}, nil
}
