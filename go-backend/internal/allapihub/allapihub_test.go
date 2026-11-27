package allapihub

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestParseV4MapsOnlyExplicitlySupportedSiteCredentials(t *testing.T) {
	input := `{
		"version":"4.0",
		"timestamp":1795741200000,
		"accounts":{"schemaVersion":1,"accounts":[
			{"id":"entry-newapi","site_name":"Example New API","site_url":"https://new.example","site_type":"new-api","authType":"access_token","account_info":{"id":"17","username":"pat-user","access_token":"fixture-pat"}},
			{"id":"entry-cookie","site_name":"Cookie API","site_url":"https://cookie.example","site_type":"new-api","authType":"cookie","account_info":{"id":"22","username":"cookie-user"},"cookieAuth":{"sessionCookie":"session=fixture-session; cf_clearance=fixture-clearance"}},
			{"id":"entry-sub","site_name":"Sub Panel","site_url":"https://sub.example","site_type":"sub2api","authType":"access_token","account_info":{"id":"31","username":"sub-user","access_token":"fixture-access-jwt"},"sub2apiAuth":{"refreshToken":"fixture-refresh-jwt","tokenExpiresAt":1795744800000}},
			{"id":"entry-unknown-site","site_name":"Other","site_url":"https://other.example","site_type":"one-api","authType":"access_token","account_info":{"id":"41","username":"other-user","access_token":"fixture-other-token"}},
			{"id":"entry-no-auth","site_name":"No Auth","site_url":"https://none.example","site_type":"new-api","authType":"none","account_info":{"id":"51","username":"none-user"}}
		]}
	}`

	plan, err := Parse([]byte(input))
	if err != nil {
		t.Fatalf("Parse() error = %v", err)
	}

	imports := plan.ImportableAccounts()
	if len(imports) != 3 {
		t.Fatalf("importable account count = %d, want 3", len(imports))
	}

	pat := imports[0]
	if got := pat.Site().SystemID(); got != "newapi" {
		t.Fatalf("PAT site system = %q", got)
	}
	if got := pat.Account().Auth; got != "token" {
		t.Fatalf("PAT auth = %q", got)
	}
	if account := pat.Account(); account.AccessToken != "fixture-pat" || account.UserID != "17" {
		t.Fatalf("PAT mapping = %#v", account)
	}

	cookie := imports[1].Account()
	if cookie.Auth != "cookie" || cookie.APIUser != "22" || cookie.Cookies["session"] != "fixture-session" || cookie.Cookies["cf_clearance"] != "fixture-clearance" {
		t.Fatalf("cookie mapping = %#v", cookie)
	}

	sub := imports[2].Account()
	refresh, expiresAt := imports[2].RefreshCredentials()
	if sub.Auth != "session" || sub.UserID != "31" || sub.UpstreamSessionToken != "fixture-access-jwt" {
		t.Fatalf("Sub2API session mapping = %#v", sub)
	}
	if refresh != "fixture-refresh-jwt" || expiresAt != 1795744800 {
		t.Fatalf("Sub2API refresh mapping = (%q, %d)", refresh, expiresAt)
	}

	summary := plan.Summary()
	if summary.Version != "4.0" || summary.Importable != 3 || summary.Skipped != 2 {
		t.Fatalf("summary = %#v", summary)
	}
	for _, record := range summary.Records {
		if record.Outcome == OutcomeSkipped && record.Reason == "" {
			t.Fatalf("skipped record has no reason: %#v", record)
		}
	}

	rawSummary, err := json.Marshal(summary)
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{"fixture-pat", "fixture-session", "fixture-clearance", "fixture-access-jwt", "fixture-refresh-jwt"} {
		if strings.Contains(string(rawSummary), secret) {
			t.Fatalf("summary exposes credential %q", secret)
		}
	}
	rawAccount, err := json.Marshal(imports[0])
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(rawAccount), "fixture-pat") {
		t.Fatalf("import wrapper exposes credential: %s", rawAccount)
	}
}

func TestSub2APIExpiryCanBeReadFromJWTMetadata(t *testing.T) {
	if got := jwtExpiry("header.eyJleHAiOjE3OTU3NDQ4MDB9.signature"); got != 1795744800 {
		t.Fatalf("jwtExpiry() = %d", got)
	}
	if got := jwtExpiry("not-a-jwt"); got != 0 {
		t.Fatalf("opaque token expiry = %d, want unknown", got)
	}
}

