package server

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"newapi-manager/internal/model"
)

func TestSiteCenterValidationSeparatesCredentialTypes(t *testing.T) {
	sub := model.Site{System: "sub2api"}
	if validateSiteAccounts(sub, []model.Account{{Name: "a", Auth: "token", UserID: "7", AccessToken: "pat"}}) == nil {
		t.Fatal("Sub2API accepted a PAT")
	}
	if err := validateSiteAccounts(sub, []model.Account{{Name: "a", Auth: "session", UserID: "7", UpstreamSessionToken: "session"}}); err != nil {
		t.Fatal(err)
	}
	if validateSiteAccounts(model.Site{}, []model.Account{{Name: "a", Auth: "session", UserID: "7", UpstreamSessionToken: "session"}}) == nil {
		t.Fatal("New API accepted Sub2API session")
	}
}

func TestRemovedHubwayProviderRequiresExplicitManualOrDisabledMigration(t *testing.T) {
	s, _ := authenticatedServer(t)
	site := model.Site{ID: "old", Label: "Old", Domain: "https://example.test", System: "sub2api", Tier: "public", Concurrency: 2, QuotaPerUnit: 1, CheckinProvider: "hubway", CheckinURL: "https://example.test/daily-benefits", AutoCheckin: true}
	err := s.validateSites([]model.Site{site})
	if err == nil || !strings.Contains(err.Error(), "手动签到") || !strings.Contains(err.Error(), "关闭签到") {
		t.Fatalf("legacy Hubway configuration should give an explicit migration path, got %v", err)
	}
}

func TestManualCheckinLinkValidation(t *testing.T) {
	s, _ := authenticatedServer(t)
	site := model.Site{ID: "sub", Label: "Sub", Domain: "https://example.test", System: "sub2api", Tier: "public", Concurrency: 2, QuotaPerUnit: 1, CheckinProvider: "manual", AutoCheckin: true}
	for _, url := range []string{"javascript:alert(1)", "https://name:password@example.test", ""} {
		site.CheckinURL = url
		if s.validateSites([]model.Site{site}) == nil {
			t.Fatalf("accepted %q", url)
		}
	}
	site.CheckinURL = "https://example.test/custom/checkin"
	sites := []model.Site{site}
	if err := s.validateSites(sites); err != nil {
		t.Fatal(err)
	}
	if sites[0].AutoCheckin {
		t.Fatal("manual site opted into server tasks")
	}
}

func TestBrowserCheckinUsesSameOriginAndRequiresButton(t *testing.T) {
	s, _ := authenticatedServer(t)
	site := model.Site{ID: "demo", Label: "Demo", Domain: "https://example.test", Tier: "public", Concurrency: 1, QuotaPerUnit: 1, CheckinProvider: "browser_click", AutoCheckin: true}
	for _, url := range []string{"https://other.test/checkin", "http://example.test/checkin", "https://example.test:8443/checkin"} {
		site.CheckinURL, site.CheckinSelector = url, "签到"
		if err := s.validateSites([]model.Site{site}); err == nil {
			t.Fatalf("accepted cross-origin check-in: %q", url)
		}
	}
	site.CheckinURL, site.CheckinSelector = "https://example.test:443/checkin", "css:"
	if err := s.validateSites([]model.Site{site}); err == nil {
		t.Fatal("accepted empty selector")
	}
	site.CheckinSelector = "css:#daily"
	sites := []model.Site{site}
	if err := s.validateSites(sites); err != nil || !sites[0].AutoCheckin {
		t.Fatalf("same-origin browser check-in was rejected: %v", err)
	}
}

func TestCheckinCanBeConfirmedByUser(t *testing.T) {
	for _, provider := range []string{"browser_click", "example"} {
		t.Run(provider, func(t *testing.T) { checkUserConfirmation(t, provider) })
	}
}

func checkUserConfirmation(t *testing.T, provider string) {
	t.Helper()
	s, request := authenticatedServer(t)
	site := model.Site{ID: "demo", Label: "Demo", Domain: "https://example.test", CheckinProvider: provider}
	account := model.Account{Name: "main", Auth: "cookie", APIUser: "7", Cookies: map[string]string{"session": "fixture"}}
	if err := s.Repo.Write("newapi_sites.json", []model.Site{site}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write(s.Repo.AccountsFile(site), []model.Account{account}); err != nil {
		t.Fatal(err)
	}
	input := map[string][]model.Confirmation{"confirmed": {{
		Name: account.Name, Auth: account.Auth, UserID: account.APIUser,
		Status: "signed", CheckedAt: float64(time.Now().Unix()), Source: "user",
	}}}
	out := request("POST", "/api/site/demo/checkin/confirm", input)
	var body struct {
		Accepted int
		Status   struct {
			Accounts []struct {
				Status string
				Source string `json:"confirmation_source"`
			}
		}
	}
	if err := json.Unmarshal(out.Body.Bytes(), &body); err != nil || body.Accepted != 1 || len(body.Status.Accounts) != 1 {
		t.Fatalf("confirmation not saved: %s", out.Body.String())
	}
	if row := body.Status.Accounts[0]; row.Source != "user" || row.Status != "signed" {
		t.Fatalf("confirmation result = %+v", row)
	}
}
