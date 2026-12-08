package store

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"

	"newapi-manager/internal/model"
)

type Repository struct {
	Root            string
	mu              sync.RWMutex
	version         uint64
	renameBatchFile func(string, string) error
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
	return r.write(name, data)
}

func (r *Repository) write(name string, data any) error {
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

type batchWriteFile struct {
	name          string
	target        string
	stage         string
	backup        string
	targetExisted bool
	backupMoved   bool
	replaced      bool
}

var ErrRepositoryChanged = errors.New("repository changed during import preparation")

func (r *Repository) renameBatch(source, destination string) error {
	if r.renameBatchFile != nil {
		return r.renameBatchFile(source, destination)
	}
	return os.Rename(source, destination)
}

// WriteBatch atomically stages a set of JSON files and rolls back earlier
// replacements if any later replacement fails. All targets must remain inside
// the repository data directory.
func (r *Repository) WriteBatch(values map[string]any) error {
	return r.writeBatch(nil, values)
}

// WriteBatchAtVersion rejects a batch if the repository changed while the
// caller prepared it from multiple files.
func (r *Repository) WriteBatchAtVersion(expectedVersion uint64, values map[string]any) error {
	return r.writeBatch(&expectedVersion, values)
}

func (r *Repository) writeBatch(expectedVersion *uint64, values map[string]any) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	if expectedVersion != nil && r.version != *expectedVersion {
		return ErrRepositoryChanged
	}
	if len(values) == 0 {
		return nil
	}

	root, err := filepath.Abs(r.Root)
	if err != nil {
		return err
	}
	names := make([]string, 0, len(values))
	for name := range values {
		names = append(names, name)
	}
	sort.Strings(names)

	files := make([]batchWriteFile, 0, len(names))
	cleanupBackups := true
	defer func() {
		for _, file := range files {
			if file.stage != "" {
				_ = os.Remove(file.stage)
			}
			if cleanupBackups && file.backup != "" {
				_ = os.Remove(file.backup)
			}
		}
	}()

	seenTargets := make(map[string]bool, len(names))
	for _, name := range names {
		target, err := filepath.Abs(r.path(name))
		if err != nil {
			return err
		}
		relative, err := filepath.Rel(root, target)
		if err != nil || relative == "." || relative == ".." || filepath.IsAbs(relative) || strings.HasPrefix(relative, ".."+string(filepath.Separator)) {
			return fmt.Errorf("batch target %q is outside the data directory", name)
		}
		if seenTargets[target] {
			return fmt.Errorf("batch target %q is duplicated", name)
		}
		seenTargets[target] = true
		if err := os.MkdirAll(filepath.Dir(target), 0755); err != nil {
			return err
		}
		info, err := os.Lstat(target)
		if err == nil && !info.Mode().IsRegular() {
			return fmt.Errorf("batch target %q is not a regular file", name)
		}
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		data, err := json.MarshalIndent(values[name], "", "  ")
		if err != nil {
			return err
		}
		staged, err := os.CreateTemp(filepath.Dir(target), ".api-manager-batch-stage-*")
		if err != nil {
			return err
		}
		file := batchWriteFile{name: name, target: target, stage: staged.Name(), targetExisted: info != nil}
		files = append(files, file)
		writeErr := staged.Chmod(0600)
		if writeErr == nil {
			_, writeErr = staged.Write(data)
		}
		if writeErr == nil {
			writeErr = staged.Sync()
		}
		closeErr := staged.Close()
		if writeErr != nil {
			return writeErr
		}
		if closeErr != nil {
			return closeErr
		}
	}

	for index := range files {
		file := &files[index]
		if file.targetExisted {
			backup, err := os.CreateTemp(filepath.Dir(file.target), ".api-manager-batch-backup-*")
			if err != nil {
				return r.rollbackBatch(files, index-1, fmt.Errorf("prepare backup for %q: %w", file.name, err), &cleanupBackups)
			}
			file.backup = backup.Name()
			if err := backup.Close(); err != nil {
				return r.rollbackBatch(files, index-1, fmt.Errorf("prepare backup for %q: %w", file.name, err), &cleanupBackups)
			}
			if err := os.Remove(file.backup); err != nil {
				return r.rollbackBatch(files, index-1, fmt.Errorf("prepare backup for %q: %w", file.name, err), &cleanupBackups)
			}
			if err := r.renameBatch(file.target, file.backup); err != nil {
				return r.rollbackBatch(files, index-1, fmt.Errorf("move existing %q: %w", file.name, err), &cleanupBackups)
			}
			file.backupMoved = true
		}
		if err := r.renameBatch(file.stage, file.target); err != nil {
			return r.rollbackBatch(files, index, fmt.Errorf("replace %q: %w", file.name, err), &cleanupBackups)
		}
		file.stage = ""
		file.replaced = true
	}

	r.version++
	return nil
}

