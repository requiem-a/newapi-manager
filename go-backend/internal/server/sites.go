package server

import (
	"net/http"
	"newapi-manager/internal/model"
)

func (s *Server) registerSites(m *http.ServeMux) {
	m.HandleFunc("/api/sites", func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			v, e := s.Repo.Sites()
			if e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
			} else {
				write(w, map[string]any{"success": true, "sites": v})
			}
			return
		}
		if r.Method == "POST" {
			var body struct {
				Sites []model.Site `json:"sites"`
			}
			if jsonBody(r, &body) != nil || body.Sites == nil {
				write(w, map[string]any{"success": false, "error": "invalid JSON"})
				return
			}
			if err := s.validateSites(body.Sites); err != nil {
				write(w, map[string]any{"success": false, "error": err.Error()})
				return
			}
			if e := s.Repo.Write("newapi_sites.json", body.Sites); e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
			} else {
				if err := s.Checkin.Reconfigure(); err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				write(w, map[string]any{"success": true, "sites": body.Sites})
			}
			return
		}
		w.WriteHeader(405)
	})
	m.HandleFunc("/api/sites/probe", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Domain   string `json:"domain"`
			System   string `json:"system"`
			UseProxy *bool  `json:"use_proxy"`
		}
		if jsonBody(r, &req) != nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		automatic := req.System == "" || req.System == "auto"
		if automatic {
			req.System = ""
		}
		useProxy := req.UseProxy == nil || *req.UseProxy
		sites := []model.Site{{ID: "probe", System: req.System, Label: "probe", Domain: req.Domain, Tier: "public", Concurrency: 10, QuotaPerUnit: 500000, UseProxy: useProxy}}
		if err := s.validateSites(sites); err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		if automatic {
			sites[0].System = "auto"
		}
		v, e := s.Upstream.ProbeSiteMetadata(r.Context(), sites[0])
		if e != nil {
			write(w, map[string]any{"success": false, "error": e.Error()})
			return
		}
		write(w, v)
	})
}
