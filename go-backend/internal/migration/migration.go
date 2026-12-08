// Package migration copies the existing JSON data contract without converting
// credentials, account references, dates or usage baselines.
package migration

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"newapi-manager/internal/datalock"
)

const maxFileSize = 64 << 20
const maxTotalSize = 512 << 20
const manifestName = "manifest.json"

type File struct {
	Path   string `json:"path"`
	Size   int64  `json:"size"`
	SHA256 string `json:"sha256"`
	Schema string `json:"schema"`
}
type Manifest struct {
	SchemaVersion int       `json:"schema_version"`
	DataSchema    string    `json:"data_schema"`
	CreatedAt     time.Time `json:"created_at"`
	Files         []File    `json:"files"`
}

// Summary deliberately contains no file contents or credential-bearing fields.
type Summary struct {
	Files          int    `json:"files"`
	Bytes          int64  `json:"bytes"`
	ManifestSHA256 string `json:"manifest_sha256"`
}
type snapshot struct {
	manifest Manifest
	raw      []byte
	data     map[string][]byte
}

var fixedFiles = map[string]string{
	"saved_config.json": "object", "new_accounts_config.json": "object",
	"agentrouter_accounts.json": "array", "legacy-agentrouter.bak.json": "array", "agentrouter_sessions.json": "object",
	"newapi_sites.json": "array", "daily_usage.json": "object",
	"checkin_state.json": "object", "anyrouter_checkin_state.json": "object",
	"token_checkin_state.json": "object",
	"checkin_settings.json":    "object", "newapi_health.json": "object",
	"keys_cache.json": "object", "go_keys_cache.json": "object", "go_keys_cache.invalid": "object",
	"monitor_settings.json": "object", "scheduler_settings.json": "object",
	"price_monitor_settings.json": "object", "price_changes.json": "array",
}

// Backup requires a stopped/cooperating data owner and a nonexistent target.
// Unupgraded Python processes do not participate in datalock and must be stopped.
func Backup(ctx context.Context, source, target string) (Summary, error) {
	source, target, err := paths(source, target)
	if err != nil {
		return Summary{}, err
	}
	if err := ctx.Err(); err != nil {
		return Summary{}, err
	}
	lock, err := acquire(source)
	if err != nil {
		return Summary{}, err
	}
	defer lock.Close()
	snap, err := capture(ctx, source)
	if err != nil {
		return Summary{}, err
	}
	if err := publish(ctx, target, func(stage string) error {
		if err := writeSnapshot(ctx, filepath.Join(stage, "data"), snap); err != nil {
			return err
		}
		return writeFile(stage, manifestName, snap.raw)
	}); err != nil {
		return Summary{}, err
	}
	return snap.summary(), nil
}

// Verify checks the complete manifest, file set, schemas and hashes. It never
// returns data values; acquiring the permanent lock may create its marker.
func Verify(ctx context.Context, backup string) (Summary, error) {
	root, err := existingRoot(backup)
	if err != nil {
		return Summary{}, err
	}
	if err := ctx.Err(); err != nil {
		return Summary{}, err
	}
	lock, err := acquire(root)
	if err != nil {
		return Summary{}, err
	}
	defer lock.Close()
	snap, err := verify(ctx, root)
	if err != nil {
		return Summary{}, err
	}
	return snap.summary(), nil
}

// Restore verifies every input before writing an isolated sibling staging
// directory, then publishes once. Existing targets, including empty ones, fail.
func Restore(ctx context.Context, backup, target string) (Summary, error) {
	backup, target, err := paths(backup, target)
	if err != nil {
		return Summary{}, err
	}
	if err := ctx.Err(); err != nil {
		return Summary{}, err
	}
	lock, err := acquire(backup)
	if err != nil {
		return Summary{}, err
	}
	defer lock.Close()
	snap, err := verify(ctx, backup)
	if err != nil {
		return Summary{}, err
	}
	if err := publish(ctx, target, func(stage string) error { return writeSnapshot(ctx, stage, snap) }); err != nil {
		return Summary{}, err
	}
	return snap.summary(), nil
}

