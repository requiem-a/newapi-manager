package allapihub

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"math"
	"net/url"
	"strconv"
	"strings"

	"newapi-manager/internal/model"
)

const (
	versionV1 = "1.0"
	versionV2 = "2.0"
	versionV3 = "3.0"
	versionV4 = "4.0"
)

type Outcome string

const (
	OutcomeImportable Outcome = "importable"
	OutcomeSkipped    Outcome = "skipped"
	OutcomeInvalid    Outcome = "invalid"
)

var ErrUnsupportedVersion = errors.New("不支持的 All API Hub 备份版本")

// RecordSummary contains review metadata only, never credentials or raw fields.
type RecordSummary struct {
	Index       int     `json:"index"`
	Outcome     Outcome `json:"outcome"`
	SiteSystem  string  `json:"site_system,omitempty"`
	SiteName    string  `json:"site_name,omitempty"`
	SiteDomain  string  `json:"site_domain,omitempty"`
	AccountName string  `json:"account_name,omitempty"`
	Identity    string  `json:"identity,omitempty"`
	AuthType    string  `json:"auth_type,omitempty"`
	Reason      string  `json:"reason,omitempty"`
}

type Summary struct {
	Version    string          `json:"version"`
	Timestamp  int64           `json:"timestamp"`
	Importable int             `json:"importable"`
	Skipped    int             `json:"skipped"`
	Invalid    int             `json:"invalid"`
	Records    []RecordSummary `json:"records"`
}

type plannedRecord struct {
	summary       RecordSummary
	site          model.Site
	account       model.Account
	refreshToken  string
	sessionExpiry int64
}

// Plan keeps credentials private and provides a separate redacted Summary.
type Plan struct {
	version   string
	timestamp int64
	records   []plannedRecord
}

// ImportableAccount exposes credentials only through explicit accessors. Its
// default JSON encoding is empty, preventing accidental preview serialization.
type ImportableAccount struct {
	record plannedRecord
}

func (a ImportableAccount) SourceIndex() int       { return a.record.summary.Index }
func (a ImportableAccount) Site() model.Site       { return a.record.site }
func (a ImportableAccount) Account() model.Account { return a.record.account }

func (a ImportableAccount) RefreshCredentials() (string, int64) {
	return a.record.refreshToken, a.record.sessionExpiry
}

func (p *Plan) Summary() Summary {
	summary := Summary{
		Version: p.version, Timestamp: p.timestamp,
		Records: make([]RecordSummary, 0, len(p.records)),
	}
	for _, record := range p.records {
		summary.Records = append(summary.Records, record.summary)
		switch record.summary.Outcome {
		case OutcomeImportable:
			summary.Importable++
		case OutcomeSkipped:
			summary.Skipped++
		case OutcomeInvalid:
			summary.Invalid++
		}
	}
	return summary
}

func (p *Plan) ImportableAccounts() []ImportableAccount {
	accounts := make([]ImportableAccount, 0)
	for _, record := range p.records {
		if record.summary.Outcome == OutcomeImportable {
			accounts = append(accounts, ImportableAccount{record: record})
		}
	}
	return accounts
}

// Parse accepts account backups written by All API Hub versions 1.0 through
// 4.0. Unknown site/auth combinations stay visible as skipped preview records.
func Parse(input []byte) (*Plan, error) {
	var envelope map[string]json.RawMessage
	if err := json.Unmarshal(input, &envelope); err != nil || envelope == nil {
		return nil, errors.New("All API Hub 备份 JSON 无效")
	}

	version := versionV1
	if raw, exists := envelope["version"]; exists {
		if err := json.Unmarshal(raw, &version); err != nil {
			return nil, errors.New("All API Hub 备份版本字段无效")
		}
	}
	if !supportedVersion(version) {
		return nil, ErrUnsupportedVersion
	}
	if raw, exists := envelope["type"]; exists {
		var kind string
		if json.Unmarshal(raw, &kind) != nil || kind != "accounts" {
			return nil, errors.New("All API Hub 备份类型不包含可导入的账号")
		}
	}
	timestamp, err := parseTimestamp(envelope["timestamp"], version == versionV1)
	if err != nil {
		return nil, err
	}

	accountsRaw, found := envelope["accounts"]
	if !found && version == versionV1 {
		var legacy struct {
			Accounts json.RawMessage `json:"accounts"`
		}
		if raw, ok := envelope["data"]; ok && json.Unmarshal(raw, &legacy) == nil {
			accountsRaw = legacy.Accounts
			found = len(accountsRaw) > 0
		}
	}
	if !found {
		return nil, errors.New("All API Hub 备份缺少账号数据")
	}

	accountRows, err := readAccountRows(accountsRaw, version)
	if err != nil {
		return nil, err
	}
	plan := &Plan{version: version, timestamp: timestamp, records: make([]plannedRecord, 0, len(accountRows))}
	for index, raw := range accountRows {
		plan.records = append(plan.records, parseRecord(index+1, raw))
	}
	return plan, nil
}

