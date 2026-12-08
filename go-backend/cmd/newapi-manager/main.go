package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"newapi-manager/internal/captchaocr"
	"newapi-manager/internal/server"
	"newapi-manager/internal/upstream"
)

func main() {
	if err := run(); err != nil {
		log.Print(err)
		os.Exit(1)
	}
}
func run() error {
	root := flag.String("data-dir", env("NEWAPI_DATA_DIR", "./data"), "isolated data directory")
	addr := flag.String("addr", env("GO_ADDR", "127.0.0.1:8004"), "listen address")
	static := flag.String("static-dir", "../frontend/dist", "built frontend directory")
	proxy := flag.String("proxy", env("HTTPS_PROXY", ""), "upstream proxy")
	controller := flag.String("mihomo-controller", env("MIHOMO_CONTROLLER", ""), "optional explicit controller URL")
	group := flag.String("mihomo-group", env("MIHOMO_GROUP", ""), "optional selector group")
	ocrURL := flag.String("captcha-ocr-url", env("CAPTCHA_OCR_URL", ""), "optional local captcha OCR service")
	automatic := flag.Bool("automatic", false, "enable scheduled check-ins, usage snapshots, price checks, and saved balance monitoring")
	flag.Parse()
	if os.Getenv("AUTH_PASSWORD") == "" {
		return errors.New("AUTH_PASSWORD must be set")
	}
	if e := os.MkdirAll(filepath.Clean(*root), 0755); e != nil {
		return e
	}
	s, err := server.Open(*root, *proxy)
	if err != nil {
		return err
	}
	defer s.Close()
	if err := importLegacyCheckinEmail(s.Notify); err != nil {
		log.Printf("旧签到邮件设置未导入，%v", err)
	}
	if err := s.Upstream.ConfigureBrowserWorker(os.Getenv("BROWSER_WORKER_URL"), os.Getenv("BROWSER_WORKER_TOKEN")); err != nil {
		return err
	}
	if err := s.ConfigureBrowserDesktop(os.Getenv("BROWSER_DESKTOP_URL")); err != nil {
		return err
	}
	if *ocrURL != "" {
		recognizer, err := captchaocr.New(*ocrURL, os.Getenv("CAPTCHA_OCR_TOKEN"))
		if err != nil {
			return err
		}
		defer recognizer.Close()
		s.Checkin.SetCaptchaRecognizer(recognizer)
		s.Upstream.SetSub2APILoginCaptchaRecognizer(recognizer)
	}
	s.StaticRoot = *static
	if err := s.Upstream.ConfigureRotation(upstream.RotationConfig{ControllerURL: *controller, Group: *group, Secret: os.Getenv("MIHOMO_SECRET")}); err != nil {
		return err
	}
	if err := s.StartSessionMaintenance(); err != nil {
		return fmt.Errorf("start automatic Sub2API session renewal: %w", err)
	}
	listener, err := net.Listen("tcp", *addr)
	if err != nil {
		return err
	}
	defer listener.Close()
	if *automatic {
		if err := s.Start(); err != nil {
			return fmt.Errorf("start automatic tasks: %w", err)
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	log.Printf("Go management backend listening on %s", listener.Addr())
	return serve(ctx, s, listener)
}
func serve(ctx context.Context, s *server.Server, listener net.Listener) error {
	defer s.Close()
	httpServer := &http.Server{Handler: s.Handler(), ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 60 * time.Second, BaseContext: func(net.Listener) context.Context { return ctx }}
	finished := make(chan error, 1)
	go func() { finished <- httpServer.Serve(listener) }()
	select {
	case err := <-finished:
		if errors.Is(err, http.ErrServerClosed) {
			return nil
		}
		return err
	case <-ctx.Done():
		closing := make(chan struct{})
		go func() { s.Close(); close(closing) }()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 35*time.Second)
		defer cancel()
		err := httpServer.Shutdown(shutdownCtx)
		if err != nil {
			_ = httpServer.Close()
		}
		<-closing
		return err
	}
}
func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}
