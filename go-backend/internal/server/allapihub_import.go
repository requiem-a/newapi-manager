package server

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"sort"
	"strings"

	"newapi-manager/internal/allapihub"
	"newapi-manager/internal/model"
	"newapi-manager/internal/store"
)

const maxAllAPIHubBackupBytes = 16 << 20

var unsafeSiteIDChars = regexp.MustCompile(`[^A-Za-z0-9_-]+`)

type allAPIHubRequest struct {
	Backup          json.RawMessage `json:"backup"`
	DuplicatePolicy string          `json:"duplicate_policy,omitempty"`
}

type allAPIHubImportSummary struct {
	Summary       allapihub.Summary `json:"summary"`
	Duplicates    int               `json:"duplicates"`
	NameConflicts int               `json:"name_conflicts"`
	Sites         struct {
		Reused int `json:"reused"`
		New    int `json:"new"`
	} `json:"sites"`
}

type allAPIHubSiteState struct {
	site      model.Site
	accounts  []model.Account
	changed   bool
	duplicate map[string]int
	nameIndex map[string]bool
}

func (s *Server) registerAllAPIHubImport(m *http.ServeMux) {
	m.HandleFunc("/api/import/all-api-hub/preview", func(w http.ResponseWriter, r *http.Request) {
		if !method(w, r, http.MethodPost) {
			return
		}
		request, err := decodeAllAPIHubRequest(w, r)
		if err != nil {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": err.Error()})
			return
		}
		plan, err := allapihub.Parse(request.Backup)
		if err != nil {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": err.Error()})
			return
		}
		summary, err := s.reviewAllAPIHubImport(plan)
		if err != nil {
			writeStatus(w, http.StatusConflict, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{
			"success": true, "summary": summary.Summary, "duplicates": summary.Duplicates,
			"name_conflicts": summary.NameConflicts, "sites": summary.Sites,
		})
	})

	m.HandleFunc("/api/import/all-api-hub/apply", func(w http.ResponseWriter, r *http.Request) {
		if !method(w, r, http.MethodPost) {
			return
		}
		request, err := decodeAllAPIHubRequest(w, r)
		if err != nil {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": err.Error()})
			return
		}
		policy := request.DuplicatePolicy
		if policy == "" {
			policy = "add_only"
		}
		if policy != "add_only" && policy != "replace_matching" {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "重复账号策略无效"})
			return
		}
		plan, err := allapihub.Parse(request.Backup)
		if err != nil {
			writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": err.Error()})
			return
		}
		result, err := s.applyAllAPIHubImport(plan, policy)
		if err != nil {
			writeStatus(w, http.StatusConflict, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, map[string]any{"success": true, "result": result})
	})
}

func decodeAllAPIHubRequest(w http.ResponseWriter, r *http.Request) (allAPIHubRequest, error) {
	if r.Body == nil {
		return allAPIHubRequest{}, errors.New("All API Hub 备份 JSON 无效")
	}
	r.Body = http.MaxBytesReader(w, r.Body, maxAllAPIHubBackupBytes)
	decoder := json.NewDecoder(r.Body)
	var request allAPIHubRequest
	if err := decoder.Decode(&request); err != nil || len(request.Backup) == 0 {
		return allAPIHubRequest{}, errors.New("All API Hub 备份 JSON 无效或超过大小限制")
	}
	var trailing any
	if err := decoder.Decode(&trailing); err != io.EOF {
		return allAPIHubRequest{}, errors.New("All API Hub 请求包含多余内容")
	}
	return request, nil
}

