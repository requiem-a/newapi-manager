package notify

import (
	"context"
	"errors"
	"log"
	"net/http"
	"sync"
	"time"

	"newapi-manager/internal/store"
)

var ErrNotConfigured = errors.New("还没启用通知渠道，请到设置里启用一个渠道")

type Message struct {
	Subject string `json:"subject"`
	Body    string `json:"body"`
}

type Notifier interface {
	Notify(context.Context, Message) error
}

type Service struct {
	repo   *store.Repository
	mu     sync.Mutex
	client *http.Client
	mailer smtpMailer
}

func New(repo *store.Repository) *Service {
	return &Service{
		repo: repo,
		client: &http.Client{
			Timeout: 15 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}
}

func (s *Service) Notify(ctx context.Context, msg Message) error {
	delivered, err := s.send(ctx, msg)
	if delivered {
		// A low-balance reminder should not repeat on channels that accepted it.
		if err != nil && ctx.Err() == nil {
			log.Print(err)
		}
		return nil
	}
	return err
}

func (s *Service) Test(ctx context.Context) error {
	_, err := s.send(ctx, Message{Subject: "API Manager 测试通知", Body: "收到这条消息，说明这个通知渠道能用。"})
	return err
}

func (s *Service) send(ctx context.Context, msg Message) (bool, error) {
	cfg, _, err := readConfig(s.repo)
	if err != nil {
		return false, err
	}
	if !cfg.Email.Enabled && !cfg.OneBot.Enabled && !cfg.Webhook.Enabled {
		return false, ErrNotConfigured
	}
	var delivered bool
	var failures []error
	record := func(err error) {
		if err != nil {
			failures = append(failures, err)
		} else {
			delivered = true
		}
	}
	if cfg.Email.Enabled {
		record(s.mailer.send(ctx, cfg.Email, msg.Subject, msg.Body))
	}
	if cfg.OneBot.Enabled && ctx.Err() == nil {
		record(s.sendOneBot(ctx, cfg.OneBot, msg))
	}
	if cfg.Webhook.Enabled && ctx.Err() == nil {
		record(s.sendWebhook(ctx, cfg.Webhook, msg))
	}
	return delivered, errors.Join(append(failures, ctx.Err())...)
}