func (s snapshot) summary() Summary {
	var size int64
	for _, f := range s.manifest.Files {
		size += f.Size
	}
	return Summary{Files: len(s.manifest.Files), Bytes: size, ManifestSHA256: hash(s.raw)}
}
func hash(raw []byte) string { sum := sha256.Sum256(raw); return hex.EncodeToString(sum[:]) }

func acquire(root string) (*datalock.Lock, error) {
	if info, err := os.Lstat(filepath.Join(root, datalock.FileName)); err == nil && !info.Mode().IsRegular() {
		return nil, errors.New("data lock must not be a link or special file")
	} else if err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	return datalock.Acquire(root)
}

func existingRoot(root string) (string, error) {
	if strings.TrimSpace(root) == "" {
		return "", errors.New("explicit data directory is required")
	}
	abs, err := filepath.Abs(root)
	if err != nil {
		return "", err
	}
	if err := noLinks(abs); err != nil {
		return "", err
	}
	info, err := os.Stat(abs)
	if err != nil {
		return "", err
	}
	if !info.IsDir() {
		return "", errors.New("data root must be a directory")
	}
	return filepath.Clean(abs), nil
}
func paths(source, target string) (string, string, error) {
	source, err := existingRoot(source)
	if err != nil {
		return "", "", err
	}
	if strings.TrimSpace(target) == "" {
		return "", "", errors.New("explicit target directory is required")
	}
	target, err = filepath.Abs(target)
	if err != nil {
		return "", "", err
	}
	target = filepath.Clean(target)
	if overlaps(source, target) {
		return "", "", errors.New("source and target must be separate, non-nested directories")
	}
	if _, err := os.Lstat(target); err == nil {
		return "", "", errors.New("target already exists; choose a new directory")
	} else if !os.IsNotExist(err) {
		return "", "", err
	}
	if _, err := existingRoot(filepath.Dir(target)); err != nil {
		return "", "", fmt.Errorf("target parent: %w", err)
	}
	return source, target, nil
}
func overlaps(a, b string) bool {
	a = strings.ToLower(filepath.Clean(a))
	b = strings.ToLower(filepath.Clean(b))
	for _, pair := range [][2]string{{a, b}, {b, a}} {
		rel, err := filepath.Rel(pair[0], pair[1])
		if err == nil && (rel == "." || (!strings.HasPrefix(rel, ".."+string(filepath.Separator)) && rel != "..")) {
			return true
		}
	}
	return false
}
func noLinks(name string) error {
	for current := filepath.Clean(name); ; current = filepath.Dir(current) {
		info, err := os.Lstat(current)
		if err != nil {
			return err
		}
		if info.Mode()&os.ModeSymlink != 0 {
			return errors.New("symbolic links are not allowed")
		}
		if current == filepath.Dir(current) {
			return nil
		}
	}
}
func safeName(name string) error {
	if name == "" || strings.ContainsAny(name, "\\:\x00") || path.IsAbs(name) || path.Clean(name) != name || !fs.ValidPath(name) {
		return errors.New("data path must be relative and remain inside its root")
	}
	for _, part := range strings.Split(name, "/") {
		lower := strings.ToLower(part)
		if strings.HasPrefix(part, ".") || strings.HasSuffix(part, ".") || strings.HasSuffix(part, " ") {
			return errors.New("hidden or ambiguous data path is not allowed")
		}
		for _, blocked := range []string{"backend", "frontend", "go-backend", "node_modules", "venv", "env", "__pycache__", "docs", "tests", "templates"} {
			if lower == blocked {
				return errors.New("source and runtime directories are not data paths")
			}
		}
		stem := strings.ToUpper(strings.Split(part, ".")[0])
		if stem == "CON" || stem == "PRN" || stem == "AUX" || stem == "NUL" || len(stem) == 4 && (strings.HasPrefix(stem, "COM") || strings.HasPrefix(stem, "LPT")) && stem[3] >= '0' && stem[3] <= '9' {
			return errors.New("reserved data path is not allowed")
		}
	}
	return nil
}
func safeID(id string) bool {
	if id == "" || id == "." || id == ".." {
		return false
	}
	for _, c := range id {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_' || c == '.') {
			return false
		}
	}
	return true
}

