package scheduler

import (
	"context"
	"sync"
	"time"
)

// Scheduler owns recurring task handles in memory. Management services own
// their settings and restore schedules explicitly after a restart.
type Scheduler struct {
	opMu   sync.Mutex
	mu     sync.Mutex
	tasks  map[string]*task
	closed bool
}

type task struct {
	cancel context.CancelFunc
	done   chan struct{}
}

func New() *Scheduler {
	return &Scheduler{tasks: make(map[string]*task)}
}

func (s *Scheduler) Start(name string, interval time.Duration, fn func(context.Context)) error {
	if interval <= 0 {
		interval = time.Hour
	}
	return s.StartAfter(name, func() time.Duration { return interval }, fn)
}

// StartAfter recalculates the next delay after each completed callback.
// Replacing a named task waits for the old callback before starting the new one.
func (s *Scheduler) StartAfter(name string, delay func() time.Duration, fn func(context.Context)) error {
	s.opMu.Lock()
	defer s.opMu.Unlock()
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return context.Canceled
	}
	old := s.tasks[name]
	s.mu.Unlock()
	if old != nil {
		old.cancel()
		<-old.done
	}
	ctx, cancel := context.WithCancel(context.Background())
	task := &task{cancel: cancel, done: make(chan struct{})}
	s.mu.Lock()
	s.tasks[name] = task
	s.mu.Unlock()
	go func() {
		defer func() {
			s.mu.Lock()
			if s.tasks[name] == task {
				delete(s.tasks, name)
			}
			close(task.done)
			s.mu.Unlock()
		}()
		for {
			d := delay()
			if d <= 0 {
				d = time.Millisecond
			}
			t := time.NewTimer(d)
			select {
			case <-ctx.Done():
				t.Stop()
				return
			case <-t.C:
				if ctx.Err() != nil {
					return
				}
				fn(ctx)
			}
		}
	}()
	return nil
}

func (s *Scheduler) Stop(name string) {
	s.opMu.Lock()
	defer s.opMu.Unlock()
	s.mu.Lock()
	task := s.tasks[name]
	s.mu.Unlock()
	if task != nil {
		task.cancel()
		<-task.done
	}
}

func (s *Scheduler) Shutdown() {
	s.opMu.Lock()
	defer s.opMu.Unlock()
	s.mu.Lock()
	s.closed = true
	tasks := make([]*task, 0, len(s.tasks))
	for _, task := range s.tasks {
		task.cancel()
		tasks = append(tasks, task)
	}
	s.mu.Unlock()
	for _, task := range tasks {
		<-task.done
	}
}

func (s *Scheduler) Running(name string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.tasks[name] != nil
}
