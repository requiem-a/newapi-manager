package notify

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

func (c EmailConfig) validate() error {
	_, _, err := c.addresses()
	return err
}

func (c EmailConfig) addresses() (*mail.Address, []*mail.Address, error) {
	if c.SMTPServer == "" || c.EmailPass == "" || strings.ContainsAny(c.SMTPServer+c.EmailUser+c.EmailTo, "\r\n") {
		return nil, nil, errors.New("邮件设置不完整，请填写 SMTP 服务器、发件邮箱、授权码和收件邮箱")
	}
	if c.SMTPPort < 0 || c.SMTPPort > 65535 {
		return nil, nil, errors.New("SMTP 端口不正确，请填写 1 到 65535")
	}
	from, err := mail.ParseAddress(c.EmailUser)
	if err != nil {
		return nil, nil, errors.New("发件邮箱不正确，请检查邮件设置")
	}
	to, err := mail.ParseAddressList(c.EmailTo)
	if err != nil {
		return nil, nil, errors.New("收件邮箱不正确，请检查邮件设置")
	}
	return from, to, nil
}

func (m smtpMailer) send(ctx context.Context, cfg EmailConfig, subject, body string) error {
	from, to, err := cfg.addresses()
	if err != nil {
		return err
	}
	port := cfg.SMTPPort
	if port == 0 {
		port = 465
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
			return errors.New("SMTP 服务没有提供 STARTTLS，请检查服务器和端口")
		}
		if err := client.StartTLS(tlsConfig); err != nil {
			return smtpError(ctx)
		}
	}
	if err := client.Auth(smtp.PlainAuth("", cfg.EmailUser, cfg.EmailPass, cfg.SMTPServer)); err != nil {
		return errors.New("SMTP 登录失败，请检查发件邮箱和授权码")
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
	return errors.New("邮件发送失败，请检查 SMTP 服务器、端口和网络")
}
