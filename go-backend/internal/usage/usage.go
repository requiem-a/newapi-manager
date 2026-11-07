package usage

import (
	"encoding/json"
	"fmt"
	"os"
	"sort"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

type Service struct {
	repo    *store.Repository
	mu      sync.Mutex
	data    map[string]map[string]any
	loaded  bool
	dirty   bool
	loadErr error
}

func New(repo *store.Repository) *Service { return &Service{repo: repo} }
func (s *Service) load() {
	if s.loaded {
		return
	}
	s.loaded = true
	s.data = map[string]map[string]any{}
	if e := s.repo.Read("daily_usage.json", &s.data); e != nil && !os.IsNotExist(e) {
		s.loadErr = e
	}
	if s.data == nil {
		s.data = map[string]map[string]any{}
	}
}
func (s *Service) Record(provider, name string, used, quota float64, tier string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.load()
	if s.loadErr != nil {
		return
	}
	d := time.Now().Format("2006-01-02")
	if s.data[d] == nil {
		s.data[d] = map[string]any{}
	}
	k := provider + ":" + name
	prev, _ := s.data[d][k].(map[string]any)
	used0 := used
	if v, ok := prev["used0"].(float64); ok {
		used0 = v
	} else if v, ok := prev["used"].(float64); ok {
		used0 = v
	}
	entry := map[string]any{"used": used, "quota": quota, "used0": used0}
	if tier == "public" || tier == "paid" {
		entry["tier"] = tier
	} else if previous, ok := prev["tier"].(string); ok && (previous == "public" || previous == "paid") {
		entry["tier"] = previous
	}
	s.data[d][k] = entry
	s.dirty = true
	s.trim()
}
func (s *Service) trim() {
	cutoff := time.Now().AddDate(0, 0, -89).Format("2006-01-02")
	for day := range s.data {
		if day < cutoff {
			delete(s.data, day)
			s.dirty = true
		}
	}
	keys := make([]string, 0, len(s.data))
	for k := range s.data {
		keys = append(keys, k)
	}
	sort.Sort(sort.Reverse(sort.StringSlice(keys)))
	if len(keys) > 90 {
		for _, k := range keys[90:] {
			delete(s.data, k)
		}
	}
}
func (s *Service) Flush() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.load()
	if s.loadErr != nil {
		return fmt.Errorf("读取用量失败: %w", s.loadErr)
	}
	if !s.dirty {
		return nil
	}
	s.load()
	if e := s.repo.Write("daily_usage.json", s.data); e != nil {
		return e
	}
	s.dirty = false
	return nil
}
func (s *Service) Today() map[string]any {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.load()
	if s.loadErr != nil {
		return map[string]any{"success": false, "error": "读取用量失败: " + s.loadErr.Error()}
	}
	skip, err := s.disabledKeys()
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	d := time.Now().Format("2006-01-02")
	out := map[string]any{"success": true, "date": d, "baseline": map[string]any{}}
	for k, v := range s.data[d] {
		if skip[k] {
			continue
		}
		if m, ok := v.(map[string]any); ok {
			base, ok := m["used0"]
			if !ok {
				base = m["used"]
			}
			if base != nil {
				out["baseline"].(map[string]any)[k] = base
			}
		}
	}
	return out
}
func (s *Service) History() map[string]any {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.load()
	if s.loadErr != nil {
		return map[string]any{"success": false, "error": "读取用量失败: " + s.loadErr.Error()}
	}
	skip, err := s.disabledKeys()
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}
	}
	s.trim()
	b, _ := json.Marshal(s.data)
	history := Decode(b)
	for _, day := range history {
		for key := range skip {
			delete(day, key)
		}
		// Older Go observations stored an empty tier. Omit invalid values so
		// the frontend can derive the classification from the current site.
		for _, value := range day {
			if entry, ok := value.(map[string]any); ok {
				if tier, ok := entry["tier"].(string); !ok || (tier != "public" && tier != "paid") {
					delete(entry, "tier")
				}
			}
		}
	}
	return map[string]any{"success": true, "history": history}
}

// Filter only the returned views. Disabled accounts keep their observations
// on disk so re-enabling them does not invent a new baseline.
func (s *Service) disabledKeys() (map[string]bool, error) {
	skip := map[string]bool{}
	var sites []model.Site
	if err := s.repo.Read("newapi_sites.json", &sites); err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	for _, site := range sites {
		accounts, err := s.repo.Accounts(site)
		if err != nil {
			return nil, err
		}
		for _, a := range accounts {
			if site.Disabled || a.Disabled {
				skip[site.ID+":"+a.Name] = true
			}
		}
	}
	// Go accepts disabled on legacy records too; never include such explicit
	// exclusions merely because the record uses an old bucket.
	for _, kind := range []string{"cookie", "token", "login"} {
		accounts, err := s.repo.Legacy(kind)
		if err != nil {
			return nil, err
		}
		provider := model.LegacySite(kind).ID
		for _, a := range accounts {
			if a.Disabled {
				skip[provider+":"+a.Name] = true
			}
		}
	}
	return skip, nil
}
func (s *Service) Snapshot() error { return s.Flush() }
func Decode(raw []byte) map[string]map[string]any {
	var v map[string]map[string]any
	_ = json.Unmarshal(raw, &v)
	return v
}
