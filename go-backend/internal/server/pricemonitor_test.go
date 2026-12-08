package server

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
	"newapi-manager/internal/pricemonitor"
)

func TestPriceMonitorManagementAndSharedWebhook(t *testing.T) {
	var multiplier atomic.Int32
	multiplier.Store(1)
	quotes := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/pricing" {
			t.Errorf("unexpected upstream path %s", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
			return
		}
		_, _ = fmt.Fprintf(w, `{"success":true,"data":[{"model_name":"gpt-fixture","quota_type":0,"model_ratio":1,"enable_groups":["normal"]}],"group_ratio":{"normal":%d}}`, multiplier.Load())
	}))
	defer quotes.Close()
	messages := make(chan notify.Message, 2)
	webhook := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var message notify.Message
		if err := json.NewDecoder(r.Body).Decode(&message); err != nil {
			t.Error(err)
		}
		messages <- message
		w.WriteHeader(http.StatusNoContent)
	}))
	defer webhook.Close()
	s, request := authenticatedServer(t)
	if err := s.Repo.Write("newapi_sites.json", []model.Site{{ID: "demo", Label: "Demo", Domain: quotes.URL}}); err != nil {
		t.Fatal(err)
	}

	post := func(path string, body any) {
		t.Helper()
		out := request(http.MethodPost, path, body)
		if out.Code != http.StatusOK || !strings.Contains(out.Body.String(), `"success":true`) {
			t.Fatalf("%s: %d %s", path, out.Code, out.Body.String())
		}
	}
	for _, path := range []string{"/api/pricing/monitor", "/api/notify/settings"} {
		anon := httptest.NewRecorder()
		s.Handler().ServeHTTP(anon, httptest.NewRequest(http.MethodGet, path, nil))
		if anon.Code != http.StatusUnauthorized {
			t.Fatalf("%s returned %d without a login", path, anon.Code)
		}
	}
	post("/api/pricing/monitor/site", map[string]any{"site_id": "demo", "enabled": true})
	post("/api/pricing/monitor/settings", pricemonitor.Settings{IntervalHours: 12, Keywords: []string{"GPT"}})
	post("/api/notify/settings", notify.Update{Webhook: &notify.WebhookConfig{Enabled: true, URL: webhook.URL}})
	post("/api/notify/test", nil)
	if settings := request(http.MethodGet, "/api/notify/settings", nil).Body.String(); strings.Contains(settings, webhook.URL) || !strings.Contains(settings, `"has_url":true`) {
		t.Fatalf("invalid saved webhook visibility: %s", settings)
	}
	waitForRun := func() pricemonitor.Status {
		t.Helper()
		deadline := time.Now().Add(3 * time.Second)
		for time.Now().Before(deadline) {
			out := request(http.MethodGet, "/api/pricing/monitor", nil)
			var result struct {
				Success bool                `json:"success"`
				Data    pricemonitor.Status `json:"data"`
			}
			if err := json.Unmarshal(out.Body.Bytes(), &result); err != nil || !result.Success {
				t.Fatalf("monitor status: %s", out.Body.String())
			}
			if !result.Data.Running && result.Data.LastAt != nil {
				return result.Data
			}
			time.Sleep(10 * time.Millisecond)
		}
		t.Fatal("the requested price check did not finish")
		return pricemonitor.Status{}
	}
	post("/api/pricing/monitor/run", nil)
	first := waitForRun()
	if first.IntervalHours != 12 || len(first.Sites) != 1 || first.Sites[0].Scope != "public" || len(first.Changes) != 0 {
		t.Fatalf("initial monitor status: %+v", first)
	}
	multiplier.Store(2)
	post("/api/pricing/monitor/run", nil)
	second := waitForRun()
	if len(second.Changes) != 1 || second.Changes[0].Kind != "multiplier_changed" || second.Changes[0].After != "默认倍率 2" {
		t.Fatalf("changed monitor status: %+v", second)
	}
	for _, phrase := range []string{"测试", "默认倍率 2"} {
		select {
		case message := <-messages:
			if !strings.Contains(message.Subject+message.Body, phrase) {
				t.Fatalf("unexpected webhook message: %+v", message)
			}
		case <-time.After(time.Second):
			t.Fatalf("no webhook message for %q", phrase)
		}
	}
	s.Close()
	reopened := New(s.DataRoot, "")
	defer reopened.Close()
	persisted, err := reopened.PriceMonitor.Status()
	if err != nil || len(persisted.Changes) != 1 || persisted.IntervalHours != 12 || persisted.LastAt == nil {
		t.Fatalf("price monitor settings/history were not restored: %+v, %v", persisted, err)
	}
	if err := reopened.Notify.Test(t.Context()); err != nil {
		t.Fatalf("saved webhook did not work after restart: %v", err)
	}
}
