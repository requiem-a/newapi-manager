package server

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"newapi-manager/internal/model"
	"newapi-manager/internal/scripts"
)

func TestSiteScriptSelectionAndRequestBindings(t *testing.T) {
	s, request := authenticatedServer(t)
	s.Upstream.SetHTTPClient(&http.Client{Transport: offlineTransport{}})
	site := model.Site{ID: "demo", Domain: "https://demo.invalid", AccountsFile: "demo_accounts.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	accounts := []model.Account{
		{Name: "selected\"</script>", UserID: "1", AccessToken: "fake-selected-pat"},
		{Name: "other", UserID: "2", AccessToken: "fake-other-pat"},
		{Name: "cookie", Auth: "cookie", APIUser: "3", Cookies: map[string]string{"session": "fake-session"}},
		{Name: "disabled", UserID: "4", AccessToken: "fake-disabled-pat", Disabled: true},
	}
	if err := s.Repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	path := "/api/site/demo/checkin/script"
	read := func(method, suffix, want string, body any) string {
		t.Helper()
		res := request(method, path+suffix, body)
		var out struct {
			Script   string           `json:"script"`
			Manifest scripts.Manifest `json:"manifest"`
		}
		if res.Code != http.StatusOK || json.Unmarshal(res.Body.Bytes(), &out) != nil || out.Manifest.Version != want {
			t.Fatalf("script response = %d %s", res.Code, res.Body.String())
		}
		if res.Header().Get("Cache-Control") != "no-store" {
			t.Fatal("script must not be cached")
		}
		return out.Script
	}
	read("GET", "", scripts.DefaultVersion, nil)
	for _, version := range []string{"v1", "v2"} {
		if _, err := s.Scripts.Register(scripts.RegisterRequest{SiteID: site.ID, Version: version, Script: "console.log('" + version + "', checkinContext.accounts);"}); err != nil {
			t.Fatal(err)
		}
		if _, err := s.Scripts.Enable(site.ID, version); err != nil {
			t.Fatal(err)
		}
	}
	read("GET", "", "v2", nil)
	if _, err := s.Scripts.Rollback(site.ID, ""); err != nil {
		t.Fatal(err)
	}
	read("GET", "", "v1", nil)
	site.CheckinScriptVersion = "v2"
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	read("GET", "", "v2", nil)
	read("GET", "?version=v1", "v1", nil)
	body := map[string]any{"accounts": []map[string]string{{"name": accounts[0].Name, "user_id": "1"}}, "site_key": "fixture-sitekey"}
	bound := read("POST", "", "v2", body)
	for _, want := range []string{"fake-selected-pat", "fixture-sitekey", "checkinContext", "console.log('v2'"} {
		if !strings.Contains(bound, want) {
			t.Fatalf("binding missing %q", want)
		}
	}
	for _, secret := range []string{"fake-other-pat", "fake-session", "fake-disabled-pat", "</script>"} {
		if strings.Contains(bound, secret) {
			t.Fatalf("unexpected binding %q", secret)
		}
	}
	_, asset, err := s.Scripts.Read(site.ID, "v2")
	if err != nil || strings.Contains(asset, "fake-selected-pat") {
		t.Fatal("binding changed stored asset", err)
	}
	for _, selected := range [][]map[string]string{nil, {{"name": "missing"}}, {{"name": "cookie", "user_id": "3"}}, {{"name": "disabled", "user_id": "4"}}, {{"name": accounts[0].Name, "user_id": "changed"}}, {{"name": accounts[0].Name, "user_id": "1"}, {"name": accounts[0].Name, "user_id": "1"}}} {
		if res := request("POST", path, map[string]any{"accounts": selected}); res.Code != http.StatusBadRequest {
			t.Fatalf("accepted invalid selection: %s", res.Body.String())
		}
	}
	if res := request("GET", path+"?version=missing", nil); res.Code != http.StatusNotFound {
		t.Fatal("missing pinned script fell back")
	}
	if err := os.WriteFile(filepath.Join(s.DataRoot, "checkin-scripts", site.ID, "versions", "v2", "script"), []byte("tampered"), 0600); err != nil {
		t.Fatal(err)
	}
	if res := request("POST", path, body); res.Code != http.StatusConflict {
		t.Fatalf("corrupt script fell back: %d", res.Code)
	}
	unauthorized := scriptRequest(t, s.Handler(), "POST", path, body, "")
	if unauthorized.Code != http.StatusUnauthorized {
		t.Fatal("script binding did not require authentication")
	}
}
