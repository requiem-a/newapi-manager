package upstream

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"

	"newapi-manager/internal/model"
)

func TestProbeDoesNotTreatFailureAsDisabledProtection(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"success":false,"data":{"turnstile_check":false}}`))
	}))
	defer server.Close()
	client := New(nil, "")
	defer client.Close()
	out, err := client.Probe(context.Background(), model.Site{ID: "fixture", Domain: server.URL})
	if err != nil || out["enabled"] != true || out["probed"] != false {
		t.Fatalf("probe = %#v, error = %v", out, err)
	}
}

func TestDirectTransportIsPrivateAndIgnoresEnvironmentProxy(t *testing.T) {
	c := New(nil, "http://proxy.invalid:8080")
	defer c.Close()
	direct, ok := c.direct.Transport.(*http.Transport)
	if !ok || direct == http.DefaultTransport || direct.Proxy != nil {
		t.Fatal("direct transport must be private with no environment proxy")
	}
	proxied, ok := c.http.Transport.(*http.Transport)
	if !ok || proxied == direct || proxied == http.DefaultTransport {
		t.Fatal("proxy and direct transports must have independent ownership")
	}
}

func TestAgentRouterSessionReuseAndReadOnlyReauthentication(t *testing.T) {
	var mu sync.Mutex
	logins, reads := 0, 0
	var protocolError string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/api/user/login" {
			var body map[string]string
			_ = json.NewDecoder(r.Body).Decode(&body)
			if r.Method != "POST" || body["username"] != "alice" || body["password"] != "secret" || r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
				protocolError = "login leaked credentials or used wrong protocol"
			}
			logins++
			http.SetCookie(w, &http.Cookie{Name: "session", Value: fmt.Sprintf("session-%d", logins)})
			fmt.Fprint(w, `{"success":true,"data":{"id":42,"quota":0,"checked_in":false}}`)
			return
		}
		reads++
		if r.Header.Get("Authorization") != "" || r.Header.Get("new-api-user") != "42" || r.Header.Get("Cookie") != fmt.Sprintf("session=session-%d", logins) {
			protocolError = "upstream request did not use the authenticated session"
		}
		if reads == 3 {
			w.WriteHeader(http.StatusUnauthorized)
			fmt.Fprint(w, `{"success":false,"message":"session expired"}`)
			return
		}
		fmt.Fprint(w, `{"success":true,"data":{"id":42,"quota":2000000,"used_quota":500000}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	site := model.Site{ID: "agentrouter", Domain: srv.URL}
	a := model.Account{Auth: "login", Name: "alice", Username: "alice", Password: "secret", AccessToken: "must-not-be-used"}
	for i := 0; i < 3; i++ {
		out, err := c.Query(context.Background(), site, a)
		if err != nil || out["success"] != true || out["quota"] != float64(4) {
			t.Fatalf("query %d: %#v, %v", i, out, err)
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if logins != 2 || reads != 4 || protocolError != "" {
		t.Fatalf("logins=%d reads=%d protocol=%s", logins, reads, protocolError)
	}
}

func TestAgentRouterCheckinKeepsConfirmedSuccessWhenBalanceFails(t *testing.T) {
	logins := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/api/user/login" {
			logins++
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "valid"})
			fmt.Fprint(w, `{"success":true,"data":{"id":42,"checked_in":true,"quota":0}}`)
			return
		}
		w.WriteHeader(http.StatusServiceUnavailable)
		fmt.Fprint(w, `{"success":false}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	s := model.Site{ID: "agentrouter", Domain: srv.URL}
	a := model.Account{Auth: "login", Name: "a", Username: "a", Password: "p"}
	for i := 0; i < 2; i++ {
		out, err := c.Checkin(context.Background(), s, a, "")
		if err != nil || out["success"] != true || out["already_signed"] != true || out["quota"] != nil || out["used"] != nil {
			t.Fatalf("checkin: %#v %v", out, err)
		}
	}
	if logins != 2 {
		t.Fatalf("each explicit check-in must log in, got %d", logins)
	}
}

func TestInfoRejectsAmbiguousCheckedState(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"success":true,"data":{"stats":{"checked_in_today":"false"}}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, _ := c.Info(context.Background(), model.Site{ID: "s", Domain: srv.URL}, model.Account{})
	if out["success"] != false {
		t.Fatalf("ambiguous state must not become a valid observation: %#v", out)
	}
}

func TestCheckinAlreadyCompatibilityRequiresExplicitFalse(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"success":"false","message":"今日已签到"}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, _ := c.Checkin(context.Background(), model.Site{ID: "s", Domain: srv.URL}, model.Account{}, "")
	if out["success"] != false {
		t.Fatalf("non-boolean success must not confirm: %#v", out)
	}
}
