package server

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"newapi-manager/internal/auth"
)

func jsonBody(r *http.Request, dst any) error {
	if r.Body == nil {
		return errors.New("empty body")
	}
	return json.NewDecoder(r.Body).Decode(dst)
}
func write(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_ = json.NewEncoder(w).Encode(v)
}
func method(w http.ResponseWriter, r *http.Request, m string) bool {
	if r.Method != m {
		w.WriteHeader(http.StatusMethodNotAllowed)
		return false
	}
	return true
}
func (s *Server) middleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		if s.closed {
			s.mu.Unlock()
			writeStatus(w, 503, map[string]any{"success": false, "error": "服务正在关闭"})
			return
		}
		s.requests.Add(1)
		s.mu.Unlock()
		defer s.requests.Done()
		ctx, cancel := context.WithCancel(r.Context())
		stop := context.AfterFunc(s.ctx, cancel)
		defer stop()
		defer cancel()
		r = r.WithContext(ctx)
		if !auth.Public(r.URL.Path) && !s.Auth.Valid(r) {
			writeStatus(w, 401, map[string]any{"success": false, "error": "未登录"})
			return
		}
		next.ServeHTTP(w, r)
	})
}
func writeStatus(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	write(w, v)
}
