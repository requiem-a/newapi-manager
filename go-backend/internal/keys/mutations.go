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
	"strings"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

const unidentifiedNewKey = "已确认创建。New API 未返回新密钥的 ID，请在列表核对可复制的密钥。"

func (s *Service) validateGroupSelection(ctx context.Context, ref string, site model.Site, a model.Account, plan upstream.KeyMutation) error {
	body := plan.Body.(map[string]any)
	group := stringVal(body["group"])
	id, _ := upstream.ParseKeyGroupID(body["group_id"])
	if group == "" && id == 0 {
		return nil
	}
	entry, _, err := s.readGroups(ctx, ref, site, a, true)
	if err != nil {
		return errors.New(safeGroupError(err))
	}
	for _, option := range entry.Groups {
		if option.Selectable && ((group != "" && option.Value == group) || (id != 0 && option.GroupID == id)) {
			return nil
		}
	}
	return errors.New("所选分组不在当前账号的可用目录中，请重新选择")
}

func operationIDFromRequest(req map[string]any) (string, error) {
	raw, ok := req["operation_id"]
	if !ok {
		var b [24]byte
		rand.Read(b[:])
		return base64.RawURLEncoding.EncodeToString(b[:]), nil
	}
	v, ok := raw.(string)
	if !ok || len(v) < minimumOperationID || len(v) > maximumOperationID {
		return "", errors.New("operation_id 格式无效")
	}
	for _, c := range v {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_' || c == '-') {
			return "", errors.New("operation_id 格式无效")
		}
	}
	return v, nil
}

func (s *Service) reserveCreateOperation(id, binding, fingerprint string) (*createOperation, bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := time.Now()
	for k, op := range s.operations {
		if op.completed && !now.Before(op.expiresAt) {
			delete(s.operations, k)
		}
	}
	if op := s.operations[id]; op != nil {
		if op.owner != binding || op.fingerprint != fingerprint {
			return nil, false, errors.New("operation_id 已用于其他账号或参数")
		}
		return op, false, nil
	}
	if len(s.operations) >= maximumCreateOperations {
		return nil, false, errors.New("创建操作已达上限，请稍后再试")
	}
	op := &createOperation{owner: binding, fingerprint: fingerprint, done: make(chan struct{})}
	s.operations[id] = op
	return op, true, nil
}

func createFailure(id, outcome, message string) map[string]any {
	return map[string]any{"success": false, "operation_id": id, "outcome": outcome, "error": message}
}

