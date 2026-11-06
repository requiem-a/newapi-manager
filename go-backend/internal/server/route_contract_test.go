package server

import (
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

func TestPythonManagementRouteMethodsAreRecognized(t *testing.T) {
	source, err := os.ReadFile(filepath.Join("..", "..", "..", "balance_server.py"))
	if err != nil {
		t.Fatal(err)
	}
	pattern := regexp.MustCompile(`_route\('(get|post)', '(/api/[^']+)'`)
	s, request := authenticatedServer(t)
	s.Upstream.SetHTTPClient(&http.Client{Transport: offlineTransport{}})
	for _, match := range pattern.FindAllStringSubmatch(string(source), -1) {
		path := strings.ReplaceAll(match[2], "{site_id}", "gorouter")
		out := request("PUT", path, nil)
		if out.Code != 405 {
			t.Errorf("Python %s %s not covered by Go method contract: PUT=%d", match[1], path, out.Code)
		}
	}
}
