package migration

import (
	"context"
	"encoding/json"
	"errors"
	"newapi-manager/internal/datalock"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func dataFixture(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	for name, body := range map[string]string{
		"saved_config.json":                              `{"accounts":[{"name":"fictional","cookies":{"session":"fake-secret"}}]}`,
		"newapi_sites.json":                              `[{"id":"demo","accounts_file":"nested/accounts.json"},{"id":"agentrouter"},{"id":"legacy"}]`,
		"nested/accounts.json":                           `[{"name":"fake","access_token":"fake-pat"}]`,
		"accounts/agentrouter.json":                      `[{"name":"main","auth":"login","username":"example","password":"fake-password"}]`,
		"legacy-agentrouter.bak.json":                    `[{"name":"main","username":"example","password":"fake-password"}]`,
		"legacy_accounts.json":                           `[{"name":"older","access_token":"legacy-fixture"}]`,
		"demo_checkin_state.json":                        `{"date":"2026-11-06","accounts":{}}`,
		"daily_usage.json":                               `{"2026-11-06":{"demo:fake":{"used":3,"used0":1,"quota":2}}}`,
		"new_accounts_config.json":                       "retired data",
		"checkin-scripts/demo/state.json":                `{"active_version":"v1"}`,
		"checkin-scripts/demo/versions/v1/script":        "function checkin() {}",
		"checkin-scripts/demo/versions/v1/manifest.json": `{"version":"v1"}`,
		".env":        "must-not-copy",
		"source.py":   "must-not-copy",
		".git/config": "must-not-copy",
	} {
		fixtureWrite(t, root, name, []byte(body))
	}
	return root
}

func TestDataOwnerLockBlocksBackup(t *testing.T) {
	source := dataFixture(t)
	lock, err := datalock.Acquire(source)
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	target := filepath.Join(t.TempDir(), "backup")
	if _, err := Backup(context.Background(), source, target); !errors.Is(err, datalock.ErrLocked) {
		t.Fatalf("live source was not rejected: %v", err)
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatal("locked source published backup")
	}
}

func TestSymlinksInDataAndBackupAreRejected(t *testing.T) {
	source := dataFixture(t)
	external := filepath.Join(t.TempDir(), "outside.json")
	if err := os.WriteFile(external, []byte(`{}`), 0600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(source, "go_keys_cache.json")
	if err := os.Symlink(external, link); err != nil {
		t.Skipf("symlink unavailable: %v", err)
	}
	if _, err := Backup(context.Background(), source, filepath.Join(t.TempDir(), "backup")); err == nil {
		t.Fatal("source symlink followed")
	}
	if err := os.Remove(link); err != nil {
		t.Fatal(err)
	}
	backup := filepath.Join(t.TempDir(), "backup")
	if _, err := Backup(context.Background(), source, backup); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(backup, "data", "daily_usage.json")
	if err := os.Remove(file); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(external, file); err != nil {
		t.Fatal(err)
	}
	if _, err := Verify(context.Background(), backup); err == nil {
		t.Fatal("backup symlink followed")
	}
}

func TestInterruptedPublicationCleansStageAndKeepsTargetAbsent(t *testing.T) {
	for _, kind := range []string{"error", "cancel", "target-race"} {
		t.Run(kind, func(t *testing.T) {
			parent := t.TempDir()
			target := filepath.Join(parent, "target")
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			err := publish(ctx, target, func(stage string) error {
				if err := writeFile(stage, "partial.json", []byte(`{}`)); err != nil {
					return err
				}
				switch kind {
				case "error":
					return errors.New("simulated interruption")
				case "cancel":
					cancel()
				case "target-race":
					return os.Mkdir(target, 0700)
				}
				return nil
			})
			if err == nil {
				t.Fatal("interrupted publication succeeded")
			}
			entries, _ := os.ReadDir(parent)
			for _, entry := range entries {
				if strings.HasPrefix(entry.Name(), ".newapi-data-stage-") {
					t.Fatal("private staging data leaked after failure")
				}
			}
			if kind == "target-race" {
				inside, _ := os.ReadDir(target)
				if len(inside) != 0 {
					t.Fatal("concurrent destination was overwritten")
				}
			} else if _, err := os.Stat(target); !os.IsNotExist(err) {
				t.Fatal("interruption published target")
			}
		})
	}
}

func TestAtomicPublishNeverReplacesExistingEmptyDirectory(t *testing.T) {
	parent := t.TempDir()
	source := filepath.Join(parent, "source")
	target := filepath.Join(parent, "target")
	if err := os.Mkdir(source, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(target, 0700); err != nil {
		t.Fatal(err)
	}
	fixtureWrite(t, source, "content", []byte("private"))
	if err := renameNew(source, target); err == nil {
		t.Fatal("atomic rename replaced existing empty directory")
	}
	if _, err := os.Stat(filepath.Join(source, "content")); err != nil {
		t.Fatal("failed publication damaged source")
	}
}

func TestUnlistedBackupFileAndUnsupportedSchemaRejected(t *testing.T) {
	source := dataFixture(t)
	backup := filepath.Join(t.TempDir(), "backup")
	if _, err := Backup(context.Background(), source, backup); err != nil {
		t.Fatal(err)
	}
	fixtureWrite(t, backup, "data/unlisted.json", []byte(`{}`))
	if _, err := Verify(context.Background(), backup); err == nil {
		t.Fatal("unlisted backup file accepted")
	}
	if err := os.Remove(filepath.Join(backup, "data/unlisted.json")); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(filepath.Join(backup, "manifest.json"))
	var m map[string]any
	_ = json.Unmarshal(raw, &m)
	m["schema_version"] = 999
	bad, _ := json.Marshal(m)
	fixtureWrite(t, backup, "manifest.json", bad)
	if _, err := Verify(context.Background(), backup); err == nil {
		t.Fatal("unsupported schema accepted")
	}
}

func TestProcessInterruptionLeavesOnlyUnpublishedPrivateStage(t *testing.T) {
	if target := os.Getenv("NEWAPI_MIGRATION_CRASH_TARGET"); target != "" {
		_ = publish(context.Background(), target, func(stage string) error {
			if err := writeFile(stage, "saved_config.json", []byte(`{"accounts":[]}`)); err != nil {
				return err
			}
			os.Exit(23)
			return nil
		})
		os.Exit(24)
	}
	parent := t.TempDir()
	target := filepath.Join(parent, "target")
	command := exec.Command(os.Args[0], "-test.run=^TestProcessInterruptionLeavesOnlyUnpublishedPrivateStage$")
	command.Env = append(os.Environ(), "NEWAPI_MIGRATION_CRASH_TARGET="+target)
	err := command.Run()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 23 {
		t.Fatalf("unexpected crash probe: %v", err)
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatal("crashed process published partial data")
	}
	entries, err := os.ReadDir(parent)
	if err != nil {
		t.Fatal(err)
	}
	if len(entries) != 1 || !strings.HasPrefix(entries[0].Name(), ".newapi-data-stage-") {
		t.Fatalf("unexpected crash remnants: %v", entries)
	}
	stage := filepath.Join(parent, entries[0].Name())
	lock, err := datalock.Acquire(stage)
	if err != nil {
		t.Fatalf("crash kept ownership locked: %v", err)
	}
	if err := lock.Close(); err != nil {
		t.Fatal(err)
	}
}

func TestConfiguredDataCannotIncludeProjectMetadata(t *testing.T) {
	for _, name := range []string{"package.json", "package-lock.json", "tsconfig.json", "nested/tsconfig.app.json", "manifest.json"} {
		source := dataFixture(t)
		body, _ := json.Marshal([]map[string]string{{"id": "demo", "state_file": name}})
		fixtureWrite(t, source, "newapi_sites.json", body)
		fixtureWrite(t, source, name, []byte(`{"private":"source metadata"}`))
		if _, err := Backup(context.Background(), source, filepath.Join(t.TempDir(), "backup")); err == nil {
			t.Fatalf("configured source metadata was backed up: %s", name)
		}
	}
}
func fixtureWrite(t *testing.T, root, name string, b []byte) {
	t.Helper()
	p := filepath.Join(root, filepath.FromSlash(name))
	if err := os.MkdirAll(filepath.Dir(p), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, b, 0600); err != nil {
		t.Fatal(err)
	}
}

func TestBackupRestoreVerifiesOnlyAllowedData(t *testing.T) {
	source := dataFixture(t)
	monitorFiles := map[string]string{
		"monitor_settings.json":       `{"notifications":{"email":{"email_pass":"fixture-only"}}}`,
		"price_monitor_settings.json": `{"interval_hours":6}`,
		"price_changes.json":          `[{"kind":"model_added"}]`,
		"price_snapshots/demo.json":   `{"scope":"account","groups":[]}`,
	}
	for name, body := range monitorFiles {
		fixtureWrite(t, source, name, []byte(body))
	}
	parent := t.TempDir()
	backup := filepath.Join(parent, "backup")
	target := filepath.Join(parent, "restored")
	summary, err := Backup(context.Background(), source, backup)
	if err != nil {
		t.Fatal(err)
	}
	if summary.Files != 12 || len(summary.ManifestSHA256) != 64 {
		t.Fatalf("bad summary: %#v", summary)
	}
	if _, err := Verify(context.Background(), backup); err != nil {
		t.Fatal(err)
	}
	if _, err := Restore(context.Background(), backup, target); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"saved_config.json", "nested/accounts.json", "accounts/agentrouter.json", "legacy-agentrouter.bak.json", "legacy_accounts.json", "daily_usage.json"} {
		want, _ := os.ReadFile(filepath.Join(source, name))
		got, err := os.ReadFile(filepath.Join(target, name))
		if err != nil || string(got) != string(want) {
			t.Fatalf("roundtrip mismatch for %s", name)
		}
	}
	for name, want := range monitorFiles {
		got, err := os.ReadFile(filepath.Join(target, name))
		if err != nil || string(got) != want {
			t.Fatalf("roundtrip mismatch for %s", name)
		}
	}
	for _, name := range []string{".env", "source.py", ".git", "manifest.json", "checkin-scripts", "new_accounts_config.json"} {
		if _, err := os.Stat(filepath.Join(target, name)); !os.IsNotExist(err) {
			t.Fatalf("unexpected restored file %s", name)
		}
	}
	if _, err := Restore(context.Background(), backup, target); err == nil {
		t.Fatal("repeated restore overwrote target")
	}
}

func TestBadHashNeverPublishesTarget(t *testing.T) {
	source := dataFixture(t)
	parent := t.TempDir()
	backup := filepath.Join(parent, "backup")
	target := filepath.Join(parent, "target")
	if _, err := Backup(context.Background(), source, backup); err != nil {
		t.Fatal(err)
	}
	fixtureWrite(t, backup, "data/daily_usage.json", []byte(`{}`))
	if _, err := Restore(context.Background(), backup, target); err == nil {
		t.Fatal("corrupt backup was restored")
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatal("failed restore published target")
	}
	if _, err := os.Stat(filepath.Join(source, "daily_usage.json")); err != nil {
		t.Fatal("source modified")
	}
}

func TestRejectsOverlappingExistingAndEscapingPaths(t *testing.T) {
	source := dataFixture(t)
	for _, target := range []string{source, filepath.Join(source, "nested-backup"), filepath.Dir(source)} {
		if _, err := Backup(context.Background(), source, target); err == nil {
			t.Fatalf("accepted unsafe destination %s", target)
		}
	}
	existing := t.TempDir()
	if _, err := Backup(context.Background(), source, existing); err == nil {
		t.Fatal("accepted existing empty destination")
	}
	for _, path := range []string{"../outside.json", "C:/outside.json", "/tmp/outside.json", ".env", "../.git/config", "nested/../../outside.json", "nested\\outside.json"} {
		body, _ := json.Marshal([]map[string]string{{"id": "demo", "accounts_file": path}})
		fixtureWrite(t, source, "newapi_sites.json", body)
		if _, err := Backup(context.Background(), source, filepath.Join(t.TempDir(), "backup")); err == nil {
			t.Fatalf("accepted configured path %q", path)
		}
	}
}

func TestCancelledBackupDoesNotPublish(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	target := filepath.Join(t.TempDir(), "target")
	if _, err := Backup(ctx, dataFixture(t), target); err == nil {
		t.Fatal("cancel ignored")
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Fatal("cancel published target")
	}
}

func TestManifestCannotInjectTraversalOrSourceFiles(t *testing.T) {
	source := dataFixture(t)
	backup := filepath.Join(t.TempDir(), "backup")
	if _, err := Backup(context.Background(), source, backup); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(filepath.Join(backup, "manifest.json"))
	if err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{"../outside.json", ".env", "backend/config.py"} {
		var manifest map[string]any
		if err := json.Unmarshal(raw, &manifest); err != nil {
			t.Fatal(err)
		}
		manifest["files"].([]any)[0].(map[string]any)["path"] = path
		bad, _ := json.Marshal(manifest)
		fixtureWrite(t, backup, "manifest.json", bad)
		_, err := Verify(context.Background(), backup)
		if err == nil {
			t.Fatalf("accepted injected path %q", path)
		}
		if strings.Contains(err.Error(), "fake-secret") {
			t.Fatal("secret in diagnostic")
		}
	}
}
