package checkin

func checkinResult(result Result, err error) Result {
	if err != nil {
		return Result{Status: statusFailed, Message: err.Error()}
	}
	var fallback string
	switch result.Status {
	case statusSigned:
		fallback = "签到成功"
	case statusAlready:
		fallback = "今日已签到"
	case statusManual:
		fallback = "需要浏览器验证"
	default:
		result.Status = statusFailed
		fallback = "签到失败"
	}
	if result.Message == "" {
		result.Message = fallback
	}
	return result
}

// ResultFromHTTP translates the existing upstream response fields at the adapter.
func ResultFromHTTP(result map[string]any, err error) (Result, error) {
	if err != nil {
		return Result{}, err
	}
	out := Result{Status: statusFailed, Message: stringAny(result["message"])}
	if boolAny(result["success"]) {
		out.Status = statusSigned
		if boolAny(result["already_signed"]) {
			out.Status = statusAlready
		}
		out.Quota = responseNumber(result["quota"])
		out.Used = responseNumber(result["used"])
	} else if result["status"] == statusManual || boolAny(result["requires_browser"]) || boolAny(result["needs_turnstile"]) || boolAny(result["turnstile_blocked"]) {
		out.Status = statusManual
	}
	return out, nil
}

func responseNumber(value any) *float64 {
	var n float64
	switch value.(type) {
	case float64, float32, int, int64:
		n = numberAny(value)
	default:
		return nil
	}
	return &n
}

func (r Result) response(name string) map[string]any {
	success := r.Status == statusSigned || r.Status == statusAlready
	out := map[string]any{"name": name, "success": success, "status": r.Status, "message": r.Message}
	if success {
		out["already_signed"] = r.Status == statusAlready
	}
	if r.Quota != nil {
		out["quota"] = *r.Quota
	}
	if r.Used != nil {
		out["used"] = *r.Used
	}
	return out
}
