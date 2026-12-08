package server

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestCaptchaBindingAndPersistence(t *testing.T) {
	var posts atomic.Int32
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/status":
			write(w, map[string]any{"success": true, "data": map[string]any{"turnstile_check": false, "checkin_captcha_enabled": true}})
		case "/api/captcha":
			write(w, map[string]any{"success": true, "data": map[string]any{"captcha_id": "upstream-proof", "image": "data:image/png;base64,aGVsbG8=", "expires_in": 60}})
		case "/api/user/checkin":
			if r.Method == "GET" {
				write(w, map[string]any{"success": true, "data": map[string]any{"stats": map[string]any{"checked_in_today": false}}})
				return
			}
			posts.Add(1)
			if r.Header.Get("New-Api-User") != "1" || r.Header.Get("Authorization") != "Bearer fake-pat" {
				t.Error("wrong account submitted")
			}
			var proof map[string]string
			json.NewDecoder(r.Body).Decode(&proof)
			if proof["captcha_id"] != "upstream-proof" || proof["captcha_code"] != "1234" {
				t.Error("wrong verification body")
			}
			write(w, map[string]any{"success": true, "message": "签到成功"})
		default:
			t.Errorf("unexpected path: %s", r.URL.Path)
		}
	}))
	defer fake.Close()
	s, request := authenticatedServer(t)
	site := model.Site{ID: "demo", Domain: fake.URL, AccountsFile: "accounts/demo.json"}
	accounts := []model.Account{{Name: "one", Auth: "token", UserID: "1", AccessToken: "fake-pat"}, {Name: "two", Auth: "token", UserID: "2", AccessToken: "other-pat"}}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	path := "/api/site/demo/checkin/captcha"
	begin := func() string {
		t.Helper()
		res := request("POST", path, map[string]any{"name": "one", "user_id": "1"})
		var body map[string]any
		if json.Unmarshal(res.Body.Bytes(), &body) != nil || body["success"] != true {
			t.Fatalf("begin: %s", res.Body.String())
		}
		if res.Header().Get("Cache-Control") != "no-store" || strings.Contains(res.Body.String(), "upstream-proof") {
			t.Fatal("challenge binding exposed or cached")
		}
		return body["challenge_id"].(string)
	}
	submit := func(name, uid, id string) map[string]any {
		t.Helper()
		res := request("POST", path, map[string]any{"name": name, "user_id": uid, "challenge_id": id, "captcha_code": "1234"})
		var body map[string]any
		if json.Unmarshal(res.Body.Bytes(), &body) != nil {
			t.Fatal(res.Body.String())
		}
		return body
	}
	if res := request("GET", path, nil); res.Code != 405 {
		t.Fatal("GET accepted")
	}
	if res := requestWithToken(t, s.Handler(), "POST", path, map[string]any{"name": "one", "user_id": "1"}, ""); res.Code != 401 {
		t.Fatal("auth missing")
	}
	id := begin()
	if submit("two", "2", id)["success"] == true || posts.Load() != 0 {
		t.Fatal("cross-account challenge accepted")
	}
	newID := begin()
	if submit("one", "1", id)["success"] == true || posts.Load() != 0 {
		t.Fatal("superseded challenge accepted")
	}
	accounts[0].AccessToken = "changed-pat"
	s.Repo.Write(site.AccountsFile, accounts)
	if submit("one", "1", newID)["success"] == true || posts.Load() != 0 {
		t.Fatal("changed credentials accepted")
	}
	accounts[0].AccessToken = "fake-pat"
	s.Repo.Write(site.AccountsFile, accounts)
	id = begin()
	out := submit("one", "1", id)
	if out["success"] != true || out["result"].(map[string]any)["success"] != true || posts.Load() != 1 {
		t.Fatalf("result: %#v", out)
	}
	if submit("one", "1", id)["success"] == true || posts.Load() != 1 {
		t.Fatal("challenge replayed")
	}
	var disk map[string]any
	if err := s.Repo.Read(s.Repo.StateFile(site), &disk); err != nil {
		t.Fatal(err)
	}
	rows := disk["accounts"].(map[string]any)
	if rows["one"].(map[string]any)["status"] != "signed" || rows["two"].(map[string]any)["status"] != "pending" {
		t.Fatalf("wrong persistence: %#v", rows)
	}
}
