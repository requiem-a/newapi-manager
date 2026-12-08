package checkin

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"sync"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

type Result struct {
	Status  string
	Message string
	Quota   *float64
	Used    *float64
}

type Provider interface {
	Name() string
	Checkin(context.Context, model.Site, model.Account) (Result, error)
}

type Deps struct {
	HTTP         *upstream.Client
	BrowserClick func(context.Context, model.Site, model.Account) (string, string, error)
}

type infoProvider interface {
	Info(context.Context, model.Site, model.Account) (map[string]any, error)
}

type probeProvider interface {
	Probe(context.Context, model.Site) (map[string]any, error)
}

type turnstileProvider interface {
	CheckinTurnstile(context.Context, model.Site, model.Account, string) (Result, error)
}

type CaptchaProvider interface {
	Captcha(context.Context, model.Site, model.Account) (upstream.CaptchaChallenge, error)
	CheckinCaptcha(context.Context, model.Site, model.Account, upstream.CaptchaProof) (Result, error)
}

// Registry is process-local and concurrency-safe. New protocol adapters can
// be registered without changing the orchestration state machine.
type Registry struct {
	mu        sync.RWMutex
	providers map[string]Provider
}

func NewRegistry() *Registry {
	return &Registry{providers: map[string]Provider{}}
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
	id := site.CheckinProviderID()
	if id == "none" {
		return nil, fmt.Errorf("此站点尚未配置签到入口")
	}
	r.mu.RLock()
	p := r.providers[id]
	r.mu.RUnlock()
	if p == nil {
		return nil, fmt.Errorf("签到方式 %q 不可用，请在站点设置中重新选择", id)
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
	sort.Strings(out)
	return out
}
