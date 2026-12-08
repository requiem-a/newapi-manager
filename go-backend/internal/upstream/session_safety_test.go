package upstream

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func TestAgentLoginAutomaticallyUsesConfiguredRotation(t *testing.T) {
	var selected []string
	var mu sync.Mutex
	current := "original"
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		if r.Method == "GET" {
			_ = json.NewEncoder(w).Encode(map[string]any{"now": current, "all": []string{"original", "node-a"}})
			return
		}
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		current = body["name"]
		selected = append(selected, current)
		w.WriteHeader(204)
	}))
	defer controller.Close()
	logins := 0
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/login" {
			logins++
			if logins == 1 {
				w.WriteHeader(429)
				return
			}
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "ok"})
			fmt.Fprint(w, `{"success":true,"data":{"id":42}}`)
			return
		}
		mu.Lock()
		if current != "node-a" {
			t.Error("authenticated request escaped its chosen rotation scope")
		}
		mu.Unlock()
		fmt.Fprint(w, `{"success":true,"data":{"quota":1000000}}`)
	}))
	defer up.Close()
	c := New(nil, "")
	defer c.Close()
	c.loginGap = 0
	if err := c.ConfigureRotation(RotationConfig{ControllerURL: controller.URL, Group: "g", MaxSwitches: 1}); err != nil {
		t.Fatal(err)
	}
	out, err := c.Query(context.Background(), model.Site{ID: "agentrouter", Domain: up.URL, UseProxy: true}, model.Account{Auth: "login", Username: "u", Password: "p"})
	if err != nil || out["success"] != true {
		t.Fatalf("query=%#v err=%v", out, err)
	}
	mu.Lock()
	defer mu.Unlock()
	if logins != 2 || len(selected) != 2 || selected[0] != "node-a" || selected[1] != "original" {
		t.Fatalf("logins=%d selected=%v", logins, selected)
	}
}

func TestQueryMissingQuotaIsNotAZeroBalanceObservation(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, `{"success":true,"data":{}}`) }))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, _ := c.Query(context.Background(), model.Site{ID: "s", Domain: srv.URL}, model.Account{})
	if out["success"] != false || out["quota"] != nil {
		t.Fatalf("missing balance treated as zero: %#v", out)
	}
}

func TestAgentLoginCacheBindsPasswordAndDeduplicatesConcurrentReads(t *testing.T) {
	var logins atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/login" {
			logins.Add(1)
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "ok"})
			fmt.Fprint(w, `{"success":true,"data":{"id":42}}`)
			return
		}
		fmt.Fprint(w, `{"success":true,"data":{"quota":1000000}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	c.loginGap = 0
	s := model.Site{ID: "agentrouter", Domain: srv.URL}
	a := model.Account{Auth: "login", Username: "u", Password: "p"}
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			out, _ := c.Query(context.Background(), s, a)
			if out["success"] != true {
				t.Error(out)
			}
		}()
	}
	wg.Wait()
	if logins.Load() != 1 {
		t.Fatalf("concurrent cache miss logged in %d times", logins.Load())
	}
	a.Password = "changed"
	_, _ = c.Query(context.Background(), s, a)
	if logins.Load() != 2 {
		t.Fatal("changed credentials reused old session")
	}
}

func TestAgentWriteUnauthorizedDoesNotReplay(t *testing.T) {
	logins, writes := 0, 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/login" {
			logins++
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "ok"})
			fmt.Fprint(w, `{"success":true,"data":{"id":42}}`)
			return
		}
		writes++
		w.WriteHeader(401)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	c.loginGap = 0
	_, err := c.Request(context.Background(), model.Site{ID: "agentrouter", Domain: srv.URL}, model.Account{Auth: "login", Username: "u", Password: "p"}, "POST", "/api/token/", map[string]string{"name": "key"})
	if err == nil || logins != 1 || writes != 1 {
		t.Fatalf("err=%v logins=%d writes=%d", err, logins, writes)
	}
}

func TestCloseCancelsInFlightRequest(t *testing.T) {
	entered := make(chan struct{})
	finished := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { close(entered); <-r.Context().Done(); close(finished) }))
	defer srv.Close()
	c := New(nil, "")
	result := make(chan struct{})
	go func() {
		defer close(result)
		_, _ = c.Query(context.Background(), model.Site{ID: "s", Domain: srv.URL}, model.Account{})
	}()
	<-entered
	c.Close()
	select {
	case <-result:
	case <-time.After(time.Second):
		t.Fatal("Close did not drain in-flight request")
	}
	select {
	case <-finished:
	case <-time.After(time.Second):
		t.Fatal("upstream request was not canceled")
	}
}

func TestRequestExposesHTTPStatusForBoundedProtocolFallback(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(429) }))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	_, err := c.Request(context.Background(), model.Site{ID: "s", Domain: srv.URL}, model.Account{}, "GET", "/api/token/", nil)
	var status interface{ StatusCode() int }
	if !errors.As(err, &status) || status.StatusCode() != 429 {
		t.Fatalf("HTTP status unavailable: %v", err)
	}
}

type blockingTransport struct {
	started, release chan struct{}
	closes           atomic.Int32
}

func (t *blockingTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	close(t.started)
	<-t.release
	return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(`{"success":true,"data":{"quota":1}}`)), Request: r}, nil
}
func (t *blockingTransport) CloseIdleConnections() { t.closes.Add(1) }

func TestConcurrentCloseWaitsForDrainAndDoesNotCloseBorrowedTransport(t *testing.T) {
	transport := &blockingTransport{started: make(chan struct{}), release: make(chan struct{})}
	c := New(nil, "")
	c.SetHTTPClient(&http.Client{Transport: transport})
	queryDone := make(chan struct{})
	go func() {
		defer close(queryDone)
		_, _ = c.Query(context.Background(), model.Site{ID: "s", Domain: "http://isolated.invalid"}, model.Account{})
	}()
	<-transport.started
	closed := make(chan struct{}, 2)
	go func() { c.Close(); closed <- struct{}{} }()
	<-c.life.Done()
	go func() { c.Close(); closed <- struct{}{} }()
	early := 0
	select {
	case <-closed:
		early++
		t.Error("Close returned before active operation drained")
	case <-time.After(20 * time.Millisecond):
	}
	close(transport.release)
	<-queryDone
	for i := early; i < 2; i++ {
		select {
		case <-closed:
		case <-time.After(time.Second):
			t.Fatal("Close did not finish")
		}
	}
	if transport.closes.Load() != 0 {
		t.Fatal("borrowed transport was closed")
	}
}

func TestQueryLoginLiveForcesLoginButOnlyReportsObservedBalance(t *testing.T) {
	logins := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/user/login" {
			logins++
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "ok"})
			fmt.Fprint(w, `{"success":true,"data":{"id":42,"quota":0}}`)
			return
		}
		if r.Method != "GET" || r.URL.Path != "/api/user/self" {
			t.Error("query performed an unsupported operation")
		}
		fmt.Fprint(w, `{"success":true,"data":{"quota":2500000,"used_quota":500000}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	c.loginGap = 0
	s := model.Site{ID: "agentrouter", Domain: srv.URL}
	a := model.Account{Auth: "login", Name: "a", Username: "u", Password: "p"}
	for _, live := range []bool{false, false, true} {
		out, err := c.QueryLogin(context.Background(), s, a, live)
		if err != nil || out["success"] != true || out["quota"] != float64(5) {
			t.Fatalf("query=%#v err=%v", out, err)
		}
	}
	if logins != 2 {
		t.Fatalf("login count=%d", logins)
	}
}
