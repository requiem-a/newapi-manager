package keys

import (
	"context"
	"crypto/sha256"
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

func New(repo *store.Repository, client *upstream.Client) *Service {
	s := &Service{repo: repo, client: client, lists: map[string]entry{}, values: map[string]string{}, generations: map[string]uint64{}}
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
	credential := a.Auth + "\x00" + a.AccessToken + "\x00" + a.APIUser + "\x00" + a.Username + "\x00" + a.UserID + "\x00" + a.Name + "\x00" + a.Password + "\x00" + a.Domain + "\x00" + a.LoginPath
	keys := make([]string, 0, len(a.Cookies))
	for k := range a.Cookies {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		credential += "\x00" + k + "=" + a.Cookies[k]
	}
	h.Write([]byte(site.ID + "\x00" + site.Domain + "\x00" + site.APIUserKey + "\x00" + fmt.Sprint(site.QuotaPerUnit, site.UseProxy) + "\x00" + a.Identity() + "\x00" + credential))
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

func row(t map[string]any, unit int) map[string]any {
	if unit <= 0 {
		unit = 500000
	}
	n := func(k string) float64 {
		v, ok := t[k].(float64)
		if ok {
			return v
		}
		return 0
	}
	key, _ := t["key"].(string)
	return map[string]any{"id": t["id"], "name": stringVal(t["name"]), "key": key, "masked": key == "" || strings.Contains(key, "*"), "status": t["status"], "unlimited_quota": boolVal(t["unlimited_quota"]), "remain_quota": round(n("remain_quota") / float64(unit)), "used_quota": round(n("used_quota") / float64(unit)), "expired_time": t["expired_time"], "created_time": t["created_time"], "accessed_time": t["accessed_time"], "group": stringVal(t["group"]), "model_limits_enabled": boolVal(t["model_limits_enabled"]), "model_limits": stringVal(t["model_limits"]), "allow_ips": stringVal(t["allow_ips"])}
}
func stringVal(v any) string  { s, _ := v.(string); return s }
func boolVal(v any) bool      { b, _ := v.(bool); return b }
func round(v float64) float64 { return float64(int64(v*100+0.5)) / 100 }

func identityChanged(ref string, site model.Site, a model.Account) map[string]any {
	return map[string]any{"ref": ref, "name": a.Name, "provider": site.Label, "success": false, "error": "账号配置已变化，请刷新后重试"}
}
func (s *Service) validOwner(ref, owner string) bool {
	site, a, err := s.resolve(ref)
	return err == nil && digest(site, a) == owner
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
	out, err := s.client.Request(ctx, site, a, http.MethodGet, "/api/token/?p=1&page_size=100", nil)
	if err != nil {
		return map[string]any{"ref": ref, "name": a.Name, "success": false, "error": err.Error()}, nil
	}
	if out["success"] != true {
		return map[string]any{"ref": ref, "name": a.Name, "success": false, "error": stringVal(out["message"])}, nil
	}
	payload, _ := out["data"].(map[string]any)
	items := payload["items"]
	if items == nil {
		items = out["data"]
	}
	arr, ok := items.([]any)
	if !ok {
		return map[string]any{"ref": ref, "name": a.Name, "success": false, "error": "密钥列表格式无效"}, nil
	}
	rows := make([]any, 0, len(arr))
	for _, it := range arr {
		if m, ok := it.(map[string]any); ok {
			rows = append(rows, row(m, site.QuotaPerUnit))
		}
	}
	total := len(rows)
	if x, ok := payload["total"].(float64); ok {
		total = int(x)
	}
	result := map[string]any{"ref": ref, "name": a.Name, "provider": site.Label, "success": true, "keys": rows, "total": total, "truncated": total > len(rows)}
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
	if len(ids) > 0 {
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

func (s *Service) mutate(ctx context.Context, ref string, create bool, req map[string]any) (map[string]any, error) {
	site, a, err := s.resolve(ref)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}, nil
	}
	owner := digest(site, a)
	// Persist a conservative invalidation marker before any upstream write.
	// If later cache replacement fails, a restarted process must not revive keys
	// that were deleted or revoked by the completed mutation.
	invalidate := func() error {
		s.mu.Lock()
		defer s.mu.Unlock()
		if err := s.repo.Write(invalidCacheFile, map[string]any{"invalidated": true}); err != nil {
			return err
		}
		s.pendingMutations++
		s.generations[owner]++
		delete(s.lists, owner)
		if !create {
			delete(s.values, valueKey(owner, req["id"]))
		}
		return nil
	}
	mutationStarted := false
	defer func() {
		if mutationStarted {
			s.mu.Lock()
			s.pendingMutations--
			s.saveLocked()
			s.mu.Unlock()
		}
	}()
	if create {
		name := strings.TrimSpace(stringVal(req["name"]))
		if name == "" {
			return map[string]any{"success": false, "error": "密钥名称不能为空"}, nil
		}
		if len([]rune(name)) > 50 {
			return map[string]any{"success": false, "error": "密钥名称不能超过 50 个字符"}, nil
		}
		unlimited := true
		if v, ok := req["unlimited_quota"].(bool); ok {
			unlimited = v
		}
		q := 0.0
		if v, ok := req["remain_quota"].(float64); ok {
			q = v
		}
		unit := site.QuotaPerUnit
		if unit <= 0 {
			unit = 500000
		}
		body := map[string]any{"name": name, "remain_quota": 0, "expired_time": -1, "unlimited_quota": unlimited, "model_limits_enabled": false, "model_limits": "", "allow_ips": "", "group": stringVal(req["group"])}
		if !unlimited {
			body["remain_quota"] = int(q * float64(unit))
		}
		if v, ok := req["expired_time"].(float64); ok {
			body["expired_time"] = int(v)
		}
		var response map[string]any
		if err = invalidate(); err != nil {
			return map[string]any{"success": false, "error": "无法安全失效密钥缓存: " + err.Error()}, nil
		}
		mutationStarted = true
		if response, err = s.client.Request(ctx, site, a, http.MethodPost, "/api/token/", body); err != nil {
			return map[string]any{"success": false, "error": err.Error()}, nil
		}
		if ok, _ := response["success"].(bool); !ok {
			return map[string]any{"success": false, "error": stringVal(response["message"])}, nil
		}
	} else {
		id := req["id"]
		if id == nil || !validID(id) {
			return map[string]any{"success": false, "error": "没有指定密钥 id"}, nil
		}
		var response map[string]any
		if err = invalidate(); err != nil {
			return map[string]any{"success": false, "error": "无法安全失效密钥缓存: " + err.Error()}, nil
		}
		mutationStarted = true
		if response, err = s.client.Request(ctx, site, a, http.MethodDelete, "/api/token/"+fmt.Sprint(id), nil); err != nil {
			return map[string]any{"success": false, "error": err.Error()}, nil
		}
		if ok, _ := response["success"].(bool); !ok {
			return map[string]any{"success": false, "error": stringVal(response["message"])}, nil
		}
		s.mu.Lock()
		delete(s.values, valueKey(owner, req["id"]))
		s.mu.Unlock()
	}
	s.mu.Lock()
	s.generations[owner]++
	delete(s.lists, owner)
	s.saveLocked()
	s.mu.Unlock()
	x, _ := s.list(ctx, ref, site, a, true)
	x["ref"] = ref
	out := map[string]any{"success": true, "account": x}
	if x["success"] != true {
		out["warning"] = "操作已成功，刷新密钥列表失败：" + stringVal(x["error"])
	}
	return out, nil
}
func (s *Service) Create(ctx context.Context, req map[string]any) (map[string]any, error) {
	return s.mutate(ctx, stringVal(req["ref"]), true, req)
}
func (s *Service) Delete(ctx context.Context, req map[string]any) (map[string]any, error) {
	return s.mutate(ctx, stringVal(req["ref"]), false, req)
}

func decode(w http.ResponseWriter, r *http.Request) (map[string]any, error) {
	var v map[string]any
	err := json.NewDecoder(r.Body).Decode(&v)
	return v, err
}
func write(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(v)
}
func (s *Service) Register(mux *http.ServeMux) {
	mux.HandleFunc("/api/keys/list", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" {
			w.WriteHeader(405)
			return
		}
		v, e := decode(w, r)
		if e != nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		refs := []string{}
		if xs, ok := v["refs"].([]any); ok {
			for _, x := range xs {
				refs = append(refs, fmt.Sprint(x))
			}
		}
		out, _ := s.List(r.Context(), refs, boolVal(v["refresh"]))
		write(w, out)
	})
	mux.HandleFunc("/api/keys/create", func(w http.ResponseWriter, r *http.Request) {
		v, e := decode(w, r)
		if e != nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		out, _ := s.Create(r.Context(), v)
		write(w, out)
	})
	mux.HandleFunc("/api/keys/delete", func(w http.ResponseWriter, r *http.Request) {
		v, e := decode(w, r)
		if e != nil {
			write(w, map[string]any{"success": false, "error": "invalid JSON"})
			return
		}
		out, _ := s.Delete(r.Context(), v)
		write(w, out)
	})
}
