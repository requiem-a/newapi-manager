package sessionmaint

import (
	"context"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/scheduler"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

const (
	sessionRenewalTaskName     = "sub2api-session-renewal"
	sessionRenewalScanInterval = time.Minute
	unknownExpiryCheckInterval = 15 * time.Minute
	failedRenewalRetryInterval = 5 * time.Minute
	manualRenewalRetryInterval = 30 * time.Minute
)

type Record struct {
	Ref           string `json:"ref"`
	SiteID        string `json:"site_id"`
	SiteLabel     string `json:"site_label"`
	AccountName   string `json:"account_name"`
	Identity      string `json:"identity,omitempty"`
	Status        string `json:"status"`
	Message       string `json:"message"`
	ExpiresAt     *int64 `json:"expires_at,omitempty"`
	LastAttemptAt int64  `json:"last_attempt_at,omitempty"`
	NextAttemptAt int64  `json:"next_attempt_at,omitempty"`
}

type Snapshot struct {
	Enabled    bool     `json:"enabled"`
	Interval   int      `json:"interval_seconds"`
	LastScanAt int64    `json:"last_scan_at,omitempty"`
	Accounts   []Record `json:"accounts"`
}

type Service struct {
	Repo                      *store.Repository
	Upstream                  *upstream.Client
	sessionScheduler          *scheduler.Scheduler
	maintenanceMu             sync.Mutex
	sessionMaintenanceStarted bool
	maintenanceRecords        map[string]Record
	lastMaintenanceScanAt     int64
}

func New(repo *store.Repository, client *upstream.Client) *Service {
	return &Service{Repo: repo, Upstream: client, sessionScheduler: scheduler.New(), maintenanceRecords: make(map[string]Record)}
}
func (s *Service) Close() { s.stop(); s.sessionScheduler.Shutdown() }

func (s *Service) Start() error {
	s.maintenanceMu.Lock()
	defer s.maintenanceMu.Unlock()
	if s.sessionMaintenanceStarted {
		return nil
	}
	firstRun := true
	if err := s.sessionScheduler.StartAfter(sessionRenewalTaskName, func() time.Duration {
		if firstRun {
			firstRun = false
			return 10 * time.Millisecond
		}
		return sessionRenewalScanInterval
	}, func(ctx context.Context) { _ = s.Scan(ctx, time.Now()) }); err != nil {
		return err
	}
	s.sessionMaintenanceStarted = true
	return nil
}

func (s *Service) stop() {
	s.maintenanceMu.Lock()
	started := s.sessionMaintenanceStarted
	s.sessionMaintenanceStarted = false
	s.maintenanceMu.Unlock()
	if started {
		s.sessionScheduler.Stop(sessionRenewalTaskName)
	}
}

func (s *Service) Scan(ctx context.Context, now time.Time) error {
	sites, err := s.Repo.Sites()
	if err != nil {
		return err
	}
	siteByID := make(map[string]model.Site, len(sites))
	for _, site := range sites {
		if site.SystemID() == "sub2api" && !site.Disabled {
			siteByID[site.ID] = site
		}
	}

	seen := make(map[string]bool)
	unreadableSites := make(map[string]bool)
	orderedSites := make([]model.Site, 0, len(siteByID))
	for _, site := range siteByID {
		orderedSites = append(orderedSites, site)
	}
	sort.Slice(orderedSites, func(i, j int) bool { return orderedSites[i].ID < orderedSites[j].ID })
	for _, site := range orderedSites {
		if err := ctx.Err(); err != nil {
			return err
		}
		accounts, err := s.Repo.Accounts(site)
		if err != nil {
			unreadableSites[site.ID] = true
			continue
		}
		for index, account := range accounts {
			if err := ctx.Err(); err != nil {
				return err
			}
			if account.Disabled || account.Auth != "session" || account.UpstreamRefreshToken == "" {
				continue
			}
			ref := "site:" + site.ID + ":" + strconv.Itoa(index)
			key := sessionMaintenanceKey(site, account)
			seen[key] = true
			record := Record{
				Ref: ref, SiteID: site.ID, SiteLabel: site.Label, AccountName: account.Name,
				Identity: account.Identity(), Status: "scheduled",
				Message: "到期前自动续期已启用",
			}
			expiresAt, hasExpiry := upstream.Sub2APISessionExpiry(account)
			if hasExpiry {
				expiresUnix := expiresAt.Unix()
				record.ExpiresAt = &expiresUnix
			}
			previous, found := s.Record(key)
			if found {
				record.LastAttemptAt = previous.LastAttemptAt
				record.NextAttemptAt = previous.NextAttemptAt
				if previous.Status != "scheduled" {
					record.Status = previous.Status
					record.Message = previous.Message
				}
			}
			if record.NextAttemptAt > now.Unix() {
				s.updateRecord(record)
				continue
			}

			shouldRefresh := hasExpiry && expiresAt.Sub(now) <= 2*time.Minute
			shouldValidate := !hasExpiry && (!found || previous.LastAttemptAt == 0 || now.Sub(time.Unix(previous.LastAttemptAt, 0)) >= unknownExpiryCheckInterval)
			if !shouldRefresh && !shouldValidate {
				s.updateRecord(record)
				continue
			}

			record.LastAttemptAt = now.Unix()
			var status upstream.AuthStatus
			if shouldRefresh {
				status, err = s.Upstream.RefreshAuthentication(ctx, site, account)
			} else {
				status, err = s.Upstream.ValidateAuthentication(ctx, site, account)
			}
			if err != nil {
				record.Status = "invalid"
				record.Message = "自动续期暂不可用，将稍后重试"
				record.NextAttemptAt = now.Add(failedRenewalRetryInterval).Unix()
			} else {
				record.Status = string(status.Status)
				record.Message = status.Message
				record.Identity = status.Identity
				record.ExpiresAt = status.ExpiresAt
				if status.Status == upstream.AuthStateManual {
					record.NextAttemptAt = now.Add(manualRenewalRetryInterval).Unix()
				} else if status.Status != upstream.AuthStateValid {
					record.NextAttemptAt = now.Add(failedRenewalRetryInterval).Unix()
				} else if record.ExpiresAt == nil {
					record.NextAttemptAt = now.Add(unknownExpiryCheckInterval).Unix()
				} else {
					record.NextAttemptAt = 0
				}
			}
			s.updateRecord(record)
		}
	}
	s.maintenanceMu.Lock()
	for key := range s.maintenanceRecords {
		if !seen[key] {
			preserve := false
			for siteID := range unreadableSites {
				if strings.HasPrefix(key, siteID+"\x00") {
					preserve = true
					break
				}
			}
			if !preserve {
				delete(s.maintenanceRecords, key)
			}
		}
	}
	s.lastMaintenanceScanAt = now.Unix()
	s.maintenanceMu.Unlock()
	return nil
}

func (s *Service) Snapshot() Snapshot {
	s.maintenanceMu.Lock()
	defer s.maintenanceMu.Unlock()
	accounts := make([]Record, 0, len(s.maintenanceRecords))
	for _, record := range s.maintenanceRecords {
		accounts = append(accounts, record)
	}
	sort.Slice(accounts, func(i, j int) bool {
		if accounts[i].SiteLabel != accounts[j].SiteLabel {
			return accounts[i].SiteLabel < accounts[j].SiteLabel
		}
		return accounts[i].AccountName < accounts[j].AccountName
	})
	return Snapshot{
		Enabled: s.sessionMaintenanceStarted, Interval: int(sessionRenewalScanInterval.Seconds()),
		LastScanAt: s.lastMaintenanceScanAt, Accounts: accounts,
	}
}

func (s *Service) updateRecord(record Record) {
	s.maintenanceMu.Lock()
	if s.maintenanceRecords == nil {
		s.maintenanceRecords = make(map[string]Record)
	}
	s.maintenanceRecords[sessionMaintenanceKeyFromRecord(record)] = record
	s.maintenanceMu.Unlock()
}

func (s *Service) Record(key string) (Record, bool) {
	s.maintenanceMu.Lock()
	defer s.maintenanceMu.Unlock()
	record, ok := s.maintenanceRecords[key]
	return record, ok
}

func sessionMaintenanceKey(site model.Site, account model.Account) string {
	return site.ID + "\x00" + account.Name + "\x00" + account.Identity()
}

func sessionMaintenanceKeyFromRecord(record Record) string {
	return record.SiteID + "\x00" + record.AccountName + "\x00" + record.Identity
}
