package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCLIBackupVerifyRestoreOnlyPrintsSummary(t *testing.T) {
	parent := t.TempDir()
	source := filepath.Join(parent, "source")
	if err := os.Mkdir(source, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(source, "saved_config.json"), []byte(`{"accounts":[{"name":"fake","cookies":{"session":"private-fake-value"}}]}`), 0600); err != nil {
		t.Fatal(err)
	}
	backup := filepath.Join(parent, "backup")
	target := filepath.Join(parent, "target")
	for _, args := range [][]string{{"backup", "--source", source, "--target", backup}, {"verify", "--source", backup}, {"restore", "--source", backup, "--target", target}} {
		var out, stderr bytes.Buffer
		if code := run(context.Background(), args, &out, &stderr); code != 0 {
			t.Fatalf("%s code %d: %s", args[0], code, stderr.String())
		}
		if strings.Contains(out.String()+stderr.String(), "private-fake-value") || strings.Contains(out.String(), "cookies") {
			t.Fatal("CLI printed data values")
		}
		var result map[string]any
		if err := json.Unmarshal(out.Bytes(), &result); err != nil {
			t.Fatal(err)
		}
		if result["files"] != float64(1) || len(result["manifest_sha256"].(string)) != 64 {
			t.Fatalf("bad summary: %#v", result)
		}
	}
}
func TestCLIRequiresExplicitPaths(t *testing.T) {
	for _, args := range [][]string{nil, {"backup"}, {"restore", "--source", "x"}, {"unknown"}} {
		var out, stderr bytes.Buffer
		if run(context.Background(), args, &out, &stderr) == 0 {
			t.Fatalf("accepted incomplete args: %v", args)
		}
	}
}
