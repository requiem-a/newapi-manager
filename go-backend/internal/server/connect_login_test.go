package server

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestConnectLoginAppendsVerifiedCookieAndReturnsOnlyReference(t *testing.T) {
	var writes atomic.Int32
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			writes.Add(1)
			http.SetCookie(w, &http.Cookie{Name: "session", Value: "fixture-new-session", Path: "/"})
		}
		fmt.Fprint(w, `{"success":true,"data":{"id":7}}`)
	}))
	defer up.Close()
	s, request := authenticatedServer(t)
	site := model.Site{ID: "demo", Domain: up.URL}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	body := map[string]any{"username": "alice", "password": "fixture-password", "name": "Alice", "expected_domain": up.URL}
	path := "/api/site/demo/connect-login"
	if response := request(http.MethodGet, path, body); response.Code != http.StatusMethodNotAllowed {
		t.Fatal("GET reached login handler")
	}
	if response := scriptRequest(t, s.Handler(), http.MethodPost, path, body, ""); response.Code != http.StatusUnauthorized {
		t.Fatal("unauthenticated request reached login handler")
	}
	body["expected_domain"] = "https://old.example"
	if response := request(http.MethodPost, path, body); !strings.Contains(response.Body.String(), `"success":false`) || writes.Load() != 0 {
		t.Fatal("changed domain submitted login")
	}
	body["expected_domain"] = up.URL
	response := request(http.MethodPost, path, body)
	var out map[string]any
	if json.Unmarshal(response.Body.Bytes(), &out) != nil || out["success"] != true || out["ref"] != "site:demo:0" || out["expected_name"] != "Alice" || out["expected_identity"] != "7" {
		t.Fatalf("connect result %s", response.Body.String())
	}
	if strings.Contains(response.Body.String(), "fixture") || response.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("login response exposes credentials or is cacheable")
	}
	accounts, err := s.Repo.Accounts(site)
	if err != nil || len(accounts) != 1 || accounts[0].Password != "" || accounts[0].Auth != "cookie" || accounts[0].Cookies["session"] != "fixture-new-session" {
		t.Fatal("verified account was not persisted as cookie-only")
	}
	response = request(http.MethodPost, path, body)
	if !strings.Contains(response.Body.String(), `"success":false`) {
		t.Fatal("duplicate account was appended")
	}
	accounts, _ = s.Repo.Accounts(site)
	if len(accounts) != 1 {
		t.Fatal("duplicate login changed existing account bucket")
	}
}

func TestConnectLoginDoesNotSaveUnverifiedOrReassignedSite(t *testing.T) {
	for _, changedSite := range []bool{false, true} {
		s, request := authenticatedServer(t)
		site := model.Site{ID: "demo"}
		up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodPost {
				http.SetCookie(w, &http.Cookie{Name: "session", Value: "fixture-new-session", Path: "/"})
				fmt.Fprint(w, `{"success":true,"data":{"id":7}}`)
				return
			}
			if changedSite {
				updated := site
				updated.Disabled = true
				if err := s.Repo.Write("newapi_sites.json", []model.Site{updated}); err != nil {
					t.Error(err)
				}
				fmt.Fprint(w, `{"success":true,"data":{"id":7}}`)
				return
			}
			fmt.Fprint(w, `{"success":true,"data":{"id":8}}`)
		}))
		site.Domain = up.URL
		if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
			t.Fatal(err)
		}
		response := request(http.MethodPost, "/api/site/demo/connect-login", map[string]any{"username": "alice", "password": "fixture", "expected_domain": up.URL})
		accounts, err := s.Repo.Accounts(site)
		if !strings.Contains(response.Body.String(), `"success":false`) || err != nil || len(accounts) != 0 {
			t.Fatalf("unverified account saved: changedSite=%v", changedSite)
		}
		up.Close()
	}
}
