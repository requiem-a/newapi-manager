package server

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"newapi-manager/internal/model"
)

func allAPIHubFixture() json.RawMessage {
	return json.RawMessage(`{
		"version":"4.0",
		"timestamp":1795741200000,
		"accounts":{"schemaVersion":1,"accounts":[
			{"id":"entry-pat","site_name":"Fixture New API","site_url":"https://new.example","site_type":"new-api","authType":"access_token","account_info":{"id":"17","username":"shared-user","access_token":"fixture-replacement-pat"}},
			{"id":"entry-new","site_name":"Fixture New API","site_url":"https://new.example","site_type":"new-api","authType":"access_token","account_info":{"id":"18","username":"new-user","access_token":"fixture-new-pat"}},
			{"id":"entry-sub","site_name":"Fixture Sub","site_url":"https://sub.example","site_type":"sub2api","authType":"access_token","account_info":{"id":"31","username":"sub-user","access_token":"fixture-access-jwt"},"sub2apiAuth":{"refreshToken":"fixture-refresh-jwt","tokenExpiresAt":1795744800000}},
			{"id":"entry-name-conflict","site_name":"Fixture New API","site_url":"https://new.example","site_type":"new-api","authType":"access_token","account_info":{"id":"100","username":"unrelated-user","access_token":"fixture-conflict-pat"}},
			{"id":"entry-name-conflict-duplicate","site_name":"Fixture New API","site_url":"https://new.example","site_type":"new-api","authType":"access_token","account_info":{"id":"100","username":"unrelated-user","access_token":"fixture-duplicate-conflict-pat"}},
			{"id":"entry-unknown","site_name":"Unknown","site_url":"https://unknown.example","site_type":"one-api","authType":"access_token","account_info":{"id":"41","username":"unknown-user","access_token":"fixture-unknown-secret"}}
		]}
	}`)
}

func allAPIHubCrossSiteIdentityFixture() json.RawMessage {
	return json.RawMessage(`{
		"version":"4.0",
		"timestamp":1795741200000,
		"accounts":{"schemaVersion":1,"accounts":[
			{"id":"first-site-user","site_name":"First Site","site_url":"https://first.example","site_type":"new-api","authType":"access_token","account_info":{"id":"17","username":"same-user","access_token":"fixture-first-pat"}},
			{"id":"second-site-user","site_name":"Second Site","site_url":"https://second.example","site_type":"new-api","authType":"access_token","account_info":{"id":"17","username":"same-user","access_token":"fixture-second-pat"}}
		]}
	}`)
}

func TestAllAPIHubImportKeepsSameIdentityOnDifferentSites(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	s := New(t.TempDir(), "")
	defer s.Close()
	managerToken := authSessionTestToken(t, s)
	request := func(path string) *httptest.ResponseRecorder {
		t.Helper()
		body, _ := json.Marshal(map[string]any{"backup": allAPIHubCrossSiteIdentityFixture()})
		req := httptest.NewRequest(http.MethodPost, path, bytes.NewReader(body))
		req.Header.Set("Authorization", "Bearer "+managerToken)
		rec := httptest.NewRecorder()
		s.Handler().ServeHTTP(rec, req)
		return rec
	}

	preview := request("/api/import/all-api-hub/preview")
	if preview.Code != http.StatusOK {
		t.Fatalf("preview status=%d body=%s", preview.Code, preview.Body.String())
	}
	var summary struct {
		Summary struct {
			Importable int `json:"importable"`
		} `json:"summary"`
		Duplicates int `json:"duplicates"`
		Sites      struct {
			New int `json:"new"`
		} `json:"sites"`
	}
	if err := json.Unmarshal(preview.Body.Bytes(), &summary); err != nil {
		t.Fatal(err)
	}
	if summary.Summary.Importable != 2 || summary.Duplicates != 0 || summary.Sites.New != 2 {
		t.Fatalf("cross-site preview collapsed independent accounts: %#v", summary)
	}

	apply := request("/api/import/all-api-hub/apply")
	if apply.Code != http.StatusOK {
		t.Fatalf("apply status=%d body=%s", apply.Code, apply.Body.String())
	}
	var applied struct {
		Result map[string]any `json:"result"`
	}
	if err := json.Unmarshal(apply.Body.Bytes(), &applied); err != nil {
		t.Fatal(err)
	}
	if applied.Result["added_accounts"] != float64(2) || applied.Result["skipped_duplicates"] != float64(0) {
		t.Fatalf("cross-site apply collapsed independent accounts: %#v", applied.Result)
	}
	sites, err := s.Repo.Sites()
	if err != nil || len(sites) != 2 {
		t.Fatalf("imported sites=%#v err=%v", sites, err)
	}
	for _, site := range sites {
		accounts, err := s.Repo.Accounts(site)
		if err != nil || len(accounts) != 1 || accounts[0].UserID != "17" {
			t.Fatalf("site %q lost its same-ID account: %#v err=%v", site.Domain, accounts, err)
		}
	}
}

