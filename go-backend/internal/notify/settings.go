package notify

import (
	"errors"
	"net/url"
	"os"
	"strconv"
	"strings"

	"newapi-manager/internal/store"
)

const SettingsFile = "monitor_settings.json"

type EmailConfig struct {
	Enabled    bool   `json:"enabled"`
	SMTPServer string `json:"smtp_server"`
	SMTPPort   int    `json:"smtp_port"`
	EmailUser  string `json:"email_user"`
	EmailPass  string `json:"email_pass,omitempty"`
	EmailTo    string `json:"email_to"`
}

type OneBotConfig struct {
	Enabled     bool   `json:"enabled"`
	URL         string `json:"onebot_url"`
	AccessToken string `json:"access_token,omitempty"`
	UserID      string `json:"qq_user_id"`
	GroupID     string `json:"qq_group_id"`
}

type WebhookConfig struct {
	Enabled bool   `json:"enabled"`
	URL     string `json:"url,omitempty"`
}

type Update struct {
	Email   *EmailConfig   `json:"email"`
	OneBot  *OneBotConfig  `json:"onebot"`
	Webhook *WebhookConfig `json:"webhook"`
}

type config struct {
	Email   EmailConfig   `json:"email"`
	OneBot  OneBotConfig  `json:"onebot"`
	Webhook WebhookConfig `json:"webhook"`
}

type Settings struct {
	Email struct {
		Enabled     bool   `json:"enabled"`
		SMTPServer  string `json:"smtp_server"`
		SMTPPort    int    `json:"smtp_port"`
		EmailUser   string `json:"email_user"`
		EmailTo     string `json:"email_to"`
		HasPassword bool   `json:"has_password"`
	} `json:"email"`
	OneBot struct {
		Enabled        bool   `json:"enabled"`
		URL            string `json:"onebot_url"`
		UserID         string `json:"qq_user_id"`
		GroupID        string `json:"qq_group_id"`
		HasAccessToken bool   `json:"has_access_token"`
	} `json:"onebot"`
	Webhook struct {
		Enabled bool `json:"enabled"`
		HasURL  bool `json:"has_url"`
	} `json:"webhook"`
}

func (c config) view() Settings {
	var view Settings
	view.Email.Enabled = c.Email.Enabled
	view.Email.SMTPServer = c.Email.SMTPServer
	view.Email.SMTPPort = c.Email.SMTPPort
	view.Email.EmailUser = c.Email.EmailUser
	view.Email.EmailTo = c.Email.EmailTo
	view.Email.HasPassword = c.Email.EmailPass != ""
	view.OneBot.Enabled = c.OneBot.Enabled
	view.OneBot.URL = c.OneBot.URL
	view.OneBot.UserID = c.OneBot.UserID
	view.OneBot.GroupID = c.OneBot.GroupID
	view.OneBot.HasAccessToken = c.OneBot.AccessToken != ""
	view.Webhook.Enabled = c.Webhook.Enabled
	view.Webhook.HasURL = c.Webhook.URL != ""
	return view
}

func readConfig(repo *store.Repository) (config, bool, error) {
	var file struct {
		Notifications *config     `json:"notifications"`
		Email         EmailConfig `json:"email"`
		EmailConfig
	}
	err := repo.Read(SettingsFile, &file)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return config{}, false, errors.New("读不到通知设置，请检查数据目录")
	}
	if file.Notifications != nil {
		return *file.Notifications, true, nil
	}
	email := file.Email
	if email == (EmailConfig{}) {
		email = file.EmailConfig
	}
	if email.SMTPPort == 0 {
		email.SMTPPort = 465
	}
	email.Enabled = email.validate() == nil
	return config{Email: email}, false, nil
}

func (s *Service) Settings() (Settings, error) {
	cfg, _, err := readConfig(s.repo)
	return cfg.view(), err
}

func (s *Service) Configure(update Update) (Settings, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	cfg, _, err := readConfig(s.repo)
	if err != nil {
		return Settings{}, err
	}
	if update.Email != nil {
		email := *update.Email
		if email.EmailPass == "" {
			email.EmailPass = cfg.Email.EmailPass
		}
		if email.SMTPPort == 0 {
			email.SMTPPort = 465
		}
		cfg.Email = email
	}
	if update.OneBot != nil {
		onebot := *update.OneBot
		if onebot.AccessToken == "" {
			onebot.AccessToken = cfg.OneBot.AccessToken
		}
		onebot.URL = strings.TrimSpace(onebot.URL)
		onebot.UserID = strings.TrimSpace(onebot.UserID)
		onebot.GroupID = strings.TrimSpace(onebot.GroupID)
		cfg.OneBot = onebot
	}
	if update.Webhook != nil {
		webhook := *update.Webhook
		webhook.URL = strings.TrimSpace(webhook.URL)
		if webhook.URL == "" {
			webhook.URL = cfg.Webhook.URL
		}
		cfg.Webhook = webhook
	}
	if err := cfg.validate(); err != nil {
		return Settings{}, err
	}
	return cfg.view(), s.save(cfg)
}

func (s *Service) ImportEmail(email EmailConfig) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	cfg, saved, err := readConfig(s.repo)
	if err != nil || saved {
		return err
	}
	if !cfg.Email.Enabled {
		email.Enabled = true
		if err := email.validate(); err != nil {
			return err
		}
		cfg.Email = email
	}
	return s.save(cfg)
}

func (s *Service) save(cfg config) error {
	if err := s.repo.Update(SettingsFile, func(file map[string]any) error {
		file["notifications"] = cfg
		for _, key := range []string{"email", "email_pass", "email_user", "smtp_server", "smtp_port"} {
			delete(file, key)
		}
		return nil
	}); err != nil {
		return errors.New("通知设置没保存，请检查数据目录是否可写")
	}
	return nil
}

func (c config) validate() error {
	if c.Email.Enabled {
		if err := c.Email.validate(); err != nil {
			return err
		}
	}
	if c.OneBot.Enabled || c.OneBot.URL != "" {
		target, err := httpURL(c.OneBot.URL)
		if err != nil || target.RawQuery != "" || target.ForceQuery {
			return errors.New("OneBot 地址不正确，请填写 HTTP 服务地址")
		}
	}
	if c.OneBot.Enabled {
		id := c.OneBot.UserID + c.OneBot.GroupID
		n, err := strconv.ParseInt(id, 10, 64)
		if (c.OneBot.UserID != "" && c.OneBot.GroupID != "") || err != nil || n <= 0 {
			return errors.New("OneBot 接收方不正确，请填写一个 QQ 号或群号")
		}
	}
	if c.Webhook.Enabled || c.Webhook.URL != "" {
		if _, err := httpURL(c.Webhook.URL); err != nil {
			return errors.New("Webhook 地址不正确，请粘贴完整的 HTTP 或 HTTPS 地址")
		}
	}
	return nil
}

func httpURL(value string) (*url.URL, error) {
	parsed, err := url.Parse(value)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Hostname() == "" || parsed.User != nil || parsed.Fragment != "" {
		return nil, errors.New("invalid HTTP URL")
	}
	return parsed, nil
}
