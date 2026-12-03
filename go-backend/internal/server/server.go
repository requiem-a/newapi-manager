package server

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/auth"
	"newapi-manager/internal/checkin"
	"newapi-manager/internal/datalock"
	"newapi-manager/internal/keys"
	"newapi-manager/internal/model"
	"newapi-manager/internal/monitor"
	"newapi-manager/internal/query"
	"newapi-manager/internal/scheduler"
	"newapi-manager/internal/scripts"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
	"newapi-manager/internal/usage"
)

type Server struct {
	Repo                      *store.Repository
	Upstream                  *upstream.Client
	Query                     *query.Service
	Keys                      *keys.Service
	Usage                     *usage.Service
	Auth                      *auth.Service
	Checkin                   *checkin.Service
	Monitor                   *monitor.Service
	Scripts                   *scripts.Registry
	DataRoot                  string
	StaticRoot                string
	Proxy                     string
	mu                        sync.Mutex
	closed                    bool
	requests                  sync.WaitGroup
	ctx                       context.Context
	cancel                    context.CancelFunc
	closeOnce                 sync.Once
	dataLock                  *datalock.Lock
	sessionScheduler          *scheduler.Scheduler
	maintenanceMu             sync.Mutex
	sessionMaintenanceStarted bool
	maintenanceRecords        map[string]sessionMaintenanceRecord
	lastMaintenanceScanAt     int64
}

// Open owns the data directory before constructing services that read it.
func Open(root, proxy string) (*Server, error) {
	lock, err := datalock.Acquire(root)
	if err != nil {
		return nil, err
	}
	s := newServer(root, proxy)
	s.dataLock = lock
	return s, nil
}

// New retains the original constructor; use Open to handle ownership errors.
func New(root, proxy string) *Server {
	s, err := Open(root, proxy)
	if err != nil {
		panic(err)
	}
	return s
}
func newServer(root, proxy string) *Server {
	repo := store.New(root)
	u := upstream.New(repo, proxy)
	us := usage.New(repo)
	q := query.New(repo, u, us)
	ctx, cancel := context.WithCancel(context.Background())
	s := &Server{Repo: repo, Upstream: u, Query: q, Keys: keys.New(repo, u), Usage: us, Auth: auth.New(), Checkin: checkin.New(repo, u), Monitor: monitor.New(repo, u, q), Scripts: scripts.New(root), DataRoot: root, StaticRoot: filepath.Join(root, "frontend", "dist"), Proxy: proxy, ctx: ctx, cancel: cancel, sessionScheduler: scheduler.New(), maintenanceRecords: make(map[string]sessionMaintenanceRecord)}
	s.Checkin.SetObservationHandler(q.RecordObservation)
	return s
}

// Start is explicit: callers configure transports and data before enabling tasks.
func (s *Server) Start() error {
	if err := s.StartSessionMaintenance(); err != nil {
		return err
	}
	if err := s.Checkin.Init(); err != nil {
		return err
	}
	return s.Checkin.Scheduler().StartAfter("daily-usage", func() time.Duration {
		now := time.Now()
		return time.Date(now.Year(), now.Month(), now.Day()+1, 0, 0, 0, 0, now.Location()).Sub(now)
	}, func(ctx context.Context) { s.Query.Snapshot(ctx) })
}
func (s *Server) Close() {
	s.closeOnce.Do(func() {
		s.mu.Lock()
		s.closed = true
		s.cancel()
		s.mu.Unlock()
		var workers sync.WaitGroup
		workers.Add(2)
		go func() { defer workers.Done(); s.Checkin.Close() }()
		go func() { defer workers.Done(); s.Monitor.Close() }()
		s.stopSessionMaintenance()
		s.sessionScheduler.Shutdown()
		s.requests.Wait()
		workers.Wait()
		_ = s.Usage.Flush()
		s.Upstream.Close()
		if s.dataLock != nil {
			_ = s.dataLock.Close()
		}
	})
}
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
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	s.registerAuth(mux)
	s.registerAuthSessions(mux)
	s.registerAllAPIHubImport(mux)
	s.registerConfig(mux)
	s.registerAccounts(mux)
	s.registerQuery(mux)
	s.registerCheckin(mux)
	s.registerCheckinProviders(mux)
	s.registerCheckinSettings(mux)
	s.registerScripts(mux)
	s.registerMonitor(mux)
	s.registerSites(mux)
	s.registerKeys(mux)
	s.registerUsage(mux)
	s.registerSystem(mux)
	return s.middleware(enforceMethods(mux))
}

