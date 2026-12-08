package upstream

import (
	"context"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/go-rod/rod/lib/launcher"

	"newapi-manager/internal/model"
)

func TestBrowserClickCheckinReturnsOnlyConfirmedResults(t *testing.T) {
	client, workerClosed := testClickBrowserWorker(t)
	var clicks atomic.Int32
	var outsideRequests atomic.Int32
	outside := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		outsideRequests.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer outside.Close()
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/favicon.ico" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		if session, err := r.Cookie("session"); err != nil || session.Value != "fixture-app-session" {
			t.Error("ordinary session cookie was not sent")
		}
		if _, err := r.Cookie("cf_clearance"); err == nil {
			t.Error("unexpected verification cookie on page request")
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		switch r.URL.Path {
		case "/clicked":
			if r.Method == http.MethodPost {
				clicks.Add(1)
			}
			w.WriteHeader(http.StatusNoContent)
		case "/wrong":
			t.Error("clicked the wrong control")
			w.WriteHeader(http.StatusBadRequest)
		case "/text":
			fmt.Fprint(w, `<button onclick="fetch('/wrong',{method:'POST'})">签到说明</button>
<button onclick="fetch('/clicked',{method:'POST'}).then(() => { document.querySelector('output').textContent='签到成功' })">签到</button>
<output></output>`)
		case "/css":
			fmt.Fprint(w, `<button id="reward" onclick="fetch('/clicked',{method:'POST'}).then(() => { document.querySelector('output').textContent='领取成功' })">领取福利</button>
<output></output>`)
		case "/already":
			fmt.Fprint(w, `<button disabled>已签到</button><button onclick="fetch('/wrong',{method:'POST'})">签到</button>`)
		case "/verification":
			fmt.Fprint(w, `<label>验证码<input name="captcha_code"></label><button onclick="fetch('/wrong',{method:'POST'})">签到</button>`)
		case "/login":
			fmt.Fprint(w, `<input type="password"><button onclick="fetch('/wrong',{method:'POST'})">签到</button>`)
		case "/overlaid":
			fmt.Fprint(w, `<button onclick="fetch('/wrong',{method:'POST'})">签到</button><div style="position:fixed;inset:0"></div>`)
		case "/ambiguous":
			fmt.Fprint(w, `<button onclick="fetch('/wrong',{method:'POST'})">签到</button><button onclick="fetch('/wrong',{method:'POST'})">签到</button>`)
		case "/redirect":
			http.Redirect(w, r, outside.URL, http.StatusFound)
		case "/limited":
			w.WriteHeader(http.StatusTooManyRequests)
			fmt.Fprint(w, `<button onclick="fetch('/wrong',{method:'POST'})">签到</button>`)
		case "/unconfirmed":
			fmt.Fprint(w, `<button onclick="fetch('/clicked',{method:'POST'})">签到</button>`)
		case "/unavailable":
			w.WriteHeader(http.StatusServiceUnavailable)
			fmt.Fprint(w, `<button onclick="fetch('/wrong',{method:'POST'})">签到</button>`)
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer target.Close()
	tests := []struct {
		path, selector, status, message string
		newClicks                       int32
	}{
		{"/text", "签到", "signed", "签到成功", 1},
		{"/css", "css:#reward", "signed", "签到成功", 1},
		{"/already", "签到", "already", "今日已签到", 0},
		{"/verification", "签到", "manual", "人机验证", 0},
		{"/login", "签到", "manual", "登录已失效", 0},
		{"/overlaid", "签到", "manual", "没找到可点击", 0},
		{"/ambiguous", "签到", "manual", "无法确定签到按钮", 0},
		{"/text", "css:[", "manual", "无法确定签到按钮", 0},
		{"/redirect", "签到", "manual", "跳到了其他站点", 0},
		{"/limited", "签到", "manual", "HTTP 429", 0},
		{"/unavailable", "签到", "failed", "", 0},
		{"/unconfirmed", "签到", "manual", browserCheckinUnconfirmed, 1},
	}
	for _, tc := range tests {
		t.Run(tc.path+"/"+tc.selector, func(t *testing.T) {
			before := clicks.Load()
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			defer cancel()
			site := model.Site{Domain: target.URL, CheckinURL: target.URL + tc.path, CheckinSelector: tc.selector}
			status, message, err := client.ClickCheckinPage(ctx, site, browserClickAccount())
			if status != tc.status || !strings.Contains(message, tc.message) || (err != nil) != (tc.status == "failed") {
				t.Fatalf("status=%q message=%q err=%v, want %q %q", status, message, err, tc.status, tc.message)
			}
			if got := clicks.Load() - before; got != tc.newClicks {
				t.Errorf("clicked %d times, want %d", got, tc.newClicks)
			}
			waitClickBrowserClosed(t, workerClosed)
		})
	}
	if outsideRequests.Load() != 0 {
		t.Fatal("cross-origin navigation reached the other site")
	}
}

func TestBrowserClickCheckinCancellationClosesWorker(t *testing.T) {
	client, workerClosed := testClickBrowserWorker(t)
	for _, afterClick := range []bool{false, true} {
		t.Run(fmt.Sprintf("afterClick=%v", afterClick), func(t *testing.T) {
			entered := make(chan struct{}, 1)
			var clicks atomic.Int32
			target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/checkin":
					if !afterClick {
						entered <- struct{}{}
						<-r.Context().Done()
						return
					}
					w.Header().Set("Content-Type", "text/html; charset=utf-8")
					fmt.Fprint(w, `<button onclick="fetch('/clicked',{method:'POST'})">签到</button>`)
				case "/clicked":
					clicks.Add(1)
					entered <- struct{}{}
					w.WriteHeader(http.StatusNoContent)
				}
			}))
			defer target.Close()

			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			site := model.Site{Domain: target.URL, CheckinURL: target.URL + "/checkin", CheckinSelector: "签到"}
			type result struct {
				status, message string
				err             error
			}
			completed := make(chan result, 1)
			go func() {
				status, message, err := client.ClickCheckinPage(ctx, site, browserClickAccount())
				completed <- result{status, message, err}
			}()
			select {
			case <-entered:
				cancel()
			case <-time.After(12 * time.Second):
				t.Fatal("browser did not reach the fixture")
			}
			select {
			case got := <-completed:
				if afterClick {
					if got.status != "manual" || got.message != browserCheckinUnconfirmed || got.err != nil || clicks.Load() != 1 {
						t.Fatalf("unconfirmed click returned %+v, clicks=%d", got, clicks.Load())
					}
				} else if got.status != "failed" || got.err == nil || clicks.Load() != 0 {
					t.Fatalf("canceled navigation returned %+v, clicks=%d", got, clicks.Load())
				}
			case <-time.After(5 * time.Second):
				t.Fatal("canceled attempt did not finish")
			}
			waitClickBrowserClosed(t, workerClosed)
		})
	}
}

