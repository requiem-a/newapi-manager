package upstream

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"newapi-manager/internal/model"
)

func TestSub2APIKeyProbeDoesNotFollowRedirectOrAcceptHTML(t *testing.T) {
	var targetRequests atomic.Int32
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		targetRequests.Add(1)
	}))
	defer target.Close()
	origin := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1/sub2api/billing" {
			http.Redirect(w, r, target.URL, http.StatusFound)
			return
		}
		w.Header().Set("Content-Type", "text/html")
		_, _ = w.Write([]byte("<html>model gateway</html>"))
	}))
	defer origin.Close()
	client := New(nil, "")
	defer client.Close()
	// The probe must keep its no-redirect rule even with an injected HTTP client.
	client.SetHTTPClient(origin.Client())
	list := KeyList{Rows: []any{map[string]any{"status": 1, "key": "fictional-probe-key"}}}
	got := client.ProbeSub2APIKey(context.Background(), model.Site{Domain: origin.URL, System: "sub2api"}, list)
	if got.State != "unavailable" || got.Billing.Error == "" || got.Models.Error == "" || targetRequests.Load() != 0 {
		t.Fatalf("redirect or HTML accepted: state=%q target=%d", got.State, targetRequests.Load())
	}
}
