package server

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

type offlineTransport struct{}

func (offlineTransport) RoundTrip(*http.Request) (*http.Response, error) {
	return nil, errors.New("unexpected upstream call in HTTP method test")
}

type transportFunc func(*http.Request) (*http.Response, error)

func (f transportFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func requestWithToken(t *testing.T, h http.Handler, method, path string, body any, token string) *httptest.ResponseRecorder {
	t.Helper()
	var data []byte
	if body != nil {
		var err error
		data, err = json.Marshal(body)
		if err != nil {
			t.Fatal(err)
		}
	}
	req := httptest.NewRequest(method, path, bytes.NewReader(data))
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	res := httptest.NewRecorder()
	h.ServeHTTP(res, req)
	return res
}

func authenticatedServer(t *testing.T) (*Server, func(string, string, any) *httptest.ResponseRecorder) {
	t.Helper()
	t.Setenv("AUTH_USERNAME", "test-user")
	t.Setenv("AUTH_PASSWORD", "fictional-password")
	s := New(t.TempDir(), "")
	t.Cleanup(s.Close)
	token, ok := s.Auth.Login("test-user", "fictional-password")
	if !ok {
		t.Fatal("login failed")
	}
	h := s.Handler()
	return s, func(method, path string, body any) *httptest.ResponseRecorder {
		raw, _ := json.Marshal(body)
		req := httptest.NewRequest(method, path, bytes.NewReader(raw))
		req.Header.Set("Authorization", "Bearer "+token)
		out := httptest.NewRecorder()
		h.ServeHTTP(out, req)
		return out
	}
}

func TestWriteRoutesRejectGETWithoutSideEffects(t *testing.T) {
	s, request := authenticatedServer(t)
	s.Upstream.SetHTTPClient(&http.Client{Transport: offlineTransport{}})
	for _, path := range []string{"/api/keys/create", "/api/keys/delete", "/api/monitor/start", "/api/monitor/stop", "/api/sites/probe", "/api/site/gorouter/query", "/api/site/gorouter/checkin/start", "/api/site/gorouter/checkin/confirm"} {
		got := request("GET", path, nil)
		if got.Code != http.StatusMethodNotAllowed {
			t.Errorf("GET %s = %d, want 405", path, got.Code)
		}
	}
}

func TestInvalidAccountSaveDoesNotOverwrite(t *testing.T) {
	s, request := authenticatedServer(t)
	if err := s.Repo.Write("accounts/gorouter.json", []map[string]any{{"name": "old", "user_id": "1", "access_token": "fictional"}}); err != nil {
		t.Fatal(err)
	}
	got := request("POST", "/api/site/gorouter/accounts", map[string]any{"other": "value"})
	var response map[string]any
	_ = json.Unmarshal(got.Body.Bytes(), &response)
	if response["success"] == true {
		t.Fatalf("missing accounts accepted: %s", got.Body.String())
	}
	data, _ := os.ReadFile(filepath.Join(s.DataRoot, "accounts/gorouter.json"))
	if !bytes.Contains(data, []byte(`"old"`)) {
		t.Fatalf("invalid request destroyed accounts: %s", data)
	}
}

func TestUnknownAPIRouteIsNotSPAHTML(t *testing.T) {
	_, request := authenticatedServer(t)
	for _, path := range []string{"/api/missing", "/api/site/gorouter/missing", "/api/site"} {
		out := request("GET", path, nil)
		if out.Code != 404 {
			t.Errorf("%s = %d", path, out.Code)
		}
	}
}

func TestExtraPathSegmentsCannotBypassMethodGate(t *testing.T) {
	_, request := authenticatedServer(t)
	for _, path := range []string{"/api/site/gorouter/accounts/extra", "/api/site/gorouter/query/extra", "/api/site/gorouter/checkin/start/extra"} {
		out := request("GET", path, nil)
		if out.Code != 404 {
			t.Errorf("extra path handled: %s %d", path, out.Code)
		}
	}
}
