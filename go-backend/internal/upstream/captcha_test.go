package upstream

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"newapi-manager/internal/model"
)

func TestGraphicCaptchaProtocol(t *testing.T) {
	posts := 0
	checked := false
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/status":
			json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"turnstile_check": false, "checkin_captcha_enabled": true}})
		case "/api/captcha":
			if r.URL.Query().Get("scene") != "checkin" || r.Header.Get("Authorization") != "" {
				t.Error("challenge request must be public and checkin-scoped")
			}
			json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"captcha_id": "fixture-id", "image": "data:image/png;base64,aGVsbG8=", "expires_in": 60}})
		case "/api/user/checkin":
			if r.Header.Get("Authorization") != "Bearer fictional-pat" || r.Header.Get("Cookie") != "" {
				t.Error("PAT and browser session mixed")
			}
			if r.Method == "GET" {
				json.NewEncoder(w).Encode(map[string]any{"success": true, "data": map[string]any{"stats": map[string]any{"checked_in_today": checked}}})
				return
			}
			posts++
			var body map[string]string
			if json.NewDecoder(r.Body).Decode(&body) != nil || body["captcha_id"] != "fixture-id" || body["captcha_code"] != "1234" || r.URL.Query().Get("turnstile") != "" {
				t.Errorf("wrong proof: %#v", body)
			}
			checked = true
			json.NewEncoder(w).Encode(map[string]any{"success": true, "message": "签到成功"})
		default:
			t.Errorf("unexpected request %s", r.URL.Path)
		}
	}))
	defer fake.Close()
	c := New(nil, "")
	defer c.Close()
	c.SetHTTPClient(fake.Client())
	site := model.Site{ID: "demo", Domain: fake.URL}
	account := model.Account{Name: "one", Auth: "token", UserID: "1", AccessToken: "fictional-pat"}
	probe, err := c.Probe(context.Background(), site)
	if err != nil || probe["checkin_captcha_enabled"] != true || probe["enabled"] != false {
		t.Fatalf("probe: %#v %v", probe, err)
	}
	challenge, err := c.Captcha(context.Background(), site, account)
	if err != nil || challenge.ID != "fixture-id" || challenge.ExpiresIn != 60 {
		t.Fatalf("challenge: %#v %v", challenge, err)
	}
	for range 2 {
		out, err := c.CheckinCaptcha(context.Background(), site, account, CaptchaProof{ID: challenge.ID, Code: "1234"})
		if err != nil || out["success"] != true {
			t.Fatalf("submit: %#v %v", out, err)
		}
	}
	if posts != 1 {
		t.Fatalf("already checked account received %d POSTs", posts)
	}
}
