import base64
import io
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image
from service import decode_probabilities, image_bytes, make_server


def fixture_image(width=120, height=40):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


class FakeRecognizer:
    def __init__(self):
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def recognize(self, raw):
        self.calls += 1
        self.entered.set()
        self.release.wait(3)
        return {"status": "recognized", "text": "1234", "confidence": .9}


class ServiceTests(unittest.TestCase):
    def test_ctc_repeats_and_blank(self):
        result = decode_probabilities({"charsets": ["", "2", "5"], "probability": [
            [.1, .9, 0], [.05, .95, 0], [.9, .1, 0], [.1, .8, .1], [0, .1, .9]]})
        self.assertEqual(result, ("225", .8))

    def test_image_limits(self):
        self.assertTrue(image_bytes(fixture_image()))
        for value in [None, "https://example.invalid/image.png", "data:image/svg+xml;base64,eA==", "data:image/png;base64,not-base64", fixture_image(1025)]:
            with self.assertRaises(ValueError):
                image_bytes(value)

    def test_authenticated_image_only_http_and_busy(self):
        model = FakeRecognizer()
        server = make_server("127.0.0.1", 0, "fixture-service-token", model)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(payload, token="fixture-service-token"):
            req = Request(f"http://127.0.0.1:{server.server_port}/recognize", data=json.dumps(payload).encode(), headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            try:
                with urlopen(req, timeout=3) as res:
                    self.assertEqual(res.headers["Cache-Control"], "no-store")
                    return res.status, json.load(res)
            except HTTPError as res:
                return res.code, json.load(res)

        try:
            self.assertEqual(request({"image": fixture_image()}, "wrong")[0], 401)
            for payload in [{"image": fixture_image(), "management_pat": "forbidden"}, [], {"image": "not an image"}]:
                self.assertEqual(request(payload)[0], 400)
            self.assertEqual(model.calls, 0)
            self.assertEqual(request({"image": fixture_image()})[1]["text"], "1234")
            model.entered.clear()
            model.release.clear()
            background = threading.Thread(target=lambda: request({"image": fixture_image()}))
            background.start()
            self.assertTrue(model.entered.wait(2))
            self.assertEqual(request({"image": fixture_image()})[0], 503)
            model.release.set()
            background.join(3)
            self.assertEqual(model.calls, 2)
        finally:
            model.release.set()
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
