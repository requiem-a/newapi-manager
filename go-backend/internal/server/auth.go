package server

import (
	"net/http"
	"newapi-manager/internal/model"
)

func (s *Server) registerAuth(m *http.ServeMux) {
	m.HandleFunc("/api/login", func(w http.ResponseWriter, r *http.Request) {
		if !method(w, r, "POST") {
			return
		}
		var req model.LoginRequest
		if jsonBody(r, &req) != nil {
			write(w, map[string]any{"success": false, "message": "请求无效"})
			return
		}
		t, ok := s.Auth.Login(req.Username, req.Password)
		if !ok {
			write(w, map[string]any{"success": false, "message": "用户名或密码错误"})
			return
		}
		write(w, map[string]any{"success": true, "token": t})
	})
	m.HandleFunc("/api/logout", func(w http.ResponseWriter, r *http.Request) {
		s.Auth.Logout(r)
		write(w, map[string]any{"success": true})
	})
	m.HandleFunc("/api/check-auth", func(w http.ResponseWriter, r *http.Request) {
		write(w, map[string]any{"authenticated": s.Auth.Valid(r)})
	})
}
