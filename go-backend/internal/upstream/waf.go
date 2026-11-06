package upstream

import (
	"encoding/hex"
	"fmt"
	"net/http"
	"regexp"
	"strings"
)

var wafChallenge = regexp.MustCompile(`arg1='([0-9A-Fa-f]+)'`)
var esaRule = regexp.MustCompile(`Denied by (\w+)`)
var wafPositions = []int{15, 35, 29, 24, 33, 16, 1, 38, 10, 9, 19, 31, 40, 27, 22, 23, 25, 13, 6, 11, 39, 18, 20, 8, 14, 21, 32, 26, 2, 30, 7, 4, 17, 5, 3, 28, 34, 37, 12, 36}

func solveChallenge(arg string) (string, error) {
	if len(arg) != 40 {
		return "", fmt.Errorf("unknown WAF challenge shape")
	}
	q := make([]byte, 40)
	for i, pos := range wafPositions {
		q[i] = arg[pos-1]
	}
	data, err := hex.DecodeString(string(q))
	if err != nil {
		return "", err
	}
	mask, _ := hex.DecodeString("3000176000856006061501533003690027800375")
	for i := range data {
		data[i] ^= mask[i]
	}
	return hex.EncodeToString(data), nil
}

func addWAFProof(req *http.Request, resp *http.Response, proof string) {
	cookies := map[string]string{}
	for _, cookie := range req.Cookies() {
		cookies[cookie.Name] = cookie.Value
	}
	for _, cookie := range resp.Cookies() {
		switch cookie.Name {
		case "acw_tc", "cdn_sec_tc", "acw_sc__v2":
			if cookie.Value != "" {
				cookies[cookie.Name] = cookie.Value
			}
		}
	}
	cookies["acw_sc__v2"] = proof
	req.Header.Del("Cookie")
	for name, value := range cookies {
		req.AddCookie(&http.Cookie{Name: name, Value: value})
	}
}

func blockedResponse(status int, raw []byte) map[string]any {
	match := esaRule.FindSubmatch(raw)
	if status != 200 && len(match) > 1 {
		if strings.Contains(strings.ToLower(string(match[1])), "ratelimit") {
			return map[string]any{"success": false, "blocked": "ratelimit", "message": "站点限流：出口 IP 被 ESA 临时封禁，请过一段时间再试"}
		}
		return map[string]any{"success": false, "blocked": "http", "message": "被站点安全策略拦截"}
	}
	return nil
}