func TestAllAPIHubPreviewExplainsMergeWithoutWritingCredentials(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "existing", System: "newapi", Label: "User Label", Domain: "https://new.example", Tier: "paid", Concurrency: 3, QuotaPerUnit: 500000, CheckinProvider: "manual", CheckinURL: "https://new.example/checkin", AccountsFile: "accounts/existing.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{
		{Name: "shared-user", Auth: "token", UserID: "17", AccessToken: "existing-pat"},
		{Name: "unrelated-user", Auth: "token", UserID: "99", AccessToken: "unrelated-pat"},
	}); err != nil {
		t.Fatal(err)
	}
	versionBefore := s.Repo.Version()
	managerToken := authSessionTestToken(t, s)

	body, _ := json.Marshal(map[string]any{"backup": allAPIHubFixture()})
	req := httptest.NewRequest(http.MethodPost, "/api/import/all-api-hub/preview", bytes.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+managerToken)
	rec := httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("preview status = %d, body = %s", rec.Code, rec.Body.String())
	}
	if s.Repo.Version() != versionBefore {
		t.Fatal("preview wrote imported data")
	}
	for _, secret := range []string{"fixture-replacement-pat", "fixture-new-pat", "fixture-access-jwt", "fixture-refresh-jwt", "fixture-conflict-pat", "fixture-duplicate-conflict-pat", "fixture-unknown-secret", "existing-pat"} {
		if strings.Contains(rec.Body.String(), secret) {
			t.Fatalf("preview response exposed credential %q", secret)
		}
	}
	var result struct {
		Success bool `json:"success"`
		Summary struct {
			Version    string `json:"version"`
			Importable int    `json:"importable"`
			Skipped    int    `json:"skipped"`
		} `json:"summary"`
		Duplicates    int `json:"duplicates"`
		NameConflicts int `json:"name_conflicts"`
		Sites         struct {
			Reused int `json:"reused"`
			New    int `json:"new"`
		} `json:"sites"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	if !result.Success || result.Summary.Version != "4.0" || result.Summary.Importable != 5 || result.Summary.Skipped != 1 || result.Duplicates != 2 || result.NameConflicts != 1 || result.Sites.Reused != 1 || result.Sites.New != 1 {
		t.Fatalf("preview summary = %#v", result)
	}
}

func TestAllAPIHubApplyAddsOnlyAndRequiresExplicitReplacement(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "local-manager-password")

	s := New(t.TempDir(), "")
	defer s.Close()
	site := model.Site{ID: "existing", System: "newapi", Label: "User Label", Domain: "https://new.example", Tier: "paid", Concurrency: 3, QuotaPerUnit: 500000, CheckinProvider: "manual", CheckinURL: "https://new.example/checkin", AccountsFile: "accounts/existing.json"}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(site.AccountsFile, []model.Account{
		{Name: "shared-user", Auth: "token", UserID: "17", AccessToken: "existing-pat"},
		{Name: "unrelated-user", Auth: "token", UserID: "99", AccessToken: "unrelated-pat"},
	}); err != nil {
		t.Fatal(err)
	}
	managerToken := authSessionTestToken(t, s)

	apply := func(policy string) map[string]any {
		t.Helper()
		body, _ := json.Marshal(map[string]any{"backup": allAPIHubFixture(), "duplicate_policy": policy})
		req := httptest.NewRequest(http.MethodPost, "/api/import/all-api-hub/apply", bytes.NewReader(body))
		req.Header.Set("Authorization", "Bearer "+managerToken)
		rec := httptest.NewRecorder()
		s.Handler().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("apply status = %d, body = %s", rec.Code, rec.Body.String())
		}
		var response map[string]any
		if err := json.Unmarshal(rec.Body.Bytes(), &response); err != nil {
			t.Fatal(err)
		}
		return response
	}

	first := apply("add_only")
	firstResult := first["result"].(map[string]any)
	if firstResult["added_accounts"] != float64(2) || firstResult["skipped_duplicates"] != float64(2) || firstResult["skipped_name_conflicts"] != float64(1) || firstResult["added_sites"] != float64(1) {
		t.Fatalf("add-only result = %#v", first)
	}
	sites, err := s.Repo.Sites()
	if err != nil || len(sites) != 2 {
		t.Fatalf("sites after import = %#v err=%v", sites, err)
	}
	if sites[0].Label != "User Label" || sites[0].Tier != "paid" || sites[0].CheckinProvider != "manual" || sites[0].CheckinURL != "https://new.example/checkin" {
		t.Fatalf("existing site settings were replaced: %#v", sites[0])
	}
	newapiAccounts, err := s.Repo.Accounts(site)
	if err != nil || len(newapiAccounts) != 3 {
		t.Fatalf("New API accounts after import = %#v err=%v", newapiAccounts, err)
	}
	if newapiAccounts[0].AccessToken != "existing-pat" || newapiAccounts[1].Name != "unrelated-user" {
		t.Fatalf("add-only replaced an existing account: %#v", newapiAccounts)
	}

	var subSite model.Site
	for _, candidate := range sites {
		if candidate.SystemID() == "sub2api" {
			subSite = candidate
		}
	}
	if subSite.ID == "" {
		t.Fatal("Sub2API site was not imported")
	}
	subAccounts, err := s.Repo.Accounts(subSite)
	if err != nil || len(subAccounts) != 1 || subAccounts[0].UpstreamRefreshToken != "fixture-refresh-jwt" || subAccounts[0].UpstreamSessionToken != "fixture-access-jwt" {
		t.Fatalf("Sub2API refresh session import = %#v err=%v", subAccounts, err)
	}

	replaced := apply("replace_matching")
	replacedResult := replaced["result"].(map[string]any)
	if replacedResult["replaced_accounts"] != float64(3) || replacedResult["skipped_duplicates"] != float64(1) || replacedResult["skipped_name_conflicts"] != float64(1) {
		t.Fatalf("explicit replacement result = %#v", replaced)
	}
	newapiAccounts, err = s.Repo.Accounts(site)
	if err != nil || len(newapiAccounts) != 3 || newapiAccounts[0].AccessToken != "fixture-replacement-pat" || newapiAccounts[1].AccessToken != "unrelated-pat" {
		t.Fatalf("explicit replacement changed wrong credentials: %#v err=%v", newapiAccounts, err)
	}
}

func authSessionTestToken(t *testing.T, s *Server) string {
	t.Helper()
	body, _ := json.Marshal(map[string]string{"username": "admin", "password": "local-manager-password"})
	rec := httptest.NewRecorder()
	s.Handler().ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/api/login", bytes.NewReader(body)))
	var result struct {
		Token string `json:"token"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &result); err != nil || result.Token == "" {
		t.Fatalf("local manager login response = %s", rec.Body.String())
	}
	return result.Token
}
