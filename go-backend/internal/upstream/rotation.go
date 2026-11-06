package upstream

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type RotationConfig struct {
	ControllerURL, Secret, Group string
	MaxSwitches                  int
}
type rotationGate struct {
	token          chan struct{}
	pending        *restorePlan
	clients        map[*Client]struct{}
	restorePending atomic.Bool
}
type restorePlan struct {
	config   RotationConfig
	original string
}
type rotationScope struct {
	gate     *rotationGate
	config   RotationConfig
	original string
	nodes    []string
	switches int
	touched  bool
	active   bool
	mu       sync.RWMutex
}
type rotationContextKey struct{}

var rotationGroups = struct {
	sync.Mutex
	groups map[string]*rotationGate
}{groups: make(map[string]*rotationGate)}

// ConfigureRotation is an explicit startup-only option. Empty controller/group
// disables rotation; no local files or environment settings are read here.
func (c *Client) ConfigureRotation(config RotationConfig) error {
	if config.ControllerURL == "" && config.Group == "" {
		return nil
	}
	u, err := url.Parse(config.ControllerURL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || config.Group == "" {
		return fmt.Errorf("invalid explicit mihomo controller/group")
	}
	config.ControllerURL = strings.TrimRight(u.String(), "/")
	if config.MaxSwitches <= 0 {
		config.MaxSwitches = 1
	}
	if config.MaxSwitches > 3 {
		return fmt.Errorf("mihomo MaxSwitches must not exceed 3")
	}
	key := config.ControllerURL + "\x00" + config.Group
	rotationGroups.Lock()
	defer rotationGroups.Unlock()
	gate := rotationGroups.groups[key]
	if gate == nil {
		gate = &rotationGate{token: make(chan struct{}, 1), clients: make(map[*Client]struct{})}
		rotationGroups.groups[key] = gate
	}
	gate.clients[c] = struct{}{}
	c.rotationConfig, c.rotation = config, gate
	return nil
}

func acquireRotation(ctx context.Context, gate *rotationGate) error {
	select {
	case gate.token <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}
func releaseRotation(gate *rotationGate) { <-gate.token }

func (c *Client) beginOperation(ctx context.Context) (context.Context, func(), error) {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return nil, nil, context.Canceled
	}
	c.operations.Add(1)
	c.mu.Unlock()
	child, cancel := context.WithCancel(ctx)
	stop := context.AfterFunc(c.life, cancel)
	return child, func() { stop(); cancel(); c.operations.Done() }, nil
}

func (c *Client) WithRotation(ctx context.Context, fn func(context.Context) error) (result error) {
	ctx, done, err := c.beginOperation(ctx)
	if err != nil {
		return err
	}
	defer done()
	gate := c.rotation
	if gate == nil {
		return fn(ctx)
	}
	if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope != nil && scope.gate == gate {
		return fn(ctx)
	}
	if err := acquireRotation(ctx, gate); err != nil {
		return err
	}
	defer releaseRotation(gate)
	if gate.pending != nil {
		return fmt.Errorf("mihomo restore is pending; recover the original exit before new proxy operations")
	}
	info, err := c.controller(ctx, c.rotationConfig, http.MethodGet, nil)
	if err != nil {
		return err
	}
	original, _ := info["now"].(string)
	if original == "" {
		return fmt.Errorf("mihomo group has no current exit")
	}
	nodes := []string{}
	if all, ok := info["all"].([]any); ok {
		for _, v := range all {
			if node, ok := v.(string); ok && node != "" && node != original {
				nodes = append(nodes, node)
			}
		}
	}
	scope := &rotationScope{gate: gate, config: c.rotationConfig, original: original, nodes: nodes, active: true}
	defer func() {
		scope.mu.Lock()
		defer scope.mu.Unlock()
		scope.active = false
		if !scope.touched {
			return
		}
		gate.pending = &restorePlan{config: scope.config, original: original}
		gate.restorePending.Store(true)
		restoreCtx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		defer cancel()
		if err := c.restoreLocked(restoreCtx, gate); err != nil {
			result = errors.Join(result, err)
		}
	}()
	return fn(context.WithValue(ctx, rotationContextKey{}, scope))
}

func (c *Client) NextExit(ctx context.Context) error {
	scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope)
	if scope == nil || scope.gate != c.rotation {
		return fmt.Errorf("exit switch requires an active rotation scope")
	}
	scope.mu.Lock()
	defer scope.mu.Unlock()
	if !scope.active {
		return fmt.Errorf("rotation scope has ended")
	}
	if scope.switches >= scope.config.MaxSwitches || scope.switches >= len(scope.nodes) {
		return fmt.Errorf("mihomo exit switch budget exhausted")
	}
	node := scope.nodes[scope.switches]
	scope.switches++
	// A lost PUT response can still mean the selection changed. Always assume
	// restoration responsibility before sending the first mutating request.
	scope.touched = true
	_, err := c.controller(ctx, scope.config, http.MethodPut, map[string]string{"name": node})
	c.resetGroupConnections(scope.gate)
	return err
}

