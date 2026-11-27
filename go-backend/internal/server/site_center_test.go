package server

import (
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
