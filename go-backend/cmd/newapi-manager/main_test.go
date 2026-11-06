package main

import (
	"context"
	"net"
	"net/http"
	"newapi-manager/internal/server"
	"testing"
	"time"
)

func TestServeStopsOnCancellationAndClosesApplication(t *testing.T) {
	t.Setenv("AUTH_PASSWORD", "fictional")
	s := server.New(t.TempDir(), "")
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- serve(ctx, s, listener) }()
	client := &http.Client{Transport: &http.Transport{Proxy: nil}, Timeout: time.Second}
	resp, err := client.Get("http://" + listener.Addr().String() + "/api/check-auth")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("server did not shut down")
	}
	if _, err := client.Get("http://" + listener.Addr().String() + "/api/check-auth"); err == nil {
		t.Fatal("listener still open")
	}
}
