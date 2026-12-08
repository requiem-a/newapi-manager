package server

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestCheckinBrowserOnlyOpensForCurrentAccount(t *testing.T) {
	s, request := authenticatedServer(t)
	if err := s.Repo.Write("accounts/gorouter.json", []model.Account{{Name: "fixture", UserID: "1", AccessToken: "fixture-secret"}}); err != nil {
		t.Fatal(err)
	}
	path := "/api/site/gorouter/checkin/browser"
	out := request(http.MethodPost, path, map[string]string{"ref": "site:gorouter:0", "expected_identity": "stale"})
	if !strings.Contains(out.Body.String(), "账号已变化") {
		t.Fatal(out.Body.String())
	}
	out = request(http.MethodPost, path, map[string]string{"ref": "site:gorouter:0", "expected_identity": "1"})
	if !strings.Contains(out.Body.String(), "远程桌面未配置") {
		t.Fatal(out.Body.String())
	}
	if err := s.ConfigureBrowserDesktop("http://localhost:6080/vnc.html"); err != nil {
		t.Fatal(err)
	}
	var calls atomic.Int32
	worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.URL.Path != "/launch" || r.Header.Get("Upgrade") != "websocket" {
			t.Error("unexpected browser worker request")
		}
		if strings.Contains(r.Header.Get("Authorization"), "fixture-secret") || r.Header.Get("Cookie") != "" {
			t.Error("account credentials went to browser worker")
		}
		http.Error(w, "offline fixture", http.StatusServiceUnavailable)
	}))
	defer worker.Close()
	if err := s.Upstream.ConfigureBrowserWorker("ws"+strings.TrimPrefix(worker.URL, "http"), strings.Repeat("a", 32)); err != nil {
		t.Fatal(err)
	}
	out = request(http.MethodPost, path, map[string]string{"ref": "site:gorouter:0", "expected_identity": "1"})
	if !strings.Contains(out.Body.String(), "无法启动服务端站点浏览器") || calls.Load() != 1 {
		t.Fatalf("browser request result = %s, calls = %d", out.Body.String(), calls.Load())
	}
}
