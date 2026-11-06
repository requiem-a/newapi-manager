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
