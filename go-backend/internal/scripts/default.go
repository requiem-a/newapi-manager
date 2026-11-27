package scripts

import _ "embed"

//go:embed default-checkin.js
var defaultCheckin string

const DefaultVersion = "builtin-newapi-v1"

// Resolve selects a pinned version, then the active version. Only an absent
// selection uses the bundled default; a broken selected asset remains an error.
func (r *Registry) Resolve(siteID, version string, allowDefault bool) (Manifest, string, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if err := validateSite(siteID); err != nil {
		return Manifest{}, "", err
	}
	if version == "" {
		state, err := r.readStateLocked(siteID)
		if err != nil {
			return Manifest{}, "", err
		}
		version = state.ActiveVersion
		if version == "" {
			if !allowDefault {
				return Manifest{}, "", ErrNotFound
			}
			return Manifest{SiteID: siteID, Version: DefaultVersion, EntryPoint: defaultEntry, SHA256: digest([]byte(defaultCheckin)), Size: int64(len(defaultCheckin))}, defaultCheckin, nil
		}
	}
	return r.readLocked(siteID, version)
}
