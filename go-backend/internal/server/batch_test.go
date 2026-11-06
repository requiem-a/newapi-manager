package server

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
)

func TestLegacyBatchEndpointHonorsRequestAccounts(t *testing.T) {
	s, request := authenticatedServer(t)
	s.Upstream.SetHTTPClient(&http.Client{Transport: transportFunc(func(r *http.Request) (*http.Response, error) {
		if r.Method != "POST" || r.Header.Get("Cookie") != "session=fictional" {
			t.Errorf("wrong request %s cookies=%s", r.Method, r.Header.Get("Cookie"))
		}
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(`{"success":true,"message":"签到成功"}`)), Request: r}, nil
	})})
	out := request("POST", "/api/checkin", map[string]any{"accounts": []any{map[string]any{"name": "provided", "api_user": "1", "cookies": map[string]string{"session": "fictional"}}}})
	var result map[string]any
	_ = json.Unmarshal(out.Body.Bytes(), &result)
	if result["results"] == nil || result["summary"] == nil {
		t.Fatalf("async response replaced batch contract: %s", out.Body.String())
	}
	rows := result["results"].([]any)
	if len(rows) != 1 || rows[0].(map[string]any)["name"] != "provided" {
		t.Fatal(out.Body.String())
	}
}
