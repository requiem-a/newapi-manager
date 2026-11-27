package server

import (
	"context"
	"fmt"
	"net/http"
)

func (s *Server) registerKeys(mux *http.ServeMux) {
	mux.HandleFunc("/api/keys/list", func(w http.ResponseWriter, r *http.Request) {
		var req map[string]any
		if jsonBody(r, &req) != nil || req == nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		refs := []string{}
		if values, ok := req["refs"].([]any); ok {
			for _, value := range values {
				refs = append(refs, fmt.Sprint(value))
			}
		}
		refresh, _ := req["refresh"].(bool)
		out, err := s.Keys.List(r.Context(), refs, refresh)
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, out)
	})
	for path, action := range map[string]func(context.Context, map[string]any) (map[string]any, error){
		"/api/keys/create": s.Keys.Create,
		"/api/keys/delete": s.Keys.Delete,
	} {
		mux.HandleFunc(path, func(w http.ResponseWriter, r *http.Request) {
			var req map[string]any
			if jsonBody(r, &req) != nil || req == nil {
				write(w, map[string]any{"success": false, "error": "invalid JSON"})
				return
			}
			out, err := action(r.Context(), req)
			if err != nil {
				write(w, map[string]any{"success": false, "error": err.Error()})
				return
			}
			write(w, out)
		})
	}
}