func TestParseSupportedBackupVersionsAndLegacyAccountsShape(t *testing.T) {
	for _, version := range []string{"1.0", "2.0", "3.0", "4.0"} {
		t.Run(version, func(t *testing.T) {
			accounts := `{"accounts":[]}`
			if version == "4.0" {
				accounts = `{"schemaVersion":1,"accounts":[]}`
			}
			input := `{"version":"` + version + `","timestamp":1795741200000,"accounts":` + accounts + `}`
			if _, err := Parse([]byte(input)); err != nil {
				t.Fatalf("Parse(%s) error = %v", version, err)
			}
		})
	}

	legacy, err := Parse([]byte(`{"timestamp":1795741200000,"data":{"accounts":[{"id":"legacy-entry","site_type":"new-api","site_name":"Legacy","site_url":"https://legacy.example","authType":"access_token","account_info":{"id":"9","username":"legacy-user","access_token":"legacy-pat"}}]}}`))
	if err != nil {
		t.Fatalf("legacy Parse() error = %v", err)
	}
	if legacy.Summary().Version != "1.0" || len(legacy.ImportableAccounts()) != 1 {
		t.Fatalf("legacy parse summary = %#v", legacy.Summary())
	}
}

func TestParseRejectsUnknownOrMalformedBackupEnvelope(t *testing.T) {
	for _, input := range []string{
		`[]`,
		`{"version":"5.0","timestamp":1795741200000,"accounts":{"accounts":[]}}`,
		`{"version":"4.0","timestamp":1795741200000,"type":"preferences","accounts":{"schemaVersion":1,"accounts":[]}}`,
		`{"version":"4.0","timestamp":0,"accounts":{"schemaVersion":1,"accounts":[]}}`,
		`{"version":"4.0","timestamp":1795741200000,"accounts":{"schemaVersion":2,"accounts":[]}}`,
		`{"version":"4.0","timestamp":1795741200000,"accounts":"not-an-account-list"}`,
	} {
		if _, err := Parse([]byte(input)); err == nil {
			t.Fatalf("Parse(%s) succeeded, want invalid envelope", input)
		}
	}
}

func TestParseExplainsInvalidAndIncompatibleRecordsWithoutEchoingSecrets(t *testing.T) {
	input := `{"version":"4.0","timestamp":1795741200000,"accounts":{"schemaVersion":1,"accounts":[
		{"id":"bad-pat","site_name":"Bad PAT","site_url":"https://bad.example","site_type":"new-api","authType":"access_token","account_info":{"id":"","username":"bad-user","access_token":"SECRET-PAT"}},
		{"id":"bad-cookie","site_name":"Bad Cookie","site_url":"https://cookie.example","site_type":"new-api","authType":"cookie","account_info":{"id":"22","username":"cookie-user"},"cookieAuth":{"sessionCookie":"cookie-without-name"}},
		{"id":"sub-without-refresh","site_name":"Sub","site_url":"https://sub.example","site_type":"sub2api","authType":"access_token","account_info":{"id":"31","username":"sub-user","access_token":"SECRET-JWT"}},
		{"id":"bad-url","site_name":"Query URL","site_url":"https://url.example/?token=SECRET-URL-TOKEN","site_type":"new-api","authType":"access_token","account_info":{"id":"4","username":"url-user","access_token":"SECRET-URL-PAT"}},
		{"id":"malformed-record","site_type":8}
	]}}`

	plan, err := Parse([]byte(input))
	if err != nil {
		t.Fatalf("Parse() error = %v", err)
	}
	summary := plan.Summary()
	if len(plan.ImportableAccounts()) != 0 || summary.Invalid != 4 || summary.Skipped != 1 {
		t.Fatalf("invalid summary = %#v", summary)
	}
	for _, record := range summary.Records {
		if record.Reason == "" {
			t.Fatalf("invalid record missing reason: %#v", record)
		}
	}
	encoded, err := json.Marshal(summary)
	if err != nil {
		t.Fatal(err)
	}
	for _, secret := range []string{"SECRET-PAT", "SECRET-JWT", "SECRET-URL-TOKEN", "SECRET-URL-PAT", "cookie-without-name"} {
		if strings.Contains(string(encoded), secret) {
			t.Fatalf("summary leaked raw input %q", secret)
		}
	}
}
