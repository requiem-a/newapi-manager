# Local captcha OCR

The Go manager sends **only the PNG image** to this optional local CPU service.
The service uses `ddddocr 1.5.6` + ONNX Runtime with original-image and minimum
RGB-channel passes. CTC decoding preserves repeated digits and letter case.
The selected candidate is returned with a model score and review status. That
score is not a calibrated probability of correctness.

In API Manager, obtaining a captcha also requests OCR and pre-fills the input.
Users can edit the result, refresh the image, or type manually. Recognition does
not submit a check-in. Existing one-use challenge and identity checks still apply.
No cloud OCR, site PAT, account name, challenge ID, or manager login is sent to
the OCR service. Its shared secret authenticates only this local service.

## Windows

Python 3.11 or newer is required. From the repository root:

```powershell
./scripts/start-captcha-ocr.ps1
```

This creates `.venv-ocr`, installs pinned dependencies, starts a hidden worker,
checks readiness, and stores a random secret outside the repository at
`%LOCALAPPDATA%/api-manager/captcha-ocr/ocr.env`. It prints paths and status only.
Load the two settings from that private file into the **Go manager process**:

- `CAPTCHA_OCR_URL=http://127.0.0.1:8017`
- `CAPTCHA_OCR_TOKEN` = the generated service secret

The URL can also be supplied with `-captcha-ocr-url`. With no URL, manual captcha
entry continues to work. An unavailable worker falls back to manual entry after
at most three seconds. Stop the worker using the PID in `process-id.txt`, after
checking that it still refers to this virtual environment's Python process.

For a Go manager running in Docker and an OCR worker running on Windows, set the
manager URL to `http://host.docker.internal:8017` using the same secret. The app
container's env must explicitly include these variables. Merely adding them to
a Compose interpolation file does not automatically inject them into a container.

## Separate OCR container

The primary Go image remains free of Python/model dependencies.

```powershell
$env:CAPTCHA_OCR_TOKEN = '<a random shared secret of at least 24 characters>'
docker compose -f ocr-service/compose.yaml up -d --build
```

The example publishes only `127.0.0.1:8017`, runs as an unprivileged user with a
read-only filesystem, and caps memory/CPU. On a shared Docker network the Go app
may use `http://captcha-ocr:8017` without publishing the port. Docker setup needs
the same shared secret in both services. For container diagnostics use
`docker compose -f ocr-service/compose.yaml logs`.

## Contract

`POST /recognize`, `Authorization: Bearer <service-secret>`:

```json
{"image":"data:image/png;base64,..."}
```

```json
{"status":"recognized","text":"3682","confidence":0.9953,"engine":"ddddocr-1.5.6-cpu"}
```

`needs_review` marks uncertain/disagreeing candidates. `unrecognized` has no
candidate. Images must be PNG, at most 1 MiB decoded, 1024×256 pixels, with valid
encoding. Only 4–8 ASCII letters/digits are offered as candidates. One inference
runs at a time; busy requests return 503. The service does not retain images,
answers or request payload logs. `/health` also requires the service secret.

## Verification

```powershell
.venv-ocr/Scripts/python.exe -m unittest discover -s ocr-service -p test_service.py -v
.venv-ocr/Scripts/python.exe ocr-service/evaluate.py
python tests/captcha_ocr_browser.py
```

The 12 labeled development samples produced 10 correct candidates: 9 accepted,
1 marked for review, and 2 declined. This set guided preprocessing; it is not an
independent accuracy estimate. [Results](../docs/reviews/go-management/20261109-captcha-ocr/evaluation.json)
include every sample, including failures.

`tests/captcha_ocr_integration.py` exercises the real OCR worker and Go executable
through the built browser UI against a local upstream fixture. It requires
`CAPTCHA_OCR_TOKEN`, `--manager <built executable>`, and `--output <folder>`.

Model/library licenses: [ddddocr (MIT)](https://github.com/sml2h3/ddddocr),
[ONNX Runtime (MIT)](https://github.com/microsoft/onnxruntime). Models are included
in the pinned package and are loaded locally; no model download occurs on an
inference request. OCR does not handle Turnstile, sliders, image-selection puzzles,
or arbitrary verification schemes.