func (s *Server) reviewAllAPIHubImport(plan *allapihub.Plan) (allAPIHubImportSummary, error) {
	sites, err := s.importSites()
	if err != nil {
		return allAPIHubImportSummary{}, errors.New("读取现有站点配置失败")
	}
	summary := allAPIHubImportSummary{Summary: plan.Summary()}
	states, newSiteKeys, err := s.prepareAllAPIHubSiteStates(plan, sites)
	if err != nil {
		return allAPIHubImportSummary{}, err
	}
	summary.Sites.New = len(newSiteKeys)
	summary.Sites.Reused = len(states) - len(newSiteKeys)
	seen := make(map[string]bool)
	for _, item := range plan.ImportableAccounts() {
		state := states[siteKey(item.Site())]
		if state == nil {
			return allAPIHubImportSummary{}, errors.New("导入站点关系无法解析")
		}
		accountKey := importAccountKey(state.site, item.Account())
		_, exists := state.duplicate[accountKey]
		if seen[accountKey] || exists {
			summary.Duplicates++
		} else if state.nameIndex[item.Account().Name] {
			summary.NameConflicts++
		}
		seen[accountKey] = true
		state.nameIndex[item.Account().Name] = true
		if !exists {
			state.duplicate[accountKey] = 0
		}
	}
	return summary, nil
}

func (s *Server) applyAllAPIHubImport(plan *allapihub.Plan, policy string) (map[string]any, error) {
	expectedVersion := s.Repo.Version()
	sites, err := s.importSites()
	if err != nil {
		return nil, errors.New("读取现有站点配置失败")
	}
	states, newSiteKeys, err := s.prepareAllAPIHubSiteStates(plan, sites)
	if err != nil {
		return nil, err
	}
	if s.Repo.Version() != expectedVersion {
		return nil, errors.New("站点或账号配置已变化，请重新预览后导入")
	}
	result := map[string]any{
		"added_sites": 0, "added_accounts": 0, "replaced_accounts": 0,
		"skipped_duplicates": 0, "skipped_name_conflicts": 0,
	}
	for _, key := range newSiteKeys {
		state := states[key]
		sites = append(sites, state.site)
		result["added_sites"] = result["added_sites"].(int) + 1
	}
	seen := make(map[string]bool)
	for _, item := range plan.ImportableAccounts() {
		state := states[siteKey(item.Site())]
		if state == nil {
			return nil, errors.New("导入站点关系无法解析")
		}
		incoming := item.Account()
		if incoming.Auth == "session" {
			incoming.UpstreamRefreshToken, incoming.UpstreamSessionExpiresAt = item.RefreshCredentials()
		}
		key := importAccountKey(state.site, incoming)
		if seen[key] {
			result["skipped_duplicates"] = result["skipped_duplicates"].(int) + 1
			continue
		}
		seen[key] = true
		if index, exists := state.duplicate[key]; exists {
			if policy == "replace_matching" {
				state.accounts[index] = replaceImportedCredentials(state.accounts[index], incoming)
				state.changed = true
				result["replaced_accounts"] = result["replaced_accounts"].(int) + 1
			} else {
				result["skipped_duplicates"] = result["skipped_duplicates"].(int) + 1
			}
			continue
		}
		if state.nameIndex[incoming.Name] {
			result["skipped_name_conflicts"] = result["skipped_name_conflicts"].(int) + 1
			continue
		}
		state.duplicate[key] = len(state.accounts)
		state.nameIndex[incoming.Name] = true
		state.accounts = append(state.accounts, incoming)
		state.changed = true
		result["added_accounts"] = result["added_accounts"].(int) + 1
	}

	writes := make(map[string]any)
	if len(newSiteKeys) > 0 {
		if err := s.validateSites(sites); err != nil {
			return nil, errors.New("导入站点配置无效")
		}
		writes["newapi_sites.json"] = sites
	}
	for _, state := range states {
		if state.changed {
			writes[s.Repo.AccountsFile(state.site)] = state.accounts
		}
	}
	if len(writes) == 0 {
		return result, nil
	}
	if err := s.Repo.WriteBatchAtVersion(expectedVersion, writes); err != nil {
		if errors.Is(err, store.ErrRepositoryChanged) {
			return nil, errors.New("站点或账号配置已变化，请重新预览后导入")
		}
		return nil, errors.New("导入配置写入失败，请检查数据目录后重试")
	}
	if len(newSiteKeys) > 0 {
		if err := s.Checkin.Reconfigure(); err != nil {
			return nil, errors.New("站点已保存，但签到服务需要重启后重新读取配置")
		}
	}
	return result, nil
}

