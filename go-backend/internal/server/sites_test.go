package server

import (
	"encoding/json"
	"testing"
)

func TestSiteSaveRejectsMissingListAndDuplicateIDs(t *testing.T) {
	s, request := authenticatedServer(t)
	before, _ := s.Repo.Sites()
	for _, body := range []any{map[string]any{"other": 1}, map[string]any{"sites": []any{map[string]any{"id": "dup", "label": "a", "domain": "example.test"}, map[string]any{"id": "dup", "label": "b", "domain": "example.test"}}}} {
		out := request("POST", "/api/sites", body)
		var v map[string]any
		_ = json.Unmarshal(out.Body.Bytes(), &v)
		if v["success"] == true {
			t.Fatal("invalid sites accepted")
		}
	}
	after, _ := s.Repo.Sites()
	if len(after) != len(before) {
		t.Fatal("invalid request destroyed sites")
	}
}
