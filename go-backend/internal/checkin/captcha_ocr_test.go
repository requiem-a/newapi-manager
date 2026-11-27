package checkin

import (
	"context"
	"errors"
	"testing"
	"time"

	"newapi-manager/internal/captchaocr"
	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type ocrFunc func(context.Context, string) (captchaocr.Result, error)

func (f ocrFunc) Recognize(ctx context.Context, image string) (captchaocr.Result, error) {
	return f(ctx, image)
}

type captchaFixtureProvider struct{ controlledProvider }

func (captchaFixtureProvider) Captcha(context.Context, model.Site, model.Account) (upstream.CaptchaChallenge, error) {
	return upstream.CaptchaChallenge{ID: "upstream-only", Image: "data:image/png;base64,fixture", ExpiresIn: 60}, nil
}
func (captchaFixtureProvider) CheckinCaptcha(context.Context, model.Site, model.Account, upstream.CaptchaProof) (map[string]any, error) {
	return map[string]any{"success": true, "message": "签到成功"}, nil
}

func TestOCRFailurePreservesManualChallengeAndSuccess(t *testing.T) {
	for _, mode := range []string{"recognized", "unavailable", "disabled"} {
		t.Run(mode, func(t *testing.T) {
			svc, site, accounts := lifecycleService(t, 1, controlledProvider{})
			if err := svc.Providers().Register(captchaFixtureProvider{}); err != nil {
				t.Fatal(err)
			}
			if mode != "disabled" {
				svc.SetCaptchaRecognizer(ocrFunc(func(ctx context.Context, image string) (captchaocr.Result, error) {
					if image != "data:image/png;base64,fixture" {
						t.Fatal("unexpected image")
					}
					deadline, ok := ctx.Deadline()
					if !ok || time.Until(deadline) > 3*time.Second {
						t.Fatal("OCR must have a deadline")
					}
					if mode == "unavailable" {
						return captchaocr.Result{}, errors.New("private service details")
					}
					return captchaocr.Result{Status: "recognized", Text: "1234", Confidence: .9}, nil
				}))
			}
			a := accounts[0]
			out, err := svc.BeginCaptcha(context.Background(), site.ID, a.Name, a.UserID)
			if err != nil {
				t.Fatal(err)
			}
			if result := out["ocr"].(captchaocr.Result); result.Status != mode {
				t.Fatalf("OCR: %#v", result)
			}
			id := out["challenge_id"].(string)
			result, err := svc.CompleteCaptcha(context.Background(), site.ID, a.Name, a.UserID, id, "5678")
			if err != nil || result["success"] != true {
				t.Fatalf("manual correction failed: %#v %v", result, err)
			}
		})
	}
}

func TestOCRDoesNotPublishChangedOrExpiredChallenge(t *testing.T) {
	for _, mode := range []string{"identity", "expires", "cancel"} {
		t.Run(mode, func(t *testing.T) {
			svc, site, accounts := lifecycleService(t, 1, controlledProvider{})
			svc.Providers().Register(captchaFixtureProvider{})
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			svc.SetCaptchaRecognizer(ocrFunc(func(context.Context, string) (captchaocr.Result, error) {
				switch mode {
				case "identity":
					accounts[0].AccessToken = "changed"
					if err := svc.repo.Write(site.AccountsFile, accounts); err != nil {
						t.Fatal(err)
					}
				case "expires":
					now := svc.now().Add(61 * time.Second)
					svc.now = func() time.Time { return now }
				case "cancel":
					cancel()
				}
				return captchaocr.Result{Status: "recognized", Text: "1234"}, nil
			}))
			if _, err := svc.BeginCaptcha(ctx, site.ID, accounts[0].Name, accounts[0].UserID); err == nil {
				t.Fatal("stale recognition published")
			}
			if len(svc.captchas) != 0 {
				t.Fatal("stale binding retained")
			}
		})
	}
}
