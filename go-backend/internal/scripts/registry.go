package scripts

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	maxScriptBytes = 1 << 20
	defaultEntry   = "checkin"
)

var (
	ErrInvalidSite    = errors.New("invalid site id")
	ErrInvalidVersion = errors.New("invalid script version")
	ErrInvalidEntry   = errors.New("invalid script entrypoint")
	ErrNotFound       = errors.New("script version not found")
	ErrConflict       = errors.New("script version already exists")
	ErrIntegrity      = errors.New("script integrity check failed")
	ErrNoRollback     = errors.New("no previous script version")
)

// Manifest describes one immutable, non-executable script asset. EntryPoint
// is metadata for a future allow-listed runner; the registry never executes it.
type Manifest struct {
	SiteID     string    `json:"site_id"`
	Version    string    `json:"version"`
	EntryPoint string    `json:"entrypoint"`
	SHA256     string    `json:"sha256"`
	Size       int64     `json:"size"`
	CreatedAt  time.Time `json:"created_at"`
}

// VersionInfo combines an immutable manifest with the current active marker.
type VersionInfo struct {
	Manifest
	Active bool `json:"active"`
}

// RegisterRequest is the only input accepted by Register. A supplied SHA256
// is checked against the exact script bytes and is never trusted blindly.
type RegisterRequest struct {
	SiteID     string `json:"site_id"`
	Version    string `json:"version"`
	EntryPoint string `json:"entrypoint,omitempty"`
	SHA256     string `json:"sha256,omitempty"`
	Script     string `json:"script"`
}

type siteState struct {
	ActiveVersion string   `json:"active_version,omitempty"`
	History       []string `json:"history,omitempty"`
}

// Registry stores versioned script assets beneath root/checkin-scripts. It is
// deliberately a content registry only: there is no method that invokes an
// interpreter, shell, or process.
type Registry struct {
	root string
	mu   sync.RWMutex
}

func New(root string) *Registry {
	if strings.TrimSpace(root) == "" {
		root = "."
	}
	return &Registry{root: filepath.Join(root, "checkin-scripts")}
}

func (r *Registry) siteRoot(siteID string) string {
	return filepath.Join(r.root, siteID)
}

func (r *Registry) versionRoot(siteID, version string) string {
	return filepath.Join(r.siteRoot(siteID), "versions", version)
}

func (r *Registry) statePath(siteID string) string {
	return filepath.Join(r.siteRoot(siteID), "state.json")
}

func validateName(value string, kind error) error {
	if value == "" || len(value) > 64 || value == "." || value == ".." || strings.ContainsAny(value, `/\\`) {
		return kind
	}
	for _, c := range value {
		if (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' {
			continue
		}
		return kind
	}
	return nil
}

func validateSite(siteID string) error { return validateName(siteID, ErrInvalidSite) }
func validateVersion(v string) error   { return validateName(v, ErrInvalidVersion) }
func validateEntryPoint(value string) error {
	if value == "" {
		return nil
	}
	if filepath.Base(value) != value || strings.ContainsAny(value, `/\\`) || strings.ContainsRune(value, 0) {
		return ErrInvalidEntry
	}
	return validateName(value, ErrInvalidEntry)
}

func normalizeHash(value string) (string, error) {
	value = strings.ToLower(strings.TrimSpace(value))
	if value == "" {
		return "", nil
	}
	if len(value) != sha256.Size*2 {
		return "", ErrIntegrity
	}
	if _, err := hex.DecodeString(value); err != nil {
		return "", ErrIntegrity
	}
	return value, nil
}

func digest(script []byte) string {
	sum := sha256.Sum256(script)
	return hex.EncodeToString(sum[:])
}

// Register adds an immutable version. Existing versions cannot be overwritten;
// callers must publish a new version and activate it explicitly.
func (r *Registry) Register(req RegisterRequest) (Manifest, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.registerLocked(req)
}

