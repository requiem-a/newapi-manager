package upstream

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"newapi-manager/internal/model"
)

func TestAnyRouterChallengeRetriesOnlyKnownEdgeChallenge(t *testing.T) {
	count := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		count++
		if count == 1 {
			http.SetCookie(w, &http.Cookie{Name: "acw_tc", Value: "fresh"})
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "must-not-replace-account"})
			fmt.Fprint(w, `<html><script>var arg1='F1B3F9F67CB65755607C9638E1C6755187AB8CB0';</script></html>`)
			return
		}
		proof, _ := r.Cookie("acw_sc__v2")
		session, _ := r.Cookie("session")
		issued, _ := r.Cookie("acw_tc")
		if proof == nil || proof.Value != "6a78929cc7f06c65e38eb19549127cf348367b1e" || session == nil || session.Value != "account" || issued == nil || issued.Value != "fresh" {
			t.Error("challenge retry mixed authentication and WAF cookies")
		}
		fmt.Fprint(w, `{"success":true}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	a := model.Account{Name: "a", Auth: "cookie", APIUser: "42", Cookies: map[string]string{"session": "account"}}
	out, err := c.Checkin(context.Background(), model.Site{ID: "anyrouter", Domain: srv.URL}, a, "")
	if err != nil || out["success"] != true || count != 2 {
		t.Fatalf("out=%#v err=%v requests=%d", out, err, count)
	}
}

func TestAnyRouterRateLimitDoesNotRetryAndKeepsClassification(t *testing.T) {
	count := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		count++
		w.WriteHeader(403)
		fmt.Fprint(w, "Denied by http_ratelimit")
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, _ := c.Query(context.Background(), model.Site{ID: "anyrouter", Domain: srv.URL}, model.Account{})
	if count != 1 || out["blocked"] != "ratelimit" {
		t.Fatalf("classification=%#v requests=%d", out, count)
	}
}

func TestProbeDoesNotTreatFailureAsDisabledProtection(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"success":false,"data":{"turnstile_check":false}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, _ := c.Probe(context.Background(), model.Site{ID: "s", Domain: srv.URL})
	if out["enabled"] != true || out["probed"] != false {
		t.Fatalf("probe=%#v", out)
	}
}
