package datalock

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const helperRoot = "NEWAPI_DATALOCK_TEST_ROOT"
const helperAction = "NEWAPI_DATALOCK_TEST_ACTION"

func TestSameProcessConflictsAndReleaseKeepsLockFile(t *testing.T) {
	root := t.TempDir()
	first, err := Acquire(root)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = first.Close() })
	second, err := Acquire(root)
	if err == nil {
		_ = second.Close()
		t.Fatal("second handle acquired the same data directory")
	}
	if !errors.Is(err, ErrLocked) {
		t.Fatalf("conflict does not wrap ErrLocked: %v", err)
	}
	if err := first.Close(); err != nil {
		t.Fatal(err)
	}
	if err := first.Close(); err != nil {
		t.Fatalf("Close is not idempotent: %v", err)
	}
	info, err := os.Stat(filepath.Join(root, ".newapi-manager.lock"))
	if err != nil || !info.Mode().IsRegular() {
		t.Fatalf("lock file removed or invalid after close: %v", err)
	}
	third, err := Acquire(root)
	if err != nil {
		t.Fatalf("released directory is still locked: %v", err)
	}
	_ = third.Close()
}

func TestDifferentRootsDoNotConflict(t *testing.T) {
	first, err := Acquire(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	second, err := Acquire(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer second.Close()
}

func TestPathAliasesUseTheSameFileLock(t *testing.T) {
	root := t.TempDir()
	first, err := Acquire(root)
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	alias := filepath.Join(root, "child", "..")
	second, err := Acquire(alias)
	if err == nil {
		_ = second.Close()
		t.Fatal("normalized path alias bypassed lock")
	}
}

func TestHardLinkedMarkerCannotBypassOwnership(t *testing.T) {
	root, alias := t.TempDir(), t.TempDir()
	first, err := Acquire(root)
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	if err := os.Link(filepath.Join(root, FileName), filepath.Join(alias, FileName)); err != nil {
		t.Fatal(err)
	}
	second, err := Acquire(alias)
	if err == nil {
		_ = second.Close()
		t.Fatal("hard-linked marker bypassed OS file ownership")
	}
	if !errors.Is(err, ErrLocked) {
		t.Fatalf("wrong alias conflict: %v", err)
	}
}

func TestAcquireCreatesMissingDirectoryAndPreservesLockContents(t *testing.T) {
	root := filepath.Join(t.TempDir(), "new", "data")
	lock, err := Acquire(root)
	if err != nil {
		t.Fatal(err)
	}
	_ = lock.Close()
	path := filepath.Join(root, ".newapi-manager.lock")
	if err := os.WriteFile(path, []byte("persistent marker"), 0600); err != nil {
		t.Fatal(err)
	}
	lock, err = Acquire(root)
	if err != nil {
		t.Fatal(err)
	}
	_ = lock.Close()
	data, err := os.ReadFile(path)
	if err != nil || string(data) != "persistent marker" {
		t.Fatalf("Acquire truncated lock file: %q %v", data, err)
	}
}

func TestInvalidRootAndNonRegularLockFileFail(t *testing.T) {
	if lock, err := Acquire(""); err == nil {
		_ = lock.Close()
		t.Fatal("empty root accepted")
	}
	root := t.TempDir()
	if err := os.Mkdir(filepath.Join(root, ".newapi-manager.lock"), 0700); err != nil {
		t.Fatal(err)
	}
	if lock, err := Acquire(root); err == nil {
		_ = lock.Close()
		t.Fatal("directory accepted as lock file")
	}
}

func TestConcurrentCloseIsIdempotent(t *testing.T) {
	lock, err := Acquire(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for range 20 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := lock.Close(); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
}

func helperCommand(t *testing.T, root, action string) *exec.Cmd {
	t.Helper()
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	t.Cleanup(cancel)
	cmd := exec.CommandContext(ctx, executable, "-test.run=^TestDataLockHelper$")
	// Both variables are test-only, and the child executable is this exact test
	// binary. No account files, service configuration or real data are loaded.
	cmd.Env = append(os.Environ(), helperRoot+"="+root, helperAction+"="+action)
	cmd.WaitDelay = 2 * time.Second
	return cmd
}

func TestOtherProcessCannotAcquireUntilRelease(t *testing.T) {
	root := t.TempDir()
	first, err := Acquire(root)
	if err != nil {
		t.Fatal(err)
	}
	defer first.Close()
	output, err := helperCommand(t, root, "try").CombinedOutput()
	if err == nil || !strings.Contains(string(output), "LOCK_DENIED") {
		t.Fatalf("child did not see lock conflict: %s %v", output, err)
	}
	if err := first.Close(); err != nil {
		t.Fatal(err)
	}
	output, err = helperCommand(t, root, "try").CombinedOutput()
	if err != nil || !strings.Contains(string(output), "LOCK_ACQUIRED") {
		t.Fatalf("child could not acquire released lock: %s %v", output, err)
	}
}

func TestChildOwnsLockAndCrashReleasesIt(t *testing.T) {
	root := t.TempDir()
	cmd := helperCommand(t, root, "hold")
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = stdin.Close()
		if cmd.ProcessState == nil {
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
		}
	})
	ready := make(chan string, 1)
	go func() { line, _ := bufio.NewReader(stdout).ReadString('\n'); ready <- strings.TrimSpace(line) }()
	select {
	case line := <-ready:
		if line != "LOCK_ACQUIRED" {
			t.Fatalf("child failed to acquire: %q", line)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("child lock acquisition timed out")
	}
	if lock, err := Acquire(root); err == nil {
		_ = lock.Close()
		t.Fatal("parent acquired child-owned lock")
	}
	// Kill does not run Go defers. Only the operating system releases this lock.
	if err := cmd.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = cmd.Wait()
	lock, err := Acquire(root)
	if err != nil {
		t.Fatalf("crashed process left a stale lock: %v", err)
	}
	defer lock.Close()
	if _, err := os.Stat(filepath.Join(root, ".newapi-manager.lock")); err != nil {
		t.Fatalf("crash removed the lock file: %v", err)
	}
}

func TestDataLockHelper(t *testing.T) {
	action := os.Getenv(helperAction)
	if action == "" {
		t.Skip("subprocess helper")
	}
	lock, err := Acquire(os.Getenv(helperRoot))
	if err != nil {
		fmt.Println("LOCK_DENIED")
		os.Exit(23)
	}
	fmt.Println("LOCK_ACQUIRED")
	if action == "hold" {
		_, _ = bufio.NewReader(os.Stdin).ReadByte()
	}
	if err := lock.Close(); err != nil {
		os.Exit(24)
	}
	os.Exit(0)
}
