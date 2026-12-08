package checkin

import (
	"context"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

func TestManualSiteCheckinNeedsExplicitDatedConfirmation(t *testing.T) {
	site := model.Site{ID: "manual", System: "sub2api", CheckinProvider: "manual", CheckinURL: "https://example.invalid/custom/checkin", AccountsFile: "accounts/manual.json", AutoCheckin: true}
	a := model.Account{Name: "a", Auth: "session", UserID: "7", UpstreamSessionToken: "fixture"}
	repo := testRepo(t, site, []model.Account{a})
	client := upstream.New(repo, "")
	defer client.Close()
	svc := New(repo, client)
	defer svc.Close()
	if err := svc.Providers().Register(&fakeProvider{id: "manual", result: Result{Status: statusManual, Message: "请在原站完成签到后确认"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := svc.Start(site.ID, "fast"); err != nil {
		t.Fatal(err)
	}
	st := waitState(t, svc, site.ID, statusManual)
	if st["signed"] != 0 {
		t.Fatal("opening/manual handoff became success")
	}
	if targets, err := svc.automaticTargets(); err != nil || len(targets) != 0 {
		t.Fatalf("manual site scheduled: %v %v", targets, err)
	}
	wrong := svc.Confirm(site.ID, []model.Confirmation{{Name: "a", Auth: "session", UserID: "7", Status: "signed", CheckedAt: float64(time.Now().AddDate(0, 0, -1).Unix())}})
	if wrong["accepted"] != 0 {
		t.Fatal("accepted yesterday")
	}
	good := svc.Confirm(site.ID, []model.Confirmation{{Name: "a", Auth: "session", UserID: "7", Status: "signed", CheckedAt: float64(time.Now().Unix())}})
	if good["accepted"] != 1 {
		t.Fatal(good)
	}
	rec := svc.Status(site.ID)["accounts"].(map[string]any)["a"].(map[string]any)
	if rec["confirmation_source"] != "user" {
		t.Fatal(rec)
	}
	out, err := svc.Sync(context.Background(), site.ID, nil)
	if err != nil || out["checked_in"] != 1 {
		t.Fatalf("sync lost manual confirmation: %v %v", out, err)
	}
	result := out["results"].([]map[string]any)[0]
	if result["verified"] != false || result["confirmation_source"] != "user" {
		t.Fatal("manual confirmation was represented as upstream verification")
	}
	a.UserID = "8"
	_ = repo.Write(site.AccountsFile, []model.Account{a})
	if svc.Status(site.ID)["signed"] != 0 {
		t.Fatal("replacement user inherited manual confirmation")
	}
}