func allowedFiles(sites []byte) (map[string]string, error) {
	allowed := map[string]string{}
	for name, schema := range fixedFiles {
		allowed[name] = schema
	}
	if len(sites) == 0 {
		return allowed, nil
	}
	var configured []struct {
		ID           string `json:"id"`
		AccountsFile string `json:"accounts_file"`
		StateFile    string `json:"state_file"`
	}
	if err := json.Unmarshal(sites, &configured); err != nil {
		return nil, errors.New("invalid site registry JSON")
	}
	ids := map[string]bool{}
	for _, site := range configured {
		if !safeID(site.ID) || ids[strings.ToLower(site.ID)] {
			return nil, errors.New("invalid or duplicate site identifier")
		}
		ids[strings.ToLower(site.ID)] = true
		priceFile := "price_snapshots/" + site.ID + ".json"
		for prior := range allowed {
			if strings.EqualFold(prior, priceFile) {
				return nil, errors.New("site price snapshot collides with another data file")
			}
		}
		allowed[priceFile] = "object"
		fields := []struct{ value, def, schema, label string }{
			{site.AccountsFile, "accounts/" + site.ID + ".json", "array", "accounts_file"},
			{site.StateFile, site.ID + "_checkin_state.json", "object", "state_file"},
		}
		for _, field := range fields {
			name := field.value
			if name == "" {
				name = field.def
			}
			if err := safeName(name); err != nil {
				return nil, fmt.Errorf("site %s must be a local relative data path: %w", field.label, err)
			}
			if !strings.HasSuffix(name, ".json") || strings.HasPrefix(name, "checkin-scripts/") || name == manifestName || strings.HasPrefix(name, "data/") {
				return nil, fmt.Errorf("site %s must identify a JSON data file", field.label)
			}
			base := strings.ToLower(path.Base(name))
			if base == "package.json" || base == "package-lock.json" || base == "npm-shrinkwrap.json" || base == "composer.json" || base == "jsconfig.json" || base == "deno.json" || strings.HasPrefix(base, "tsconfig.") || strings.HasPrefix(base, "eslint.") || base == "manifest.json" {
				return nil, fmt.Errorf("site %s cannot name project metadata", field.label)
			}
			for prior := range allowed {
				if strings.EqualFold(prior, name) {
					return nil, fmt.Errorf("site %s collides with another data file", field.label)
				}
			}
			allowed[name] = field.schema
		}
	}
	for _, site := range configured {
		if site.AccountsFile == "" {
			// Older registries could omit the file name and use this flat path.
			name := site.ID + "_accounts.json"
			if _, exists := allowed[name]; !exists {
				allowed[name] = "array"
			}
		}
	}
	return allowed, nil
}
func scriptSchema(name string) (string, bool) {
	parts := strings.Split(name, "/")
	if len(parts) < 3 || parts[0] != "checkin-scripts" || !safeID(parts[1]) {
		return "", false
	}
	if len(parts) == 3 && parts[2] == "state.json" {
		return "object", true
	}
	if len(parts) == 5 && parts[2] == "versions" && safeID(parts[3]) {
		switch parts[4] {
		case "manifest.json":
			return "object", true
		case "script":
			return "script", true
		}
	}
	return "", false
}