func supportedVersion(version string) bool {
	switch version {
	case versionV1, versionV2, versionV3, versionV4:
		return true
	default:
		return false
	}
}

func parseTimestamp(raw json.RawMessage, allowString bool) (int64, error) {
	if len(raw) == 0 || string(raw) == "null" {
		return 0, errors.New("All API Hub 备份缺少时间戳")
	}
	var value float64
	if err := json.Unmarshal(raw, &value); err != nil {
		if !allowString {
			return 0, errors.New("All API Hub 备份时间戳无效")
		}
		var text string
		if json.Unmarshal(raw, &text) != nil {
			return 0, errors.New("All API Hub 备份时间戳无效")
		}
		value, err = strconv.ParseFloat(strings.TrimSpace(text), 64)
		if err != nil {
			return 0, errors.New("All API Hub 备份时间戳无效")
		}
	}
	if math.IsNaN(value) || math.IsInf(value, 0) || value <= 0 || value > math.MaxInt64 {
		return 0, errors.New("All API Hub 备份时间戳无效")
	}
	return int64(value), nil
}

func readAccountRows(raw json.RawMessage, version string) ([]json.RawMessage, error) {
	if len(raw) == 0 || string(raw) == "null" {
		return nil, errors.New("All API Hub 备份账号数据无效")
	}
	var rows []json.RawMessage
	if raw[0] == '[' {
		if version == versionV4 {
			return nil, errors.New("All API Hub 4.0 账号数据结构无效")
		}
		if err := json.Unmarshal(raw, &rows); err != nil {
			return nil, errors.New("All API Hub 备份账号数据无效")
		}
		return rows, nil
	}

	var accountConfig map[string]json.RawMessage
	if err := json.Unmarshal(raw, &accountConfig); err != nil || accountConfig == nil {
		return nil, errors.New("All API Hub 备份账号数据无效")
	}
	if version == versionV4 {
		var schemaVersion int
		if json.Unmarshal(accountConfig["schemaVersion"], &schemaVersion) != nil || schemaVersion != 1 {
			return nil, errors.New("All API Hub 4.0 账号数据版本无效")
		}
	}
	if err := json.Unmarshal(accountConfig["accounts"], &rows); err != nil || rows == nil {
		return nil, errors.New("All API Hub 备份账号列表无效")
	}
	return rows, nil
}

