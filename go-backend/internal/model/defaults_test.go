package model

import (
	"encoding/json"
	"testing"
)

func TestSiteDefaultsAndExplicitFalseSurviveRoundTrip(t *testing.T) {
	var s Site
	if err := json.Unmarshal([]byte(`{"id":"demo","label":"Demo","domain":"example.test"}`), &s); err != nil {
		t.Fatal(err)
	}
	if !s.AutoCheckin || !s.UseProxy || s.Tier != "public" || s.QuotaPerUnit != 500000 || s.Concurrency != 10 {
		t.Fatalf("missing Python defaults: %#v", s)
	}
	s.AutoCheckin, s.UseProxy = false, false
	raw, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	var round Site
	if err := json.Unmarshal(raw, &round); err != nil {
		t.Fatal(err)
	}
	if round.AutoCheckin || round.UseProxy {
		t.Fatalf("false flags lost during round trip: %s", raw)
	}
}

func TestSharedAccountDecodeLeavesDefaultToOwningBucket(t *testing.T) {
	var account Account
	if err := json.Unmarshal([]byte(`{"name":"old","access_token":"fictional-pat","user_id":"7"}`), &account); err != nil {
		t.Fatal(err)
	}
	if account.Auth != "" || account.Identity() != "7" {
		t.Fatalf("shared account decoder guessed the owning configuration bucket: %#v", account)
	}
	encoded, err := json.Marshal(account)
	if err != nil {
		t.Fatal(err)
	}
	var round Account
	if err = json.Unmarshal(encoded, &round); err != nil {
		t.Fatal(err)
	}
	if round.Auth != "" {
		t.Fatalf("shared account roundtrip invented an auth kind: %s", encoded)
	}
}

func TestAccountExplicitAuthRemainsUnchanged(t *testing.T) {
	for _, auth := range []string{"cookie", "login", "token"} {
		var account Account
		body := `{"name":"explicit","auth":"` + auth + `","api_user":"cookie-user","user_id":"pat-user","username":"login-user"}`
		if err := json.Unmarshal([]byte(body), &account); err != nil {
			t.Fatal(err)
		}
		if account.Auth != auth {
			t.Fatalf("explicit %s became %s", auth, account.Auth)
		}
	}
}
