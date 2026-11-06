package checkin

import (
	"context"
	"fmt"
	"strings"
	"sync"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

// Provider is the protocol boundary for site check-in. A provider owns
// request ordering, authentication and result interpretation; the Service
// owns batching, cancellation and persistence.
type Provider interface {
	Name() string
	Checkin(context.Context, model.Site, model.Account, string) (map[string]any, error)
	Info(context.Context, model.Site, model.Account) (map[string]any, error)
	Probe(context.Context, model.Site) (map[string]any, error)
}

type upstreamProvider struct {
	id     string
	client *upstream.Client
}

func (p upstreamProvider) Name() string { return p.id }
func (p upstreamProvider) Checkin(ctx context.Context, s model.Site, a model.Account, token string) (map[string]any, error) {
	return p.client.Checkin(ctx, s, a, token)
}
func (p upstreamProvider) Info(ctx context.Context, s model.Site, a model.Account) (map[string]any, error) {
	return p.client.Info(ctx, s, a)
}
func (p upstreamProvider) Probe(ctx context.Context, s model.Site) (map[string]any, error) {
	return p.client.Probe(ctx, s)
}

// Registry is process-local and concurrency-safe. New protocol adapters can
// be registered without changing the orchestration state machine.
type Registry struct {
	mu        sync.RWMutex
	providers map[string]Provider
}

func NewRegistry(client *upstream.Client) *Registry {
	r := &Registry{providers: map[string]Provider{}}
	r.Register(upstreamProvider{id: "newapi", client: client})
	return r
}
func (r *Registry) Register(provider Provider) error {
	if provider == nil || strings.TrimSpace(provider.Name()) == "" {
		return fmt.Errorf("check-in provider must have a name")
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.providers[provider.Name()] = provider
	return nil
}
func (r *Registry) Resolve(site model.Site) (Provider, error) {
	id := strings.TrimSpace(site.CheckinProvider)
	if id == "" {
		id = "newapi"
	}
	r.mu.RLock()
	p := r.providers[id]
	r.mu.RUnlock()
	if p == nil {
		return nil, fmt.Errorf("unsupported check-in provider %q", id)
	}
	return p, nil
}
func (r *Registry) Names() []string {
	r.mu.RLock()
	defer r.mu.RUnlock()
	out := make([]string, 0, len(r.providers))
	for id := range r.providers {
		out = append(out, id)
	}
	return out
}