func parseRecord(index int, raw json.RawMessage) plannedRecord {
	row, ok := readObject(raw)
	if !ok {
		return invalidRecord(index, "账号记录格式无效")
	}
	accountInfo, ok := objectField(row, "account_info")
	if !ok {
		return invalidRecord(index, "账号身份信息无效")
	}
	accountID, idOK := stringField(accountInfo, "id")
	username, _ := stringField(accountInfo, "username")
	accessToken, tokenOK := stringField(accountInfo, "access_token")
	accountID, username, accessToken = strings.TrimSpace(accountID), strings.TrimSpace(username), strings.TrimSpace(accessToken)

	siteType, typeOK := stringField(row, "site_type")
	if !typeOK || strings.TrimSpace(siteType) == "" {
		return invalidRecord(index, "站点类型字段无效")
	}
	system, supportedSite := importSystem(strings.TrimSpace(siteType))
	if !supportedSite {
		return plannedRecord{summary: RecordSummary{Index: index, Outcome: OutcomeSkipped, Reason: "站点类型暂不支持"}}
	}

	siteURL, urlOK := stringField(row, "site_url")
	if !urlOK {
		return invalidRecord(index, "站点地址无效")
	}
	domain, host, validURL := normalizeSiteURL(siteURL)
	if !validURL {
		return invalidRecord(index, "站点地址无效")
	}

	siteName, _ := stringField(row, "site_name")
	siteName = strings.TrimSpace(siteName)
	if siteName == "" {
		siteName = host
	}
	accountName := username
	if accountName == "" {
		accountName, _ = stringField(row, "id")
		accountName = strings.TrimSpace(accountName)
	}
	if accountName == "" {
		accountName = accountID
	}
	if accountName == "" {
		return invalidRecord(index, "账号名称与身份不能为空")
	}
	if !idOK || accountID == "" {
		return invalidRecord(index, "账号上游身份不能为空")
	}

	authType, authOK := stringField(row, "authType")
	if !authOK {
		return invalidRecord(index, "账号认证方式字段无效")
	}
	authType = strings.TrimSpace(authType)

	site := model.Site{System: system, Label: siteName, Domain: domain, Tier: "public", Concurrency: 10, QuotaPerUnit: 500000}
	if system == "sub2api" {
		site.QuotaPerUnit = 1
	}
	account := model.Account{Name: accountName, UserID: accountID}
	summary := RecordSummary{
		Index: index, Outcome: OutcomeImportable, SiteSystem: system,
		SiteName: siteName, SiteDomain: domain, AccountName: accountName,
		Identity: accountID, AuthType: authType,
	}
	record := plannedRecord{summary: summary, site: site, account: account}

	switch system {
	case "newapi":
		switch authType {
		case "access_token":
			if !tokenOK || accessToken == "" {
				return invalidRecord(index, "New API 管理访问令牌缺失")
			}
			account.Auth, account.AccessToken = "token", accessToken
		case "cookie":
			cookieAuth, exists := objectField(row, "cookieAuth")
			cookieValue, cookieString := stringField(cookieAuth, "sessionCookie")
			if !exists || !cookieString || strings.TrimSpace(cookieValue) == "" {
				return invalidRecord(index, "New API Cookie 会话缺失")
			}
			cookies, err := parseCookieHeader(cookieValue)
			if err != nil || cookies["session"] == "" {
				return invalidRecord(index, "New API Cookie 会话格式不受支持")
			}
			account.Auth, account.APIUser, account.Cookies = "cookie", accountID, cookies
		default:
			return plannedRecord{summary: skippedSummary(index, "newapi", siteName, domain, accountName, accountID, authType, "New API 认证方式暂不支持")}
		}
	case "sub2api":
		if authType != "access_token" {
			return plannedRecord{summary: skippedSummary(index, system, siteName, domain, accountName, accountID, authType, "Sub2API 认证方式暂不支持")}
		}
		if !tokenOK || accessToken == "" {
			return invalidRecord(index, "Sub2API 上游访问会话缺失")
		}
		subAuth, exists := objectField(row, "sub2apiAuth")
		refreshToken, refreshOK := stringField(subAuth, "refreshToken")
		if !exists || !refreshOK || strings.TrimSpace(refreshToken) == "" {
			return plannedRecord{summary: skippedSummary(index, system, siteName, domain, accountName, accountID, authType, "Sub2API 刷新会话缺失，不能安全降级为一次性会话")}
		}
		expiresAt, err := sessionExpiry(subAuth, accessToken)
		if err != nil {
			return invalidRecord(index, "Sub2API 会话过期信息无效")
		}
		account.Auth, account.UpstreamSessionToken = "session", accessToken
		record.account = account
		record.refreshToken, record.sessionExpiry = strings.TrimSpace(refreshToken), expiresAt
	}

	if disabled, present := boolField(row, "disabled"); present {
		account.Disabled = disabled
	}
	record.account = account
	return record
}

func importSystem(siteType string) (string, bool) {
	switch siteType {
	case "new-api":
		return "newapi", true
	case "sub2api":
		return "sub2api", true
	default:
		return "", false
	}
}

