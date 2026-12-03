package keys

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
	"newapi-manager/internal/upstream"
)

// This cache has Go-specific ownership metadata; preserve Python's rollback cache.
const cacheFile = "go_keys_cache.json"
const invalidCacheFile = "go_keys_cache.invalid"

type Service struct {
	repo             *store.Repository
	client           *upstream.Client
	mu               sync.Mutex
	lists            map[string]entry
	values           map[string]string
	generations      map[string]uint64
	groups           map[string]groupEntry
	groupGenerations map[string]uint64
	operations       map[string]*createOperation
	bindingSecret    [32]byte
	persistFailed    bool
	pendingMutations int
}
type entry struct {
	TS      time.Time      `json:"ts"`
	Owner   string         `json:"owner"`
	Version uint64         `json:"version"`
	Result  map[string]any `json:"result"`
}
type diskCache struct {
	Version int              `json:"version"`
	Entries map[string]entry `json:"entries"`
}

type groupEntry struct {
	Owner     string
	FetchedAt time.Time
	State     string
	Groups    []upstream.KeyGroup
	Warning   string
}

type createOperation struct {
	owner       string
	fingerprint string
	done        chan struct{}
	completed   bool
	outcome     string
	message     string
	expiresAt   time.Time
}

const (
	groupCacheTTL           = 2 * time.Minute
	createOperationTTL      = 15 * time.Minute
	minimumOperationID      = 16
	maximumOperationID      = 128
	maximumCreateOperations = 1024
)

func New(repo *store.Repository, client *upstream.Client) *Service {
	s := &Service{
		repo: repo, client: client, lists: map[string]entry{}, values: map[string]string{},
		generations: map[string]uint64{}, groups: map[string]groupEntry{},
		groupGenerations: map[string]uint64{}, operations: map[string]*createOperation{},
	}
	rand.Read(s.bindingSecret[:])
	s.load()
	return s
}

func (s *Service) load() {
	var d diskCache
	if s.repo != nil {
		if _, err := os.Stat(filepath.Join(s.repo.Root, invalidCacheFile)); err == nil || !os.IsNotExist(err) {
			s.persistFailed = true
			return
		}
	}
	if s.repo == nil || s.repo.Read(cacheFile, &d) != nil || d.Entries == nil || d.Version != 1 {
		return
	}
	s.mu.Lock()
	for k, v := range d.Entries {
		if k == v.Owner && v.Result["success"] == true && time.Since(v.TS) >= 0 && time.Since(v.TS) < 24*time.Hour {
			if _, present := v.Result["total_known"]; !present {
				rows, _ := v.Result["keys"].([]any)
				total, validTotal := v.Result["total"].(float64)
				uncertainFullPage := len(rows) == 100 && total == float64(len(rows))
				v.Result["total_known"] = validTotal && !uncertainFullPage
				if uncertainFullPage {
					v.Result["truncated"] = true
				}
			}
			s.lists[k] = v
		}
	}
	s.mu.Unlock()
}
func (s *Service) saveLocked() {
	if s.repo == nil {
		return
	}
	d := diskCache{Version: 1, Entries: s.lists}
	s.persistFailed = s.repo.Write(cacheFile, d) != nil
	if !s.persistFailed && s.pendingMutations == 0 {
		err := os.Remove(filepath.Join(s.repo.Root, invalidCacheFile))
		s.persistFailed = err != nil && !os.IsNotExist(err)
	}
}
func cloneMap(m map[string]any) map[string]any {
	b, _ := json.Marshal(m)
	var o map[string]any
	_ = json.Unmarshal(b, &o)
	return o
}
func digest(site model.Site, a model.Account) string {
	h := sha256.New()
	credential := a.Auth + "\x00" + a.AccessToken + "\x00" + a.APIUser + "\x00" + a.Username + "\x00" + a.UserID + "\x00" + a.Name + "\x00" + a.Password + "\x00" + a.UpstreamSessionToken + "\x00" + a.Email + "\x00" + a.Domain + "\x00" + a.LoginPath
	keys := make([]string, 0, len(a.Cookies))
	for k := range a.Cookies {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		credential += "\x00" + k + "=" + a.Cookies[k]
	}
	h.Write([]byte(site.SystemID() + "\x00" + site.ID + "\x00" + site.Domain + "\x00" + site.APIUserKey + "\x00" + fmt.Sprint(site.QuotaPerUnit, site.UseProxy) + "\x00" + a.Identity() + "\x00" + credential))
	return hex.EncodeToString(h.Sum(nil))
}
func valueKey(owner string, id any) string { return owner + ":" + fmt.Sprint(id) }

