package server

import (
	"strings"
	"testing"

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
	site := model.Site{ID: "old", Label: "Old", Domain: "https://example.test", System: "sub2api", Tier: "public", Concurrency: 2, QuotaPerUnit: 1, CheckinProvider: "hubway", CheckinURL: "https://example.test/daily-benefits", AutoCheckin: true}
	err := validateSites([]model.Site{site})
	if err == nil || !strings.Contains(err.Error(), "手动签到") || !strings.Contains(err.Error(), "关闭签到") {
		t.Fatalf("legacy Hubway configuration should give an explicit migration path, got %v", err)
	}
}

func TestManualCheckinLinkValidation(t *testing.T) {
	site := model.Site{ID: "sub", Label: "Sub", Domain: "https://example.test", System: "sub2api", Tier: "public", Concurrency: 2, QuotaPerUnit: 1, CheckinProvider: "manual", AutoCheckin: true}
	for _, url := range []string{"javascript:alert(1)", "https://name:password@example.test", ""} {
		site.CheckinURL = url
		if validateSites([]model.Site{site}) == nil {
			t.Fatalf("accepted %q", url)
		}
	}
	site.CheckinURL = "https://example.test/custom/checkin"
	sites := []model.Site{site}
	if err := validateSites(sites); err != nil {
		t.Fatal(err)
	}
	if sites[0].AutoCheckin {
		t.Fatal("manual site opted into server tasks")
	}
}