type scriptRegisterRequest struct {
	SiteID     string `json:"site_id"`
	Version    string `json:"version"`
	EntryPoint string `json:"entrypoint,omitempty"`
	SHA256     string `json:"sha256,omitempty"`
	Script     string `json:"script"`
}

func scriptErrorStatus(err error) int {
	switch {
	case errors.Is(err, scripts.ErrNotFound):
		return http.StatusNotFound
	case errors.Is(err, scripts.ErrConflict), errors.Is(err, scripts.ErrIntegrity), errors.Is(err, scripts.ErrNoRollback):
		return http.StatusConflict
	case errors.Is(err, scripts.ErrInvalidSite), errors.Is(err, scripts.ErrInvalidVersion), errors.Is(err, scripts.ErrInvalidEntry):
		return http.StatusBadRequest
	default:
		return http.StatusInternalServerError
	}
}

func (s *Server) registerScripts(m *http.ServeMux) {
	// The registry is content-only. No route invokes an interpreter or process.
	m.HandleFunc("/api/checkin/scripts", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			siteID := strings.TrimSpace(r.URL.Query().Get("site_id"))
			if siteID == "" {
				writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "site_id is required"})
				return
			}
			scriptVersions, err := s.Scripts.List(siteID)
			if err != nil {
				writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
				return
			}
			active := ""
			for _, item := range scriptVersions {
				if item.Active {
					active = item.Version
					break
				}
			}
			write(w, map[string]any{"success": true, "site_id": siteID, "active_version": active, "versions": scriptVersions})
		case http.MethodPost:
			var req scriptRegisterRequest
			if jsonBody(r, &req) != nil {
				writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid JSON"})
				return
			}
			manifest, err := s.Scripts.Register(scripts.RegisterRequest{SiteID: req.SiteID, Version: req.Version, EntryPoint: req.EntryPoint, SHA256: req.SHA256, Script: req.Script})
			if err != nil {
				writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
				return
			}
			write(w, map[string]any{"success": true, "manifest": manifest})
		default:
			w.WriteHeader(http.StatusMethodNotAllowed)
		}
	})
	m.HandleFunc("/api/checkin/scripts/", func(w http.ResponseWriter, r *http.Request) {
		path := strings.Trim(strings.TrimPrefix(r.URL.Path, "/api/checkin/scripts/"), "/")
		parts := strings.Split(path, "/")
		if len(parts) == 0 || parts[0] == "" {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "site_id is required"})
			return
		}
		siteID := parts[0]
		if len(parts) == 1 && r.Method == http.MethodGet {
			versions, err := s.Scripts.List(siteID)
			if err != nil {
				writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
				return
			}
			active := ""
			for _, item := range versions {
				if item.Active {
					active = item.Version
					break
				}
			}
			write(w, map[string]any{"success": true, "site_id": siteID, "active_version": active, "versions": versions})
			return
		}
		if len(parts) >= 2 && parts[1] == "versions" && len(parts) == 3 && r.Method == http.MethodGet {
			manifest, script, err := s.Scripts.Read(siteID, parts[2])
			if err != nil {
				writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
				return
			}
			write(w, map[string]any{"success": true, "manifest": manifest, "script": script})
			return
		}
		if len(parts) >= 2 && (parts[1] == "activate" || parts[1] == "enable") && (len(parts) == 2 || len(parts) == 3) && r.Method == http.MethodPost {
			version := ""
			if len(parts) == 3 {
				version = parts[2]
			} else {
				var body struct {
					Version string `json:"version"`
				}
				if jsonBody(r, &body) != nil {
					writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
				version = body.Version
			}
			active, err := s.Scripts.Enable(siteID, version)
			if err != nil {
				writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
				return
			}
			write(w, map[string]any{"success": true, "active": active})
			return
		}
		if len(parts) >= 2 && parts[1] == "rollback" && (len(parts) == 2 || len(parts) == 3) && r.Method == http.MethodPost {
			version := ""
			if len(parts) == 3 {
				version = parts[2]
			} else if r.Body != nil {
				var body struct {
					Version string `json:"version"`
				}
				if err := jsonBody(r, &body); err != nil && !errors.Is(err, io.EOF) {
					writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
				version = body.Version
			}
			active, err := s.Scripts.Rollback(siteID, version)
			if err != nil {
				writeStatus(w, scriptErrorStatus(err), map[string]any{"success": false, "error": err.Error()})
				return
			}
			write(w, map[string]any{"success": true, "active": active})
			return
		}
		writeStatus(w, http.StatusNotFound, map[string]any{"success": false, "error": "unknown script route"})
	})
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
func (s *Server) registerConfig(m *http.ServeMux) {
	m.HandleFunc("/api/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case "GET":
			var v any
			e := s.Repo.Read("saved_config.json", &v)
			if errors.Is(e, os.ErrNotExist) {
				write(w, map[string]any{"success": true, "data": nil})
			} else if e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
			} else {
				write(w, map[string]any{"success": true, "data": v})
			}
		case "POST":
			var v map[string]any
			if jsonBody(r, &v) != nil || v == nil {
				write(w, map[string]any{"success": false, "error": "invalid JSON"})
				return
			}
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
func (s *Server) registerAccounts(m *http.ServeMux) {
	m.HandleFunc("/api/token/accounts", s.legacyAccounts("token"))
	m.HandleFunc("/api/login-accounts/accounts", s.legacyAccounts("login"))
	m.HandleFunc("/api/site/", func(w http.ResponseWriter, r *http.Request) {
		p := strings.TrimPrefix(r.URL.Path, "/api/site/")
		parts := strings.Split(p, "/")
		if len(parts) < 2 {
			http.NotFound(w, r)
			return
		}
		id, action := parts[0], parts[1]
		sites, _ := s.Repo.Sites()
		var site model.Site
		for _, x := range sites {
			if x.ID == id {
				site = x
			}
		}
		if site.ID == "" {
			write(w, map[string]any{"success": false, "error": "站点不存在"})
			return
		}
		switch action {
		case "connect-login":
			s.siteConnectLogin(w, r, site)
			return
		case "account-overview":
			s.siteAccountOverview(w, r, site)
			return
		case "pricing":
			s.sitePricing(w, r, site)
			return
		case "accounts":
			if len(parts) == 3 && parts[2] == "add" {
				s.addConnectedAccount(w, r, site)
				return
			}
			if r.Method == "GET" {
				a, e := s.Repo.Accounts(site)
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					write(w, map[string]any{"success": true, "accounts": a})
				}
				return
			}
			if r.Method == "POST" {
				var body struct {
					Accounts []model.Account `json:"accounts"`
				}
				if jsonBody(r, &body) != nil || body.Accounts == nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
				if err := validateSiteAccounts(site, body.Accounts); err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				if e := s.Repo.Write(siteFile(site), body.Accounts); e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					write(w, map[string]any{"success": true})
				}
				return
			}
		case "checkin":
			sub := ""
			if len(parts) > 2 {
				sub = parts[2]
			}
			switch sub {
			case "start":
				out, e := s.Checkin.Start(r.Context(), "site", id, "fast")
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					s.writeCheckinResponse(w, out, "site", id)
				}
			case "status":
				s.writeCheckinStatus(w, "site", id)
			case "stop":
				if err := s.Checkin.Stop("site", id); err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
				write(w, map[string]any{"success": true, "message": "签到已停止"})
			case "confirm":
				var req struct {
					Confirmed []model.Confirmation `json:"confirmed"`
				}
				if err := jsonBody(r, &req); err != nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
				s.writeCheckinResponse(w, s.Checkin.Confirm(id, req.Confirmed), "site", id)
			case "sync":
				var req struct {
					Confirmed []model.Confirmation `json:"confirmed"`
				}
				_ = jsonBody(r, &req)
				out, e := s.Checkin.Sync(r.Context(), id, req.Confirmed)
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
				} else {
					s.writeCheckinResponse(w, out, "site", id)
				}
			case "info":
				write(w, s.Checkin.Info(r.Context(), id))
			case "script":
				s.siteCheckinScript(w, r, site)
			case "captcha":
				s.siteCheckinCaptcha(w, r, id)
			case "cookie":
				var req struct {
					Name      string `json:"name"`
					Turnstile string `json:"turnstile"`
				}
				if jsonBody(r, &req) != nil || req.Name == "" || req.Turnstile == "" {
					write(w, map[string]any{"success": false, "error": "name and turnstile are required"})
					return
				}
				accounts, e := s.Repo.Accounts(site)
				if e != nil {
					write(w, map[string]any{"success": false, "error": e.Error()})
					return
				}
				for _, a := range accounts {
					if a.Name == req.Name && a.Auth == "cookie" && !a.Disabled {
						out, err := s.Checkin.CheckinAccount(r.Context(), site, a, req.Turnstile)
						if err != nil {
							write(w, map[string]any{"success": false, "error": err.Error()})
							return
						}
						write(w, map[string]any{"success": true, "result": out})
						return
					}
				}
				write(w, map[string]any{"success": false, "error": "cookie account not found"})
			default:
				write(w, map[string]any{"success": false, "error": "unknown check-in action"})
			}
			return
		case "query":
			var req struct {
				Names []string `json:"names"`
			}
			if r.Body != nil && r.ContentLength != 0 {
				if err := jsonBody(r, &req); err != nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
			}
			out := s.Query.SiteSelected(r.Context(), id, req.Names)
			write(w, out)
			return
		case "turnstile":
			out, e := s.Checkin.ProbeSite(r.Context(), site)
			write(w, map[string]any{"success": e == nil, "turnstile": out})
			return
		}
		http.NotFound(w, r)
	})
}
func siteFile(site model.Site) string {
	if site.AccountsFile != "" {
		return site.AccountsFile
	}
	return site.ID + "_accounts.json"
}
func (s *Server) legacyAccounts(kind string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			a, e := s.Repo.Legacy(kind)
			if e != nil {
				write(w, map[string]any{"success": false, "error": e.Error()})
			} else {
				write(w, map[string]any{"success": true, "accounts": a})
			}
			return
		}
		if r.Method != "POST" {
			w.WriteHeader(405)
			return
		}
		var body struct {
			Accounts []model.Account `json:"accounts"`
		}
		if jsonBody(r, &body) != nil || body.Accounts == nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		if err := validateAccounts(kind, body.Accounts); err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		name := map[string]any{"token": "new_accounts_config.json", "login": "agentrouter_accounts.json"}[kind].(string)
		var data any = body
		if kind == "login" {
			data = body.Accounts
		}
		if e := s.Repo.Write(name, data); e != nil {
			write(w, map[string]any{"success": false, "error": e.Error()})
		} else {
			write(w, map[string]any{"success": true})
		}
	}
}
func (s *Server) registerQuery(m *http.ServeMux) {
	m.HandleFunc("/api/query", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Accounts []model.Account `json:"accounts"`
		}
		_ = jsonBody(r, &req)
		write(w, s.Query.Legacy(r.Context(), "cookie", req.Accounts))
	})
	m.HandleFunc("/api/token/query", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Accounts []model.Account `json:"accounts"`
		}
		_ = jsonBody(r, &req)
		write(w, s.Query.Legacy(r.Context(), "token", req.Accounts))
	})
	m.HandleFunc("/api/login-accounts/balances", func(w http.ResponseWriter, r *http.Request) {
		write(w, s.Query.LoginBalances(r.Context(), r.URL.Query().Get("live") == "true" || r.URL.Query().Get("live") == "1", r.URL.Query().Get("names")))
	})
	m.HandleFunc("/api/login-accounts/query", func(w http.ResponseWriter, r *http.Request) { write(w, s.Query.Legacy(r.Context(), "login", nil)) })
	m.HandleFunc("/api/sites/health", func(w http.ResponseWriter, r *http.Request) {
		write(w, s.Query.Health())
	})
}

