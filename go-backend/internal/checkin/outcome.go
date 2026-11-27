package checkin

// checkinOutcome interprets an executed check-in, never a read-only Info probe.
// Errors take precedence; browser hints cannot override confirmed success.
func checkinOutcome(result map[string]any, err error) (status, message string) {
	if err != nil {
		return statusFailed, err.Error()
	}
	status, message = statusFailed, "签到失败"
	if boolAny(result["success"]) {
		status, message = statusSigned, "签到成功"
		if boolAny(result["already_signed"]) {
			status, message = statusAlready, "今日已签到"
		}
	} else if result["status"] == statusManual || boolAny(result["requires_browser"]) || boolAny(result["needs_turnstile"]) || boolAny(result["turnstile_blocked"]) {
		status, message = statusManual, "需要浏览器验证"
	}
	if supplied := stringAny(result["message"]); supplied != "" {
		message = supplied
	}
	return status, message
}
