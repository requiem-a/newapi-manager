package model

import "strings"

type Site struct {
	ID           string `json:"id"`
	System       string `json:"system,omitempty"`
	Label        string `json:"label"`
	Domain       string `json:"domain"`
	Accent       string `json:"accent,omitempty"`
	Tier         string `json:"tier,omitempty"`
	UserInfoPath string `json:"user_info_path,omitempty"`
	SignInPath   string `json:"sign_in_path,omitempty"`
	StatusPath   string `json:"status_path,omitempty"`
	APIUserKey   string `json:"api_user_key,omitempty"`
	QuotaPerUnit int    `json:"quota_per_unit,omitempty"`
	Concurrency  int    `json:"concurrency,omitempty"`
	AutoCheckin  bool   `json:"auto_checkin,omitempty"`
	UseProxy     bool   `json:"use_proxy,omitempty"`
	Disabled     bool   `json:"disabled,omitempty"`
	AccountsFile string `json:"accounts_file,omitempty"`
	StateFile    string `json:"state_file,omitempty"`
	// CheckinProvider selects the protocol adapter. Empty keeps the generic
	// New API adapter for existing site files.
	CheckinProvider string `json:"checkin_provider,omitempty"`
	// CheckinMode is auto, server, or browser. It is metadata consumed by the
	// Go orchestrator; browser scripts are returned as managed assets.
	CheckinMode          string `json:"checkin_mode,omitempty"`
	CheckinScriptVersion string `json:"checkin_script_version,omitempty"`
	CheckinURL           string `json:"checkin_url,omitempty"`
	CheckinNotes         string `json:"checkin_notes,omitempty"`
}

func (s Site) SystemID() string {
	if s.System == "" {
		return "newapi"
	}
	return s.System
}

func (s Site) CheckinProviderID() string {
	if s.CheckinProvider != "" {
		return s.CheckinProvider
	}
	if s.SystemID() == "sub2api" {
		return "none"
	}
	return "newapi"
}

func (s Site) ManualCheckin() bool { return s.CheckinProviderID() == "manual" }
func (s Site) HasCheckin() bool    { return s.CheckinProviderID() != "none" }

type Account struct {
	Name                 string `json:"name"`
	Auth                 string `json:"auth,omitempty"`
	AccessToken          string `json:"access_token,omitempty"`
	UpstreamSessionToken string `json:"upstream_session_token,omitempty"`
	// UpstreamRefreshToken is an upstream Sub2API session-renewal credential.
	// It is never a New API management PAT or an inference key.
	UpstreamRefreshToken string `json:"upstream_refresh_token,omitempty"`
	// UpstreamSessionExpiresAt is the upstream access-session expiry as Unix seconds.
	UpstreamSessionExpiresAt int64             `json:"upstream_session_expires_at,omitempty"`
	Email                    string            `json:"email,omitempty"`
	UserID                   string            `json:"user_id,omitempty"`
	Cookies                  map[string]string `json:"cookies,omitempty"`
	APIUser                  string            `json:"api_user,omitempty"`
	Username                 string            `json:"username,omitempty"`
	Password                 string            `json:"password,omitempty"`
	Domain                   string            `json:"domain,omitempty"`
	LoginPath                string            `json:"login_path,omitempty"`
	Provider                 string            `json:"provider,omitempty"`
	Disabled                 bool              `json:"disabled,omitempty"`
}

func (a Account) Identity() string {
	if strings.EqualFold(a.Auth, "cookie") {
		return a.APIUser
	}
	if a.UserID != "" {
		return a.UserID
	}
	if a.Email != "" {
		return strings.ToLower(a.Email)
	}
	return a.Username
}

type Confirmation struct {
	Name      string  `json:"name"`
	Auth      string  `json:"auth,omitempty"`
	UserID    string  `json:"user_id"`
	Status    string  `json:"status"`
	CheckedAt float64 `json:"checked_at"`
}

type LoginRequest struct {
	Username string `json:"username"`
	Password string `json:"password"`
}

func LegacySite(kind string) Site {
	switch kind {
	case "cookie":
		return Site{ID: "anyrouter", Label: "AnyRouter", Domain: "https://anyrouter.top", UserInfoPath: "/api/user/self", SignInPath: "/api/user/sign_in", StatusPath: "/api/status", APIUserKey: "new-api-user", UseProxy: true}
	case "login":
		return Site{ID: "agentrouter", Label: "AgentRouter", Domain: "https://agentrouter.org", UserInfoPath: "/api/user/self", SignInPath: "/api/user/sign_in", StatusPath: "/api/status", APIUserKey: "new-api-user", UseProxy: true}
	default:
		return Site{ID: "anyrouter", Label: "AnyRouter", Domain: "https://anyrouter.top", UserInfoPath: "/api/user/self", SignInPath: "/api/user/sign_in", StatusPath: "/api/status", APIUserKey: "new-api-user", UseProxy: true}
	}
}