func (r *Registry) registerLocked(req RegisterRequest) (Manifest, error) {
	if err := validateSite(req.SiteID); err != nil {
		return Manifest{}, err
	}
	if err := validateVersion(req.Version); err != nil {
		return Manifest{}, err
	}
	if err := validateEntryPoint(req.EntryPoint); err != nil {
		return Manifest{}, err
	}
	if req.EntryPoint == "" {
		req.EntryPoint = defaultEntry
	}
	content := []byte(req.Script)
	if len(content) > maxScriptBytes {
		return Manifest{}, fmt.Errorf("script exceeds %d bytes", maxScriptBytes)
	}
	if strings.ContainsRune(req.Script, 0) {
		return Manifest{}, errors.New("script contains NUL byte")
	}
	actual := digest(content)
	want, err := normalizeHash(req.SHA256)
	if err != nil {
		return Manifest{}, err
	}
	if want != "" && want != actual {
		return Manifest{}, fmt.Errorf("%w: expected %s, got %s", ErrIntegrity, want, actual)
	}
	versionRoot := r.versionRoot(req.SiteID, req.Version)
	if _, err := os.Stat(versionRoot); err == nil {
		return Manifest{}, ErrConflict
	} else if !errors.Is(err, os.ErrNotExist) {
		return Manifest{}, err
	}
	manifest := Manifest{SiteID: req.SiteID, Version: req.Version, EntryPoint: req.EntryPoint, SHA256: actual, Size: int64(len(content)), CreatedAt: time.Now().UTC()}
	if err := os.MkdirAll(versionRoot, 0755); err != nil {
		return Manifest{}, err
	}
	if err := atomicWrite(filepath.Join(versionRoot, "script"), content, 0600); err != nil {
		_ = os.RemoveAll(versionRoot)
		return Manifest{}, err
	}
	manifestBytes, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		_ = os.RemoveAll(versionRoot)
		return Manifest{}, err
	}
	if err := atomicWrite(filepath.Join(versionRoot, "manifest.json"), manifestBytes, 0600); err != nil {
		_ = os.RemoveAll(versionRoot)
		return Manifest{}, err
	}
	return manifest, nil
}

// Put is a compatibility alias for callers that use storage terminology.
func (r *Registry) Put(req RegisterRequest) (Manifest, error) { return r.Register(req) }

func (r *Registry) readStateLocked(siteID string) (siteState, error) {
	var state siteState
	b, err := os.ReadFile(r.statePath(siteID))
	if errors.Is(err, os.ErrNotExist) {
		return state, nil
	}
	if err != nil {
		return state, err
	}
	if err := json.Unmarshal(b, &state); err != nil {
		return state, err
	}
	return state, nil
}

func (r *Registry) writeStateLocked(siteID string, state siteState) error {
	if len(state.History) > 32 {
		state.History = state.History[len(state.History)-32:]
	}
	b, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return err
	}
	return atomicWrite(r.statePath(siteID), b, 0600)
}

func (r *Registry) manifestLocked(siteID, version string) (Manifest, error) {
	if err := validateSite(siteID); err != nil {
		return Manifest{}, err
	}
	if err := validateVersion(version); err != nil {
		return Manifest{}, err
	}
	b, err := os.ReadFile(filepath.Join(r.versionRoot(siteID, version), "manifest.json"))
	if errors.Is(err, os.ErrNotExist) {
		return Manifest{}, ErrNotFound
	}
	if err != nil {
		return Manifest{}, err
	}
	var manifest Manifest
	if err := json.Unmarshal(b, &manifest); err != nil {
		return Manifest{}, err
	}
	if manifest.SiteID != siteID || manifest.Version != version || manifest.SHA256 == "" {
		return Manifest{}, ErrIntegrity
	}
	if err := validateEntryPoint(manifest.EntryPoint); err != nil {
		return Manifest{}, ErrIntegrity
	}
	return manifest, nil
}

// Read returns a manifest and verified script text. A changed or truncated
// script is rejected before it can reach any caller.
func (r *Registry) Read(siteID, version string) (Manifest, string, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	manifest, err := r.manifestLocked(siteID, version)
	if err != nil {
		return Manifest{}, "", err
	}
	content, err := os.ReadFile(filepath.Join(r.versionRoot(siteID, version), "script"))
	if errors.Is(err, os.ErrNotExist) {
		return Manifest{}, "", ErrIntegrity
	}
	if err != nil {
		return Manifest{}, "", err
	}
	if int64(len(content)) != manifest.Size || digest(content) != manifest.SHA256 {
		return Manifest{}, "", ErrIntegrity
	}
	return manifest, string(content), nil
}

func (r *Registry) listLocked(siteID string) ([]VersionInfo, error) {
	if err := validateSite(siteID); err != nil {
		return nil, err
	}
	entries, err := os.ReadDir(filepath.Join(r.siteRoot(siteID), "versions"))
	if errors.Is(err, os.ErrNotExist) {
		return []VersionInfo{}, nil
	}
	if err != nil {
		return nil, err
	}
	state, err := r.readStateLocked(siteID)
	if err != nil {
		return nil, err
	}
	versions := make([]string, 0, len(entries))
	for _, entry := range entries {
		if entry.IsDir() {
			versions = append(versions, entry.Name())
		}
	}
	sort.Strings(versions)
	result := make([]VersionInfo, 0, len(versions))
	for _, version := range versions {
		manifest, err := r.manifestLocked(siteID, version)
		if err != nil {
			return nil, err
		}
		info, err := os.Stat(filepath.Join(r.versionRoot(siteID, version), "script"))
		if err != nil || info.Size() != manifest.Size {
			return nil, ErrIntegrity
		}
		result = append(result, VersionInfo{Manifest: manifest, Active: state.ActiveVersion == version})
	}
	return result, nil
}

