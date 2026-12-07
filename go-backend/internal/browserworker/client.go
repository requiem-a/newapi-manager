package browserworker

import (
	"context"
	"crypto/tls"
	"errors"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/go-rod/rod/lib/cdp"
	"github.com/go-rod/rod/lib/utils"
)

const proxyHeader = "X-API-Manager-Browser-Proxy"
const launchPath = "/launch"

type Client struct {
	endpoint string
	token    string
}

func New(endpoint, token string) (*Client, error) {
	u, err := url.Parse(endpoint)
	if err != nil || (u.Scheme != "ws" && u.Scheme != "wss") || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
		return nil, errors.New("browser worker URL must be a ws or wss origin")
	}
	if !validToken(token) {
		return nil, errors.New("browser worker token must contain at least 32 printable, non-space ASCII characters")
	}
	if u.Port() == "" {
		port := "80"
		if u.Scheme == "wss" {
			port = "443"
		}
		u.Host = net.JoinHostPort(u.Hostname(), port)
	}
	u.Path = launchPath
	return &Client{endpoint: u.String(), token: token}, nil
}

func validToken(token string) bool {
	return len(token) >= 32 && strings.IndexFunc(token, func(r rune) bool { return r < 33 || r > 126 }) == -1
}

func (c *Client) Connect(ctx context.Context, useProxy bool) (*cdp.Client, func(), error) {
	launchCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	// Canceled launches must close the upgrade connection while the worker is still starting Chromium.
	var conn net.Conn
	var stopLaunch func() bool
	dialer := dialFunc(func(ctx context.Context, network, address string) (net.Conn, error) {
		var err error
		dial := &net.Dialer{}
		if strings.HasPrefix(c.endpoint, "wss:") {
			tlsDial := &tls.Dialer{NetDialer: dial}
			conn, err = tlsDial.DialContext(ctx, network, address)
		} else {
			conn, err = dial.DialContext(ctx, network, address)
		}
		if err == nil {
			stopLaunch = context.AfterFunc(ctx, func() { _ = conn.Close() })
		}
		return conn, err
	})
	header := http.Header{"Authorization": {"Bearer " + c.token}}
	if useProxy {
		header.Set(proxyHeader, "1")
	}
	ws := &cdp.WebSocket{Dialer: dialer}
	if err := ws.Connect(launchCtx, c.endpoint, header); err != nil {
		if stopLaunch != nil {
			stopLaunch()
			_ = conn.Close()
		}
		return nil, nil, errors.New("could not start Chromium through the browser worker")
	}
	stopLaunch()
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	return cdp.New().Logger(utils.LoggerQuiet).Start(ws), func() {
		stop()
		_ = conn.Close()
	}, nil
}

type dialFunc func(context.Context, string, string) (net.Conn, error)

func (d dialFunc) DialContext(ctx context.Context, network, address string) (net.Conn, error) {
	return d(ctx, network, address)
}