func (c *Client) resetGroupConnections(gate *rotationGate) {
	rotationGroups.Lock()
	defer rotationGroups.Unlock()
	for client := range gate.clients {
		for _, transport := range client.owned {
			transport.CloseIdleConnections()
		}
	}
}

func (c *Client) restoreLocked(ctx context.Context, gate *rotationGate) error {
	if gate.pending == nil {
		return nil
	}
	plan := gate.pending
	if _, err := c.controller(ctx, plan.config, http.MethodPut, map[string]string{"name": plan.original}); err != nil {
		return fmt.Errorf("mihomo original exit restoration failed: %w", err)
	}
	info, err := c.controller(ctx, plan.config, http.MethodGet, nil)
	if err != nil || info["now"] != plan.original {
		return fmt.Errorf("mihomo original exit restoration could not be confirmed")
	}
	c.resetGroupConnections(gate)
	gate.pending = nil
	gate.restorePending.Store(false)
	return nil
}

// RotationStatus is a local snapshot; controller credentials are never returned.
func (c *Client) RotationStatus() map[string]any {
	if c.rotation == nil {
		return map[string]any{"enabled": false, "group": "", "restore_pending": false}
	}
	return map[string]any{"enabled": true, "group": c.rotationConfig.Group, "restore_pending": c.rotation.restorePending.Load()}
}

func (c *Client) RecoverRotation(ctx context.Context) error {
	gate := c.rotation
	if gate == nil {
		return nil
	}
	if err := acquireRotation(ctx, gate); err != nil {
		return err
	}
	defer releaseRotation(gate)
	return c.restoreLocked(ctx, gate)
}

func (c *Client) controller(ctx context.Context, config RotationConfig, method string, body any) (map[string]any, error) {
	var reader io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		reader = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, config.ControllerURL+"/proxies/"+url.PathEscape(config.Group), reader)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+config.Secret)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	h := &http.Client{Transport: c.owned[0], Timeout: 8 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := h.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("mihomo HTTP %d", resp.StatusCode)
	}
	out := map[string]any{}
	if method == http.MethodGet {
		if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&out); err != nil {
			return nil, fmt.Errorf("invalid mihomo group response")
		}
	}
	return out, nil
}

func (c *Client) lockProxyRequest(ctx context.Context, useProxy bool) (func(), error) {
	gate := c.rotation
	if gate == nil || !useProxy {
		return func() {}, nil
	}
	if scope, _ := ctx.Value(rotationContextKey{}).(*rotationScope); scope != nil && scope.gate == gate {
		scope.mu.RLock()
		if !scope.active {
			scope.mu.RUnlock()
			return nil, fmt.Errorf("rotation scope has ended")
		}
		return scope.mu.RUnlock, nil
	}
	if err := acquireRotation(ctx, gate); err != nil {
		return nil, err
	}
	if gate.pending != nil {
		releaseRotation(gate)
		return nil, fmt.Errorf("mihomo restore is pending; proxy operation refused")
	}
	return func() { releaseRotation(gate) }, nil
}