func (r *Repository) rollbackBatch(files []batchWriteFile, last int, cause error, cleanupBackups *bool) error {
	var rollbackErrors []error
	for index := last; index >= 0; index-- {
		file := &files[index]
		if file.replaced {
			if err := os.Remove(file.target); err != nil && !errors.Is(err, os.ErrNotExist) {
				rollbackErrors = append(rollbackErrors, fmt.Errorf("remove replacement for %q: %w", file.name, err))
			}
		}
		if file.backupMoved {
			if err := r.renameBatch(file.backup, file.target); err != nil {
				rollbackErrors = append(rollbackErrors, fmt.Errorf("restore %q: %w", file.name, err))
				*cleanupBackups = false
			}
		}
	}
	if len(rollbackErrors) > 0 {
		return errors.Join(append([]error{cause}, rollbackErrors...)...)
	}
	return cause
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

func defaultSites() []model.Site {
	return []model.Site{
		{ID: "gorouter", Label: "GoRouter", Domain: "https://gorouter.app", Tier: "public", StateFile: "gorouter_checkin_state.json", UseProxy: true},
		{ID: "tabitoken", Label: "TaBiAI", Domain: "https://tabitoken.com", Tier: "public", UseProxy: true},
	}
}

func (r *Repository) Sites() ([]model.Site, error) {
	var sites []model.Site
	e := r.Read("newapi_sites.json", &sites)
	if errors.Is(e, os.ErrNotExist) {
		sites = defaultSites()
		if we := r.Write("newapi_sites.json", sites); we != nil {
			return nil, we
		}
		return sites, nil
	}
	return sites, e
}

func (r *Repository) UpdateSites(update func([]model.Site) error) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	const name = "newapi_sites.json"
	var sites []model.Site
	data, err := os.ReadFile(r.path(name))
	if errors.Is(err, os.ErrNotExist) {
		sites = defaultSites()
	} else if err != nil {
		return err
	} else if err := json.Unmarshal(data, &sites); err != nil {
		return err
	}
	if err := update(sites); err != nil {
		return err
	}
	return r.write(name, sites)
}

func (r *Repository) Accounts(site model.Site) ([]model.Account, error) {
	name := accountFileName(site)
	var a []model.Account
	e := r.Read(name, &a)
	if errors.Is(e, os.ErrNotExist) {
		return []model.Account{}, nil
	}
	// Existing New API accounts can omit auth when they use a management PAT.
	if e == nil {
		for i := range a {
			if a[i].Auth == "" && site.SystemID() == "newapi" {
				a[i].Auth = "token"
			}
		}
	}
	return a, e
}

func accountFileName(site model.Site) string {
	if site.AccountsFile != "" {
		return site.AccountsFile
	}
	return SiteAccountsFile(site.ID)
}

func SiteAccountsFile(siteID string) string { return "accounts/" + siteID + ".json" }

// UpdateAccounts reads, updates, and atomically writes one site account array
// under the repository lock. The callback must reject stale credential state
// before mutating the slice, so session rotation cannot overwrite a concurrent
// user edit.
func (r *Repository) UpdateAccounts(site model.Site, update func([]model.Account) error) error {
	r.mu.Lock()
	defer r.mu.Unlock()

	name := accountFileName(site)
	p := r.path(name)
	b, err := os.ReadFile(p)
	if err != nil {
		return err
	}
	var accounts []model.Account
	if err := json.Unmarshal(b, &accounts); err != nil {
		return fmt.Errorf("%s: invalid account array", name)
	}
	if err := update(accounts); err != nil {
		return err
	}
	data, err := json.MarshalIndent(accounts, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(p), 0755); err != nil {
		return err
	}
	tmp := p + ".tmp"
	if err := os.WriteFile(tmp, data, 0600); err != nil {
		return err
	}
	if err := os.Rename(tmp, p); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	r.version++
	return nil
}
func (r *Repository) AccountsFile(site model.Site) string {
	return r.path(accountFileName(site))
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
		i, e := strconv.ParseUint(parts[2], 10, 32)
		if e != nil || i >= uint64(len(a)) {
			return s, model.Account{}, fmt.Errorf("invalid account ref %s", ref)
		}
		return s, a[i], nil
	}
	return model.Site{}, model.Account{}, fmt.Errorf("invalid account ref %s", ref)
}
