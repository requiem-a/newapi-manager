package store

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"newapi-manager/internal/model"
)

type Repository struct {
	Root    string
	mu      sync.RWMutex
	version uint64
}

func New(root string) *Repository { return &Repository{Root: root} }
func (r *Repository) path(name string) string {
	if filepath.IsAbs(name) {
		return name
	}
	return filepath.Join(r.Root, name)
}
func (r *Repository) Read(name string, dst any) error {
	r.mu.RLock()
	defer r.mu.RUnlock()
	b, e := os.ReadFile(r.path(name))
	if e != nil {
		return e
	}
	return json.Unmarshal(b, dst)
}
func (r *Repository) Write(name string, data any) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	p := r.path(name)
	if e := os.MkdirAll(filepath.Dir(p), 0755); e != nil {
		return e
	}
	b, e := json.MarshalIndent(data, "", "  ")
	if e != nil {
		return e
	}
	tmp := p + ".tmp"
	if e = os.WriteFile(tmp, b, 0600); e != nil {
		return e
	}
	if e = os.Rename(tmp, p); e != nil {
		_ = os.Remove(tmp)
		return e
	}
	r.version++
	return nil
}
func (r *Repository) Update(name string, fn func(map[string]any) error) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	p := r.path(name)
	raw := map[string]any{}
	if b, e := os.ReadFile(p); e == nil {
		if e = json.Unmarshal(b, &raw); e != nil {
			return e
		}
		if raw == nil {
			return fmt.Errorf("%s must contain a JSON object", name)
		}
	} else if !errors.Is(e, os.ErrNotExist) {
		return e
	}
	if e := fn(raw); e != nil {
		return e
	}
	if e := os.MkdirAll(filepath.Dir(p), 0755); e != nil {
		return e
	}
	b, e := json.MarshalIndent(raw, "", "  ")
	if e != nil {
		return e
	}
	tmp := p + ".tmp"
	if e = os.WriteFile(tmp, b, 0600); e != nil {
		return e
	}
	if e = os.Rename(tmp, p); e != nil {
		_ = os.Remove(tmp)
		return e
	}
	r.version++
	return nil
}
func (r *Repository) Version() uint64 { r.mu.RLock(); defer r.mu.RUnlock(); return r.version }
func (r *Repository) Sites() ([]model.Site, error) {
	var sites []model.Site
	e := r.Read("newapi_sites.json", &sites)
	if errors.Is(e, os.ErrNotExist) {
		sites = []model.Site{{ID: "gorouter", Label: "GoRouter", Domain: "https://gorouter.app", Tier: "public", AccountsFile: "gorouter_accounts.json", StateFile: "gorouter_checkin_state.json", UseProxy: true}, {ID: "tabitoken", Label: "TaBiAI", Domain: "https://tabitoken.com", Tier: "public", UseProxy: true}}
		if we := r.Write("newapi_sites.json", sites); we != nil {
			return nil, we
		}
		return sites, nil
	}
	return sites, e
}
func (r *Repository) Accounts(site model.Site) ([]model.Account, error) {
	name := site.AccountsFile
	if name == "" {
		name = site.ID + "_accounts.json"
	}
	var a []model.Account
	e := r.Read(name, &a)
	if errors.Is(e, os.ErrNotExist) {
		return []model.Account{}, nil
	}
	// Python's NewapiAccountItem defaults omitted auth to token. Apply that
	// default only to this site-owned bucket; legacy Cookie/Login payloads use
	// the same Go struct and obtain their authentication kind from their owner.
	if e == nil {
		for i := range a {
			if a[i].Auth == "" && site.SystemID() == "newapi" {
				a[i].Auth = "token"
			}
		}
	}
	return a, e
}
func (r *Repository) Legacy(kind string) ([]model.Account, error) {
	var a []model.Account
	switch kind {
	case "token":
		var raw struct {
			Accounts []model.Account `json:"accounts"`
		}
		e := r.Read("new_accounts_config.json", &raw)
		if errors.Is(e, os.ErrNotExist) {
			return []model.Account{}, nil
		}
		if e != nil {
			return nil, e
		}
		for i := range raw.Accounts {
			raw.Accounts[i].Auth = "token"
		}
		return raw.Accounts, nil
	case "login":
		e := r.Read("agentrouter_accounts.json", &a)
		if errors.Is(e, os.ErrNotExist) {
			return []model.Account{}, nil
		}
		for i := range a {
			a[i].Auth = "login"
		}
		return a, e
	case "cookie":
		var raw struct {
			Accounts []model.Account `json:"accounts"`
		}
		e := r.Read("saved_config.json", &raw)
		if errors.Is(e, os.ErrNotExist) {
			return []model.Account{}, nil
		}
		if e != nil {
			return nil, e
		}
		for i := range raw.Accounts {
			raw.Accounts[i].Auth = "cookie"
		}
		return raw.Accounts, nil
	default:
		return nil, fmt.Errorf("unknown legacy kind %q", kind)
	}
}
func (r *Repository) AccountsFile(site model.Site) string {
	n := site.AccountsFile
	if n == "" {
		n = site.ID + "_accounts.json"
	}
	return r.path(n)
}
func (r *Repository) StateFile(site model.Site) string {
	n := site.StateFile
	if n == "" {
		n = site.ID + "_checkin_state.json"
	}
	return r.path(n)
}
func (r *Repository) Resolve(ref string) (model.Site, model.Account, error) {
	parts := strings.Split(ref, ":")
	if len(parts) == 2 && (parts[0] == "token" || parts[0] == "cookie" || parts[0] == "login") {
		a, e := r.Legacy(parts[0])
		if e != nil {
			return model.Site{}, model.Account{}, e
		}
		i, e := strconvIndex(parts[1])
		if e != nil || i < 0 || i >= len(a) {
			return model.Site{}, model.Account{}, fmt.Errorf("invalid account ref %s", ref)
		}
		return model.LegacySite(parts[0]), a[i], nil
	}
	if len(parts) == 3 && parts[0] == "site" {
		sites, e := r.Sites()
		if e != nil {
			return model.Site{}, model.Account{}, e
		}
		var s model.Site
		for _, x := range sites {
			if x.ID == parts[1] {
				s = x
				break
			}
		}
		if s.ID == "" {
			return model.Site{}, model.Account{}, fmt.Errorf("unknown site %s", parts[1])
		}
		a, e := r.Accounts(s)
		if e != nil {
			return s, model.Account{}, e
		}
		i, e := strconvIndex(parts[2])
		if e != nil || i < 0 || i >= len(a) {
			return s, model.Account{}, fmt.Errorf("invalid account ref %s", ref)
		}
		return s, a[i], nil
	}
	return model.Site{}, model.Account{}, fmt.Errorf("invalid account ref %s", ref)
}
func strconvIndex(s string) (int, error) {
	var n int
	if s == "" {
		return 0, errors.New("empty index")
	}
	for _, c := range s {
		if c < '0' || c > '9' {
			return 0, errors.New("not index")
		}
		n = n*10 + int(c-'0')
	}
	return n, nil
}