func (s *Server) registerCheckin(m *http.ServeMux) {
	batch := func(kind string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			var req struct {
				Accounts []model.Account `json:"accounts"`
			}
			if kind != "login" && r.Body != nil && r.ContentLength != 0 {
				if err := jsonBody(r, &req); err != nil {
					write(w, map[string]any{"success": false, "error": "invalid JSON"})
					return
				}
			}
			if kind == "cookie" && req.Accounts == nil {
				write(w, map[string]any{"success": false, "error": "accounts is required"})
				return
			}
			if req.Accounts != nil {
				if err := validateAccounts(kind, req.Accounts); err != nil {
					write(w, map[string]any{"success": false, "error": err.Error()})
					return
				}
			}
			out, err := s.Checkin.Batch(r.Context(), kind, req.Accounts)
			if err != nil {
				write(w, map[string]any{"success": false, "error": err.Error()})
				return
			}
			s.writeCheckinResponse(w, out, kind, "")
		}
	}
	start := func(kind, site string, mode string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			out, err := s.Checkin.Start(r.Context(), kind, site, mode)
			if err != nil {
				write(w, map[string]any{"success": false, "error": err.Error()})
				return
			}
			s.writeCheckinResponse(w, out, kind, site)
		}
	}
	status := func(kind, site string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			s.writeCheckinStatus(w, kind, site)
		}
	}
	stop := func(kind, site string) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			if err := s.Checkin.Stop(kind, site); err != nil {
				write(w, map[string]any{"success": false, "error": err.Error()})
				return
			}
			write(w, map[string]any{"success": true, "message": "签到已停止"})
		}
	}
	m.HandleFunc("/api/checkin", batch("cookie"))
	m.HandleFunc("/api/token/checkin", batch("token"))
	m.HandleFunc("/api/login-accounts/checkin/fast", batch("login"))
	m.HandleFunc("/api/login-accounts/checkin/start", start("login", "", "slow"))
	m.HandleFunc("/api/login-accounts/checkin/stop", stop("login", ""))
	m.HandleFunc("/api/login-accounts/checkin/status", status("login", ""))
	m.HandleFunc("/api/anyrouter/checkin/start", start("cookie", "", "fast"))
	m.HandleFunc("/api/anyrouter/checkin/status", status("cookie", ""))
	m.HandleFunc("/api/anyrouter/cookie-status", func(w http.ResponseWriter, r *http.Request) {
		accounts, err := s.Repo.Legacy("cookie")
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, upstream.CookieStatus(accounts))
	})
	m.HandleFunc("/api/anyrouter/renew", s.renewCookies)
}

