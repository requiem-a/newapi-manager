package scheduler

import (
	"context"
	"sync/atomic"
	"testing"
	"time"
)

func TestStopWaitsForCallback(t *testing.T) {
	s := New(nil)
	entered, release := make(chan struct{}), make(chan struct{})
	if err := s.Start("one", time.Millisecond, func(ctx context.Context) { close(entered); <-ctx.Done(); <-release }); err != nil {
		t.Fatal(err)
	}
	<-entered
	done := make(chan struct{})
	go func() { s.Stop("one"); close(done) }()
	select {
	case <-done:
		close(release)
		t.Fatal("Stop returned before callback finished")
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	<-done
	if s.Running("one") {
		t.Fatal("stopped task remains running")
	}
}

func TestShutdownWaitsAndRejectsStart(t *testing.T) {
	s := New(nil)
	entered, release := make(chan struct{}), make(chan struct{})
	_ = s.Start("one", time.Millisecond, func(ctx context.Context) { close(entered); <-ctx.Done(); <-release })
	<-entered
	done := make(chan struct{})
	go func() { s.Shutdown(); close(done) }()
	select {
	case <-done:
		close(release)
		t.Fatal("Shutdown returned before callback finished")
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	<-done
	if err := s.Start("two", time.Millisecond, func(context.Context) {}); err == nil {
		t.Fatal("closed scheduler accepted a task")
	}
}

func TestReplacementDoesNotOverlapOldCallback(t *testing.T) {
	s := New(nil)
	defer s.Shutdown()
	entered, release, replaced := make(chan struct{}), make(chan struct{}), make(chan struct{})
	var active atomic.Int32
	var overlap atomic.Bool
	_ = s.Start("daily", time.Millisecond, func(ctx context.Context) { active.Add(1); close(entered); <-ctx.Done(); <-release; active.Add(-1) })
	<-entered
	go func() {
		_ = s.Start("daily", time.Millisecond, func(context.Context) {
			if active.Load() != 0 {
				overlap.Store(true)
			}
		})
		close(replaced)
	}()
	select {
	case <-replaced:
		close(release)
		t.Fatal("replacement returned before old worker ended")
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	<-replaced
	time.Sleep(5 * time.Millisecond)
	if overlap.Load() {
		t.Fatal("replacement ran concurrently with old callback")
	}
}