func read(ctx context.Context, root *os.Root, name string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if err := safeName(name); err != nil {
		return nil, err
	}
	parts := strings.Split(name, "/")
	for i := range parts {
		info, err := root.Lstat(strings.Join(parts[:i+1], "/"))
		if err != nil {
			return nil, err
		}
		if info.Mode()&os.ModeSymlink != 0 {
			return nil, errors.New("symbolic link in data path")
		}
	}
	f, err := root.Open(name)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() > maxFileSize {
		return nil, errors.New("data file is not regular or exceeds size limit")
	}
	raw, err := io.ReadAll(io.LimitReader(&contextReader{ctx: ctx, reader: f}, maxFileSize+1))
	if err != nil {
		return nil, err
	}
	if len(raw) > maxFileSize {
		return nil, errors.New("data file exceeds size limit")
	}
	return raw, nil
}

type contextReader struct {
	ctx    context.Context
	reader io.Reader
}

func (r *contextReader) Read(p []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, err
	}
	return r.reader.Read(p)
}
func checkSchema(raw []byte, schema string) error {
	if schema == "script" {
		return nil
	}
	trimmed := bytes.TrimSpace(raw)
	if !json.Valid(trimmed) || len(trimmed) == 0 {
		return errors.New("invalid JSON data")
	}
	if schema == "object" && trimmed[0] == '{' || schema == "array" && trimmed[0] == '[' {
		return nil
	}
	return errors.New("JSON data has an incompatible top-level schema")
}

func capture(ctx context.Context, source string) (snapshot, error) {
	root, err := os.OpenRoot(source)
	if err != nil {
		return snapshot{}, err
	}
	defer root.Close()
	sites, err := read(ctx, root, "newapi_sites.json")
	if err != nil && !os.IsNotExist(err) {
		return snapshot{}, err
	}
	allowed, err := allowedFiles(sites)
	if err != nil {
		return snapshot{}, err
	}
	for _, name := range []string{"new_accounts_config.json", "anyrouter_checkin_state.json", "token_checkin_state.json"} {
		delete(allowed, name)
	}
	s := snapshot{manifest: Manifest{SchemaVersion: 1, DataSchema: "newapi-manager-json-v1", CreatedAt: time.Now().UTC(), Files: []File{}}, data: map[string][]byte{}}
	names := make([]string, 0, len(allowed))
	for name := range allowed {
		names = append(names, name)
	}
	sort.Strings(names)
	var total int64
	for _, name := range names {
		raw, err := read(ctx, root, name)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return snapshot{}, fmt.Errorf("read data file %s: %w", name, err)
		}
		if err := checkSchema(raw, allowed[name]); err != nil {
			return snapshot{}, fmt.Errorf("file %s: %w", name, err)
		}
		total += int64(len(raw))
		if total > maxTotalSize {
			return snapshot{}, errors.New("data set exceeds size limit")
		}
		s.data[name] = raw
		s.manifest.Files = append(s.manifest.Files, File{Path: name, Size: int64(len(raw)), SHA256: hash(raw), Schema: allowed[name]})
	}
	if len(s.data) == 0 {
		return snapshot{}, errors.New("no recognized data files found")
	}
	s.raw, err = json.MarshalIndent(s.manifest, "", "  ")
	return s, err
}
func verify(ctx context.Context, backup string) (snapshot, error) {
	root, err := os.OpenRoot(backup)
	if err != nil {
		return snapshot{}, err
	}
	defer root.Close()
	raw, err := read(ctx, root, manifestName)
	if err != nil {
		return snapshot{}, err
	}
	if len(raw) > 1<<20 {
		return snapshot{}, errors.New("manifest exceeds size limit")
	}
	var m Manifest
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&m); err != nil {
		return snapshot{}, errors.New("invalid backup manifest")
	}
	if decoder.Decode(new(any)) != io.EOF {
		return snapshot{}, errors.New("invalid trailing manifest content")
	}
	if m.SchemaVersion != 1 || m.DataSchema != "newapi-manager-json-v1" || m.CreatedAt.IsZero() || len(m.Files) == 0 {
		return snapshot{}, errors.New("unsupported or incomplete backup manifest")
	}
	s := snapshot{manifest: m, raw: raw, data: map[string][]byte{}}
	seen := map[string]bool{}
	var total int64
	for _, f := range m.Files {
		if err := safeName(f.Path); err != nil {
			return snapshot{}, err
		}
		key := strings.ToLower(f.Path)
		if seen[key] {
			return snapshot{}, errors.New("duplicate backup file path")
		}
		seen[key] = true
		if f.Size < 0 || f.Size > maxFileSize || len(f.SHA256) != 64 {
			return snapshot{}, errors.New("invalid backup file metadata")
		}
		body, err := read(ctx, root, "data/"+f.Path)
		if err != nil {
			return snapshot{}, err
		}
		if int64(len(body)) != f.Size || hash(body) != f.SHA256 {
			return snapshot{}, fmt.Errorf("backup integrity mismatch: %s", f.Path)
		}
		if err := checkSchema(body, f.Schema); err != nil {
			return snapshot{}, fmt.Errorf("file %s: %w", f.Path, err)
		}
		total += f.Size
		if total > maxTotalSize {
			return snapshot{}, errors.New("backup exceeds size limit")
		}
		s.data[f.Path] = body
	}
	allowed, err := allowedFiles(s.data["newapi_sites.json"])
	if err != nil {
		return snapshot{}, err
	}
	for _, f := range m.Files {
		schema, ok := allowed[f.Path]
		if !ok {
			// Backups made before the F12 feature was removed can contain scripts.
			schema, ok = scriptSchema(f.Path)
		}
		if !ok || schema != f.Schema {
			return snapshot{}, errors.New("manifest contains a file outside the data contract")
		}
	}
	entries, err := os.ReadDir(backup)
	if err != nil {
		return snapshot{}, err
	}
	for _, entry := range entries {
		if entry.Name() != manifestName && entry.Name() != "data" && entry.Name() != datalock.FileName {
			return snapshot{}, errors.New("backup contains unlisted top-level files")
		}
	}
	count := 0
	err = filepath.WalkDir(filepath.Join(backup, "data"), func(name string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if entry.Type()&os.ModeSymlink != 0 {
			return errors.New("symbolic link in backup")
		}
		if entry.IsDir() {
			return nil
		}
		rel, err := filepath.Rel(filepath.Join(backup, "data"), name)
		if err != nil {
			return err
		}
		if _, ok := s.data[filepath.ToSlash(rel)]; !ok {
			return errors.New("backup contains an unlisted data file")
		}
		count++
		return nil
	})
	if err != nil {
		return snapshot{}, err
	}
	if count != len(m.Files) {
		return snapshot{}, errors.New("backup file set does not match manifest")
	}
	return s, nil
}

