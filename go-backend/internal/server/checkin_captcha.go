package server

import (
	"net/http"
	"strings"
)

func (s *Server) siteCheckinCaptcha(w http.ResponseWriter, r *http.Request, siteID string) {
	w.Header().Set("Cache-Control", "no-store")
	var req struct {
		Name        string `json:"name"`
		UserID      string `json:"user_id"`
		ChallengeID string `json:"challenge_id"`
		Code        string `json:"captcha_code"`
	}
	if jsonBody(r, &req) != nil || req.Name == "" || req.UserID == "" {
		writeStatus(w, http.StatusBadRequest, map[string]any{"success": false, "error": "请指定账号及用户 ID"})
		return
	}
	if req.ChallengeID == "" {
		out, err := s.Checkin.BeginCaptcha(r.Context(), siteID, req.Name, req.UserID)
		if err != nil {
			write(w, map[string]any{"success": false, "error": err.Error()})
			return
		}
		write(w, out)
		return
	}
	out, err := s.Checkin.CompleteCaptcha(r.Context(), siteID, req.Name, req.UserID, req.ChallengeID, strings.TrimSpace(req.Code))
	if err != nil {
		write(w, map[string]any{"success": false, "error": err.Error()})
		return
	}
	s.writeCheckinResponse(w, map[string]any{"success": true, "result": out, "status": s.Checkin.Status("site", siteID)}, "site", siteID)
}
