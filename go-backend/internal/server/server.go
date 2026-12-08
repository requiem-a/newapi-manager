package server

import (
	"context"
	"log"
	"newapi-manager/internal/auth"
	"newapi-manager/internal/checkin"
	"newapi-manager/internal/checkin/plugins"
	"newapi-manager/internal/datalock"
	"newapi-manager/internal/keys"
	"newapi-manager/internal/monitor"
	"newapi-manager/internal/notify"
	"newapi-manager/internal/pricemonitor"
	"newapi-manager/internal/query"
	"newapi-manager/internal/sessionmaint"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
	"newapi-manager/internal/usage"
	"path/filepath"
	"sync"
	"time"
)

type Server struct {
	Repo              *store.Repository
	Upstream          *upstream.Client
	Query             *query.Service
	Keys              *keys.Service
	Usage             *usage.Service
	Auth              *auth.Service
	Checkin           *checkin.Service
	Monitor           *monitor.Service
	Notify            *notify.Service
	PriceMonitor      *pricemonitor.Service
	DataRoot          string
	StaticRoot        string
	Proxy             string
	browserDesktopURL string
	mu                sync.Mutex
	closed            bool
	requests          sync.WaitGroup
	ctx               context.Context
	cancel            context.CancelFunc
	closeOnce         sync.Once
	dataLock          *datalock.Lock
	Sessions          *sessionmaint.Service
}

// Open owns the data directory before constructing services that read it.
func Open(root, proxy string) (*Server, error) {
	lock, err := datalock.Acquire(root)
	if err != nil {
		return nil, err
	}
	repo := store.New(root)
	if err := repo.MigrateAccounts(); err != nil {
		_ = lock.Close()
		return nil, err
	}
	s, err := newServer(repo, root, proxy)
	if err != nil {
		_ = lock.Close()
		return nil, err
	}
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
func newServer(repo *store.Repository, root, proxy string) (*Server, error) {
	u := upstream.New(repo, proxy)
	signin := checkin.New(repo, u)
	if err := plugins.RegisterAll(signin.Providers(), checkin.Deps{HTTP: u, BrowserClick: u.ClickCheckinPage}); err != nil {
		u.Close()
		return nil, err
	}
	us := usage.New(repo)
	q := query.New(repo, u, us)
	notifications := notify.New(repo)
	prices, err := pricemonitor.New(repo, u.PricingForMonitor, notifications)
	if err != nil {
		u.Close()
		return nil, err
	}
	ctx, cancel := context.WithCancel(context.Background())
	s := &Server{
		Repo: repo, Upstream: u, Query: q, Keys: keys.New(repo, u), Usage: us, Auth: auth.New(),
		Checkin: signin, Monitor: monitor.New(repo, u, notifications), Notify: notifications, PriceMonitor: prices,
		DataRoot: root, StaticRoot: filepath.Join(root, "frontend", "dist"), Proxy: proxy,
		ctx: ctx, cancel: cancel, Sessions: sessionmaint.New(repo, u),
	}
	s.Checkin.SetObservationHandler(q.RecordBalance)
	s.Checkin.SetFailureNotifier(notifications)
	return s, nil
}

// Start is explicit: callers configure transports and data before enabling tasks.
func (s *Server) Start() error {
	if err := s.StartSessionMaintenance(); err != nil {
		return err
	}
	if err := s.Checkin.Init(); err != nil {
		return err
	}
	if err := s.Monitor.Resume(); err != nil {
		log.Print("低余额监控未恢复: ", err)
	}
	if err := s.PriceMonitor.StartSchedule(); err != nil {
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
		workers.Add(3)
		go func() { defer workers.Done(); s.Checkin.Close() }()
		go func() { defer workers.Done(); s.Monitor.Close() }()
		go func() { defer workers.Done(); s.PriceMonitor.Close() }()
		s.Sessions.Close()
		s.requests.Wait()
		workers.Wait()
		_ = s.Usage.Flush()
		s.Upstream.Close()
		if s.dataLock != nil {
			_ = s.dataLock.Close()
		}
	})
}

func (s *Server) StartSessionMaintenance() error { return s.Sessions.Start() }
