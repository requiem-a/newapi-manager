import assert from "node:assert/strict";
import { captchaSuggestion, captchaOCRMessage } from "../frontend/src/features/checkin/captcha-ocr.ts";

assert.equal(captchaSuggestion({status:"recognized", text:"a2B8", confidence:.9}), "a2B8");
assert.equal(captchaSuggestion({status:"needs_review", text:"1244", confidence:.2}), "1244");
for (const status of ["disabled", "unavailable", "unrecognized"]) {
  assert.equal(captchaSuggestion({status, text:"1234"}), "");
  assert.match(captchaOCRMessage({status}), /手动/);
}
for (const text of ["", "1", "12 34", "中文验证码", "<script>"]) assert.equal(captchaSuggestion({status:"recognized",text}), "");
assert.match(captchaOCRMessage({status:"needs_review"}), /不确定/);
assert.equal(captchaSuggestion(), "");
console.log("captcha OCR: candidates preserve case; invalid/unavailable responses retain manual fallback");
