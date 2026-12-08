package usage

import (
	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestHistorySnapshotCannotMutateBaseline(t *testing.T) {
	r := store.New(t.TempDir())
	s := New(r)
	s.Record("a", "same", 5, 10, "public")
	s.Record("b", "same", 8, 12, "paid")
	s.Record("a", "same", 7, 9, "public")
	snapshot := s.History()["history"].(map[string]map[string]any)
	day := time.Now().Format("2006-01-02")
	snapshot[day]["a:same"].(map[string]any)["used0"] = 99.0
	if s.Today()["baseline"].(map[string]any)["a:same"] != 5.0 {
		t.Fatal("history aliases live baseline")
	}
	if err := s.Flush(); err != nil {
		t.Fatal(err)
	}
	restored := New(r)
	if restored.Today()["baseline"].(map[string]any)["b:same"] != 8.0 {
		t.Fatal("same names crossed sites")
	}
}

func TestCorruptUsageIsReportedAndNeverOverwritten(t *testing.T) {
	r := store.New(t.TempDir())
	path := filepath.Join(r.Root, "daily_usage.json")
	broken := []byte(`{"2026-01-01":`)
	if err := os.WriteFile(path, broken, 0600); err != nil {
		t.Fatal(err)
	}
	s := New(r)
	s.Record("a", "x", 1, 2, "public")
	if err := s.Flush(); err == nil {
		t.Fatal("corrupt usage file was silently replaced")
	}
	got, _ := os.ReadFile(path)
	if string(got) != string(broken) {
		t.Fatal("corrupt usage bytes changed")
	}
	if s.Today()["success"] != false || s.History()["success"] != false {
		t.Fatal("corrupt usage was presented as empty success")
	}
}

func TestUsageViewsExcludeDisabledObjectsWithoutDeletingHistory(t *testing.T) {
	r := store.New(t.TempDir())
	if err := r.Write("newapi_sites.json", []model.Site{{ID: "off", Disabled: true}, {ID: "on"}}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("accounts/off.json", []model.Account{{Name: "a"}}); err != nil {
		t.Fatal(err)
	}
	if err := r.Write("accounts/on.json", []model.Account{{Name: "a", Disabled: true}, {Name: "b"}}); err != nil {
		t.Fatal(err)
	}
	s := New(r)
	s.Record("off", "a", 1, 2, "public")
	s.Record("on", "a", 3, 4, "public")
	s.Record("on", "b", 5, 6, "public")
	base := s.Today()["baseline"].(map[string]any)
	if len(base) != 1 || base["on:b"] != 5.0 {
		t.Fatalf("disabled usage leaked into totals: %#v", base)
	}
	day := time.Now().Format("2006-01-02")
	history := s.History()["history"].(map[string]map[string]any)
	if len(history[day]) != 1 {
		t.Fatalf("disabled history leaked: %#v", history)
	}
	if err := s.Flush(); err != nil {
		t.Fatal(err)
	}
	var disk map[string]map[string]any
	if err := r.Read("daily_usage.json", &disk); err != nil {
		t.Fatal(err)
	}
	if len(disk[day]) != 3 {
		t.Fatal("visibility filtering deleted historical observations")
	}
}
func TestTrimRemovesOldCalendarDates(t *testing.T) {
	r := store.New(t.TempDir())
	old := time.Now().AddDate(0, 0, -100).Format("2006-01-02")
	_ = r.Write("daily_usage.json", map[string]any{old: map[string]any{"a:x": map[string]any{"used": 1}}})
	s := New(r)
	s.Record("a", "x", 2, 3, "public")
	if _, ok := s.History()["history"].(map[string]map[string]any)[old]; ok {
		t.Fatal("calendar-expired date retained")
	}
}
func TestLegacyBaselineFallsBackToUsed(t *testing.T) {
	r := store.New(t.TempDir())
	day := time.Now().Format("2006-01-02")
	_ = r.Write("daily_usage.json", map[string]any{day: map[string]any{"a:x": map[string]any{"used": 3}}})
	if New(r).Today()["baseline"].(map[string]any)["a:x"] != 3.0 {
		t.Fatal("legacy baseline missing")
	}
}

func TestUnspecifiedTierDoesNotDisableFrontendFallback(t *testing.T) {
	r := store.New(t.TempDir())
	s := New(r)
	s.Record("anyrouter", "legacy", 1, 2, "")
	s.Record("paid-site", "retained", 3, 4, "paid")
	s.Record("paid-site", "retained", 5, 6, "")
	s.Record("paid-site", "retained", 6, 7, "unsupported")
	if err := s.Flush(); err != nil {
		t.Fatal(err)
	}
	var disk map[string]map[string]any
	if err := r.Read("daily_usage.json", &disk); err != nil {
		t.Fatal(err)
	}
	day := disk[time.Now().Format("2006-01-02")]
	if _, exists := day["anyrouter:legacy"].(map[string]any)["tier"]; exists {
		t.Fatal("unspecified tier must be omitted for frontend fallback")
	}
	paid := day["paid-site:retained"].(map[string]any)
	if paid["tier"] != "paid" || paid["used0"] != 3.0 {
		t.Fatalf("missing tier overwrote existing classification/baseline: %#v", paid)
	}
}

func TestHistoryOmitsExistingInvalidTierWithoutMutatingData(t *testing.T) {
	r := store.New(t.TempDir())
	date := time.Now().Format("2006-01-02")
	if err := r.Write("daily_usage.json", map[string]any{date: map[string]any{
		"a:empty":   map[string]any{"used": 1, "quota": 2, "tier": ""},
		"a:invalid": map[string]any{"used": 1, "quota": 2, "tier": "unsupported"},
		"a:paid":    map[string]any{"used": 1, "quota": 2, "tier": "paid"},
	}}); err != nil {
		t.Fatal(err)
	}
	s := New(r)
	history := s.History()["history"].(map[string]map[string]any)
	for _, key := range []string{"a:empty", "a:invalid"} {
		if _, exists := history[date][key].(map[string]any)["tier"]; exists {
			t.Fatalf("unsafe tier reached frontend: %s", key)
		}
	}
	if history[date]["a:paid"].(map[string]any)["tier"] != "paid" {
		t.Fatal("valid tier was removed")
	}
	if s.data[date]["a:empty"].(map[string]any)["tier"] != "" {
		t.Fatal("history serialization mutated cached data")
	}
}
