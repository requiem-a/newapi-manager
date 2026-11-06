package server

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestStaticAssetsAndSPARoutes(t *testing.T) {
	s, request := authenticatedServer(t)
	root := filepath.Join(s.DataRoot, "frontend", "dist")
	_ = os.MkdirAll(filepath.Join(root, "assets"), 0755)
	_ = os.WriteFile(filepath.Join(root, "index.html"), []byte("<html>app</html>"), 0600)
	_ = os.WriteFile(filepath.Join(root, "assets", "app.js"), []byte("console.log('app')"), 0600)
	asset := request("GET", "/assets/app.js", nil)
	if asset.Body.String() != "console.log('app')" || !strings.Contains(asset.Header().Get("Content-Type"), "javascript") {
		t.Fatalf("asset: %d %s", asset.Code, asset.Body.String())
	}
	page := request("GET", "/accounts", nil)
	if page.Body.String() != "<html>app</html>" {
		t.Fatal(page.Body.String())
	}
	missing := request("GET", "/assets/missing.js", nil)
	if missing.Code != 404 {
		t.Fatalf("missing asset became index: %d", missing.Code)
	}
}
func TestProxyInfoMatchesShapeWithoutCredentials(t *testing.T) {
	t.Setenv("HTTPS_PROXY", "http://user:private@127.0.0.1:9999")
	_, request := authenticatedServer(t)
	out := request("GET", "/api/system/proxy-info", nil)
	if strings.Contains(out.Body.String(), "private") || !strings.Contains(out.Body.String(), `"has_credentials"`) {
		t.Fatalf("proxy-info: %s", out.Body.String())
	}
}
