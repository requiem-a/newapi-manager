package notify

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"unicode/utf8"
)

type oneBotMessage struct {
	UserID     int64  `json:"user_id,omitempty"`
	GroupID    int64  `json:"group_id,omitempty"`
	Message    string `json:"message"`
	AutoEscape bool   `json:"auto_escape"`
}

func (s *Service) sendOneBot(ctx context.Context, cfg OneBotConfig, msg Message) error {
	target, err := httpURL(cfg.URL)
	if err != nil {
		return fmt.Errorf("OneBot 地址不正确，请检查通知设置")
	}
	action := "send_private_msg"
	payload := oneBotMessage{Message: msg.Subject + "\n" + msg.Body, AutoEscape: true}
	if cfg.GroupID != "" {
		action = "send_group_msg"
		payload.GroupID, _ = strconv.ParseInt(cfg.GroupID, 10, 64)
	} else {
		payload.UserID, _ = strconv.ParseInt(cfg.UserID, 10, 64)
	}
	body, _ := json.Marshal(payload)
	resp, err := s.post(ctx, "OneBot", target.JoinPath(action), cfg.AccessToken, "application/json", string(body))
	if err != nil {
		return err
	}
	defer resp.Close()
	var result struct {
		Status  string `json:"status"`
		Retcode *int   `json:"retcode"`
	}
	if err := json.NewDecoder(resp).Decode(&result); err != nil || result.Status != "ok" || result.Retcode == nil || *result.Retcode != 0 {
		return fmt.Errorf("OneBot 没有确认送达，请检查机器人状态和接收方")
	}
	return nil
}

type weComMessage struct {
	Type string    `json:"msgtype"`
	Text weComText `json:"text"`
}

type weComText struct {
	Content string `json:"content"`
}

func weComContent(text string) string {
	const maxBytes = 2048
	const suffix = "\n其余内容请在面板查看。"
	if len(text) <= maxBytes {
		return text
	}
	end := maxBytes - len(suffix)
	for !utf8.RuneStart(text[end]) {
		end--
	}
	prefix := text[:end]
	// Keep a partial first detail when the only complete line is the subject.
	if lineEnd := strings.LastIndexByte(prefix, '\n'); lineEnd > strings.IndexByte(text, '\n') {
		prefix = prefix[:lineEnd]
	}
	return strings.TrimRight(prefix, "\r\n") + suffix
}

type feishuMessage struct {
	Type    string     `json:"msg_type"`
	Content feishuText `json:"content"`
}

type feishuText struct {
	Text string `json:"text"`
}

func (s *Service) sendWebhook(ctx context.Context, cfg WebhookConfig, msg Message) error {
	target, err := httpURL(cfg.URL)
	if err != nil {
		return fmt.Errorf("Webhook 地址不正确，请检查通知设置")
	}
	text := msg.Subject + "\n" + msg.Body
	channel := "Webhook"
	contentType := "application/json"
	var body []byte
	switch strings.ToLower(target.Hostname()) {
	case "qmsg.zendee.cn":
		channel = "Qmsg"
		contentType = "application/x-www-form-urlencoded"
		body = []byte(url.Values{"msg": {text}}.Encode())
	case "qyapi.weixin.qq.com":
		channel = "企业微信"
		body, _ = json.Marshal(weComMessage{Type: "text", Text: weComText{Content: weComContent(text)}})
	case "open.feishu.cn", "open.larksuite.com":
		channel = "飞书"
		body, _ = json.Marshal(feishuMessage{Type: "text", Content: feishuText{Text: text}})
	default:
		body, _ = json.Marshal(msg)
	}
	resp, err := s.post(ctx, channel, target, "", contentType, string(body))
	if err != nil {
		return err
	}
	defer resp.Close()
	if channel == "Webhook" {
		return nil
	}
	var result struct {
		Success    *bool `json:"success"`
		Code       *int  `json:"code"`
		ErrCode    *int  `json:"errcode"`
		StatusCode *int  `json:"StatusCode"`
	}
	if err := json.NewDecoder(resp).Decode(&result); err != nil {
		return fmt.Errorf("%s 返回的内容无法识别，请检查机器人地址", channel)
	}
	var accepted bool
	switch channel {
	case "Qmsg":
		accepted = result.Success != nil && *result.Success
	case "企业微信":
		accepted = result.ErrCode != nil && *result.ErrCode == 0
	case "飞书":
		accepted = (result.Code != nil || result.StatusCode != nil) &&
			(result.Code == nil || *result.Code == 0) && (result.StatusCode == nil || *result.StatusCode == 0)
	}
	if !accepted {
		return fmt.Errorf("%s 拒绝了消息，请检查机器人地址和权限", channel)
	}
	return nil
}

type responseBody struct {
	io.Reader
	io.Closer
}

func (s *Service) post(ctx context.Context, channel string, target *url.URL, token, contentType, body string) (io.ReadCloser, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, target.String(), strings.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("%s 地址不正确，请检查通知设置", channel)
	}
	request.Header.Set("Content-Type", contentType)
	if token != "" {
		request.Header.Set("Authorization", "Bearer "+token)
	}
	response, err := s.client.Do(request)
	if err != nil {
		return nil, fmt.Errorf("%s 连不上，请检查地址和网络后再试", channel)
	}
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		_ = response.Body.Close()
		return nil, fmt.Errorf("%s 返回 HTTP %d，请检查地址和权限", channel, response.StatusCode)
	}
	return responseBody{Reader: io.LimitReader(response.Body, 16*1024), Closer: response.Body}, nil
}
