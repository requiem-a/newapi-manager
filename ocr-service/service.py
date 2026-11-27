"""Local, image-only captcha OCR. No account credentials or upstream requests."""
import argparse
import base64
import binascii
import hmac
import io
import json
import math
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageChops

MAX_BODY = 1_500_000
MAX_IMAGE = 1 << 20
ENGINE = "ddddocr-1.5.6-cpu"


def image_bytes(value):
    if not isinstance(value, str) or not value.startswith("data:image/png;base64,"):
        raise ValueError("expected a PNG data URL")
    try:
        raw = base64.b64decode(value.partition(",")[2], validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("invalid image encoding") from error
    if not raw or len(raw) > MAX_IMAGE:
        raise ValueError("image size out of range")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "PNG" or not (1 <= image.width <= 1024 and 1 <= image.height <= 256):
                raise ValueError("image dimensions or format out of range")
            image.verify()
    except (OSError, SyntaxError) as error:
        raise ValueError("invalid PNG") from error
    return raw


def decode_probabilities(result):
    """CTC collapse; blanks separate repeated characters, e.g. 2,blank,2."""
    chars, scores, previous = [], [], ""
    for row in result["probability"]:
        index = max(range(len(row)), key=row.__getitem__)
        char, score = result["charsets"][index], float(row[index])
        if not math.isfinite(score):
            raise ValueError("invalid model probability")
        if char:
            if char != previous:
                chars.append(char)
                scores.append(score)
            else:
                scores[-1] = max(scores[-1], score)
        previous = char
    return "".join(chars), min(scores, default=0.0)


class Recognizer:
    def __init__(self):
        import ddddocr
        self.model = ddddocr.DdddOcr(show_ad=False, use_gpu=False)
        self.model.set_ranges(6)  # ASCII letters + digits, case preserved.

    def recognize(self, raw):
        # Preserve faint colored glyphs that ordinary luminance turns white.
        with Image.open(io.BytesIO(raw)) as image:
            red, green, blue = image.convert("RGB").split()
            enhanced = ImageChops.darker(ImageChops.darker(red, green), blue)
            buffer = io.BytesIO()
            enhanced.save(buffer, format="PNG")
        candidates = []
        for data in (raw, buffer.getvalue()):
            text, score = decode_probabilities(self.model.classification(data, probability=True))
            if re.fullmatch(r"[A-Za-z0-9]{4,8}", text):
                candidates.append((text, score))
        if not candidates:
            return {"status": "unrecognized", "text": "", "confidence": 0, "engine": ENGINE}
        text, score = max(candidates, key=lambda item: item[1])
        agrees = len({item[0] for item in candidates}) == 1
        return {"status": "recognized" if score >= 0.7 and agrees else "needs_review",
                "text": text, "confidence": round(score, 4), "engine": ENGINE}


def make_server(host, port, token, recognizer):
    inference = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, *_args):
            pass  # Never log payloads, tokens, images or answers.

        def reply(self, status, body):
            data = json.dumps(body, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            return hmac.compare_digest(self.headers.get("Authorization", "").encode("utf-8"), ("Bearer " + token).encode("utf-8"))

        def do_GET(self):
            if self.path != "/health":
                self.reply(404, {"error": "not found"})
            elif not self.authorized():
                self.reply(401, {"error": "unauthorized"})
            else:
                self.reply(200, {"ready": True, "engine": ENGINE})

        def do_POST(self):
            if self.path != "/recognize":
                self.reply(404, {"error": "not found"})
                return
            if not self.authorized():
                self.reply(401, {"error": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY or self.headers.get("Transfer-Encoding"):
                    raise ValueError("request size out of range")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) or set(payload) != {"image"}:
                    raise ValueError("only image is accepted")
                raw = image_bytes(payload["image"])
            except (ValueError, TimeoutError):
                self.reply(400, {"error": "invalid image request"})
                return
            if not inference.acquire(blocking=False):
                self.reply(503, {"error": "recognizer busy"})
                return
            try:
                result = recognizer.recognize(raw)
            except Exception:
                self.reply(500, {"error": "recognition failed"})
            else:
                self.reply(200, result)
            finally:
                inference.release()

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8017)
    args = parser.parse_args()
    token = os.environ.get("CAPTCHA_OCR_TOKEN", "")
    if len(token) < 24 or not token.isascii() or any(c.isspace() for c in token):
        parser.error("CAPTCHA_OCR_TOKEN must contain at least 24 ASCII characters without whitespace")
    server = make_server(args.host, args.port, token, Recognizer())
    print(f"Captcha OCR ready on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
