package upstream

import (
	"context"
	"encoding/base64"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func TestCookieStatusReportsExpiryWithoutExposingSession(t *testing.T) {
	stamp := time.Now().Add(-24 * time.Hour).Unix()
	session := base64.RawURLEncoding.EncodeToString([]byte(fmt.Sprintf("%d|payload|signature", stamp)))
	out := CookieStatus([]model.Account{{Name: "a", APIUser: "42", Cookies: map[string]string{"session": session}}, {Name: "bad", Cookies: map[string]string{"session": "not-decodable"}}})
	items := out["accounts"].([]map[string]any)
	if out["success"] != true || items[0]["days_left"] != float64(29) || items[0]["api_user"] != "42" || items[1]["expires_at"] != nil {
		t.Fatalf("status: %#v", out)
	}
	if _, ok := items[0]["session"]; ok {
		t.Fatal("session leaked")
	}
}

func TestAnyRouterRenewVerifiesNewSessionBeforeReturningIt(t *testing.T) {
	for _, accepted := range []bool{true, false} {
		t.Run(fmt.Sprint(accepted), func(t *testing.T) {
			requests := 0
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				requests++
				if r.Header.Get("Authorization") != "" {
					t.Error("renewal must never carry a PAT")
				}
				if r.URL.Path == "/api/oauth/state" {
					if r.Header.Get("Cookie") != "session=old" || r.Header.Get("new-api-user") != "42" {
						t.Error("missing original session")
					}
					http.SetCookie(w, &http.Cookie{Name: "session", Value: "renewed"})
					fmt.Fprint(w, `{"success":true,"data":"state"}`)
					return
				}
				if r.URL.Path != "/api/user/self" || r.Header.Get("Cookie") != "session=renewed" {
					t.Error("verification must use new session")
				}
				if accepted {
					fmt.Fprint(w, `{"success":true,"data":{"id":42}}`)
				} else {
					fmt.Fprint(w, `{"success":false}`)
				}
			}))
			defer srv.Close()
			c := New(nil, "")
			defer c.Close()
			out, err := c.RenewAt(context.Background(), model.Site{ID: "anyrouter", Domain: srv.URL}, model.Account{Name: "a", Auth: "cookie", APIUser: "42", Cookies: map[string]string{"session": "old"}})
			if err != nil || out["success"] != accepted || requests != 2 {
				t.Fatalf("renewal=%#v err=%v requests=%d", out, err, requests)
			}
			if accepted && out["new_session"] != "renewed" {
				t.Fatal("verified cookie not returned")
			}
			if !accepted && out["new_session"] != nil {
				t.Fatal("unverified cookie returned")
			}
		})
	}
}

func TestAnyRouterRenewRejectsPATWithoutNetwork(t *testing.T) {
	c := New(nil, "")
	defer c.Close()
	out, err := c.RenewAt(context.Background(), model.Site{ID: "anyrouter", Domain: "http://must-not-contact.invalid"}, model.Account{Auth: "token", AccessToken: "pat"})
	if err != nil || out["success"] != false || out["message"] != "Cookie renewal requires a configured cookie account" {
		t.Fatalf("unexpected rejection: %#v %v", out, err)
	}
}

func TestAnyRouterRenewPreservesESARateLimitClassification(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(403)
		fmt.Fprint(w, "Denied by http_ratelimit")
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, _ := c.RenewAt(context.Background(), model.Site{ID: "anyrouter", Domain: srv.URL}, model.Account{Auth: "cookie", APIUser: "42", Cookies: map[string]string{"session": "old"}})
	if out["blocked"] != "ratelimit" {
		t.Fatalf("batch cannot stop on ESA limit: %#v", out)
	}
}
