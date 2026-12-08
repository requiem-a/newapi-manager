package server

import "net/http"

func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	s.registerAuth(mux)
	s.registerAuthSessions(mux)
	s.registerAllAPIHubImport(mux)
	s.registerConfig(mux)
	s.registerAccounts(mux)
	s.registerQuery(mux)
	s.registerCheckinSettings(mux)
	s.registerMonitor(mux)
	s.registerNotify(mux)
	s.registerPriceMonitor(mux)
	s.registerSites(mux)
	s.registerKeys(mux)
	s.registerUsage(mux)
	s.registerSystem(mux)
	return s.middleware(enforceMethods(mux))
}

func (s *Server) registerQuery(m *http.ServeMux) {
	m.HandleFunc("/api/sites/health", func(w http.ResponseWriter, r *http.Request) { write(w, s.Query.Health()) })
}
func (s *Server) registerUsage(m *http.ServeMux) {
	m.HandleFunc("/api/usage/today", func(w http.ResponseWriter, r *http.Request) { write(w, s.Usage.Today()) })
	m.HandleFunc("/api/usage/history", func(w http.ResponseWriter, r *http.Request) { write(w, s.Usage.History()) })
}
func (s *Server) registerSystem(m *http.ServeMux) {
	m.HandleFunc("/api/system/proxy-info", func(w http.ResponseWriter, r *http.Request) { write(w, s.proxyInfo()) })
	m.HandleFunc("/", s.staticHandler)
}
