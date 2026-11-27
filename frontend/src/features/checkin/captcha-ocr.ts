import type { CaptchaOCRResult } from "./checkin-api";

export function captchaSuggestion(result?: CaptchaOCRResult): string {
  return result && (result.status === "recognized" || result.status === "needs_review") && /^[A-Za-z0-9]{4,8}$/.test(result.text) ? result.text : "";
}

export function captchaOCRMessage(result?: CaptchaOCRResult): string {
  switch (result?.status) {
    case "recognized": return "已自动识别，请核对图片后提交；识别结果可修改。";
    case "needs_review": return "识别结果不确定，请核对并修改后提交。";
    case "unrecognized": return "未能可靠识别，请手动输入或换一张。";
    case "unavailable": return "自动识别暂不可用，可手动输入或换一张。";
    default: return "未启用自动识别，请手动输入验证码。";
  }
}
