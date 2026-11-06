package monitor

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func monitorFixture(t *testing.T, handler http.Handler) (*Service, Config) {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	repo := store.New(t.TempDir())
	if err := repo.Write("newapi_sites.json", []model.Site{{ID: "test", Domain: server.URL, QuotaPerUnit: 1}}); err != nil {
		t.Fatal(err)
	}
	u := upstream.New(repo, "")
	u.SetHTTPClient(server.Client())
	t.Cleanup(u.Close)
	s := New(repo, u, nil)
	t.Cleanup(s.Close)
	return s, Config{Accounts: []model.Account{{Name: "example", Auth: "token", UserID: "1", AccessToken: "fake-pat"}}, SiteID: "test", IntervalHours: 6, Threshold: 10}
}

func TestFailedEmailDoesNotMarkAlerted(t *testing.T) {
	s, cfg := monitorFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":2,"used_quota":3}}`)
	}))
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	go func() {
		conn, err := listener.Accept()
		if err == nil {
			defer conn.Close()
			_, _ = io.WriteString(conn, "554 fake-password must not appear in logs\r\n")
		}
	}()
	host, port, _ := net.SplitHostPort(listener.Addr().String())
	n, _ := strconv.Atoi(port)
	cfg.Email = EmailConfig{SMTPServer: host, SMTPPort: n, EmailUser: "sender@example.test", EmailPass: "fake-password", EmailTo: "recipient@example.test"}
	s.check(context.Background(), cfg)
	if got := s.Status()["alerted_accounts"].([]string); len(got) != 0 {
		t.Fatalf("failed or missing email was marked as delivered: %v", got)
	}
	for _, log := range s.Status()["logs"].([]map[string]any) {
		if strings.Contains(log["message"].(string), cfg.Email.EmailPass) {
			t.Fatal("SMTP password appeared in monitor logs")
		}
	}
}

func TestStopWaitsForInFlightQuery(t *testing.T) {
	entered, cancelled, release := make(chan struct{}), make(chan struct{}), make(chan struct{})
	u := upstream.New(nil, "")
	u.SetHTTPClient(&http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		close(entered)
		<-r.Context().Done()
		close(cancelled)
		<-release
		return nil, r.Context().Err()
	})})
	s := New(nil, u, nil)
	defer s.Close()
	_, err := s.Start(context.Background(), Config{Accounts: []model.Account{{Name: "example"}}, IntervalHours: 6})
	if err != nil {
		t.Fatal(err)
	}
	<-entered
	stopped := make(chan struct{})
	go func() { s.Stop(); close(stopped) }()
	<-cancelled
	early := false
	select {
	case <-stopped:
		early = true
	case <-time.After(30 * time.Millisecond):
	}
	close(release)
	select {
	case <-stopped:
	case <-time.After(time.Second):
		t.Fatal("Stop did not finish after the query returned")
	}
	if early {
		t.Fatal("Stop returned while the cancelled query still owned work")
	}
	status := s.Status()
	if status["running"] != false || status["next_check"] != nil || status["last_check"] != nil {
		t.Fatalf("cancelled round overwrote stopped state: %#v", status)
	}
}

func TestCloseRejectsNewMonitor(t *testing.T) {
	s := New(nil, nil, nil)
	s.Close()
	out, err := s.Start(context.Background(), Config{})
	s.Stop()
	if err == nil && out["success"] == true {
		t.Fatal("closed monitor accepted a new task")
	}
}

func TestStopAndRestartWaitForOldRound(t *testing.T) {
	entered, cancelled, release := make(chan struct{}), make(chan struct{}), make(chan struct{})
	var calls atomic.Int32
	u := upstream.New(nil, "")
	u.SetHTTPClient(&http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		if calls.Add(1) == 1 {
			close(entered)
			<-r.Context().Done()
			close(cancelled)
			<-release
			return nil, r.Context().Err()
		}
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(`{"success":true,"data":{"quota":50000000,"used_quota":0}}`))}, nil
	})})
	s := New(nil, u, nil)
	defer s.Close()
	cfg := Config{Accounts: []model.Account{{Name: "old"}}, IntervalHours: 6, Threshold: 10}
	if _, err := s.Start(context.Background(), cfg); err != nil {
		t.Fatal(err)
	}
	<-entered
	stopped := make(chan struct{})
	go func() { s.Stop(); close(stopped) }()
	<-cancelled
	restarted := make(chan error, 1)
	cfg.Accounts = []model.Account{{Name: "new"}}
	go func() { _, err := s.Start(context.Background(), cfg); restarted <- err }()
	select {
	case <-restarted:
		t.Fatal("restart overtook the old query")
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	<-stopped
	if err := <-restarted; err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(time.Second)
	for s.Status()["last_check"] == nil && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	status := s.Status()
	if status["running"] != true || status["last_check"] == nil || status["next_check"] == nil {
		t.Fatalf("new round was lost: %#v", status)
	}
	s.Stop()
}