func (s *Service) resolve(ref string) (model.Site, model.Account, error) {
	if s.repo == nil {
		return model.Site{}, model.Account{}, fmt.Errorf("repository unavailable")
	}
	site, a, err := s.repo.Resolve(ref)
	if err != nil {
		return site, a, err
	}
	if site.Disabled {
		return site, a, fmt.Errorf("site disabled")
	}
	if a.Disabled {
		return site, a, fmt.Errorf("account disabled")
	}
	return site, a, nil
}

func stringVal(v any) string { s, _ := v.(string); return s }
func boolVal(v any) bool     { b, _ := v.(bool); return b }

func identityChanged(ref string, site model.Site, a model.Account) map[string]any {
	return map[string]any{"ref": ref, "name": a.Name, "provider": site.Label, "success": false, "error": "账号配置已变化，请刷新后重试"}
}
func (s *Service) validOwner(ref, owner string) bool {
	site, a, err := s.resolve(ref)
	return err == nil && digest(site, a) == owner
}

// Bind the form to the selected record. A renewable session can rotate while
// the form is open; the adapter checks the actual JWT's principal before POST.
func (s *Service) accountBinding(ref string, site model.Site, a model.Account) string {
	if site.SystemID() == "sub2api" && a.Auth == "session" && a.UpstreamRefreshToken != "" {
		a.UpstreamSessionToken, a.UpstreamRefreshToken = "", ""
		a.UpstreamSessionExpiresAt = 0
	}
	mac := hmac.New(sha256.New, s.bindingSecret[:])
	binding, _ := json.Marshal([]any{ref, site, a})
	mac.Write(binding)
	return base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
}

func (s *Service) currentKeyAccount(ref string, site model.Site, expected model.Account) (model.Account, bool) {
	currentSite, current, err := s.resolve(ref)
	if err != nil || currentSite != site {
		return model.Account{}, false
	}
	if digest(site, current) == digest(site, expected) && current.UpstreamRefreshToken == expected.UpstreamRefreshToken {
		return current, true
	}
	if s.accountBinding(ref, site, current) != s.accountBinding(ref, site, expected) ||
		!s.client.VerifiedKeyRotation(site, expected, current) {
		return model.Account{}, false
	}
	return current, true
}

