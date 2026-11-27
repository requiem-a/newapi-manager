package checkin

import (
	"context"
	"testing"

	"newapi-manager/internal/model"
)

type fakeProvider struct {
	id     string
	checks int
}

func (p *fakeProvider) Name() string { return p.id }
func (p *fakeProvider) Checkin(context.Context, model.Site, model.Account, string) (map[string]any, error) {
	p.checks++
	return map[string]any{"success": true}, nil
}
func (p *fakeProvider) Info(context.Context, model.Site, model.Account) (map[string]any, error) {
	return map[string]any{"success": true}, nil
}
func (p *fakeProvider) Probe(context.Context, model.Site) (map[string]any, error) {
	return map[string]any{"enabled": false}, nil
}

func TestRegistryResolvesConfiguredProvider(t *testing.T) {
	fake := &fakeProvider{id: "custom"}
	r := NewRegistry(nil)
	if err := r.Register(fake); err != nil {
		t.Fatal(err)
	}
	p, err := r.Resolve(model.Site{ID: "s", CheckinProvider: "custom"})
	if err != nil || p.Name() != "custom" {
		t.Fatalf("provider = %v, %v", p, err)
	}
	if _, err := r.Resolve(model.Site{ID: "s", CheckinProvider: "missing"}); err == nil {
		t.Fatal("missing provider should fail")
	}
}

func TestRegistryDoesNotRegisterHubway(t *testing.T) {
	r := NewRegistry(nil)
	if _, err := r.Resolve(model.Site{ID: "legacy", System: "sub2api", CheckinProvider: "hubway"}); err == nil {
		t.Fatal("Hubway provider should no longer be registered")
	}
}
