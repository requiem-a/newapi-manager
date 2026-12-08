package notify

import (
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"errors"
	"io"
	"mime"
	"mime/quotedprintable"
	"net"
	"net/http"
	"net/http/httptest"
	"net/mail"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/store"
)

// A local SMTP peer exercises the actual wire protocol, including TLS and AUTH.
type smtpFixture struct {
	config    EmailConfig
	roots     *x509.CertPool
	serverTLS *tls.Config
	messages  chan string
	attempts  atomic.Int32
	reject    atomic.Bool
	listener  net.Listener
}

func newSMTPFixture(t *testing.T) *smtpFixture {
	t.Helper()
	certServer := httptest.NewTLSServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	certificate := certServer.TLS.Certificates[0]
	parsed, err := x509.ParseCertificate(certificate.Certificate[0])
	if err != nil {
		t.Fatal(err)
	}
	certServer.Close()
	roots := x509.NewCertPool()
	roots.AddCert(parsed)
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	host, port, _ := net.SplitHostPort(listener.Addr().String())
	n, _ := strconv.Atoi(port)
	f := &smtpFixture{config: EmailConfig{SMTPServer: host, SMTPPort: n, EmailUser: "sender@example.test", EmailPass: "fake-password", EmailTo: "recipient@example.test"}, roots: roots, serverTLS: &tls.Config{Certificates: []tls.Certificate{certificate}, MinVersion: tls.VersionTLS12}, messages: make(chan string, 10), listener: listener}
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			f.serve(conn, false)
		}
	}()
	t.Cleanup(func() { listener.Close(); <-finished })
	return f
}

func (f *smtpFixture) serve(conn net.Conn, implicit bool) {
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(3 * time.Second))
	secure := implicit
	if implicit {
		conn = tls.Server(conn, f.serverTLS)
	}
	reader := bufio.NewReader(conn)
	_, _ = io.WriteString(conn, "220 localhost ready\r\n")
	for {
		line, err := reader.ReadString('\n')
		if err != nil {
			return
		}
		switch {
		case strings.HasPrefix(line, "EHLO"):
			if secure {
				_, _ = io.WriteString(conn, "250-localhost\r\n250 AUTH PLAIN\r\n")
			} else {
				_, _ = io.WriteString(conn, "250-localhost\r\n250 STARTTLS\r\n")
			}
		case strings.HasPrefix(line, "STARTTLS"):
			_, _ = io.WriteString(conn, "220 ready for TLS\r\n")
			conn = tls.Server(conn, f.serverTLS)
			reader = bufio.NewReader(conn)
			secure = true
		case strings.HasPrefix(line, "AUTH PLAIN "):
			f.attempts.Add(1)
			encoded := strings.TrimSpace(strings.TrimPrefix(line, "AUTH PLAIN "))
			got, _ := base64.StdEncoding.DecodeString(encoded)
			if !secure || string(got) != "\x00"+f.config.EmailUser+"\x00"+f.config.EmailPass || f.reject.Load() {
				_, _ = io.WriteString(conn, "535 fake-password rejected\r\n")
			} else {
				_, _ = io.WriteString(conn, "235 authenticated\r\n")
			}
		case strings.HasPrefix(line, "MAIL FROM:"), strings.HasPrefix(line, "RCPT TO:"):
			_, _ = io.WriteString(conn, "250 OK\r\n")
		case strings.HasPrefix(line, "DATA"):
			_, _ = io.WriteString(conn, "354 send message\r\n")
			var body strings.Builder
			for {
				text, err := reader.ReadString('\n')
				if err != nil {
					return
				}
				if text == ".\r\n" {
					break
				}
				body.WriteString(text)
			}
			f.messages <- body.String()
			_, _ = io.WriteString(conn, "250 accepted\r\n")
		case strings.HasPrefix(line, "QUIT"):
			_, _ = io.WriteString(conn, "221 bye\r\n")
			return
		default:
			_, _ = io.WriteString(conn, "500 unknown\r\n")
		}
	}
}