func normalizeSiteURL(value string) (domain, hostname string, ok bool) {
	parsed, err := url.Parse(strings.TrimSpace(value))
	if err != nil || parsed.Hostname() == "" || parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" {
		return "", "", false
	}
	parsed.Scheme = strings.ToLower(parsed.Scheme)
	if parsed.Scheme != "http" && parsed.Scheme != "https" {
		return "", "", false
	}
	parsed.Host = strings.ToLower(parsed.Host)
	parsed.Path = strings.TrimRight(parsed.Path, "/")
	parsed.RawPath = ""
	return strings.TrimRight(parsed.String(), "/"), parsed.Hostname(), true
}

func parseCookieHeader(value string) (map[string]string, error) {
	cookies := make(map[string]string)
	for _, part := range strings.Split(value, ";") {
		name, cookieValue, ok := strings.Cut(strings.TrimSpace(part), "=")
		name, cookieValue = strings.TrimSpace(name), strings.TrimSpace(cookieValue)
		if !ok || name == "" || strings.ContainsAny(name, " \t\r\n,;=") || strings.ContainsAny(cookieValue, "\r\n;") {
			return nil, errors.New("invalid cookie header")
		}
		for _, char := range name {
			switch char {
			case '(', ')', '<', '>', '@', ',', ';', ':', '\\', '"', '/', '[', ']', '?', '=', '{', '}', ' ':
				return nil, errors.New("invalid cookie name")
			}
			if char < 0x21 || char > 0x7e {
				return nil, errors.New("invalid cookie name")
			}
		}
		cookies[name] = cookieValue
	}
	if len(cookies) == 0 {
		return nil, errors.New("empty cookie header")
	}
	return cookies, nil
}

func sessionExpiry(subAuth map[string]json.RawMessage, accessToken string) (int64, error) {
	if raw, exists := subAuth["tokenExpiresAt"]; exists && string(raw) != "null" {
		var timestamp float64
		if err := json.Unmarshal(raw, &timestamp); err != nil || math.IsNaN(timestamp) || math.IsInf(timestamp, 0) || timestamp <= 0 || timestamp > math.MaxInt64 {
			return 0, errors.New("invalid session expiry")
		}
		// All API Hub stores tokenExpiresAt as Unix milliseconds.
		if timestamp < 1e12 {
			return 0, errors.New("unsupported session expiry unit")
		}
		return int64(timestamp / 1000), nil
	}
	return jwtExpiry(accessToken), nil
}

func jwtExpiry(token string) int64 {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return 0
	}
	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return 0
	}
	var claims map[string]json.RawMessage
	if json.Unmarshal(payload, &claims) != nil {
		return 0
	}
	var expiry int64
	if json.Unmarshal(claims["exp"], &expiry) != nil || expiry <= 0 {
		return 0
	}
	return expiry
}

func readObject(raw json.RawMessage) (map[string]json.RawMessage, bool) {
	var value map[string]json.RawMessage
	if json.Unmarshal(raw, &value) != nil || value == nil {
		return nil, false
	}
	return value, true
}

func objectField(source map[string]json.RawMessage, key string) (map[string]json.RawMessage, bool) {
	raw, ok := source[key]
	if !ok {
		return nil, false
	}
	return readObject(raw)
}

func stringField(source map[string]json.RawMessage, key string) (string, bool) {
	raw, ok := source[key]
	if !ok {
		return "", false
	}
	var value string
	if err := json.Unmarshal(raw, &value); err != nil {
		return "", false
	}
	return value, true
}

func boolField(source map[string]json.RawMessage, key string) (bool, bool) {
	raw, ok := source[key]
	if !ok {
		return false, false
	}
	var value bool
	if json.Unmarshal(raw, &value) != nil {
		return false, false
	}
	return value, true
}

func invalidRecord(index int, reason string) plannedRecord {
	return plannedRecord{summary: RecordSummary{Index: index, Outcome: OutcomeInvalid, Reason: reason}}
}

func skippedSummary(index int, system, siteName, domain, accountName, identity, authType, reason string) RecordSummary {
	return RecordSummary{
		Index: index, Outcome: OutcomeSkipped, SiteSystem: system,
		SiteName: siteName, SiteDomain: domain, AccountName: accountName,
		Identity: identity, AuthType: authType, Reason: reason,
	}
}
