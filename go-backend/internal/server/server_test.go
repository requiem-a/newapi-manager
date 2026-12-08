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
