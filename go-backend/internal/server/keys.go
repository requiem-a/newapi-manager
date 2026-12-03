package server

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
)

func readKeyRequest(r *http.Request, req *map[string]any) bool {
	if r.Body == nil {
		return false
	}
	decoder := json.NewDecoder(r.Body)
	if r.URL.Path == "/api/keys/create" {
		// Preserve a group ID's exact JSON value until the adapter validates it.
		decoder.UseNumber()
	}
	return decoder.Decode(req) == nil && *req != nil && decoder.Decode(new(any)) == io.EOF
}

func (s *Server) registerKeys(mux *http.ServeMux) {
	mux.HandleFunc("/api/keys/groups", func(w http.ResponseWriter, r *http.Request) {
		var req map[string]any
		if !readKeyRequest(r, &req) {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		out, err := s.Keys.Groups(r.Context(), req)
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, out)
	})
	mux.HandleFunc("/api/keys/list", func(w http.ResponseWriter, r *http.Request) {
		var req map[string]any
		if !readKeyRequest(r, &req) {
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
			if !readKeyRequest(r, &req) {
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
