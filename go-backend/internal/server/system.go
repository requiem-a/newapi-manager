package server

import (
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
)

func (s *Server) proxyInfo() map[string]any {
	value := s.Proxy
	has := false
	if u, err := url.Parse(value); err == nil && u.User != nil {
		has = true
		u.User = url.UserPassword("***", "***")
		value = u.String()
	}
	rotation := s.Upstream.RotationStatus()
	return map[string]any{"success": true, "proxy": map[string]any{"url": value, "source": "explicit", "has_credentials": has, "reachable": nil}, "mihomo": map[string]any{"group": rotation["group"], "rotation_enabled": rotation["enabled"], "restore_pending": rotation["restore_pending"], "config_path": "", "config_exists": false}}
}
func (s *Server) staticHandler(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/api" || strings.HasPrefix(r.URL.Path, "/api/") {
		http.NotFound(w, r)
		return
	}
	if r.Method != "GET" && r.Method != "HEAD" {
		w.WriteHeader(405)
		return
	}
	// HTML and missing assets must not retain references/errors across releases.
	w.Header().Set("Cache-Control", "no-store")
	clean := filepath.Clean(filepath.FromSlash(r.URL.Path))
	clean = strings.TrimLeft(clean, "/\\")
	if clean == "." {
		clean = ""
	}
	root, err := filepath.Abs(s.StaticRoot)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	target := filepath.Join(root, clean)
	rel, err := filepath.Rel(root, target)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		http.NotFound(w, r)
		return
	}
	if info, err := os.Stat(target); err == nil && !info.IsDir() {
		if strings.HasPrefix(r.URL.Path, "/assets/") {
			w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
		}
		http.ServeFile(w, r, target)
		return
	}
	if strings.HasPrefix(r.URL.Path, "/assets/") || filepath.Ext(clean) != "" {
		http.NotFound(w, r)
		return
	}
	index := filepath.Join(root, "index.html")
	if _, err := os.Stat(index); err == nil {
		http.ServeFile(w, r, index)
		return
	}
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	_, _ = w.Write([]byte("API Manager Go backend"))
}
