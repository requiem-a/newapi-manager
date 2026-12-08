package checkin

import (
	"bytes"
	"context"
	"os"
	"testing"

	"newapi-manager/internal/model"
)

func TestInvalidStateCannotBeSilentlyReplacedByAnyEntry(t *testing.T) {
	for _, body := range []string{`{"broken":`, "null", "[]", `{"accounts":null}`, `{"accounts":[]}`} {
		for _, operation := range []string{"status", "start", "confirm", "sync", "single"} {
			t.Run(operation+"/"+body, func(t *testing.T) {
				svc, site, accounts := lifecycleService(t, 1, controlledProvider{check: func(context.Context, model.Account) (map[string]any, error) {
					t.Error("corrupt state reached upstream")
					return map[string]any{"success": true}, nil
				}})
				path := svc.repo.StateFile(site)
				if err := os.WriteFile(path, []byte(body), 0600); err != nil {
					t.Fatal(err)
				}
				var out map[string]any
				var err error
				switch operation {
				case "status":
					out = svc.Status("demo")
				case "start":
					out, err = svc.Start("demo", "fast")
				case "confirm":
					out = svc.Confirm("demo", nil)
				case "sync":
					out, err = svc.Sync(context.Background(), "demo", nil)
				case "single":
					out, err = svc.CheckinAccount(context.Background(), site, accounts[0], "proof")
				}
				if err == nil && out["success"] != false {
					t.Fatalf("corrupt state not diagnosed: %#v", out)
				}
				got, readErr := os.ReadFile(path)
				if readErr != nil || !bytes.Equal(got, []byte(body)) {
					t.Fatalf("corrupt state overwritten: %q %v", got, readErr)
				}
			})
		}
	}
}

func TestUnreadableStatePathStopsWrites(t *testing.T) {
	svc, site, _ := lifecycleService(t, 1, controlledProvider{})
	if err := os.Mkdir(svc.repo.StateFile(site), 0700); err != nil {
		t.Fatal(err)
	}
	if out := svc.Confirm("demo", nil); out["success"] != false {
		t.Fatalf("read error ignored: %#v", out)
	}
}

func TestCachedStateDoesNotHideLaterDiskCorruption(t *testing.T) {
	svc, site, _ := lifecycleService(t, 1, controlledProvider{})
	_ = svc.Status("demo")
	path := svc.repo.StateFile(site)
	original := []byte(`{"accounts":null}`)
	if err := os.WriteFile(path, original, 0600); err != nil {
		t.Fatal(err)
	}
	if out := svc.Confirm("demo", nil); out["success"] != false {
		t.Fatal("cached state bypassed disk error")
	}
	if out := svc.Status("demo"); out["success"] != false {
		t.Fatal("cached status hid disk error")
	}
	got, _ := os.ReadFile(path)
	if !bytes.Equal(got, original) {
		t.Fatal("cached state overwrote corrupt disk")
	}
}

func TestRepairingStateAllowsExplicitRetry(t *testing.T) {
	svc, site, _ := lifecycleService(t, 1, controlledProvider{})
	path := svc.repo.StateFile(site)
	if err := os.WriteFile(path, []byte("null"), 0600); err != nil {
		t.Fatal(err)
	}
	if out := svc.Confirm("demo", nil); out["success"] != false {
		t.Fatal("invalid state accepted")
	}
	if err := svc.repo.Write(path, blank(site)); err != nil {
		t.Fatal(err)
	}
	if out := svc.Confirm("demo", nil); out["success"] != true {
		t.Fatalf("explicitly repaired state rejected: %#v", out)
	}
}