func (s *Service) readGroups(ctx context.Context, ref string, site model.Site, account model.Account, refresh bool) (groupEntry, bool, error) {
	owner := digest(site, account)
	if !s.validOwner(ref, owner) {
		return groupEntry{}, false, errors.New("账号配置已变化，请刷新后重试")
	}

	s.mu.Lock()
	if refresh {
		s.groupGenerations[owner]++
		delete(s.groups, owner)
	}
	generation := s.groupGenerations[owner]
	if cached, ok := s.groups[owner]; ok && !refresh && cached.Owner == owner && time.Since(cached.FetchedAt) >= 0 && time.Since(cached.FetchedAt) < groupCacheTTL {
		if !s.validOwner(ref, owner) {
			s.mu.Unlock()
			return groupEntry{}, false, errors.New("账号配置已变化，请刷新后重试")
		}
		s.mu.Unlock()
		return cached, true, nil
	}
	s.mu.Unlock()

	var groups []upstream.KeyGroup
	var requestErr error
	request := func(scope context.Context) error {
		groups, requestErr = s.client.KeyGroups(scope, site, account)
		return requestErr
	}
	if site.UseProxy {
		if err := s.client.WithRotation(ctx, request); err != nil {
			requestErr = err
		}
	} else {
		requestErr = request(ctx)
	}

	entry := groupEntry{Owner: owner, FetchedAt: time.Now(), Groups: groups}
	if requestErr != nil {
		if !errors.Is(requestErr, upstream.ErrKeyGroupsUnsupported) {
			return groupEntry{}, false, requestErr
		}
		entry.State = "unsupported"
		entry.Warning = "此站点版本不支持读取账号可用分组"
	} else if len(groups) == 0 {
		entry.State = "empty"
		entry.Groups = []upstream.KeyGroup{}
	} else {
		entry.State = "available"
	}
	current, same := s.currentKeyAccount(ref, site, account)
	if !same {
		return groupEntry{}, false, errors.New("账号配置已变化，请刷新后重试")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.groupGenerations[owner] != generation {
		return groupEntry{}, false, errors.New("分组目录请求已过期，请重新读取")
	}
	// Another request under a rotated credential may already have fresher
	// data. Only cache snapshots collected wholly under a single owner.
	if owner == digest(site, current) {
		s.groups[owner] = entry
	}
	return entry, false, nil
}

func groupErrorCode(err error) string {
	var status interface{ StatusCode() int }
	if errors.As(err, &status) {
		switch status.StatusCode() {
		case http.StatusUnauthorized:
			return "UPSTREAM_AUTH_REQUIRED"
		case http.StatusForbidden:
			return "UPSTREAM_FORBIDDEN"
		case http.StatusTooManyRequests:
			return "UPSTREAM_RATE_LIMITED"
		default:
			if status.StatusCode() >= http.StatusInternalServerError {
				return "UPSTREAM_UNAVAILABLE"
			}
		}
	}
	return "UPSTREAM_ERROR"
}

func (s *Service) Groups(ctx context.Context, req map[string]any) (map[string]any, error) {
	ref := stringVal(req["ref"])
	if ref == "" {
		return map[string]any{"success": false, "error": "没有指定账号", "error_code": "INVALID_REF"}, nil
	}
	site, account, err := s.resolve(ref)
	if err != nil {
		result := map[string]any{"success": false, "ref": ref, "error": err.Error(), "error_code": "INVALID_REF"}
		if site.ID != "" {
			result["system"] = site.SystemID()
		}
		return result, nil
	}
	for field, value := range map[string]string{"expected_name": account.Name, "expected_identity": account.Identity()} {
		if expected, ok := req[field]; ok && expected != value {
			return map[string]any{"success": false, "ref": ref, "error": "账号配置已变化，请重新选择", "error_code": "STALE_ACCOUNT"}, nil
		}
	}
	refresh, _ := req["refresh"].(bool)
	entry, cached, err := s.readGroups(ctx, ref, site, account, refresh)
	current, same := s.currentKeyAccount(ref, site, account)
	if !same {
		return map[string]any{"success": false, "ref": ref, "error_code": "STALE_ACCOUNT", "error": "账号配置已变化，请重新选择账号"}, nil
	}
	binding := s.accountBinding(ref, site, current)
	if err != nil {
		return map[string]any{
			"success": false, "ref": ref, "system": site.SystemID(), "state": "failed",
			"groups": []upstream.KeyGroup{}, "error": safeGroupError(err), "error_code": groupErrorCode(err), "account_binding": binding,
		}, nil
	}
	result := map[string]any{
		"success": true, "ref": ref, "system": site.SystemID(), "state": entry.State,
		"groups": append([]upstream.KeyGroup{}, entry.Groups...), "cached": cached, "account_binding": binding,
		"fetched_at": entry.FetchedAt.Unix(),
	}
	if entry.Warning != "" {
		result["warning"] = entry.Warning
	}
	return result, nil
}

func safeGroupError(err error) string {
	switch groupErrorCode(err) {
	case "UPSTREAM_AUTH_REQUIRED":
		return "上游账号认证已失效，请在认证管理中核验"
	case "UPSTREAM_FORBIDDEN":
		return "上游拒绝读取当前账号的分组目录"
	case "UPSTREAM_RATE_LIMITED":
		return "上游限制了分组查询频率，请稍后再试"
	default:
		return "无法读取当前账号的分组目录，请刷新后再试"
	}
}

func (s *Service) list(ctx context.Context, ref string, site model.Site, a model.Account, refresh bool) (map[string]any, error) {
	owner := digest(site, a)
	s.mu.Lock()
	if refresh {
		s.generations[owner]++
	}
	generation := s.generations[owner]
	s.mu.Unlock()
	return s.listAt(ctx, ref, site, a, refresh, generation)
}

func (s *Service) listAt(ctx context.Context, ref string, site model.Site, a model.Account, refresh bool, gen uint64) (map[string]any, error) {
	owner := digest(site, a)
	if !s.validOwner(ref, owner) {
		return identityChanged(ref, site, a), nil
	}
	s.mu.Lock()
	e, hit := s.lists[owner]
	if s.generations[owner] != gen {
		s.mu.Unlock()
		return identityChanged(ref, site, a), nil
	}
	if hit && !refresh && !s.persistFailed && time.Since(e.TS) < 24*time.Hour {
		out := cloneMap(e.Result)
		out["cached"] = true
		out["cached_at"] = e.TS.Unix()
		s.mu.Unlock()
		return s.revealCached(ctx, ref, site, a, out, gen), nil
	}
	s.mu.Unlock()
	list, err := s.client.ListKeys(ctx, site, a)
	if err != nil {
		return map[string]any{"ref": ref, "name": a.Name, "provider": site.Label, "success": false, "error": err.Error()}, nil
	}
	rows, total := list.Rows, list.Total
	result := map[string]any{"ref": ref, "name": a.Name, "provider": site.Label, "success": true, "keys": rows, "total": total, "total_known": list.TotalKnown, "truncated": list.Truncated}
	if !s.validOwner(ref, owner) {
		return identityChanged(ref, site, a), nil
	}
	s.mu.Lock()
	if s.generations[owner] != gen {
		s.mu.Unlock()
		return identityChanged(ref, site, a), nil
	}
	s.lists[owner] = entry{TS: time.Now(), Owner: owner, Result: cloneMap(result)}
	s.saveLocked()
	s.mu.Unlock()
	return s.revealCached(ctx, ref, site, a, result, gen), nil
}
func (s *Service) revealCached(ctx context.Context, ref string, site model.Site, a model.Account, result map[string]any, start uint64) map[string]any {
	owner := digest(site, a)
	if !s.validOwner(ref, owner) {
		return identityChanged(ref, site, a)
	}
	s.mu.Lock()
	if s.generations[owner] != start {
		s.mu.Unlock()
		return identityChanged(ref, site, a)
	}
	s.mu.Unlock()
	delete(result, "warning")
	rows, _ := result["keys"].([]any)
	ids := make([]any, 0)
	for _, x := range rows {
		if m, ok := x.(map[string]any); ok && boolVal(m["masked"]) {
			s.mu.Lock()
			v := s.values[valueKey(owner, m["id"])]
			s.mu.Unlock()
			if v != "" {
				m["key"] = v
				m["masked"] = false
			} else if m["id"] != nil {
				ids = append(ids, m["id"])
			}
		}
	}
	full := map[string]any{}
	if len(ids) > 0 && site.SystemID() == "newapi" {
		out, err := s.revealRequest(ctx, ref, owner, start, site, a, "/api/token/batch/keys", map[string]any{"ids": ids})
		if err == nil && out["success"] == true {
			if data, ok := out["data"].(map[string]any); ok {
				full, _ = data["keys"].(map[string]any)
			}
		}
		if err != nil {
			result["warning"] = "取完整密钥失败：" + err.Error()
		}
		if isStatus(err, 404, 405, 501) {
			if len(ids) > 5 {
				result["warning"] = fmt.Sprintf("该站点不支持批量取密钥，且待取 %d 个超过单账号上限", len(ids))
			} else {
				delete(result, "warning")
				full = map[string]any{}
				for _, id := range ids {
					if !validID(id) {
						continue
					}
					one, e := s.revealRequest(ctx, ref, owner, start, site, a, "/api/token/"+fmt.Sprint(id)+"/key", nil)
					if e != nil {
						result["warning"] = "取完整密钥失败：" + e.Error()
						if isStatus(e, 401, 403, 429) || ctx.Err() != nil {
							break
						}
						continue
					}
					if one["success"] == true {
						if data, ok := one["data"].(map[string]any); ok {
							full[fmt.Sprint(id)] = data["key"]
						}
					}
				}
			}
		}
	}
	if !s.validOwner(ref, owner) {
		return identityChanged(ref, site, a)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.generations[owner] != start {
		return identityChanged(ref, site, a)
	}
	missing := 0
	for _, x := range rows {
		if m, ok := x.(map[string]any); ok && boolVal(m["masked"]) {
			if v, ok := full[fmt.Sprint(m["id"])].(string); ok && v != "" && !strings.Contains(v, "*") {
				m["key"] = v
				m["masked"] = false
				s.values[valueKey(owner, m["id"])] = v
			} else {
				missing++
			}
		}
	}
	if missing > 0 && result["warning"] == nil {
		result["warning"] = fmt.Sprintf("%d 个密钥未取到完整值", missing)
	}
	stored := cloneMap(result)
	delete(stored, "warning")
	delete(stored, "cached")
	delete(stored, "cached_at")
	ts := time.Now()
	if e, ok := s.lists[owner]; ok {
		ts = e.TS
	}
	s.lists[owner] = entry{TS: ts, Owner: owner, Result: stored}
	s.saveLocked()
	if s.persistFailed {
		result["warning"] = "密钥缓存保存失败，本进程将重新查询"
	}
	return result
}

func isStatus(err error, codes ...int) bool {
	var status interface{ StatusCode() int }
	if !errors.As(err, &status) {
		return false
	}
	for _, code := range codes {
		if status.StatusCode() == code {
			return true
		}
	}
	return false
}

func validID(id any) bool {
	value := fmt.Sprint(id)
	if value == "" {
		return false
	}
	for _, c := range value {
		if c < '0' || c > '9' {
			return false
		}
	}
	return true
}

func (s *Service) revealRequest(ctx context.Context, ref, owner string, generation uint64, site model.Site, a model.Account, path string, body any) (map[string]any, error) {
	valid := func() bool {
		s.mu.Lock()
		same := s.generations[owner] == generation
		s.mu.Unlock()
		return same && s.validOwner(ref, owner)
	}
	if !valid() {
		return nil, errors.New("账号配置或密钥代次已变化")
	}
	out, err := s.client.Request(ctx, site, a, http.MethodPost, path, body)
	// These POST endpoints only reveal existing values. A definite 429 is the
	// sole retry condition; create/delete and ambiguous failures never replay.
	if site.UseProxy && isStatus(err, 429) && valid() {
		if rotateErr := s.client.NextExit(ctx); rotateErr == nil && valid() {
			return s.client.Request(ctx, site, a, http.MethodPost, path, body)
		}
	}
	return out, err
}

func (s *Service) needsNetwork(owner string, refresh bool) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, ok := s.lists[owner]
	if refresh || !ok || s.persistFailed || time.Since(e.TS) < 0 || time.Since(e.TS) >= 24*time.Hour {
		return true
	}
	rows, _ := e.Result["keys"].([]any)
	for _, value := range rows {
		if row, ok := value.(map[string]any); ok && boolVal(row["masked"]) && s.values[valueKey(owner, row["id"])] == "" {
			return true
		}
	}
	return false
}

func (s *Service) List(ctx context.Context, refs []string, refresh bool) (map[string]any, error) {
	if len(refs) == 0 {
		return map[string]any{"success": false, "error": "没有指定账号"}, nil
	}
	type pending struct {
		index      int
		ref, owner string
		site       model.Site
		account    model.Account
		generation uint64
	}
	accounts := make([]any, len(refs))
	var proxied []pending
	run := func(ctx context.Context, p pending) {
		x, err := s.listAt(ctx, p.ref, p.site, p.account, refresh, p.generation)
		if err != nil {
			x = map[string]any{"success": false, "error": err.Error()}
		}
		x["ref"] = p.ref
		accounts[p.index] = x
	}
	prepared := make([]pending, 0, len(refs))
	batchGenerations := map[string]uint64{}
	for i, ref := range refs {
		site, a, err := s.resolve(ref)
		if err != nil {
			accounts[i] = map[string]any{"ref": ref, "name": ref, "provider": "", "success": false, "error": err.Error()}
			continue
		}
		owner := digest(site, a)
		s.mu.Lock()
		generation, seen := batchGenerations[owner]
		if !seen {
			if refresh {
				s.generations[owner]++
			}
			generation = s.generations[owner]
			batchGenerations[owner] = generation
		}
		s.mu.Unlock()
		prepared = append(prepared, pending{i, ref, owner, site, a, generation})
	}
	for _, p := range prepared {
		if p.site.UseProxy && s.needsNetwork(p.owner, refresh) {
			proxied = append(proxied, p)
		} else {
			run(ctx, p)
		}
	}
	if len(proxied) > 0 {
		err := s.client.WithRotation(ctx, func(scope context.Context) error {
			for _, p := range proxied {
				if scope.Err() != nil {
					return scope.Err()
				}
				run(scope, p)
			}
			return nil
		})
		if err != nil {
			for _, p := range proxied {
				accounts[p.index] = map[string]any{"ref": p.ref, "name": p.account.Name, "success": false, "error": err.Error()}
			}
		}
	}
	// A fast account can become stale while another account waits on the network.
	for _, p := range prepared {
		s.mu.Lock()
		same := s.generations[p.owner] == p.generation
		s.mu.Unlock()
		if !same || !s.validOwner(p.ref, p.owner) {
			accounts[p.index] = identityChanged(p.ref, p.site, p.account)
		}
	}
	return map[string]any{"success": true, "accounts": accounts}, nil
}
