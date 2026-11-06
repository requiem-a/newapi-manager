package upstream

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"newapi-manager/internal/model"
)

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
