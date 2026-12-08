package server

import (
	"encoding/json"
	"errors"
	"net/http"
	"os"

	"newapi-manager/internal/monitor"
	"newapi-manager/internal/notify"
)

func (s *Server) registerConfig(m *http.ServeMux) {
	m.HandleFunc("/api/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case "GET":
			var v map[string]json.RawMessage
			e := s.Repo.Read("saved_config.json", &v)
			if errors.Is(e, os.ErrNotExist) {
				write(w, map[string]any{"success": true, "data": nil})
			} else if e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
			} else {
				delete(v, "accounts")
				write(w, map[string]any{"success": true, "data": v})
			}
		case "POST":
			var v map[string]json.RawMessage
			if jsonBody(r, &v) != nil || v == nil {
				write(w, map[string]any{"success": false, "error": "invalid JSON"})
				return
			}
			delete(v, "accounts")
			if e := s.Repo.Write("saved_config.json", v); e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
			} else {
				write(w, map[string]any{"success": true})
			}
		default:
			w.WriteHeader(405)
		}
	})
}
func (s *Server) registerCheckinSettings(m *http.ServeMux) {
	m.HandleFunc("/api/checkin/providers", func(w http.ResponseWriter, r *http.Request) {
		write(w, map[string]any{"success": true, "providers": s.Checkin.Providers().Names()})
	})
	m.HandleFunc("/api/checkin/settings", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case "GET":
			settings, e := s.Checkin.Settings()
			if e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
				return
			}
			write(w, map[string]any{"success": true, "settings": settings})
		case "POST":
			var settings map[string]any
			if jsonBody(r, &settings) != nil {
				write(w, map[string]any{"success": false, "error": "invalid JSON"})
				return
			}
			settings, e := s.Checkin.UpdateSettings(settings)
			if e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
				return
			}
			write(w, map[string]any{"success": true, "settings": settings})
		default:
			w.WriteHeader(http.StatusMethodNotAllowed)
		}
	})
}

func (s *Server) registerMonitor(m *http.ServeMux) {
	m.HandleFunc("/api/monitor/start", func(w http.ResponseWriter, r *http.Request) {
		var cfg monitor.Config
		if jsonBody(r, &cfg) != nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		out, e := s.Monitor.Start(r.Context(), cfg)
		if e != nil {
			write(w, map[string]any{"success": false, "error": e.Error()})
		} else {
			write(w, out)
		}
	})
	m.HandleFunc("/api/monitor/stop", func(w http.ResponseWriter, r *http.Request) {
		if err := s.Monitor.Stop(); err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{"success": true, "message": "监控已停止"})
	})
	m.HandleFunc("/api/monitor/status", func(w http.ResponseWriter, r *http.Request) { write(w, s.Monitor.Status()) })
}

func (s *Server) registerNotify(m *http.ServeMux) {
	m.HandleFunc("/api/notify/settings", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		var settings notify.Settings
		var err error
		switch r.Method {
		case http.MethodGet:
			settings, err = s.Notify.Settings()
		case http.MethodPost:
			var update *notify.Update
			if jsonBody(r, &update) != nil || update == nil {
				write(w, map[string]any{"success": false, "error": "通知设置格式不正确，请刷新页面后再保存"})
				return
			}
			settings, err = s.Notify.Configure(*update)
		}
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{"success": true, "settings": settings})
	})
	m.HandleFunc("/api/notify/test", func(w http.ResponseWriter, r *http.Request) {
		if err := s.Notify.Test(r.Context()); err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{"success": true, "message": "测试消息已发送，请查看接收端"})
	})
}