func writeFile(root, name string, raw []byte) error {
	full := filepath.Join(root, filepath.FromSlash(name))
	if err := os.MkdirAll(filepath.Dir(full), 0700); err != nil {
		return err
	}
	f, err := os.OpenFile(full, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	_, writeErr := f.Write(raw)
	return errors.Join(writeErr, f.Sync(), f.Close())
}
func writeSnapshot(ctx context.Context, root string, s snapshot) error {
	for _, file := range s.manifest.Files {
		if err := ctx.Err(); err != nil {
			return err
		}
		if err := writeFile(root, file.Path, s.data[file.Path]); err != nil {
			return err
		}
	}
	return nil
}
func publish(ctx context.Context, target string, write func(string) error) error {
	stage, err := os.MkdirTemp(filepath.Dir(target), ".newapi-data-stage-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage) // Only the exact freshly-created private directory.
	lock, err := acquire(stage)
	if err != nil {
		return err
	}
	if err := write(stage); err != nil {
		_ = lock.Close()
		return err
	}
	if err := ctx.Err(); err != nil {
		_ = lock.Close()
		return err
	}
	if err := lock.Close(); err != nil {
		return err
	}
	if err := noLinks(filepath.Dir(target)); err != nil {
		return err
	}
	if _, err := os.Lstat(target); err == nil {
		return errors.New("target appeared before publication")
	} else if !os.IsNotExist(err) {
		return err
	}
	return renameNew(stage, target)
}
