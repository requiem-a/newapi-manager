package checkin

import (
	"context"
	"crypto/rand"
	"errors"
	"time"

	"newapi-manager/internal/captchaocr"
	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type captchaBinding struct {
	site       model.Site
	account    model.Account
	upstreamID string
	date       string
	expires    time.Time
}

// SetCaptchaRecognizer is configured by the application before serving requests.
func (s *Service) SetCaptchaRecognizer(recognizer captchaocr.Recognizer) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.captchaOCR = recognizer
}

func (s *Service) BeginCaptcha(ctx context.Context, siteID, name, userID string) (map[string]any, error) {
	site, accounts, err := s.target("site", siteID)
	if err != nil {
		return nil, err
	}
	p, err := s.provider(site)
	if err != nil {
		return nil, err
	}
	cp, ok := p.(CaptchaProvider)
	if !ok {
		return nil, errors.New("此签到协议不支持图形验证码")
	}
	var account model.Account
	for _, a := range accounts {
		if a.Name == name && a.Auth == "token" && a.UserID == userID {
			account = a
			break
		}
	}
	if account.Name == "" {
		return nil, errors.New("PAT 账号不存在或身份已变化")
	}
	challenge, err := cp.Captcha(ctx, site, account)
	if err != nil {
		return nil, err
	}
	expires := s.now().Add(time.Duration(challenge.ExpiresIn) * time.Second)
	date := s.today()
	s.mu.RLock()
	recognizer := s.captchaOCR
	s.mu.RUnlock()
	recognition := captchaocr.Result{Status: "disabled"}
	if recognizer != nil {
		// OCR failure must leave the original challenge usable for manual entry.
		ocrCtx, cancel := context.WithTimeout(ctx, min(3*time.Second, time.Duration(challenge.ExpiresIn)*time.Second))
		recognition, err = recognizer.Recognize(ocrCtx, challenge.Image)
		cancel()
		if err != nil {
			recognition = captchaocr.Result{Status: "unavailable"}
		}
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	if s.today() != date || !s.now().Before(expires) {
		return nil, errors.New("验证码已过期，请重新获取")
	}
	if !s.matchesCurrentTarget("site", site, account) {
		return nil, errors.New("账号或站点配置已变化")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed {
		return nil, errors.New("check-in service is closed")
	}
	if s.captchas == nil {
		s.captchas = map[string]captchaBinding{}
	}
	for id, old := range s.captchas {
		if !s.now().Before(old.expires) || (old.site.ID == siteID && old.account.Name == name) {
			delete(s.captchas, id)
		}
	}
	if len(s.captchas) >= 256 {
		return nil, errors.New("等待验证的账号过多，请稍后重试")
	}
	id := rand.Text()
	s.captchas[id] = captchaBinding{site, account, challenge.ID, date, expires}
	return map[string]any{"success": true, "challenge_id": id, "image": challenge.Image, "expires_in": int(expires.Sub(s.now()).Seconds()), "ocr": recognition}, nil
}

func (s *Service) CompleteCaptcha(ctx context.Context, siteID, name, userID, challengeID, code string) (map[string]any, error) {
	if code == "" || len(code) > 32 {
		return nil, errors.New("请输入有效的图形验证码")
	}
	s.mu.Lock()
	binding, ok := s.captchas[challengeID]
	if ok && binding.site.ID == siteID && binding.account.Name == name && binding.account.UserID == userID {
		delete(s.captchas, challengeID) // Every submission consumes the local challenge, including network failures.
	} else {
		ok = false
	}
	s.mu.Unlock()
	if !ok || binding.date != s.today() || !s.now().Before(binding.expires) {
		return nil, errors.New("验证码已过期或不属于此账号，请重新获取")
	}
	if !s.matchesCurrentTarget("site", binding.site, binding.account) {
		return nil, errors.New("账号或站点配置已变化，请重新获取验证码")
	}
	p, err := s.provider(binding.site)
	if err != nil {
		return nil, err
	}
	cp, ok := p.(CaptchaProvider)
	if !ok {
		return nil, errors.New("此签到协议不支持图形验证码")
	}
	return s.checkinAccount(ctx, binding.site, binding.account, func(runctx context.Context) (map[string]any, error) {
		return cp.CheckinCaptcha(runctx, binding.site, binding.account, upstream.CaptchaProof{ID: binding.upstreamID, Code: code})
	})
}
