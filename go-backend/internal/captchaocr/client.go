// Package captchaocr talks only to the explicitly configured local image service.
package captchaocr

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"image/png"
	"io"
	"math"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
)

type Result struct {
	Status     string  `json:"status"`
	Text       string  `json:"text"`
	Confidence float64 `json:"confidence"`
	Engine     string  `json:"engine,omitempty"`
}

type Recognizer interface {
	Recognize(context.Context, string) (Result, error)
}

type Client struct {
	endpoint, token string
	http            *http.Client
}

func New(endpoint, token string) (*Client, error) {
	u, err := url.Parse(endpoint)
	if err != nil || u.Scheme != "http" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
		return nil, errors.New("OCR 地址必须是本机或私网 HTTP 服务根地址")
	}
	host := u.Hostname()
	ip := net.ParseIP(host)
	if host != "localhost" && host != "host.docker.internal" && host != "captcha-ocr" && (ip == nil || (!ip.IsLoopback() && !ip.IsPrivate())) {
		return nil, errors.New("OCR 仅支持本机或私网服务")
	}
	if len(token) < 24 || strings.ContainsAny(token, "\r\n\t ") {
		return nil, errors.New("CAPTCHA_OCR_TOKEN 至少需要 24 个非空白字符")
	}
	for _, char := range token {
		if char < 33 || char > 126 {
			return nil, errors.New("CAPTCHA_OCR_TOKEN 必须使用可打印 ASCII 字符")
		}
	}
	transport := &http.Transport{Proxy: nil, DialContext: (&net.Dialer{Timeout: time.Second}).DialContext, MaxIdleConnsPerHost: 2, IdleConnTimeout: 30 * time.Second}
	client := &http.Client{Transport: transport, Timeout: 3 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	return &Client{strings.TrimRight(endpoint, "/") + "/recognize", token, client}, nil
}

func (c *Client) Close() { c.http.CloseIdleConnections() }

var codePattern = regexp.MustCompile(`^[A-Za-z0-9]{4,8}$`)

func (c *Client) Recognize(ctx context.Context, image string) (Result, error) {
	if !strings.HasPrefix(image, "data:image/png;base64,") || len(image) > 1_400_000 {
		return Result{}, errors.New("验证码图片无效")
	}
	raw, err := base64.StdEncoding.DecodeString(strings.TrimPrefix(image, "data:image/png;base64,"))
	if err != nil {
		return Result{}, errors.New("验证码图片无效")
	}
	config, err := png.DecodeConfig(bytes.NewReader(raw))
	if err != nil || config.Width < 1 || config.Width > 1024 || config.Height < 1 || config.Height > 256 {
		return Result{}, errors.New("验证码图片尺寸无效")
	}
	// The request contract intentionally has no site, account or credential fields.
	body, _ := json.Marshal(struct {
		Image string `json:"image"`
	}{image})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.endpoint, bytes.NewReader(body))
	if err != nil {
		return Result{}, errors.New("无法创建 OCR 请求")
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Content-Type", "application/json")
	response, err := c.http.Do(req)
	if err != nil {
		return Result{}, errors.New("本地 OCR 服务暂不可用")
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return Result{}, errors.New("本地 OCR 服务暂不可用")
	}
	data, err := io.ReadAll(io.LimitReader(response.Body, 4097))
	if err != nil || len(data) > 4096 {
		return Result{}, errors.New("OCR 响应格式无效")
	}
	var out Result
	if json.Unmarshal(data, &out) != nil || math.IsNaN(out.Confidence) || out.Confidence < 0 || out.Confidence > 1 || len(out.Engine) > 80 {
		return Result{}, errors.New("OCR 响应格式无效")
	}
	switch out.Status {
	case "recognized", "needs_review":
		if !codePattern.MatchString(out.Text) {
			return Result{}, errors.New("OCR 候选字码无效")
		}
	case "unrecognized":
		out.Text, out.Confidence = "", 0
	default:
		return Result{}, errors.New("OCR 响应状态无效")
	}
	if out.Status == "recognized" && out.Confidence < 0.7 {
		out.Status = "needs_review"
	}
	return out, nil
}
