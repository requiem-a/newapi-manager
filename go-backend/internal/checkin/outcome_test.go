package checkin

import (
	"context"
	"errors"
	"testing"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type outcomeProvider struct {
	result map[string]any
	err    error
}

func (p outcomeProvider) Name() string { return "newapi" }
func (p outcomeProvider) Checkin(context.Context, model.Site, model.Account, string) (map[string]any, error) {
	return cloneMap(p.result), p.err
}
func (p outcomeProvider) Probe(context.Context, model.Site) (map[string]any, error) {
	return map[string]any{"enabled": false}, nil
}
func (p outcomeProvider) Info(context.Context, model.Site, model.Account) (map[string]any, error) {
	return nil, errors.New("unexpected info request")
}

func TestExecutionPathsPersistSameOutcome(t *testing.T) {
	cases := []struct {
		name            string
		result          map[string]any
		err             error
		status, message string
	}{
		{"browser", map[string]any{"requires_browser": true}, nil, statusManual, "需要浏览器验证"},
		{"turnstile", map[string]any{"needs_turnstile": true}, nil, statusManual, "需要浏览器验证"},
		{"blocked", map[string]any{"turnstile_blocked": true}, nil, statusManual, "需要浏览器验证"},
		{"manual", map[string]any{"status": "manual", "message": "请验证"}, nil, statusManual, "请验证"},
		{"signed", map[string]any{"success": true, "requires_browser": true, "quota": 1, "used": 2}, nil, statusSigned, "签到成功"},
		{"already", map[string]any{"success": true, "already_signed": true}, nil, statusAlready, "今日已签到"},
		{"failure", map[string]any{"success": false, "message": "上游拒绝"}, nil, statusFailed, "上游拒绝"},
		{"empty", nil, nil, statusFailed, "签到失败"},
		{"non_boolean", map[string]any{"success": "true", "requires_browser": "true"}, nil, statusFailed, "签到失败"},
		{"error", map[string]any{"success": true, "requires_browser": true}, errors.New("network error"), statusFailed, "network error"},
	}
	for _, tc := range cases {
		for _, path := range []string{"single", "batch", "background"} {
			t.Run(tc.name+"/"+path, func(t *testing.T) {
				site := model.Site{ID: "demo", Domain: "https://example.invalid", AccountsFile: "demo_accounts.json"}
				a := model.Account{Name: "a", Auth: "token", UserID: "1", AccessToken: "fake-pat"}
				repo := testRepo(t, site, []model.Account{a})
				if err := repo.Write("new_accounts_config.json", map[string]any{"accounts": []model.Account{a}}); err != nil {
					t.Fatal(err)
				}
				sites, err := repo.Sites()
				if err != nil {
					t.Fatal(err)
				}
				site = sites[0]
				client := upstream.New(repo, "")
				defer client.Close()
				svc := New(repo, client)
				defer svc.Close()
				if err := svc.Providers().Register(outcomeProvider{tc.result, tc.err}); err != nil {
					t.Fatal(err)
				}
				kind, id := "site", site.ID
				switch path {
				case "single":
					_, err := svc.CheckinAccount(context.Background(), site, a, "")
					if !errors.Is(err, tc.err) {
						t.Fatal(err)
					}
				case "batch":
					kind, id = "token", ""
					if _, err := svc.Batch(context.Background(), kind, nil); err != nil {
						t.Fatal(err)
					}
				case "background":
					if _, err := svc.Start(context.Background(), kind, id, "fast"); err != nil {
						t.Fatal(err)
					}
					deadline := time.Now().Add(2 * time.Second)
					for svc.Status(kind, id)["running"] == true && time.Now().Before(deadline) {
						time.Sleep(time.Millisecond)
					}
				}
				st := svc.Status(kind, id)
				rec := accountRecord(st["accounts"].(map[string]any)[a.Name])
				if st["running"] != false || rec["status"] != tc.status || rec["message"] != tc.message {
					t.Fatalf("state = %#v; want %s / %s", st, tc.status, tc.message)
				}
				var disk map[string]any
				if err := repo.Read(svc.statePath(kind, site), &disk); err != nil {
					t.Fatal(err)
				}
				if got := accountRecord(disk["accounts"].(map[string]any)[a.Name]); got["status"] != tc.status || got["message"] != tc.message {
					t.Fatalf("persisted result = %#v", got)
				}
			})
		}
	}
}
