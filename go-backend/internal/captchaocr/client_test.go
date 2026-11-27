package captchaocr

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"image"
	"image/png"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func testImage() string {
	var b bytes.Buffer
	_ = png.Encode(&b, image.NewRGBA(image.Rect(0, 0, 120, 40)))
	return "data:image/png;base64," + base64.StdEncoding.EncodeToString(b.Bytes())
}

func TestImageOnlyContractAndFailureBoundaries(t *testing.T) {
	var calls atomic.Int32
	mode := "success"
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Method != "POST" || r.URL.Path != "/recognize" || r.Header.Get("Authorization") != "Bearer fictional-ocr-service-token" || r.Header.Get("Cookie") != "" {
			t.Error("wrong OCR request")
		}
		var payload map[string]any
		if json.NewDecoder(r.Body).Decode(&payload) != nil || len(payload) != 1 || payload["image"] != testImage() {
			t.Fatal("non-image data sent to recognizer")
		}
		switch mode {
		case "success":
			json.NewEncoder(w).Encode(Result{Status: "recognized", Text: "a2B8", Confidence: .95, Engine: "fixture"})
		case "low":
			json.NewEncoder(w).Encode(Result{Status: "recognized", Text: "a2B8", Confidence: .1})
		case "redirect":
			w.Header().Set("Location", "/other")
			w.WriteHeader(302)
		case "delay":
			time.Sleep(100 * time.Millisecond)
			w.Write([]byte(`{}`))
		case "large":
			w.Write([]byte(strings.Repeat("x", 4097)))
		case "bad":
			w.Write([]byte(`{"status":"recognized","text":"<script>","confidence":1}`))
		case "error":
			w.WriteHeader(500)
			w.Write([]byte("private failure details"))
		}
	}))
	defer fake.Close()
	client, err := New(fake.URL, "fictional-ocr-service-token")
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	for _, m := range []string{"success", "low", "redirect", "large", "bad", "error", "delay"} {
		mode = m
		ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
		out, err := client.Recognize(ctx, testImage())
		cancel()
		if m == "success" {
			if err != nil || out.Text != "a2B8" {
				t.Fatal(out, err)
			}
		} else if m == "low" {
			if err != nil || out.Status != "needs_review" {
				t.Fatal(out, err)
			}
		} else if err == nil {
			t.Errorf("%s accepted", m)
		}
	}
	before := calls.Load()
	for _, data := range []string{"https://external.invalid/x.png", "data:image/svg+xml;base64,abcd", "data:image/png;base64,abcd"} {
		if _, err := client.Recognize(context.Background(), data); err == nil {
			t.Error("invalid image accepted")
		}
	}
	if calls.Load() != before || before != 7 {
		t.Fatal("invalid images or redirects made extra requests", calls.Load())
	}
}

func TestOCRConfigurationRejectsPublicOrAmbiguousDestinations(t *testing.T) {
	for _, url := range []string{"https://ocr.example", "http://8.8.8.8", "http://127.0.0.1/anything", "http://user@127.0.0.1", "http://127.0.0.1?token=secret"} {
		if _, err := New(url, "fictional-ocr-service-token"); err == nil {
			t.Errorf("accepted %s", url)
		}
	}
	for _, url := range []string{"http://127.0.0.1:8017", "http://[::1]:8017", "http://host.docker.internal:8017", "http://captcha-ocr:8017"} {
		c, err := New(url, "fictional-ocr-service-token")
		if err != nil {
			t.Fatal(err)
		}
		c.Close()
	}
}
