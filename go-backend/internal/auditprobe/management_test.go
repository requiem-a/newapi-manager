package auditprobe

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"newapi-manager/internal/server"
)

func fixture(t *testing.T) (*server.Server, func(string, string, string) map[string]any) {
	t.Helper()
	t.Setenv("AUTH_USERNAME", "audit")
	t.Setenv("AUTH_PASSWORD", "fictional")
	s := server.New(t.TempDir(), "")
	t.Cleanup(s.Close)
	if err := s.Repo.Write("newapi_sites.json", []map[string]any{{"id": "demo", "label": "Demo", "domain": "https://isolated.invalid", "auto_checkin": false, "use_proxy": false}}); err != nil {
		t.Fatal(err)
	}
	if err := s.Repo.Write("demo_accounts.json", []map[string]any{{"name": "a", "auth": "token", "user_id": "42", "access_token": "fictional", "disabled": false}}); err != nil {
		t.Fatal(err)
	}
	token, _ := s.Auth.Login("audit", "fictional")
	h := s.Handler()
	return s, func(method, path, body string) map[string]any {
		t.Helper()
		req := httptest.NewRequest(method, path, bytes.NewBufferString(body))
		req.Header.Set("Authorization", "Bearer "+token)
		res := httptest.NewRecorder()
		h.ServeHTTP(res, req)
		var out map[string]any
		if err := json.Unmarshal(res.Body.Bytes(), &out); err != nil {
			t.Fatalf("invalid HTTP result: %d %s", res.Code, res.Body.String())
		}
		return out
	}
}

func TestNullConfigMustNotEraseSavedAccounts(t *testing.T) {
	s, request := fixture(t)
	original := []byte(`{"accounts":[{"name":"saved","api_user":"7","cookies":{"session":"fictional"}}]}`)
	path := filepath.Join(s.DataRoot, "saved_config.json")
	if err := os.WriteFile(path, original, 0600); err != nil {
		t.Fatal(err)
	}
	out := request(http.MethodPost, "/api/config", "null")
	got, _ := os.ReadFile(path)
	if out["success"] == true || !bytes.Equal(got, original) {
		t.Fatalf("null config accepted and replaced saved accounts: success=%v disk=%s", out["success"], got)
	}
}

func TestNullHealthDocumentMustNotPanicQuery(t *testing.T) {
	s, request := fixture(t)
	if err := s.Repo.Write("demo_accounts.json", []any{}); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(s.DataRoot, "newapi_health.json"), []byte("null"), 0600); err != nil {
		t.Fatal(err)
	}
	defer func() {
		if p := recover(); p != nil {
			t.Errorf("query panicked on valid JSON null: %v", p)
		}
	}()
	out := request(http.MethodPost, "/api/site/demo/query", "{}")
	if out["success"] == true {
		t.Fatal("null persisted object must be diagnosed before rewriting")
	}
}

func TestCheckinConfirmMustNotOverwriteCorruptState(t *testing.T) {
	s, request := fixture(t)
	path := filepath.Join(s.DataRoot, "demo_checkin_state.json")
	original := []byte(`{"date":"preserve-me",broken`)
	if err := os.WriteFile(path, original, 0600); err != nil {
		t.Fatal(err)
	}
	out := request(http.MethodPost, "/api/site/demo/checkin/confirm", `{"confirmed":[]}`)
	got, _ := os.ReadFile(path)
	if out["success"] == true || !bytes.Equal(got, original) {
		t.Fatalf("corrupt state silently replaced: success=%v disk=%s", out["success"], got)
	}
}

func TestDisabledAccountCannotReceiveBrowserConfirmation(t *testing.T) {
	s, request := fixture(t)
	if err := s.Repo.Write("demo_accounts.json", []map[string]any{{"name": "a", "auth": "token", "user_id": "42", "access_token": "fictional", "disabled": true}}); err != nil {
		t.Fatal(err)
	}
	body, _ := json.Marshal(map[string]any{"confirmed": []map[string]any{{"name": "a", "auth": "token", "user_id": "42", "status": "signed", "checked_at": time.Now().Unix()}}})
	out := request(http.MethodPost, "/api/site/demo/checkin/confirm", string(body))
	if out["accepted"] != float64(0) {
		t.Fatalf("disabled account accepted: %#v", out)
	}
}
