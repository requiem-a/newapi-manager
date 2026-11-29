package upstream

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/go-rod/rod/lib/launcher"
	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

func TestSub2APIBrowserLoginKeepsAccountStorageAndCancellationIsolated(t *testing.T) {
	binary, found := launcher.LookPath()
	if !found {
		t.Skip("no installed Chromium-compatible browser")
	}

	type storageObservation struct {
		Marker        string `json:"marker"`
		InitialCookie string `json:"initial_cookie"`
		InitialLocal  string `json:"initial_local"`
		Cookie        string `json:"cookie"`
		Local         string `json:"local"`
	}
	markers := []string{rand.Text(), rand.Text()}
	accounts := []model.Account{
		{Name: "same-name", Auth: "password", Email: "first@example.test", UserID: "11", Password: "fictional-first-password"},
		{Name: "same-name", Auth: "password", Email: "second@example.test", UserID: "22", Password: "fictional-second-password"},
	}
	var fixtureMu sync.Mutex
	observations := make(map[string][]storageObservation)
	complete := make(map[string]bool)
	loginRequests := make(map[string]int)
	profileRequests := make(map[string]int)
	pageLoads := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		switch r.URL.Path {
		case "/login":
			fixtureMu.Lock()
			index := pageLoads
			pageLoads++
			fixtureMu.Unlock()
			if index >= len(markers) {
				w.Header().Set("Content-Type", "text/html")
				_, _ = fmt.Fprint(w, "<html></html>")
				return
			}
			markerJSON, _ := json.Marshal(markers[index])
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = fmt.Fprintf(w, `<html><body><p>Local browser isolation fixture</p><script>
const marker = %s;
const initialCookie = document.cookie;
const initialLocal = localStorage.getItem('isolation-marker') || '';
document.cookie = 'isolation-marker=' + marker + '; Path=/; SameSite=Strict';
localStorage.setItem('isolation-marker', marker);
let finishing = false;
async function tick() {
  await fetch('/storage-observation', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({marker, initial_cookie: initialCookie, initial_local: initialLocal,
      cookie: document.cookie, local: localStorage.getItem('isolation-marker') || ''})
  });
  const response = await fetch('/completion?marker=' + encodeURIComponent(marker));
  const command = await response.json();
  if (command.complete && !finishing) {
    finishing = true;
    const login = await fetch('/api/v1/auth/login?marker=' + encodeURIComponent(marker), {method: 'POST'});
    const session = await login.json();
    const profile = await fetch('/api/v1/auth/me', {headers: {Authorization: 'Bearer ' + session.data.access_token}});
    await profile.json();
  }
  setTimeout(tick, 75);
}
tick();
</script></body></html>`, markerJSON)
		case "/storage-observation":
			var observation storageObservation
			if err := json.NewDecoder(r.Body).Decode(&observation); err != nil {
				http.Error(w, "invalid storage observation", http.StatusBadRequest)
				return
			}
			fixtureMu.Lock()
			observations[observation.Marker] = append(observations[observation.Marker], observation)
			fixtureMu.Unlock()
			w.WriteHeader(http.StatusNoContent)
		case "/completion":
			fixtureMu.Lock()
			shouldComplete := complete[r.URL.Query().Get("marker")]
			fixtureMu.Unlock()
			_ = json.NewEncoder(w).Encode(map[string]bool{"complete": shouldComplete})
		case "/api/v1/auth/login", "/api/v1/auth/me":
			marker := r.URL.Query().Get("marker")
			if r.URL.Path == "/api/v1/auth/me" {
				marker = strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer fixture-access-")
			}
			fixtureMu.Lock()
			if r.URL.Path == "/api/v1/auth/login" {
				loginRequests[marker]++
			} else {
				profileRequests[marker]++
			}
			fixtureMu.Unlock()
			index := -1
			for candidate := range markers {
				if markers[candidate] == marker {
					index = candidate
				}
			}
			if index < 0 {
				http.Error(w, "unknown synthetic browser", http.StatusBadRequest)
				return
			}
			user := map[string]any{"id": 11 * (index + 1), "email": accounts[index].Email}
			if r.URL.Path == "/api/v1/auth/me" {
				if r.Header.Get("Authorization") != "Bearer fixture-access-"+marker {
					t.Error("local identity request used a different browser's synthetic session")
				}
				_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": user})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": map[string]any{
				"access_token": "fixture-access-" + marker, "refresh_token": "fixture-refresh-" + marker,
				"expires_in": 3600, "user": user,
			}})
		case "/favicon.ico":
			w.WriteHeader(http.StatusNoContent)
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	repo := store.New(t.TempDir())
	site := model.Site{ID: "isolated", System: "sub2api", Domain: server.URL, AccountsFile: "isolated_accounts.json"}
	if err := repo.Write(site.AccountsFile, accounts); err != nil {
		t.Fatal(err)
	}
	client := New(repo, "")
	defer client.Close()
	start := func(account model.Account) Sub2APILoginChallenge {
		t.Helper()
		challenge, err := client.startSub2APIBrowserLogin(context.Background(), site, account, binary, true)
		if err != nil || challenge.ID == "" {
			t.Fatalf("start isolated synthetic browser challenge=%#v err=%v", challenge, err)
		}
		return challenge
	}
	waitFor := func(description string, condition func() bool) {
		t.Helper()
		deadline := time.Now().Add(20 * time.Second)
		for time.Now().Before(deadline) {
			if condition() {
				return
			}
			time.Sleep(50 * time.Millisecond)
		}
		t.Fatalf("timed out waiting for %s", description)
	}
	observationCount := func(marker string) int {
		fixtureMu.Lock()
		defer fixtureMu.Unlock()
		return len(observations[marker])
	}

	first := start(accounts[0])
	waitFor("first browser storage report", func() bool { return observationCount(markers[0]) > 0 })
	if repeated := start(accounts[0]); repeated.ID != first.ID {
		t.Fatal("same account configuration opened a new browser challenge")
	}
	second := start(accounts[1])
	if second.ID == first.ID {
		t.Fatal("same-name accounts with different identities shared a browser challenge")
	}
	waitFor("second browser storage report", func() bool { return observationCount(markers[1]) > 0 })
	third := model.Account{Name: "same-name", Auth: "password", Email: "third@example.test", UserID: "33", Password: "fictional-third-password"}
	if _, err := client.startSub2APIBrowserLogin(context.Background(), site, third, binary, true); err == nil {
		t.Fatal("third concurrent browser login exceeded the configured two-browser limit")
	}

	fixtureMu.Lock()
	for _, marker := range markers {
		for _, observation := range observations[marker] {
			if observation.InitialCookie != "" || observation.InitialLocal != "" {
				fixtureMu.Unlock()
				t.Fatal("fresh account browser inherited another browser's Cookie or localStorage")
			}
			if observation.Local != marker || !strings.Contains(observation.Cookie, "isolation-marker="+marker) {
				fixtureMu.Unlock()
				t.Fatal("account browser storage marker changed across isolated profiles")
			}
		}
	}
	if pageLoads != 2 {
		fixtureMu.Unlock()
		t.Fatalf("browser page loads=%d, want two distinct profiles", pageLoads)
	}
	secondBeforeCancellation := len(observations[markers[1]])
	fixtureMu.Unlock()
	if !client.CancelSub2APIBrowserLogin(first.ID) {
		t.Fatal("first browser challenge could not be canceled")
	}
	if _, ok := client.Sub2APIBrowserLoginStatus(first.ID); ok {
		t.Fatal("canceled browser challenge remained active")
	}
	waitFor("second browser to continue after first cancellation", func() bool {
		return observationCount(markers[1]) > secondBeforeCancellation
	})
	fixtureMu.Lock()
	complete[markers[1]] = true
	fixtureMu.Unlock()
	var finalStatus AuthStatus
	t.Cleanup(func() {
		if t.Failed() {
			t.Logf("last second-browser status: %#v", finalStatus)
			fixtureMu.Lock()
			t.Logf("synthetic login requests=%d profile requests=%d", loginRequests[markers[1]], profileRequests[markers[1]])
			fixtureMu.Unlock()
		}
	})
	waitFor("second browser's synthetic login completion", func() bool {
		status, ok := client.Sub2APIBrowserLoginStatus(second.ID)
		finalStatus = status
		if ok && status.Status == AuthStateInvalid {
			t.Fatalf("second browser login ended after cancellation of the first: %#v", status)
		}
		return ok && status.Valid && status.Identity == accounts[1].UserID
	})
	saved, err := repo.Accounts(site)
	if err != nil || len(saved) != 2 {
		t.Fatalf("read synthetic account state after isolated login: %v", err)
	}
	if saved[0].UpstreamSessionToken != "" || saved[0].UpstreamRefreshToken != "" {
		t.Fatal("second browser login wrote credentials into the canceled same-name account")
	}
	if saved[1].UpstreamSessionToken != "fixture-access-"+markers[1] || saved[1].UpstreamRefreshToken != "fixture-refresh-"+markers[1] {
		t.Fatal("second browser's synthetic session was not saved to its own identity")
	}
	thirdChallenge := start(third)
	defer client.CancelSub2APIBrowserLogin(thirdChallenge.ID)
	if status, ok := client.Sub2APIBrowserLoginStatus(second.ID); !ok || !status.Valid {
		t.Fatal("starting another account removed the previous account's completed result")
	}
}
