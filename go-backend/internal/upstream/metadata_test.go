package upstream

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"newapi-manager/internal/model"
)

func TestAutoProbeDiscoversSub2APICheckinFromPublicMenu(t *testing.T) {
	paths := []string{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.URL.Path)
		if r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" || r.Method != http.MethodGet {
			t.Error("probe must use public read requests")
		}
		if r.URL.Path == "/api/status" {
			fmt.Fprint(w, `<html>Sub2API</html>`)
			return
		}
		if r.URL.Path != "/api/v1/settings/public" {
			t.Errorf("unexpected probe path %s", r.URL.Path)
		}
		fmt.Fprint(w, `{"code":0,"data":{"registration_enabled":true,"site_name":"Fixture","custom_menu_items":[{"id":"daily-checkin","label":"每日签到","visibility":"user","url":"https://untrusted.example/checkin/"}]}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, err := c.ProbeSiteMetadata(context.Background(), model.Site{System: "auto", Domain: srv.URL})
	info, _ := out["info"].(map[string]any)
	discovery, _ := info["checkin_discovery"].(map[string]any)
	if err != nil || out["success"] != true || info["system"] != "sub2api" || info["quota_per_unit"] != 1 || discovery["state"] != "found" || discovery["provider"] != "manual" || discovery["url"] != srv.URL+"/custom/daily-checkin" {
		t.Fatalf("probe=%#v err=%v", out, err)
	}
	if len(paths) != 2 {
		t.Fatalf("probe requested %d paths", len(paths))
	}
	encoded, _ := json.Marshal(out)
	if strings.Contains(string(encoded), "untrusted.example") {
		t.Fatal("probe exposed embedded content target")
	}
}

func TestSub2APICheckinDiscoveryDoesNotGuessMissingOrAmbiguousMenus(t *testing.T) {
	for name, data := range map[string]map[string]any{
		"missing":       {},
		"disabled":      {"custom_menu_items": []any{map[string]any{"id": "checkin", "enabled": false}}},
		"admin":         {"custom_menu_items": []any{map[string]any{"id": "checkin", "visibility": "admin"}}},
		"unsafe-id":     {"custom_menu_items": []any{map[string]any{"id": "../checkin"}}},
		"invalid-shape": {"custom_menu_items": "checkin"},
		"ambiguous":     {"custom_menu_items": []any{map[string]any{"id": "daily-checkin"}, map[string]any{"id": "checkin"}}},
	} {
		t.Run(name, func(t *testing.T) {
			out := discoverSubCheckin(model.Site{Domain: "https://site.example"}, data)
			if out["state"] == "found" || out["provider"] != "none" || out["url"] != nil {
				t.Fatalf("guessed check-in from invalid evidence: %#v", out)
			}
		})
	}
}

func TestAutoProbeKeepsNewAPICapabilityAndDoesNotContactSecondProtocol(t *testing.T) {
	requests := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests++
		fmt.Fprint(w, `{"success":true,"data":{"version":"v1","checkin_enabled":true}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, err := c.ProbeSiteMetadata(context.Background(), model.Site{System: "auto", Domain: srv.URL})
	info, _ := out["info"].(map[string]any)
	discovery, _ := info["checkin_discovery"].(map[string]any)
	if err != nil || out["success"] != true || info["system"] != "newapi" || discovery["provider"] != "newapi" || discovery["state"] != "found" || requests != 1 {
		t.Fatalf("probe=%#v requests=%d err=%v", out, requests, err)
	}
}

func TestProbeSiteMetadataReturnsManagementContract(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/status" || r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
			t.Error("metadata probe sent credentials or used wrong path")
		}
		fmt.Fprint(w, `{"success":true,"data":{"version":"v1","system_name":"Demo","checkin_enabled":true,"turnstile_check":true,"quota_per_unit":1000}}`)
	}))
	defer srv.Close()
	c := New(nil, "")
	defer c.Close()
	out, err := c.ProbeSiteMetadata(context.Background(), model.Site{Domain: srv.URL, StatusPath: "/status"})
	info, _ := out["info"].(map[string]any)
	if err != nil || out["success"] != true || info["version"] != "v1" || info["system_name"] != "Demo" || info["checkin_enabled"] != true || info["turnstile_check"] != true || info["quota_per_unit"] != float64(1000) {
		t.Fatalf("metadata=%#v err=%v", out, err)
	}
}

func TestRotationStatusIsLocalAndContainsNoCredentials(t *testing.T) {
	c := New(nil, "")
	defer c.Close()
	if c.RotationStatus()["enabled"] != false {
		t.Fatal("unconfigured rotation enabled")
	}
	if err := c.ConfigureRotation(RotationConfig{ControllerURL: "http://127.0.0.1:1", Group: "g", Secret: "secret"}); err != nil {
		t.Fatal(err)
	}
	out := c.RotationStatus()
	if out["enabled"] != true || out["group"] != "g" || out["restore_pending"] != false {
		t.Fatalf("status=%#v", out)
	}
	if out["secret"] != nil || out["controller"] != nil {
		t.Fatal("controller credentials exposed")
	}
}
