package model

import (
	"encoding/json"
	"testing"
)

func TestSub2APIDefaultsDoNotInheritNewAPIProtocol(t *testing.T) {
	var site Site
	if err := json.Unmarshal([]byte(`{"id":"sub","label":"Sub","domain":"https://sub.example","system":"sub2api"}`), &site); err != nil {
		t.Fatal(err)
	}
	if site.AutoCheckin || site.UserInfoPath == "/api/user/self" || site.QuotaPerUnit != 1 {
		t.Fatalf("Sub2API inherited New API defaults: %+v", site)
	}
	raw, _ := json.Marshal(site)
	var result map[string]any
	_ = json.Unmarshal(raw, &result)
	if result["system"] != "sub2api" {
		t.Fatal("system lost on round trip")
	}
}

func TestSub2APISessionCredentialRoundTrip(t *testing.T) {
	var account Account
	if err := json.Unmarshal([]byte(`{"name":"sub","auth":"session","user_id":"7","upstream_session_token":"fictional-session"}`), &account); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(account)
	var result map[string]any
	_ = json.Unmarshal(raw, &result)
	if result["upstream_session_token"] != "fictional-session" || account.AccessToken != "" {
		t.Fatal("session credential was lost or conflated with PAT")
	}
}
