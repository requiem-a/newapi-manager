package auth

import (
	"net/http/httptest"
	"testing"
	"time"
)

func TestLoginTokenLifecycle(t *testing.T) {
	s := &Service{User: "admin", Password: "secret", tokens: map[string]time.Time{}}
	token, ok := s.Login("admin", "secret")
	if !ok || token == "" {
		t.Fatal("expected token")
	}
	r := httptest.NewRequest("GET", "/api/config", nil)
	r.Header.Set("Authorization", "Bearer "+token)
	if !s.Valid(r) {
		t.Fatal("token should validate")
	}
	s.Logout(r)
	if s.Valid(r) {
		t.Fatal("revoked token should fail")
	}
}
