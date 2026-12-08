package notify

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"unicode/utf8"

	"newapi-manager/internal/store"
)

func TestOneBotUsesSavedTokenAndConfiguredRecipient(t *testing.T) {
	for _, tc := range []struct {
		name, path  string
		user, group string
		want        oneBotMessage
	}{
		{"私聊", "/bot/send_private_msg", "12345678901", "", oneBotMessage{UserID: 12345678901}},
		{"群聊", "/bot/send_group_msg", "", "12345678902", oneBotMessage{GroupID: 12345678902}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			receiver := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodPost || r.URL.Path != tc.path || r.Header.Get("Authorization") != "Bearer fake-qq-token" {
					t.Errorf("wrong OneBot request: %s %s", r.Method, r.URL.Path)
				}
				want := tc.want
				want.Message = "API Manager 测试通知\n收到这条消息，说明这个通知渠道能用。"
				want.AutoEscape = true
				var got oneBotMessage
				if err := json.NewDecoder(r.Body).Decode(&got); err != nil || got != want {
					t.Errorf("wrong OneBot payload: %+v, %v", got, err)
				}
				_, _ = io.WriteString(w, `{"status":"ok","retcode":0}`)
			}))
			defer receiver.Close()
			repo := store.New(t.TempDir())
			cfg := OneBotConfig{Enabled: true, URL: receiver.URL + "/bot", UserID: tc.user, GroupID: tc.group, AccessToken: "fake-qq-token"}
			if _, err := New(repo).Configure(Update{OneBot: &cfg}); err != nil {
				t.Fatal(err)
			}
			cfg.AccessToken = ""
			s := New(store.New(repo.Root))
			settings, err := s.Configure(Update{OneBot: &cfg})
			if err != nil || !settings.OneBot.HasAccessToken {
				t.Fatalf("saved OneBot token was lost: %v", err)
			}
			data, err := json.Marshal(settings)
			if err != nil || strings.Contains(string(data), "fake-qq-token") {
				t.Fatal("OneBot token returned in notification settings")
			}
			if err := s.Test(context.Background()); err != nil {
				t.Fatal(err)
			}
		})
	}
}

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestWebhookFormatsAndBusinessReplies(t *testing.T) {
	msg := Message{Subject: "主题", Body: "内容"}
	for _, tc := range []struct {
		name, host, contentType, payload, reply string
		wantErr                                 bool
	}{
		{"generic", "", "application/json", `{"subject":"主题","body":"内容"}`, "", false},
		{"qmsg", "qmsg.zendee.cn", "application/x-www-form-urlencoded", url.Values{"msg": {"主题\n内容"}}.Encode(), `{"success":true,"code":0}`, false},
		{"wecom", "qyapi.weixin.qq.com", "application/json", `{"msgtype":"text","text":{"content":"主题\n内容"}}`, `{"errcode":0}`, false},
		{"feishu", "open.feishu.cn", "application/json", `{"msg_type":"text","content":{"text":"主题\n内容"}}`, `{"code":0}`, false},
		{"provider rejection", "open.feishu.cn", "application/json", `{"msg_type":"text","content":{"text":"主题\n内容"}}`, `{"code":19021,"msg":"fake-webhook-key"}`, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			receiver := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				data, err := io.ReadAll(r.Body)
				if err != nil || string(data) != tc.payload || r.Method != http.MethodPost ||
					r.Header.Get("Content-Type") != tc.contentType || r.URL.Query().Get("key") != "fake-webhook-key" {
					t.Errorf("wrong webhook request: %s %s %s %v", r.Method, r.Header.Get("Content-Type"), data, err)
				}
				_, _ = io.WriteString(w, tc.reply)
			}))
			defer receiver.Close()
			repo := store.New(t.TempDir())
			target, _ := url.Parse(receiver.URL + "/send?key=fake-webhook-key")
			local := target.Host
			if tc.host != "" {
				target.Host = tc.host
			}
			cfg := WebhookConfig{Enabled: true, URL: target.String()}
			if _, err := New(repo).Configure(Update{Webhook: &cfg}); err != nil {
				t.Fatal(err)
			}
			s := New(store.New(repo.Root))
			settings, err := s.Configure(Update{Webhook: &WebhookConfig{Enabled: true}})
			if err != nil || !settings.Webhook.HasURL {
				t.Fatalf("saved webhook URL was lost: %v", err)
			}
			s.client.Transport = roundTripFunc(func(request *http.Request) (*http.Response, error) {
				request = request.Clone(request.Context())
				request.URL.Host = local
				return receiver.Client().Transport.RoundTrip(request)
			})
			if err := s.Notify(context.Background(), msg); (err != nil) != tc.wantErr || (err != nil && strings.Contains(err.Error(), "fake-webhook-key")) {
				t.Fatalf("unexpected delivery result: %v", err)
			}
		})
	}
}

func TestWeComTextFitsProviderLimit(t *testing.T) {
	longLine := strings.Repeat("模型", 600)
	const subject = "报价变化\n"
	const firstChange = "GPT：输入 1 → 2"
	const note = "\n其余内容请在面板查看。"
	atLimit := subject + strings.Repeat("a", 2048-len(subject))
	if got := weComContent(atLimit); got != atLimit {
		t.Fatal("text within the provider limit was truncated")
	}
	if got := weComContent(subject + firstChange + "\n" + longLine); got != subject+firstChange+note {
		t.Fatalf("text was not shortened at the end of a complete change: %q", got)
	}
	got := weComContent(subject + longLine)
	if len(got) > 2048 || !utf8.ValidString(got) || !strings.HasPrefix(got, subject+"模型") || !strings.HasSuffix(got, note) {
		t.Fatal("a single long detail must fit without splitting a UTF-8 character")
	}
}
