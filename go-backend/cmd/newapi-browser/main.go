package main

import (
	"log"
	"net/http"
	"os"
	"time"

	"github.com/go-rod/rod/lib/launcher"
	"newapi-manager/internal/browserworker"
)

func main() {
	binary, found := launcher.LookPath()
	if !found {
		log.Fatal("Chromium is required by the browser worker")
	}
	handler, err := browserworker.Handler(os.Getenv("BROWSER_WORKER_TOKEN"), binary, os.Getenv("BROWSER_UPSTREAM_PROXY"))
	if err != nil {
		log.Fatal(err)
	}
	addr := os.Getenv("BROWSER_WORKER_ADDR")
	if addr == "" {
		addr = "127.0.0.1:7317"
	}
	server := &http.Server{Addr: addr, Handler: handler, ReadHeaderTimeout: 5 * time.Second}
	log.Fatal(server.ListenAndServe())
}