func (r *Registry) List(siteID string) ([]VersionInfo, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	return r.listLocked(siteID)
}

func (r *Registry) ListVersions(siteID string) ([]VersionInfo, error) { return r.List(siteID) }

// Verify checks the complete script bytes for one version. List intentionally
// performs only a cheap size check so a large registry remains fast; callers
// that need an integrity sweep can call Verify for each listed version.
func (r *Registry) Verify(siteID, version string) error {
	r.mu.RLock()
	defer r.mu.RUnlock()
	_, _, err := r.readLocked(siteID, version)
	return err
}

func (r *Registry) Active(siteID string) (VersionInfo, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if err := validateSite(siteID); err != nil {
		return VersionInfo{}, err
	}
	state, err := r.readStateLocked(siteID)
	if err != nil {
		return VersionInfo{}, err
	}
	if state.ActiveVersion == "" {
		return VersionInfo{}, ErrNotFound
	}
	manifest, script, err := r.readLocked(siteID, state.ActiveVersion)
	if err != nil {
		return VersionInfo{}, err
	}
	_ = script
	return VersionInfo{Manifest: manifest, Active: true}, nil
}

func (r *Registry) readLocked(siteID, version string) (Manifest, string, error) {
	manifest, err := r.manifestLocked(siteID, version)
	if err != nil {
		return Manifest{}, "", err
	}
	content, err := os.ReadFile(filepath.Join(r.versionRoot(siteID, version), "script"))
	if err != nil || int64(len(content)) != manifest.Size || digest(content) != manifest.SHA256 {
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return Manifest{}, "", err
		}
		return Manifest{}, "", ErrIntegrity
	}
	return manifest, string(content), nil
}

func (r *Registry) activateLocked(siteID, version string) (VersionInfo, error) {
	if err := validateSite(siteID); err != nil {
		return VersionInfo{}, err
	}
	if err := validateVersion(version); err != nil {
		return VersionInfo{}, err
	}
	manifest, _, err := r.readLocked(siteID, version)
	if err != nil {
		return VersionInfo{}, err
	}
	state, err := r.readStateLocked(siteID)
	if err != nil {
		return VersionInfo{}, err
	}
	if state.ActiveVersion != "" && state.ActiveVersion != version {
		state.History = append(state.History, state.ActiveVersion)
	}
	state.ActiveVersion = version
	if err := r.writeStateLocked(siteID, state); err != nil {
		return VersionInfo{}, err
	}
	return VersionInfo{Manifest: manifest, Active: true}, nil
}

func (r *Registry) Activate(siteID, version string) (VersionInfo, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.activateLocked(siteID, version)
}

func (r *Registry) Enable(siteID, version string) (VersionInfo, error) {
	return r.Activate(siteID, version)
}

// Rollback activates an explicit version when supplied, otherwise the most
// recent prior active version recorded in the bounded history.
func (r *Registry) Rollback(siteID, version string) (VersionInfo, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if version != "" {
		return r.activateLocked(siteID, version)
	}
	if err := validateSite(siteID); err != nil {
		return VersionInfo{}, err
	}
	state, err := r.readStateLocked(siteID)
	if err != nil {
		return VersionInfo{}, err
	}
	if len(state.History) == 0 {
		return VersionInfo{}, ErrNoRollback
	}
	version = state.History[len(state.History)-1]
	state.History = state.History[:len(state.History)-1]
	manifest, _, err := r.readLocked(siteID, version)
	if err != nil {
		return VersionInfo{}, err
	}
	if state.ActiveVersion != "" {
		state.History = append(state.History, state.ActiveVersion)
	}
	state.ActiveVersion = version
	if err := r.writeStateLocked(siteID, state); err != nil {
		return VersionInfo{}, err
	}
	return VersionInfo{Manifest: manifest, Active: true}, nil
}

func atomicWrite(path string, data []byte, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(path), 0755); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".tmp-")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if err := tmp.Chmod(mode); err != nil {
		_ = tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmpName, path); err == nil {
		return nil
	}
	// Windows cannot replace an existing file with RenameFile in all setups.
	// Remove-and-rename is retained as a portability fallback; content is fully
	// synced before the target is touched, and the registry lock prevents races.
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return os.Rename(tmpName, path)
}