func (s *Server) writeCheckinStatus(w http.ResponseWriter, kind, id string) {
	status := s.Checkin.Status(kind, id)
	if status["success"] == false {
		write(w, status)
		return
	}
	s.writeCheckinResponse(w, map[string]any{"success": true, "status": status}, kind, id)
}

func (s *Server) registerCheckinProviders(m *http.ServeMux) {
	m.HandleFunc("/api/checkin/providers", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		write(w, map[string]any{"success": true, "providers": s.Checkin.Providers().Names()})
	})
}

func (s *Server) registerCheckinSettings(m *http.ServeMux) {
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
		s.Monitor.Stop()
		write(w, map[string]any{"success": true, "message": "监控已停止"})
	})
	m.HandleFunc("/api/monitor/status", func(w http.ResponseWriter, r *http.Request) { write(w, s.Monitor.Status()) })
}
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
			if err := validateSites(body.Sites); err != nil {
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
		if err := validateSites(sites); err != nil {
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
func (s *Server) registerUsage(m *http.ServeMux) {
	m.HandleFunc("/api/usage/today", func(w http.ResponseWriter, r *http.Request) { write(w, s.Usage.Today()) })
	m.HandleFunc("/api/usage/history", func(w http.ResponseWriter, r *http.Request) { write(w, s.Usage.History()) })
	m.HandleFunc("/api/usage/snapshot", func(w http.ResponseWriter, r *http.Request) {
		write(w, s.Query.Snapshot(r.Context()))
	})
}
func (s *Server) registerSystem(m *http.ServeMux) {
	m.HandleFunc("/api/waf/warmup", func(w http.ResponseWriter, r *http.Request) {
		out, e := s.Upstream.Warmup(r.Context())
		if e != nil {
			write(w, map[string]any{"success": false, "error": e.Error()})
		} else {
			write(w, out)
		}
	})
	m.HandleFunc("/api/system/proxy-info", func(w http.ResponseWriter, r *http.Request) {
		write(w, s.proxyInfo())
	})
	m.HandleFunc("/", s.staticHandler)
}

// Keep context in the public package API so callers can build cancellation-aware handlers.
var _ = context.Background