func TestBrowserClickCheckinRequiresSiteAndOrdinarySession(t *testing.T) {
	client := New(nil, "")
	defer client.Close()
	site := model.Site{Domain: "https://example.test", CheckinURL: "https://other.example.test/checkin", CheckinSelector: "签到"}
	status, message, err := client.ClickCheckinPage(context.Background(), site, browserClickAccount())
	if status != "manual" || !strings.Contains(message, "同源") || err != nil {
		t.Fatalf("changed site origin returned %q %q %v", status, message, err)
	}
	site.CheckinURL = "https://example.test/checkin"
	status, message, err = client.ClickCheckinPage(context.Background(), site, model.Account{Auth: "token"})
	if status != "manual" || !strings.Contains(message, "网页会话") || err != nil {
		t.Fatalf("unsupported credential returned %q %q %v", status, message, err)
	}
	status, message, err = client.ClickCheckinPage(context.Background(), site, browserClickAccount())
	if status != "manual" || !strings.Contains(message, "远程浏览器未配置") || err != nil {
		t.Fatalf("missing worker returned %q %q %v", status, message, err)
	}
}

func testClickBrowserWorker(t *testing.T) (*Client, <-chan struct{}) {
	t.Helper()
	binary, found := launcher.LookPath()
	if !found {
		t.Skip("no installed Chromium-compatible browser")
	}
	manager := launcher.NewManager()
	manager.Logger = log.New(io.Discard, "", 0)
	manager.BeforeLaunch = func(l *launcher.Launcher, _ http.ResponseWriter, r *http.Request) {
		*l = *launcher.New().Context(r.Context()).Bin(binary).Headless(true)
	}
	const token = "fictional-browser-worker-token-for-tests"
	closed := make(chan struct{}, 16)
	worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/launch" || r.Header.Get("Authorization") != "Bearer "+token {
			http.Error(w, "invalid browser worker request", http.StatusUnauthorized)
			return
		}
		defer func() { closed <- struct{}{} }()
		r.Host = "localhost"
		manager.ServeHTTP(w, r)
	}))
	t.Cleanup(worker.Close)
	client := New(nil, "")
	t.Cleanup(client.Close)
	if err := client.ConfigureBrowserWorker("ws"+strings.TrimPrefix(worker.URL, "http"), token); err != nil {
		t.Fatal(err)
	}
	return client, closed
}

func waitClickBrowserClosed(t *testing.T, workerClosed <-chan struct{}) {
	t.Helper()
	select {
	case <-workerClosed:
	case <-time.After(5 * time.Second):
		t.Fatal("browser worker connection did not close")
	}
}

func browserClickAccount() model.Account {
	return model.Account{
		Name: "fixture", Auth: "cookie", APIUser: "1",
		Cookies: map[string]string{"session": "fixture-app-session", "cf_clearance": "not-an-app-session"},
	}
}
