package upstream

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"newapi-manager/internal/model"
)

func TestQuerySeparatesPATAndCookieCredentials(t *testing.T) {
	var got http.Header
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = r.Header.Clone()
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"success":true,"data":{"quota":1000000,"used_quota":250000,"username":"demo"}}`))
	}))
	defer srv.Close()
	c := New(nil, "")
	c.SetHTTPClient(srv.Client())
	site := model.Site{ID: "s", Domain: srv.URL, UserInfoPath: "/api/user/self", APIUserKey: "New-Api-User"}
	pat := model.Account{Name: "pat", Auth: "token", AccessToken: "PAT-SECRET", UserID: "42"}
	if out, _ := c.Query(context.Background(), site, pat); out["success"] != true {
		t.Fatalf("query failed: %#v", out)
	}
	if got.Get("Authorization") != "Bearer PAT-SECRET" || got.Get("Cookie") != "" || got.Get("New-Api-User") != "42" {
		t.Fatalf("PAT headers leaked or missing: %#v", got)
	}
	cookie := model.Account{Name: "cookie", Auth: "cookie", APIUser: "u-7", Cookies: map[string]string{"session": "SESSION-SECRET"}}
	if _, _ = c.Query(context.Background(), site, cookie); got.Get("Authorization") != "" || got.Get("Cookie") != "session=SESSION-SECRET" || got.Get("New-Api-User") != "u-7" {
		t.Fatalf("Cookie headers leaked or missing: %#v", got)
	}
}

func TestSub2APIRequestsDoNotUseHubwaySpecificHeaders(t *testing.T) {
	var got http.Header
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = r.Header.Clone()
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"success":true,"data":{}}`))
	}))
	defer srv.Close()
	c := New(nil, "")
	c.SetHTTPClient(srv.Client())
	site := model.Site{ID: "legacy", System: "sub2api", Domain: srv.URL, CheckinProvider: "hubway"}
	account := model.Account{Name: "fixture", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture-session"}
	if _, _, _, err := c.requestRaw(context.Background(), site, &account, http.MethodGet, "/api/v1/auth/me", nil); err != nil {
		t.Fatal(err)
	}
	if got.Get("Referer") != srv.URL+"/dashboard" || got.Get("X-User-UI-Request") != "" {
		t.Fatalf("Sub2API request used Hubway-specific headers: %#v", got)
	}
}

func TestCheckinRequiresBooleanSuccess(t *testing.T) {
	cases := []struct {
		body    string
		success bool
		already bool
	}{
		{`{"success":"true","message":"签到成功"}`, false, false},
		{`{"success":false,"message":"今日已签到"}`, true, true},
		{`{"success":false,"message":"已签到但状态未知"}`, false, false},
	}
	for i, tc := range cases {
		t.Run(string(rune('a'+i)), func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()
			c := New(nil, "")
			c.SetHTTPClient(srv.Client())
			site := model.Site{ID: "s", Domain: srv.URL, SignInPath: "/api/user/checkin", APIUserKey: "New-Api-User"}
			a := model.Account{Name: "a", Auth: "token", AccessToken: "PAT", UserID: "1"}
			out, err := c.Checkin(context.Background(), site, a, strings.Repeat("proof", 1))
			if err != nil || out["success"] != tc.success || (tc.already && out["already_signed"] != true) {
				t.Fatalf("unexpected checkin result: %#v err=%v", out, err)
			}
		})
	}
}
