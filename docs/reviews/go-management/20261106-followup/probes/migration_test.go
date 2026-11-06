package auditprobe

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"newapi-manager/internal/migration"
)

func migrationSource(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "saved_config.json"), []byte(`{"accounts":[]}`), 0600); err != nil {
		t.Fatal(err)
	}
	return root
}

func TestMigrationPreservesTokenCheckinStateWrittenByGo(t *testing.T) {
	source := migrationSource(t)
	original := []byte(`{"date":"2026-11-06","running":false,"accounts":{"a":{"status":"signed","auth":"token","user_id":"42"}}}`)
	if err := os.WriteFile(filepath.Join(source, "token_checkin_state.json"), original, 0600); err != nil {
		t.Fatal(err)
	}
	parent := t.TempDir()
	backup := filepath.Join(parent, "backup")
	restored := filepath.Join(parent, "restored")
	if _, err := migration.Backup(context.Background(), source, backup); err != nil {
		t.Fatal(err)
	}
	if _, err := migration.Restore(context.Background(), backup, restored); err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(filepath.Join(restored, "token_checkin_state.json"))
	if err != nil || !bytes.Equal(got, original) {
		t.Fatalf("recognized live Go check-in history silently omitted: %v", err)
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
