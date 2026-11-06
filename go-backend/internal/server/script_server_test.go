package server

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
)

func scriptRequest(t *testing.T, h http.Handler, method, path string, body any, token string) *httptest.ResponseRecorder {
	t.Helper()
	var data []byte
	if body != nil {
		data, _ = json.Marshal(body)
	}
	req := httptest.NewRequest(method, path, bytes.NewReader(data))
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	res := httptest.NewRecorder()
	h.ServeHTTP(res, req)
	return res
}

func TestScriptRegistryHTTPContract(t *testing.T) {
	old := os.Getenv("AUTH_PASSWORD")
	defer os.Setenv("AUTH_PASSWORD", old)
	_ = os.Setenv("AUTH_PASSWORD", "secret")
	s := New(t.TempDir(), "")
	defer s.Close()
	h := s.Handler()
	login := scriptRequest(t, h, http.MethodPost, "/api/login", map[string]string{"username": "admin", "password": "secret"}, "")
	if login.Code != http.StatusOK {
		t.Fatalf("login status = %d", login.Code)
	}
	var loginBody map[string]any
	if err := json.Unmarshal(login.Body.Bytes(), &loginBody); err != nil {
		t.Fatal(err)
	}
	token, _ := loginBody["token"].(string)
	if token == "" {
		t.Fatalf("login body = %s", login.Body.String())
	}
	if got := scriptRequest(t, h, http.MethodGet, "/api/checkin/scripts", nil, token); got.Code != http.StatusBadRequest {
		t.Fatalf("missing site id status = %d", got.Code)
	}
	register := scriptRequest(t, h, http.MethodPost, "/api/checkin/scripts", map[string]any{"site_id": "site-a", "version": "v1", "script": "checkin()"}, token)
	if register.Code != http.StatusOK {
		t.Fatalf("register status = %d body=%s", register.Code, register.Body.String())
	}
	register = scriptRequest(t, h, http.MethodPost, "/api/checkin/scripts", map[string]any{"site_id": "site-a", "version": "v2", "script": "checkin-v2()"}, token)
	if register.Code != http.StatusOK {
		t.Fatalf("second register status = %d body=%s", register.Code, register.Body.String())
	}
	activate := scriptRequest(t, h, http.MethodPost, "/api/checkin/scripts/site-a/activate", map[string]string{"version": "v1"}, token)
	if activate.Code != http.StatusOK {
		t.Fatalf("activate status = %d body=%s", activate.Code, activate.Body.String())
	}
	read := scriptRequest(t, h, http.MethodGet, "/api/checkin/scripts/site-a/versions/v1", nil, token)
	if read.Code != http.StatusOK || !bytes.Contains(read.Body.Bytes(), []byte("checkin()")) {
		t.Fatalf("read status/body = %d %s", read.Code, read.Body.String())
	}
	list := scriptRequest(t, h, http.MethodGet, "/api/checkin/scripts?site_id=site-a", nil, token)
	if list.Code != http.StatusOK || !bytes.Contains(list.Body.Bytes(), []byte(`"active_version":"v1"`)) {
		t.Fatalf("list status/body = %d %s", list.Code, list.Body.String())
	}
	rollback := scriptRequest(t, h, http.MethodPost, "/api/checkin/scripts/site-a/rollback", nil, token)
	if rollback.Code != http.StatusConflict {
		t.Fatalf("rollback without history status = %d body=%s", rollback.Code, rollback.Body.String())
	}
	activate = scriptRequest(t, h, http.MethodPost, "/api/checkin/scripts/site-a/activate/v2", nil, token)
	if activate.Code != http.StatusOK {
		t.Fatalf("path activate status = %d body=%s", activate.Code, activate.Body.String())
	}
	rollback = scriptRequest(t, h, http.MethodPost, "/api/checkin/scripts/site-a/rollback", nil, token)
	if rollback.Code != http.StatusOK || !bytes.Contains(rollback.Body.Bytes(), []byte(`"version":"v1"`)) {
		t.Fatalf("rollback status/body = %d %s", rollback.Code, rollback.Body.String())
	}
}
