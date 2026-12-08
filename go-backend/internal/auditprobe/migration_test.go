package auditprobe

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"newapi-manager/internal/migration"
)

func migrationSource(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	writeBackupFixture(t, root, "saved_config.json", []byte(`{"interval_hours":6,"threshold":10}`))
	return root
}

func writeBackupFixture(t *testing.T, root, name string, body []byte) {
	t.Helper()
	path := filepath.Join(root, filepath.FromSlash(name))
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, body, 0600); err != nil {
		t.Fatal(err)
	}
}

func TestMigrationKeepsSiteCheckinStateAndSkipsRetiredFiles(t *testing.T) {
	source := migrationSource(t)
	writeBackupFixture(t, source, "newapi_sites.json", []byte(`[{"id":"demo","label":"Demo","domain":"https://isolated.invalid"}]`))
	accounts := []byte(`[{"name":"a","auth":"token","user_id":"42","access_token":"fictional"}]`)
	state := []byte(`{"date":"2026-11-06","running":false,"accounts":{"a":{"status":"signed","auth":"token","user_id":"42"}}}`)
	writeBackupFixture(t, source, "accounts/demo.json", accounts)
	writeBackupFixture(t, source, "demo_checkin_state.json", state)
	retired := []string{"new_accounts_config.json", "anyrouter_checkin_state.json", "token_checkin_state.json", "checkin-scripts/demo/state.json"}
	for _, name := range retired {
		writeBackupFixture(t, source, name, []byte(`{"retired":true}`))
	}
	ctx := context.Background()
	parent := t.TempDir()
	backup := filepath.Join(parent, "backup")
	restored := filepath.Join(parent, "restored")
	if _, err := migration.Backup(ctx, source, backup); err != nil {
		t.Fatal(err)
	}
	if _, err := migration.Restore(ctx, backup, restored); err != nil {
		t.Fatal(err)
	}
	for name, original := range map[string][]byte{"accounts/demo.json": accounts, "demo_checkin_state.json": state} {
		got, err := os.ReadFile(filepath.Join(restored, name))
		if err != nil || !bytes.Equal(got, original) {
			t.Fatalf("site data changed during backup and restore (%s): %v", name, err)
		}
	}
	for _, name := range retired {
		if _, err := os.Stat(filepath.Join(restored, name)); !os.IsNotExist(err) {
			t.Fatalf("retired file in new backup (%s): %v", name, err)
		}
	}
}

func TestRestoreAcceptsRetiredFilesInExistingV1Backup(t *testing.T) {
	backup := t.TempDir()
	state := []byte(`{"date":"2026-11-06","running":false,"accounts":{}}`)
	script := []byte("// Archived check-in script fixture")
	files := []struct {
		name, schema string
		body         []byte
	}{
		{"token_checkin_state.json", "object", state},
		{"checkin-scripts/demo/versions/v1/script", "script", script},
	}
	manifest := migration.Manifest{SchemaVersion: 1, DataSchema: "newapi-manager-json-v1", CreatedAt: time.Date(2026, time.November, 6, 12, 0, 0, 0, time.UTC)}
	for _, file := range files {
		writeBackupFixture(t, backup, "data/"+file.name, file.body)
		manifest.Files = append(manifest.Files, migration.File{Path: file.name, Schema: file.schema, Size: int64(len(file.body)), SHA256: fmt.Sprintf("%x", sha256.Sum256(file.body))})
	}
	raw, err := json.Marshal(manifest)
	if err != nil {
		t.Fatal(err)
	}
	writeBackupFixture(t, backup, "manifest.json", raw)
	ctx := context.Background()
	if _, err := migration.Verify(ctx, backup); err != nil {
		t.Fatal(err)
	}
	restored := filepath.Join(t.TempDir(), "restored")
	if _, err := migration.Restore(ctx, backup, restored); err != nil {
		t.Fatal(err)
	}
	for _, file := range files {
		got, err := os.ReadFile(filepath.Join(restored, file.name))
		if err != nil || !bytes.Equal(got, file.body) {
			t.Fatalf("archived file not restored (%s): %v", file.name, err)
		}
	}
}

func TestMigrationPublicBoundaryRejectsTamperingExtrasAndEscape(t *testing.T) {
	for _, mode := range []string{"tamper", "extra", "escape", "cancel", "existing"} {
		t.Run(mode, func(t *testing.T) {
			source := migrationSource(t)
			parent := t.TempDir()
			backup := filepath.Join(parent, "backup")
			target := filepath.Join(parent, "restore")
			if mode == "escape" {
				raw, _ := json.Marshal([]map[string]string{{"id": "demo", "accounts_file": "../outside.json"}})
				if err := os.WriteFile(filepath.Join(source, "newapi_sites.json"), raw, 0600); err != nil {
					t.Fatal(err)
				}
				if _, err := migration.Backup(context.Background(), source, backup); err == nil {
					t.Fatal("escaping configured path accepted")
				}
				return
			}
			if _, err := migration.Backup(context.Background(), source, backup); err != nil {
				t.Fatal(err)
			}
			ctx := context.Background()
			switch mode {
			case "tamper":
				if err := os.WriteFile(filepath.Join(backup, "data", "saved_config.json"), []byte(`{}`), 0600); err != nil {
					t.Fatal(err)
				}
			case "extra":
				if err := os.WriteFile(filepath.Join(backup, "data", "extra.json"), []byte(`{}`), 0600); err != nil {
					t.Fatal(err)
				}
			case "cancel":
				var cancel context.CancelFunc
				ctx, cancel = context.WithCancel(ctx)
				cancel()
			case "existing":
				if err := os.Mkdir(target, 0700); err != nil {
					t.Fatal(err)
				}
			}
			if _, err := migration.Restore(ctx, backup, target); err == nil {
				t.Fatal("invalid restore accepted")
			}
			if mode != "existing" {
				if _, err := os.Stat(target); !os.IsNotExist(err) {
					t.Fatal("failed/canceled restore published target")
				}
			} else {
				files, _ := os.ReadDir(target)
				if len(files) > 0 {
					t.Fatal("existing target overwritten")
				}
			}
		})
	}
}
