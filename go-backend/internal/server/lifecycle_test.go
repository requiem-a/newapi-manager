package server

import (
	"encoding/json"
	"net/http"
	"testing"
)

func TestCheckinSettingsUseDomainValidationAndPersist(t *testing.T) {
	s, request := authenticatedServer(t)
	got := request("POST", "/api/checkin/settings", map[string]any{"agentrouter_auto": false, "anyrouter_auto": false, "agentrouter_gap_min": 80, "agentrouter_gap_max": 10, "gorouter_auto": false})
	if got.Code != 200 {
		t.Fatal(got.Body.String())
	}
	got = request("GET", "/api/checkin/settings", nil)
	var raw map[string]any
	_ = json.Unmarshal(got.Body.Bytes(), &raw)
	settings := raw["settings"].(map[string]any)
	if settings["agentrouter_gap_min"] != 10.0 || settings["agentrouter_gap_max"] != 80.0 {
		t.Fatalf("settings bypassed domain service: %s", got.Body.String())
	}
	sites, err := s.Repo.Sites()
	if err != nil {
		t.Fatal(err)
	}
	for _, site := range sites {
		if site.ID == "gorouter" && site.AutoCheckin {
			t.Fatal("site switch not persisted")
		}
	}
}

func TestClosedServerRejectsRequests(t *testing.T) {
	s, request := authenticatedServer(t)
	s.Close()
	got := request("POST", "/api/config", map[string]any{"accounts": []any{}})
	if got.Code != http.StatusServiceUnavailable {
		t.Fatalf("closed server accepted request: %d %s", got.Code, got.Body.String())
	}
}
