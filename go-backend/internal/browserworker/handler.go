package browserworker

import (
	"crypto/subtle"
	"errors"
	"net/http"
	"os"
	"strings"

	"github.com/go-rod/rod/lib/launcher"
)

func Handler(token, binary, proxy string) (http.Handler, error) {
	if !validToken(token) {
		return nil, errors.New("browser worker token must contain at least 32 printable, non-space ASCII characters")
	}
	slots := make(chan struct{}, 2)
	browserEnv := make([]string, 0, 9)
	for _, key := range []string{"DISPLAY", "XAUTHORITY", "HOME", "XDG_RUNTIME_DIR", "PATH", "LANG", "LANGUAGE", "TZ", "TMPDIR"} {
		if value, ok := os.LookupEnv(key); ok {
			browserEnv = append(browserEnv, key+"="+value)
		}
	}
	manager := launcher.NewManager()
	manager.BeforeLaunch = func(l *launcher.Launcher, _ http.ResponseWriter, r *http.Request) {
		configured := launcher.New().Context(r.Context()).Bin(binary).Headless(false).Env(browserEnv...).
			Set("no-first-run", "").Set("no-default-browser-check", "")
		configured.Delete("disable-site-isolation-trials").Delete("disable-features")
		if proxy != "" && r.Header.Get(proxyHeader) == "1" {
			configured.Proxy(proxy)
		}
		// Only these server-owned settings reach Chromium. The caller cannot supply launch flags.
		*l = *configured
	}

	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	})
	mux.HandleFunc("GET "+launchPath, func(w http.ResponseWriter, r *http.Request) {
		if subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+token)) != 1 {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		if !strings.EqualFold(r.Header.Get("Upgrade"), "websocket") {
			http.Error(w, "WebSocket required", http.StatusUpgradeRequired)
			return
		}
		select {
		case slots <- struct{}{}:
			defer func() { <-slots }()
		default:
			http.Error(w, "browser limit reached", http.StatusTooManyRequests)
			return
		}
		r.Header.Del("Authorization")
		r.Header.Del(launcher.HeaderName)
		r.Header.Set("Upgrade", "websocket")
		// Chromium rejects the Compose service name in the DevTools Host header.
		r.Host = "localhost"
		manager.ServeHTTP(w, r)
	})
	return mux, nil
}