func (s *Service) Create(ctx context.Context, req map[string]any) (result map[string]any, err error) {
	id, err := operationIDFromRequest(req)
	if err != nil {
		return createFailure("", "not_sent", err.Error()), nil
	}
	ref := stringVal(req["ref"])
	site, a, err := s.resolve(ref)
	if err != nil {
		return createFailure(id, "not_sent", "账号不可用，请重新选择"), nil
	}
	binding := s.accountBinding(ref, site, a)
	if expected, exists := req["account_binding"]; exists && !hmac.Equal([]byte(stringVal(expected)), []byte(binding)) {
		return createFailure(id, "not_sent", "所选账号配置已变化，请重新读取分组"), nil
	}
	plan, err := upstream.PlanKeyMutation(site, true, req)
	if err != nil {
		return createFailure(id, "not_sent", err.Error()), nil
	}
	// Fingerprint the requested expiry, which stays fixed even when Sub2API
	// recalculates the relative number of days at a later time.
	fields, err := json.Marshal([]any{req["name"], req["group"], req["group_id"], req["unlimited_quota"], req["remain_quota"], req["expired_time"]})
	if err != nil {
		return createFailure(id, "not_sent", "创建参数无效"), nil
	}
	fingerprint := fmt.Sprintf("%x", sha256.Sum256(fields))
	op, first, err := s.reserveCreateOperation(id, binding, fingerprint)
	if err != nil {
		return createFailure(id, "not_sent", err.Error()), nil
	}
	if !first {
		select {
		case <-ctx.Done():
			return createFailure(id, "unknown", "相同操作仍在处理中，请刷新列表核对"), nil
		case <-op.done:
		}
		if op.outcome != "confirmed" {
			return createFailure(id, op.outcome, op.message), nil
		}
		refreshed, _ := s.list(ctx, ref, site, a, true)
		return creationConfirmed(id, ref, refreshed, op.message), nil
	}
	defer func() {
		outcome, message := "unknown", "创建响应中断，请刷新列表核对"
		if result != nil {
			outcome = stringVal(result["outcome"])
			message = stringVal(result["error"])
			if outcome == "confirmed" {
				message = stringVal(result["warning"])
			}
		}
		s.mu.Lock()
		op.outcome, op.message, op.completed, op.expiresAt = outcome, message, true, time.Now().Add(createOperationTTL)
		close(op.done)
		s.mu.Unlock()
	}()
	if err = s.validateGroupSelection(ctx, ref, site, a, plan); err != nil {
		return createFailure(id, "not_sent", err.Error()), nil
	}
	current, ok := s.currentKeyAccount(ref, site, a)
	if !ok {
		return createFailure(id, "not_sent", "账号配置已变化，请重新选择"), nil
	}
	owner := digest(site, current)
	var generation uint64
	started := false
	defer func() {
		if started {
			s.endMutation()
		}
	}()

	authorize := func(sending model.Account) error {
		saved, ok := s.currentKeyAccount(ref, site, current)
		if !ok {
			return errors.New("账号配置已变化，请重新选择")
		}
		if saved.Auth == "session" && site.SystemID() == "sub2api" && saved.UpstreamSessionToken != sending.UpstreamSessionToken {
			return errors.New("上游账号会话已更新，请重新核验")
		}
		current = saved
		owner = digest(site, current)
		var e error
		generation, e = s.beginMutation(owner, nil)
		started = e == nil
		return e
	}
	var header string
	if site.SystemID() == "sub2api" {
		// The stable upstream principal and caller operation distinguish tenants
		// across local restarts; no management credential is sent in this header.
		namespace, _ := json.Marshal([]string{"api-manager/create-key", site.Domain, site.ID, a.Identity(), id, fingerprint})
		h := sha256.Sum256(namespace)
		header = hex.EncodeToString(h[:])
	}
	response, err := s.client.CreateKey(ctx, site, current, plan, header, authorize)
	if err != nil {
		var preflight *upstream.NotSentError
		var refused *upstream.BusinessError
		if errors.As(err, &preflight) || !started {
			return createFailure(id, "not_sent", "创建前核验失败，请检查账号配置与认证后再试"), nil
		}
		if errors.As(err, &refused) || isStatus(err, 400, 401, 403, 404, 405, 409, 422, 429) {
			return createFailure(id, "rejected", "上游拒绝了创建请求，请核对分组、权限、额度或有效期"), nil
		}
		return createFailure(id, "unknown", "上游未确认创建结果，请先刷新列表核对"), nil
	}

	newID, secret := createdSubKey(site, plan, response)
	valid := s.validOwner(ref, owner)
	s.mu.Lock()
	if valid && s.generations[owner] == generation && secret != "" {
		s.values[valueKey(owner, newID)] = secret
	}
	s.generations[owner]++
	generation = s.generations[owner]
	delete(s.lists, owner)
	s.mu.Unlock()

	if !valid {
		return creationConfirmed(id, ref, identityChanged(ref, site, a), "已在原账号创建，当前配置已变化，请核对原账号"), nil
	}
	refreshed, _ := s.listAt(ctx, ref, site, current, true, generation)
	warning := stringVal(response["warning"])
	if site.SystemID() == "newapi" {
		warning = strings.TrimSpace(warning + " " + unidentifiedNewKey)
	} else if !listHasFullKey(refreshed, newID) || secret == "" {
		warning = strings.TrimSpace(warning + " 已确认创建。尚未核实新密钥的完整值，请刷新列表核对。")
	}
	return creationConfirmed(id, ref, refreshed, warning), nil
}

