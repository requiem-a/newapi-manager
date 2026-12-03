package upstream

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestNewAPICookieLoginVerifiesPrincipalWithoutKeepingPassword(t *testing.T) {
	var writes, reads atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/user/login":
			writes.Add(1)
			if r.Method != http.MethodPost || r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
				t.Error("login used wrong request or existing credentials")
			}
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "fixture-session", Path: "/"})
			fmt.Fprint(w, `{"success":true,"data":{"id":7}}`)
		case "/custom-self":
			reads.Add(1)
			cookie, err := r.Cookie("session")
			if err != nil || cookie.Value != "fixture-session" || r.Header.Get("New-Api-User") != "7" {
				t.Error("identity check did not use new session and user ID")
			}
			fmt.Fprint(w, `{"success":true,"data":{"id":7}}`)
		default:
			t.Errorf("unexpected request %s", r.URL.Path)
		}
	}))
	defer srv.Close()
	client := New(nil, "")
	defer client.Close()
	account, err := client.LoginNewAPICookie(context.Background(), model.Site{Domain: srv.URL, UserInfoPath: "/custom-self"}, "alice", "fixture-password", "Alice")
	if err != nil || account.Auth != "cookie" || account.APIUser != "7" || account.Password != "" || account.AccessToken != "" || account.Cookies["session"] != "fixture-session" || writes.Load() != 1 || reads.Load() != 1 {
		t.Fatalf("login failed or retained unexpected credential fields, err=%v writes=%d reads=%d", err, writes.Load(), reads.Load())
	}
}

func TestNewAPICookieLoginRejectsUnverifiedSessionAndChallengesWithoutReplay(t *testing.T) {
	for _, scenario := range []string{"mismatch", "unverified", "challenge", "redirect", "jwt"} {
		t.Run(scenario, func(t *testing.T) {
			var writes, reads, redirected atomic.Int32
			other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { redirected.Add(1) }))
			defer other.Close()
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodPost {
					writes.Add(1)
					if scenario == "redirect" {
						http.Redirect(w, r, other.URL, http.StatusTemporaryRedirect)
						return
					}
					if scenario == "challenge" {
						fmt.Fprint(w, `{"success":true,"data":{"requires_2fa":true}}`)
						return
					}
					if scenario == "jwt" {
						fmt.Fprint(w, `{"success":true,"data":{"access_token":"fixture-jwt","user":{"id":7}}}`)
						return
					}
					http.SetCookie(w, &http.Cookie{Name: "session", Value: "fixture-session", Path: "/"})
					fmt.Fprint(w, `{"success":true,"data":{"id":7}}`)
					return
				}
				reads.Add(1)
				if scenario == "mismatch" {
					fmt.Fprint(w, `{"success":true,"data":{"id":8}}`)
				} else {
					fmt.Fprint(w, `{"success":false,"data":{"id":7}}`)
				}
			}))
			defer srv.Close()
			client := New(nil, "")
			defer client.Close()
			account, err := client.LoginNewAPICookie(context.Background(), model.Site{ID: "anyrouter", Domain: srv.URL}, "alice", "fixture-password", "Alice")
			if err == nil || account.Cookies != nil || writes.Load() != 1 || redirected.Load() != 0 {
				t.Fatalf("unverified login accepted or replayed: err=%v writes=%d redirect=%d", err, writes.Load(), redirected.Load())
			}
			if scenario != "mismatch" && scenario != "unverified" && reads.Load() != 0 {
				t.Fatal("continued after incomplete login")
			}
		})
	}
}