func (s *Server) importSites() ([]model.Site, error) {
	var sites []model.Site
	if err := s.Repo.Read("newapi_sites.json", &sites); err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return []model.Site{}, nil
		}
		return nil, err
	}
	return sites, nil
}

func (s *Server) prepareAllAPIHubSiteStates(plan *allapihub.Plan, sites []model.Site) (map[string]*allAPIHubSiteState, []string, error) {
	states := make(map[string]*allAPIHubSiteState)
	newSiteKeys := make([]string, 0)
	usedIDs := make(map[string]bool, len(sites))
	for _, site := range sites {
		usedIDs[site.ID] = true
	}
	for _, item := range plan.ImportableAccounts() {
		key := siteKey(item.Site())
		if states[key] != nil {
			continue
		}
		var matches []model.Site
		for _, site := range sites {
			if siteKey(site) == key {
				matches = append(matches, site)
			}
		}
		if len(matches) > 1 {
			return nil, nil, errors.New("同协议与域名存在多个站点，暂不能导入")
		}
		var site model.Site
		isNew := len(matches) == 0
		if isNew {
			site = item.Site()
			site.ID = uniqueImportedSiteID(site, usedIDs)
			site.AccountsFile = store.SiteAccountsFile(site.ID)
			if site.SystemID() == "sub2api" {
				site.CheckinProvider = "none"
			}
			usedIDs[site.ID] = true
			newSiteKeys = append(newSiteKeys, key)
		} else {
			site = matches[0]
		}
		accounts, err := s.Repo.Accounts(site)
		if err != nil {
			return nil, nil, errors.New("读取现有账号配置失败")
		}
		state := &allAPIHubSiteState{site: site, accounts: accounts, duplicate: make(map[string]int), nameIndex: make(map[string]bool)}
		for index, account := range accounts {
			state.nameIndex[account.Name] = true
			state.duplicate[importAccountKey(site, account)] = index
		}
		states[key] = state
	}
	sort.Strings(newSiteKeys)
	return states, newSiteKeys, nil
}

func uniqueImportedSiteID(site model.Site, used map[string]bool) string {
	parsed, _ := url.Parse(site.Domain)
	host := parsed.Hostname()
	base := unsafeSiteIDChars.ReplaceAllString(host, "-")
	base = strings.Trim(base, "-_")
	if base == "" {
		base = "site"
	}
	system := "newapi"
	if site.SystemID() == "sub2api" {
		system = "sub2api"
	}
	base = "allhub-" + system + "-" + base
	for suffix := 1; ; suffix++ {
		candidate := base
		if suffix > 1 {
			candidate = fmt.Sprintf("%s-%d", base, suffix)
		}
		if !used[candidate] {
			return candidate
		}
	}
}

func siteKey(site model.Site) string {
	return site.SystemID() + "\x00" + normalizeImportDomain(site.Domain)
}

func normalizeImportDomain(value string) string {
	parsed, err := url.Parse(strings.TrimSpace(value))
	if err != nil {
		return strings.TrimRight(strings.ToLower(strings.TrimSpace(value)), "/")
	}
	parsed.Scheme = strings.ToLower(parsed.Scheme)
	parsed.Host = strings.ToLower(parsed.Host)
	parsed.Path = strings.TrimRight(parsed.Path, "/")
	parsed.RawPath = ""
	return strings.TrimRight(parsed.String(), "/")
}

func importAccountKey(site model.Site, account model.Account) string {
	return siteKey(site) + "\x00" + account.Auth + "\x00" + strings.TrimSpace(account.Identity())
}

func replaceImportedCredentials(existing, incoming model.Account) model.Account {
	existing.Auth = incoming.Auth
	existing.AccessToken = incoming.AccessToken
	existing.UpstreamSessionToken = incoming.UpstreamSessionToken
	existing.UpstreamRefreshToken = incoming.UpstreamRefreshToken
	existing.UpstreamSessionExpiresAt = incoming.UpstreamSessionExpiresAt
	existing.Email = incoming.Email
	existing.Password = incoming.Password
	existing.UserID = incoming.UserID
	existing.Cookies = incoming.Cookies
	existing.APIUser = incoming.APIUser
	return existing
}
