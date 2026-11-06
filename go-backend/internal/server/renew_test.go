package server

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
)

type transportFunc func(*http.Request) (*http.Response, error)

func (f transportFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func TestRenewPersistsConfirmedSessionWithoutReturningSecret(t *testing.T) {
	s, request := authenticatedServer(t)
	_ = s.Repo.Write("saved_config.json", map[string]any{"accounts": []any{map[string]any{"name": "a", "api_user": "1", "cookies": map[string]string{"session": "old"}}}, "monitor": map[string]any{"threshold": 20}})
	s.Upstream.SetHTTPClient(&http.Client{Transport: transportFunc(func(r *http.Request) (*http.Response, error) {
		h := http.Header{"Content-Type": []string{"application/json"}}
		body := `{"success":true,"data":{"id":1}}`
		if strings.HasSuffix(r.URL.Path, "/oauth/state") {
			h.Add("Set-Cookie", "session=renewed-secret; Path=/")
		} else if r.Header.Get("Cookie") != "session=renewed-secret" {
			t.Errorf("wrong verification cookie: %s", r.Header.Get("Cookie"))
		}
		return &http.Response{StatusCode: 200, Header: h, Body: io.NopCloser(strings.NewReader(body)), Request: r}, nil
	})})
	out := request("POST", "/api/anyrouter/renew", map[string]any{"names": []string{"a"}})
	var result map[string]any
	_ = json.Unmarshal(out.Body.Bytes(), &result)
	if result["success"] != true || strings.Contains(out.Body.String(), "renewed-secret") {
		t.Fatal(out.Body.String())
	}
	var saved map[string]any
	if err := s.Repo.Read("saved_config.json", &saved); err != nil {
		t.Fatal(err)
	}
	if saved["accounts"].([]any)[0].(map[string]any)["cookies"].(map[string]any)["session"] != "renewed-secret" || saved["monitor"] == nil {
		t.Fatalf("renewal not persisted or config lost: %#v", saved)
	}
}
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
