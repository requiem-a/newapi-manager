package model

import "encoding/json"

// Missing fields retain the Python model defaults; explicit false is preserved.
func (s *Site) UnmarshalJSON(data []byte) error {
	type plain Site
	value := plain{Accent: "orange", Tier: "public", UserInfoPath: "/api/user/self", SignInPath: "/api/user/checkin", StatusPath: "/api/status", APIUserKey: "new-api-user", QuotaPerUnit: 500000, Concurrency: 10, AutoCheckin: true, UseProxy: true}
	if err := json.Unmarshal(data, &value); err != nil {
		return err
	}
	*s = Site(value)
	return nil
}

func (s Site) MarshalJSON() ([]byte, error) {
	type plain Site
	return json.Marshal(struct {
		plain
		AutoCheckin bool `json:"auto_checkin"`
		UseProxy    bool `json:"use_proxy"`
		Disabled    bool `json:"disabled"`
	}{plain(s), s.AutoCheckin, s.UseProxy, s.Disabled})
}
