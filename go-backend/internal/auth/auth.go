package auth

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"net/http"
	"os"
	"sync"
	"time"
)

type Service struct {
	User, Password string
	mu             sync.Mutex
	tokens         map[string]time.Time
}

func New() *Service {
	return &Service{User: env("AUTH_USERNAME", "admin"), Password: os.Getenv("AUTH_PASSWORD"), tokens: map[string]time.Time{}}
}
func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}
func (s *Service) Login(user, pw string) (string, bool) {
	if s.Password == "" {
		return "", false
	}
	if subtle.ConstantTimeCompare([]byte(user), []byte(s.User)) != 1 || subtle.ConstantTimeCompare([]byte(pw), []byte(s.Password)) != 1 {
		return "", false
	}
	b := make([]byte, 24)
	if _, e := rand.Read(b); e != nil {
		return "", false
	}
	t := hex.EncodeToString(b)
	s.mu.Lock()
	s.tokens[t] = time.Now().Add(30 * 24 * time.Hour)
	s.mu.Unlock()
	return t, true
}
func (s *Service) Valid(r *http.Request) bool {
	v := r.Header.Get("Authorization")
	if len(v) < 8 || v[:7] != "Bearer " {
		return false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	exp, ok := s.tokens[v[7:]]
	if !ok || time.Now().After(exp) {
		delete(s.tokens, v[7:])
		return false
	}
	return true
}
func (s *Service) Logout(r *http.Request) {
	v := r.Header.Get("Authorization")
	if len(v) >= 7 {
		s.mu.Lock()
		delete(s.tokens, v[7:])
		s.mu.Unlock()
	}
}
func Public(path string) bool {
	return path == "/" || path == "/api/login" || path == "/api/logout" || path == "/api/check-auth" || len(path) < 4 || path[:4] != "/api"
}
