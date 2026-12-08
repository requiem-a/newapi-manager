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
	"newapi-manager/internal/notify"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func monitorRepo(t *testing.T, domain string, account model.Account) *store.Repository {
	t.Helper()
	repo := store.New(t.TempDir())
	if err := repo.Write("newapi_sites.json", []model.Site{{ID: "test", Domain: domain, QuotaPerUnit: 1}}); err != nil {
		t.Fatal(err)
	}
	if err := repo.Write("accounts/test.json", []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	return repo
}

func monitorFixture(t *testing.T, handler http.Handler) (*Service, Config) {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	repo := monitorRepo(t, server.URL, model.Account{Name: "example", Auth: "token", UserID: "1", AccessToken: "fake-pat"})
	u := upstream.New(repo, "")
	u.SetHTTPClient(server.Client())
	t.Cleanup(u.Close)
	s := New(repo, u, notify.New(repo))
	t.Cleanup(s.Close)
	return s, Config{SiteID: "test", IntervalHours: 6, Threshold: 10}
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
	cfg.Email = notify.EmailConfig{Enabled: true, SMTPServer: host, SMTPPort: n, EmailUser: "sender@example.test", EmailPass: "fake-password", EmailTo: "recipient@example.test"}
	if _, err := s.notifications.Configure(notify.Update{Email: &cfg.Email}); err != nil {
		t.Fatal(err)
	}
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
	repo := monitorRepo(t, "https://fixture.invalid", model.Account{Name: "example", Auth: "token", UserID: "1", AccessToken: "fake-pat"})
	s := New(repo, u, notify.New(repo))
	defer s.Close()
	_, err := s.Start(context.Background(), Config{SiteID: "test", IntervalHours: 6})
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
	repo := store.New(t.TempDir())
	s := New(repo, nil, notify.New(repo))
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
	repo := monitorRepo(t, "https://fixture.invalid", model.Account{Name: "example", Auth: "token", UserID: "1", AccessToken: "fake-pat"})
	s := New(repo, u, notify.New(repo))
	defer s.Close()
	cfg := Config{SiteID: "test", IntervalHours: 6, Threshold: 10}
	if _, err := s.Start(context.Background(), cfg); err != nil {
		t.Fatal(err)
	}
	<-entered
	stopped := make(chan struct{})
	go func() { s.Stop(); close(stopped) }()
	<-cancelled
	restarted := make(chan error, 1)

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
	cfg.Email = notify.EmailConfig{SMTPServer: host, SMTPPort: n, EmailUser: "sender@example.test", EmailPass: "fake-password", EmailTo: "recipient@example.test"}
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

func TestMonitorKeepsLegacyEmailAndResumesFromSavedSettings(t *testing.T) {
	s, _ := monitorFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":100,"used_quota":3}}`)
	}))
	var cfg Config
	if err := json.Unmarshal([]byte(`{"email":{"smtp_server":"smtp.example.test","smtp_port":465,"email_user":"sender@example.test","email_pass":"fake-password","email_to":"recipient@example.test"},"interval_hours":6,"threshold":10,"site_id":"test"}`), &cfg); err != nil {
		t.Fatal(err)
	}
	if cfg.Email.EmailPass != "fake-password" || cfg.Email.EmailTo != "recipient@example.test" {
		t.Fatal("nested email request was not decoded")
	}
	if _, err := s.Start(context.Background(), cfg); err != nil {
		t.Fatal(err)
	}
	s.Close()
	raw, err := os.ReadFile(filepath.Join(s.repo.Root, "monitor_settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	restarted := New(s.repo, s.upstream, notify.New(s.repo))
	t.Cleanup(restarted.Close)
	status, err := json.Marshal(restarted.Status())
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{"fake-password", "fake-pat", "smtp_server", "email_user"} {
		if strings.Contains(string(status), secret) {
			t.Fatalf("private configuration leaked: %s", secret)
		}
	}
	var persisted struct {
		savedConfig
		Notifications struct {
			Email notify.EmailConfig `json:"email"`
		} `json:"notifications"`
	}
	if err := json.Unmarshal(raw, &persisted); err != nil {
		t.Fatal(err)
	}
	if !persisted.Running || persisted.SiteID != "test" || persisted.AccountCount != 1 || persisted.Notifications.Email.EmailPass != "fake-password" {
		t.Fatalf("persistence contract changed: %#v", persisted)
	}
	if err := restarted.Resume(); err != nil || restarted.Status()["running"] != true {
		t.Fatalf("did not resume saved monitor: %v", err)
	}
	if err := restarted.Stop(); err != nil {
		t.Fatal(err)
	}
	if err := restarted.Resume(); err != nil || restarted.Status()["running"] != false {
		t.Fatalf("resumed manually stopped monitor: %v", err)
	}
	settings, err := restarted.notifications.Settings()
	if err != nil || !settings.Email.HasPassword {
		t.Fatalf("stopping monitor lost notification credentials: %v", err)
	}
}

func TestLowBalanceRetriesAfterNotificationFailureAndRecovery(t *testing.T) {
	var quota, sends atomic.Int32
	quota.Store(2)
	s, cfg := monitorFixture(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, `{"success":true,"data":{"quota":`+strconv.Itoa(int(quota.Load()))+`,"used_quota":3}}`)
	}))
	webhook := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var message notify.Message
		if err := json.NewDecoder(r.Body).Decode(&message); err != nil || !strings.Contains(message.Subject, "1 个账号余额不足") || !strings.Contains(message.Body, "example：$") {
			t.Errorf("余额通知格式错误: %+v %v", message, err)
		}
		if sends.Add(1) == 1 {
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	}))
	defer webhook.Close()
	if _, err := s.notifications.Configure(notify.Update{Webhook: &notify.WebhookConfig{Enabled: true, URL: webhook.URL}}); err != nil {
		t.Fatal(err)
	}

	s.check(context.Background(), cfg)
	if got := s.Status()["alerted_accounts"].([]string); len(got) != 0 || sends.Load() != 1 {
		t.Fatalf("failed notification marked alerted: %v", got)
	}
	s.check(context.Background(), cfg)
	s.check(context.Background(), cfg)
	if got := s.Status()["alerted_accounts"].([]string); len(got) != 1 || got[0] != "example" || sends.Load() != 2 {
		t.Fatalf("successful delivery should alert once: %v", got)
	}
	quota.Store(10)
	s.check(context.Background(), cfg)
	if got := s.Status()["alerted_accounts"].([]string); len(got) != 0 {
		t.Fatalf("recovered balance retained alert mark: %v", got)
	}
	quota.Store(1)
	s.check(context.Background(), cfg)
	if sends.Load() != 3 {
		t.Fatal("low balance after recovery did not alert again")
	}
}

func TestMonitorUsesSelectedSiteCookieAuthentication(t *testing.T) {
	headers := make(chan http.Header, 1)
	u := upstream.New(nil, "")
	u.SetHTTPClient(&http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		headers <- r.Header.Clone()
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(`{"success":true,"data":{"quota":50000000,"used_quota":0}}`))}, nil
	})})
	repo := monitorRepo(t, "https://fixture.invalid", model.Account{Name: "cookie", Auth: "cookie", APIUser: "42", Cookies: map[string]string{"session": "fake-session"}})
	s := New(repo, u, notify.New(repo))
	defer s.Close()
	cfg := Config{SiteID: "test", IntervalHours: 6, Threshold: 10}
	s.check(context.Background(), cfg)
	var got http.Header
	select {
	case got = <-headers:
	case <-time.After(time.Second):
		t.Fatal("monitor did not use the site's Cookie account")
	}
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
			s := New(repo, u, notify.New(repo))
			defer s.Close()
			cfg := Config{SiteID: id, IntervalHours: 6}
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