func TestCloseCancelsAndWaitsForSMTP(t *testing.T) {
	s, cfg := monitorFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":2,"used_quota":3}}`)
	}))
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	accepted, disconnected := make(chan struct{}), make(chan struct{})
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		close(accepted)
		_, _ = io.Copy(io.Discard, conn)
		close(disconnected)
	}()
	host, port, _ := net.SplitHostPort(listener.Addr().String())
	n, _ := strconv.Atoi(port)
	cfg.Email = EmailConfig{SMTPServer: host, SMTPPort: n, EmailUser: "sender@example.test", EmailPass: "fake-password", EmailTo: "recipient@example.test"}
	if _, err := s.Start(context.Background(), cfg); err != nil {
		t.Fatal(err)
	}
	select {
	case <-accepted:
	case <-time.After(time.Second):
		t.Fatal("SMTP send did not start")
	}
	closed := make(chan struct{})
	go func() { s.Close(); close(closed) }()
	select {
	case <-closed:
	case <-time.After(time.Second):
		t.Fatal("Close did not cancel SMTP")
	}
	select {
	case <-disconnected:
	case <-time.After(time.Second):
		t.Fatal("Close leaked SMTP connection")
	}
	status := s.Status()
	if status["running"] != false || status["next_check"] != nil || status["last_check"] != nil || len(status["alerted_accounts"].([]string)) != 0 {
		t.Fatalf("cancelled mail changed status: %#v", status)
	}
}

func TestNestedEmailContractAndSanitizedPersistence(t *testing.T) {
	s, _ := monitorFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":100,"used_quota":3}}`)
	}))
	var cfg Config
	if err := json.Unmarshal([]byte(`{"accounts":[{"name":"example","auth":"token","user_id":"1","access_token":"fake-pat"}],"email":{"smtp_server":"smtp.example.test","smtp_port":465,"email_user":"sender@example.test","email_pass":"fake-password","email_to":"recipient@example.test"},"interval_hours":6,"threshold":10,"site_id":"test"}`), &cfg); err != nil {
		t.Fatal(err)
	}
	if cfg.Email.EmailPass != "fake-password" || cfg.Email.EmailTo != "recipient@example.test" {
		t.Fatal("nested email request was not decoded")
	}
	if _, err := s.Start(context.Background(), cfg); err != nil {
		t.Fatal(err)
	}
	s.Stop()
	raw, err := os.ReadFile(filepath.Join(s.repo.Root, "monitor_settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	status, err := json.Marshal(s.Status())
	if err != nil {
		t.Fatal(err)
	}
	for _, text := range []string{string(raw), string(status)} {
		for _, secret := range []string{"fake-password", "fake-pat", "smtp_server", "email_user"} {
			if strings.Contains(text, secret) {
				t.Fatalf("private configuration leaked: %s", secret)
			}
		}
	}
	var persisted map[string]any
	if err := json.Unmarshal(raw, &persisted); err != nil {
		t.Fatal(err)
	}
	if len(persisted) != 4 || persisted["email_to"] != "recipient@example.test" || persisted["account_count"] != float64(1) {
		t.Fatalf("persistence contract changed: %#v", persisted)
	}
}

func TestLegacyCookieMonitorUsesCookieAuthentication(t *testing.T) {
	headers := make(chan http.Header, 1)
	u := upstream.New(nil, "")
	u.SetHTTPClient(&http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		headers <- r.Header.Clone()
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(`{"success":true,"data":{"quota":50000000,"used_quota":0}}`))}, nil
	})})
	s := New(nil, u, nil)
	defer s.Close()
	// Existing Python AccountItem / frontend CookieAccount have no auth tag.
	cfg := Config{Accounts: []model.Account{{Name: "legacy", APIUser: "42", Cookies: map[string]string{"session": "fake-session"}}}, IntervalHours: 6, Threshold: 10}
	s.check(context.Background(), cfg)
	got := <-headers
	if got.Get("Cookie") != "session=fake-session" || got.Get("new-api-user") != "42" || got.Get("Authorization") != "" {
		t.Fatalf("legacy cookie account was sent without its authentication: %#v", got)
	}
}

func TestMonitorRejectsUnknownAndDisabledSitesWithoutNetwork(t *testing.T) {
	for _, id := range []string{"unknown", "disabled"} {
		t.Run(id, func(t *testing.T) {
			repo := store.New(t.TempDir())
			if err := repo.Write("newapi_sites.json", []model.Site{{ID: "disabled", Disabled: true, Domain: "https://example.invalid"}}); err != nil {
				t.Fatal(err)
			}
			var calls atomic.Int32
			u := upstream.New(repo, "")
			u.SetHTTPClient(&http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) { calls.Add(1); return nil, context.Canceled })})
			s := New(repo, u, nil)
			defer s.Close()
			cfg := Config{SiteID: id, Accounts: []model.Account{{Name: "example", AccessToken: "fake-pat"}}, IntervalHours: 6}
			out, err := s.Start(context.Background(), cfg)
			s.Stop()
			if err == nil && out["success"] == true {
				t.Fatalf("accepted %s site", id)
			}
			s.check(context.Background(), cfg)
			if calls.Load() != 0 {
				t.Fatalf("rejected site made %d upstream calls", calls.Load())
			}
		})
	}
}