func createdSubKey(site model.Site, plan upstream.KeyMutation, response map[string]any) (int64, string) {
	if site.SystemID() != "sub2api" {
		return 0, ""
	}
	data, _ := response["data"].(map[string]any)
	id, ok := upstream.ParseKeyGroupID(data["id"])
	if !ok {
		return 0, ""
	}
	body := plan.Body.(map[string]any)
	want, _ := upstream.ParseKeyGroupID(body["group_id"])
	got, groupOK := upstream.ParseKeyGroupID(data["group_id"])
	if (data["group_id"] != nil && !groupOK) || got != want {
		return 0, ""
	}
	if nested, ok := data["group"].(map[string]any); ok && nested["id"] != nil {
		nestedID, ok := upstream.ParseKeyGroupID(nested["id"])
		if !ok || nestedID != want {
			return 0, ""
		}
	}
	secret := stringVal(data["key"])
	if secret == "" || strings.TrimSpace(secret) != secret || strings.Contains(secret, "*") {
		return id, ""
	}
	return id, secret
}

func listHasFullKey(list map[string]any, id int64) bool {
	rows, _ := list["keys"].([]any)
	for _, row := range rows {
		item, _ := row.(map[string]any)
		rowID, ok := upstream.ParseKeyGroupID(item["id"])
		if ok && rowID == id && !boolVal(item["masked"]) && stringVal(item["key"]) != "" {
			return true
		}
	}
	return false
}

func creationConfirmed(id, ref string, account map[string]any, warning string) map[string]any {
	account["ref"] = ref
	out := map[string]any{"success": true, "outcome": "confirmed", "operation_id": id, "account": account}
	if account["success"] != true {
		warning = strings.TrimSpace("已创建密钥，但列表刷新失败。请稍后刷新列表。 " + warning)
	}
	if warning != "" {
		out["warning"] = warning
	}
	return out
}

func (s *Service) beginMutation(owner string, deleted any) (uint64, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.repo.Write(invalidCacheFile, map[string]any{"invalidated": true}); err != nil {
		return 0, err
	}
	s.pendingMutations++
	s.generations[owner]++
	delete(s.lists, owner)
	if deleted != nil {
		delete(s.values, valueKey(owner, deleted))
	}
	return s.generations[owner], nil
}

func (s *Service) endMutation() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.pendingMutations--
	s.saveLocked()
}

func (s *Service) Delete(ctx context.Context, req map[string]any) (map[string]any, error) {
	ref := stringVal(req["ref"])
	site, a, err := s.resolve(ref)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}, nil
	}
	plan, err := upstream.PlanKeyMutation(site, false, req)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}, nil
	}
	owner := digest(site, a)
	if _, err = s.beginMutation(owner, req["id"]); err != nil {
		return map[string]any{"success": false, "error": "无法安全失效密钥缓存"}, nil
	}
	defer s.endMutation()
	response, err := s.client.Request(ctx, site, a, plan.Method, plan.Path, plan.Body)
	if err != nil {
		return map[string]any{"success": false, "error": err.Error()}, nil
	}
	if response["success"] != true {
		return map[string]any{"success": false, "error": stringVal(response["message"])}, nil
	}
	s.mu.Lock()
	delete(s.lists, owner)
	delete(s.values, valueKey(owner, req["id"]))
	s.generations[owner]++
	generation := s.generations[owner]
	s.mu.Unlock()
	refreshed, _ := s.listAt(ctx, ref, site, a, true, generation)
	refreshed["ref"] = ref
	out := map[string]any{"success": true, "account": refreshed}
	if refreshed["success"] != true {
		out["warning"] = "操作已成功，刷新密钥列表失败：" + stringVal(refreshed["error"])
	}
	return out, nil
}
