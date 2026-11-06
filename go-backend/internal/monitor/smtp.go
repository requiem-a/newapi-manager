package monitor

import (
	"bytes"
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"mime"
	"mime/quotedprintable"
	"net"
	"net/mail"
	"net/smtp"
	"strconv"
	"strings"
	"time"
)

// smtpMailer keeps the complete transaction bounded, including the greeting,
// TLS handshake, authentication and DATA acknowledgement.
type smtpMailer struct {
	tlsConfig *tls.Config
	timeout   time.Duration
}

func (m smtpMailer) send(ctx context.Context, cfg EmailConfig, subject, body string) error {
	if strings.ContainsAny(cfg.SMTPServer+cfg.EmailUser+cfg.EmailTo, "\r\n") {
		return errors.New("invalid SMTP configuration")
	}
	from, err := mail.ParseAddress(cfg.EmailUser)
	if err != nil {
		return errors.New("invalid SMTP sender")
	}
	to, err := mail.ParseAddressList(cfg.EmailTo)
	if err != nil || len(to) == 0 {
		return errors.New("invalid SMTP recipient")
	}
	if cfg.SMTPServer == "" || cfg.EmailPass == "" {
		return errors.New("missing SMTP configuration")
	}
	port := cfg.SMTPPort
	if port == 0 {
		port = 465
	}
	if port < 1 || port > 65535 {
		return errors.New("invalid SMTP port")
	}
	timeout := m.timeout
	if timeout <= 0 {
		timeout = 30 * time.Second
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	conn, err := (&net.Dialer{Timeout: timeout}).DialContext(ctx, "tcp", net.JoinHostPort(cfg.SMTPServer, strconv.Itoa(port)))
	if err != nil {
		return smtpError(ctx)
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	if err := conn.SetDeadline(deadline); err != nil {
		return smtpError(ctx)
	}
	cancelled := make(chan struct{})
	stop := context.AfterFunc(ctx, func() { _ = conn.Close(); close(cancelled) })
	defer func() {
		if !stop() {
			<-cancelled
		}
	}()
	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS12}
	if m.tlsConfig != nil {
		tlsConfig = m.tlsConfig.Clone()
	}
	tlsConfig.ServerName = cfg.SMTPServer
	transport := conn
	if port == 465 {
		secure := tls.Client(conn, tlsConfig)
		if err := secure.HandshakeContext(ctx); err != nil {
			return smtpError(ctx)
		}
		transport = secure
	}
	client, err := smtp.NewClient(transport, cfg.SMTPServer)
	if err != nil {
		return smtpError(ctx)
	}
	defer client.Close()
	if port != 465 {
		if ok, _ := client.Extension("STARTTLS"); !ok {
			return errors.New("SMTP server does not support STARTTLS")
		}
		if err := client.StartTLS(tlsConfig); err != nil {
			return smtpError(ctx)
		}
	}
	if err := client.Auth(smtp.PlainAuth("", cfg.EmailUser, cfg.EmailPass, cfg.SMTPServer)); err != nil {
		return smtpError(ctx)
	}
	if err := client.Mail(from.Address); err != nil {
		return smtpError(ctx)
	}
	for _, recipient := range to {
		if err := client.Rcpt(recipient.Address); err != nil {
			return smtpError(ctx)
		}
	}
	writer, err := client.Data()
	if err != nil {
		return smtpError(ctx)
	}
	var message bytes.Buffer
	fmt.Fprintf(&message, "From: %s\r\nTo: %s\r\nSubject: %s\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=UTF-8\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n", from.String(), cfg.EmailTo, mime.BEncoding.Encode("UTF-8", subject))
	encoded := quotedprintable.NewWriter(&message)
	_, _ = encoded.Write([]byte(body))
	_ = encoded.Close()
	if _, err := writer.Write(message.Bytes()); err != nil {
		return smtpError(ctx)
	}
	if err := writer.Close(); err != nil {
		return smtpError(ctx)
	}
	// A successful DATA acknowledgement is the delivery boundary. A later
	// QUIT failure must not turn accepted mail into a retry and duplicate it.
	_ = client.Quit()
	return nil
}

func smtpError(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	return errors.New("SMTP transaction failed")
}
