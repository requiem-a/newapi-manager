package upstream

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

func TestRotationRestoresAfterCancellationAndSerializesClients(t *testing.T) {
	var mu sync.Mutex
	current := "original"
	var selected []string
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		if r.Header.Get("Authorization") != "Bearer controller-secret" {
			t.Error("controller auth missing")
		}
		if r.Method == "GET" {
			_ = json.NewEncoder(w).Encode(map[string]any{"now": current, "all": []string{"original", "node-a", "node-b"}})
			return
		}
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		current = body["name"]
		selected = append(selected, current)
		w.WriteHeader(204)
	}))
	defer controller.Close()
	first, second := New(nil, ""), New(nil, "")
	defer first.Close()
	defer second.Close()
	config := RotationConfig{ControllerURL: controller.URL, Secret: "controller-secret", Group: "group", MaxSwitches: 1}
	if err := first.ConfigureRotation(config); err != nil {
		t.Fatal(err)
	}
	if err := second.ConfigureRotation(config); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	entered := make(chan struct{})
	release := make(chan struct{})
	result := make(chan error, 1)
	go func() {
		result <- first.WithRotation(ctx, func(scope context.Context) error {
			if err := first.NextExit(scope); err != nil {
				return err
			}
			close(entered)
			<-release
			return scope.Err()
		})
	}()
	<-entered
	secondEntered := make(chan struct{})
	secondDone := make(chan error, 1)
	go func() {
		secondDone <- second.WithRotation(context.Background(), func(context.Context) error {
			close(secondEntered)
			mu.Lock()
			defer mu.Unlock()
			if current != "original" {
				return fmt.Errorf("observed another task's exit %s", current)
			}
			return nil
		})
	}()
	select {
	case <-secondEntered:
		t.Fatal("second client entered active shared rotation")
	case <-time.After(25 * time.Millisecond):
	}
	cancel()
	close(release)
	if err := <-result; !errors.Is(err, context.Canceled) {
		t.Fatalf("want cancellation, got %v", err)
	}
	if err := <-secondDone; err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	defer mu.Unlock()
	if current != "original" || len(selected) != 2 || selected[0] != "node-a" || selected[1] != "original" {
		t.Fatalf("selected=%v current=%s", selected, current)
	}
}

func TestRotationRestoreFailureBlocksUntilExplicitRecovery(t *testing.T) {
	var mu sync.Mutex
	current := "original"
	rejectRestore := true
	controller := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		if r.Method == "GET" {
			_ = json.NewEncoder(w).Encode(map[string]any{"now": current, "all": []string{"original", "node-a"}})
			return
		}
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["name"] == "original" && rejectRestore {
			w.WriteHeader(503)
			return
		}
		current = body["name"]
		w.WriteHeader(204)
	}))
	defer controller.Close()
	c := New(nil, "")
	defer c.Close()
	if err := c.ConfigureRotation(RotationConfig{ControllerURL: controller.URL, Group: "g", MaxSwitches: 1}); err != nil {
		t.Fatal(err)
	}
	err := c.WithRotation(context.Background(), func(scope context.Context) error { return c.NextExit(scope) })
	if err == nil {
		t.Fatal("failed restore must be reported")
	}
	called := false
	if err = c.WithRotation(context.Background(), func(context.Context) error { called = true; return nil }); err == nil || called {
		t.Fatal("pending recovery must block subsequent operations")
	}
	mu.Lock()
	rejectRestore = false
	mu.Unlock()
	if err = c.RecoverRotation(context.Background()); err != nil {
		t.Fatal(err)
	}
	if err = c.WithRotation(context.Background(), func(context.Context) error { called = true; return nil }); err != nil || !called {
		t.Fatal("recovered gate should admit operations")
	}
}
