package server

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
)

func TestHandlerAuthAndSitesContract(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "secret")
	s := New(t.TempDir(), "")
	defer s.Close()
	h := s.Handler()
	unauth := httptest.NewRecorder()
	h.ServeHTTP(unauth, httptest.NewRequest(http.MethodGet, "/api/sites", nil))
	if unauth.Code != http.StatusUnauthorized {
		t.Fatalf("unauth status = %d", unauth.Code)
	}
	body, _ := json.Marshal(map[string]string{"username": "admin", "password": "secret"})
	login := httptest.NewRecorder()
	h.ServeHTTP(login, httptest.NewRequest(http.MethodPost, "/api/login", bytes.NewReader(body)))
	if login.Code != http.StatusOK {
		t.Fatalf("login status = %d", login.Code)
	}
	var result map[string]any
	if json.Unmarshal(login.Body.Bytes(), &result) != nil || result["success"] != true {
		t.Fatalf("login response = %s", login.Body.String())
	}
	token, _ := result["token"].(string)
	req := httptest.NewRequest(http.MethodGet, "/api/sites", nil)
	req.Header.Set("Authorization", "Bearer "+token)
	got := httptest.NewRecorder()
	h.ServeHTTP(got, req)
	if got.Code != http.StatusOK {
		t.Fatalf("sites status = %d", got.Code)
	}
	if !strings.Contains(got.Body.String(), "gorouter") {
		t.Fatalf("sites response = %s", got.Body.String())
	}
}

func TestScriptManagementRoutes(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "secret")
	s := New(t.TempDir(), "")
	defer s.Close()
	h := s.Handler()
	body, _ := json.Marshal(map[string]string{"username": "admin", "password": "secret"})
	login := httptest.NewRecorder()
	h.ServeHTTP(login, httptest.NewRequest(http.MethodPost, "/api/login", bytes.NewReader(body)))
	var authResponse map[string]any
	_ = json.Unmarshal(login.Body.Bytes(), &authResponse)
	token, _ := authResponse["token"].(string)
	request := func(method, url string, body any) *httptest.ResponseRecorder {
		var reader *bytes.Reader
		if body == nil {
			reader = bytes.NewReader(nil)
		} else {
			b, _ := json.Marshal(body)
			reader = bytes.NewReader(b)
		}
		req := httptest.NewRequest(method, url, reader)
		req.Header.Set("Authorization", "Bearer "+token)
		req.Header.Set("Content-Type", "application/json")
		out := httptest.NewRecorder()
		h.ServeHTTP(out, req)
		return out
	}
	registered := request(http.MethodPost, "/api/checkin/scripts", map[string]any{"site_id": "gorouter", "version": "v1", "script": "console.log('demo')"})
	if registered.Code != http.StatusOK {
		t.Fatalf("register status = %d, body = %s", registered.Code, registered.Body.String())
	}
	activated := request(http.MethodPost, "/api/checkin/scripts/gorouter/activate", map[string]string{"version": "v1"})
	if activated.Code != http.StatusOK {
		t.Fatalf("activate status = %d, body = %s", activated.Code, activated.Body.String())
	}
	active := request(http.MethodGet, "/api/site/gorouter/checkin/script", nil)
	if active.Code != http.StatusOK || !strings.Contains(active.Body.String(), "console.log") {
		t.Fatalf("active status = %d, body = %s", active.Code, active.Body.String())
	}
}
