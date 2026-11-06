package auth

import "testing"

func TestMissingPasswordCannotAuthenticate(t *testing.T) {
	t.Setenv("AUTH_PASSWORD", "")
	t.Setenv("AUTH_USERNAME", "admin")
	if _, ok := New().Login("admin", ""); ok {
		t.Fatal("empty configured password authenticated")
	}
}