func TestSMTPKeepsCredentialsAfterRestart(t *testing.T) {
	peer := newSMTPFixture(t)
	repo := store.New(t.TempDir())
	cfg := peer.config
	cfg.Enabled = true
	if _, err := New(repo).Configure(Update{Email: &cfg}); err != nil {
		t.Fatal(err)
	}
	cfg.EmailPass = ""
	s := New(store.New(repo.Root))
	settings, err := s.Configure(Update{Email: &cfg})
	if err != nil || !settings.Email.HasPassword {
		t.Fatalf("editing with an empty password lost the saved password: %v", err)
	}
	s.mailer.tlsConfig = &tls.Config{RootCAs: peer.roots, MinVersion: tls.VersionTLS12}
	msg := Message{Subject: "测试邮件", Body: "这是一条测试邮件。"}
	peer.reject.Store(true)
	if err := s.Notify(context.Background(), msg); err == nil || strings.Contains(err.Error(), peer.config.EmailPass) {
		t.Fatalf("incorrect SMTP rejection: %v", err)
	}
	peer.reject.Store(false)
	if err := s.Notify(context.Background(), msg); err != nil || peer.attempts.Load() != 2 {
		t.Fatalf("could not send using the saved password: %v", err)
	}
	var raw string
	select {
	case raw = <-peer.messages:
	default:
		t.Fatal("SMTP server did not receive the alert")
	}
	message, err := mail.ReadMessage(strings.NewReader(raw))
	if err != nil {
		t.Fatal(err)
	}
	subject, err := new(mime.WordDecoder).DecodeHeader(message.Header.Get("Subject"))
	if err != nil || subject != msg.Subject {
		t.Fatalf("bad subject: %q %v", subject, err)
	}
	body, err := io.ReadAll(quotedprintable.NewReader(message.Body))
	if err != nil || strings.TrimSpace(string(body)) != msg.Body {
		t.Fatalf("bad body: %q %v", body, err)
	}
	if strings.Contains(raw, peer.config.EmailPass) {
		t.Fatal("credential in email")
	}
}

func TestSMTPWaitsForCancellationAndTimeout(t *testing.T) {
	for _, kind := range []string{"cancel", "timeout"} {
		t.Run(kind, func(t *testing.T) {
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
			cfg := EmailConfig{SMTPServer: host, SMTPPort: n, EmailUser: "sender@example.test", EmailPass: "fake-password", EmailTo: "recipient@example.test"}
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			m := smtpMailer{timeout: 200 * time.Millisecond}
			finished := make(chan error, 1)
			go func() { finished <- m.send(ctx, cfg, "subject", "body") }()
			<-accepted
			if kind == "cancel" {
				cancel()
			}
			select {
			case err := <-finished:
				if err == nil || (kind == "cancel" && !errors.Is(err, context.Canceled)) {
					t.Fatalf("send result: %v", err)
				}
			case <-time.After(2 * time.Second):
				t.Fatal("SMTP greeting wait did not terminate")
			}
			select {
			case <-disconnected:
			case <-time.After(time.Second):
				t.Fatal("SMTP connection leaked")
			}
		})
	}
}

func TestSMTPImplicitTLS(t *testing.T) {
	peer := newSMTPFixture(t)
	listener, err := net.Listen("tcp", "127.0.0.1:465")
	if err != nil {
		t.Skipf("local SMTP TLS port unavailable: %v", err)
	}
	defer listener.Close()
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		conn, err := listener.Accept()
		if err == nil {
			peer.serve(conn, true)
		}
	}()
	cfg := peer.config
	cfg.SMTPPort = 465
	m := smtpMailer{tlsConfig: &tls.Config{RootCAs: peer.roots, MinVersion: tls.VersionTLS12}}
	if err := m.send(context.Background(), cfg, "implicit TLS", "hello"); err != nil {
		t.Fatal(err)
	}
	<-finished
	select {
	case <-peer.messages:
	default:
		t.Fatal("TLS SMTP did not receive message")
	}
}
