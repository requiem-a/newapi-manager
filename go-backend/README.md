# API Manager — Go backend

This directory contains the Go management service for API Manager (formerly New API Manager), supporting New API and Sub2API sites. It preserves the existing JSON files, `_ref` account addressing, credential separation, and frontend response envelopes. Go is the current production entry point; the Python source is retained for rollback. Internal module, command and data identifiers keep their existing names for compatibility.

Run it on the development port with:

```powershell
$env:AUTH_USERNAME = "admin"
$env:AUTH_PASSWORD = "change-me"
go run ./cmd/newapi-manager -data-dir .\data -addr 127.0.0.1:8004 -static-dir ..\frontend\dist
```

The service covers account/site configuration, balance observations and usage history, calling-key list/create/delete with cache generations, check-in state and browser confirmation, monitoring, and recurring task shutdown. Upstream calls are cancellable and tests use `httptest`; no real account or site is contacted by the test suite.

The Go provider supports generic New API PAT/Cookie requests, AgentRouter login/session reuse, explicitly configured mihomo rotation, and AnyRouter Cookie renewal with identity verification. AgentRouter sessions live in memory for six hours; the Python session cache is not imported. Standard Go TLS does not imitate curl_cffi's Chrome fingerprint, and live WAF/Turnstile compatibility has not been verified. AgentRouter has no proven read-only daily check-in endpoint; the status probe reports that limit instead of logging in to guess.

Use Go 1.24 or newer. `AUTH_PASSWORD` is required. The default listener is loopback port 8004; the Python service on 8003 is not changed. Keep Go on an isolated data copy: Go and upgraded Python now share a process-level data-directory lock. A second cooperating service or backup tool is rejected until the first owner finishes cleanup. Older Python builds do not use this lock and must be stopped before migration; direct repository scripts and external custom data paths also require explicit coordination.

Automatic work is opt-in with `-automatic`. It restores configured check-in switches, performs eligible startup catch-up, schedules check-in at local 00:00:10 and balance snapshots at midnight. Without that flag, management and manual actions remain available but daily work is not started. Settings edits do not silently opt in. Slow AgentRouter check-in uses the saved minute interval; stopping or exiting waits for work to finish cleanup.

Optional proxy rotation uses `-mihomo-controller` and `-mihomo-group` (or `MIHOMO_CONTROLLER` / `MIHOMO_GROUP`), plus `MIHOMO_SECRET`. Nothing reads the user's mihomo configuration file. Rotation restores the original selection after completion/cancellation; a failed restoration blocks later proxy operations for that controller/group. Recovery is available to embedding applications through `RecoverRotation(ctx)`; the CLI does not silently clear that condition. The implementation has a bounded node budget and does not reproduce Python's public-IP deduplication or candidate-WAF probing.

SMTP monitoring accepts the existing nested `email` payload. Port 465 uses TLS; other ports require STARTTLS. Failed delivery is eligible for retry, confirmed delivery is deduplicated until balance recovers, and Stop/Close cancels and drains the transaction. SMTP passwords are not saved with monitor preferences.

Persistent account, site, usage and check-in files retain their existing JSON shapes. Go uses `go_keys_cache.json` plus `go_keys_cache.invalid` for its own derived key cache, preserving Python's `keys_cache.json`. A durable invalidation marker prevents a completed deletion from restoring stale keys after a cache-write failure. Script assets remain content-only; no Playwright task runner is included.

Graphic captcha check-in can optionally prefill a locally recognized code. Configure `CAPTCHA_OCR_URL` (or `-captcha-ocr-url`) and the dedicated `CAPTCHA_OCR_TOKEN` for the separate CPU OCR service. Only the image is sent; candidates remain editable and check-in submission stays explicit. An unavailable service falls back to manual input within three seconds. Setup, sample results and Docker/Windows instructions: [local OCR](../ocr-service/README.md).

Validation and remaining migration gates: [2026-11-06 delivery report](../docs/reviews/go-management/20261106/report.md). The production entry point remains Python; SQLite, live-site validation and the production data switch are not part of this offline delivery.

Run local checks from this directory:

```powershell
$env:GOTOOLCHAIN = "local"
$env:GOPROXY = "off"
$env:GOSUMDB = "off"
go test -race -count=1 ./...
go vet ./...
go build ./...
```

The race check requires a working C compiler on Windows. Tests use temporary directories, local HTTP/SMTP servers or in-memory transports, never real accounts.

Site records may set `checkin_provider` and `checkin_mode` (`auto`, `server`, or `browser`). Empty provider values remain compatible with the generic `newapi` adapter. The provider registry owns protocol behavior while the check-in service owns cancellation and state, so a new site protocol can be added without copying the scheduler or persistence code.

Sub2API account authentication supports manager-initiated password/TOTP login and refresh-token renewal. When the site requires browser login, the manager opens a separate Chromium process with a fresh temporary profile per account challenge. Up to two account browser logins can be active at once. Sites configured to use the manager proxy use that same proxy-pool endpoint in Chromium. This reuses the pool but does not pin an exit for the whole browser session. A configured local OCR service can recognize supported 4–8 character image codes and submit one high-confidence candidate. Uncertain or unsupported challenges remain visible for the user to complete. Install Chrome/Chromium on the host to enable browser login and configure `CAPTCHA_OCR_URL` plus `CAPTCHA_OCR_TOKEN` to enable local OCR. The manager only captures the configured site's login and identity responses and does not expose session tokens to the frontend.

## Deploy all components to a Linux server

Use [the server Compose override](../compose.server.yaml) with the base Compose file. API Manager, the Chromium desktop and the OCR service run on the server. The desktop is shared by the API Manager operator and uses its own password. The browser worker creates a temporary Chromium profile for each challenge. Only the API Manager container mounts the account data.

1. Build the three images on a machine with Docker, Go, Node, pnpm and PowerShell. Install the frontend dependencies from the lockfile first. Use the server's architecture for `-Architecture`.

   ```powershell
   ./scripts/build-container.ps1 -ServerImages -ImageTag api-manager:server -PreviousContainer ''
   docker save -o api-manager-server.tar api-manager:server api-manager-browser:local api-manager-ocr:local
   ```

2. Transfer the archive and the two Compose files to the server and run `docker load -i api-manager-server.tar`. Copy or restore the data directory with `newapi-data` after stopping any other instance that uses the same accounts for automatic tasks. The server directory must be writable by UID 10001. For a fresh installation create an empty directory owned by that UID.
3. In the server deployment directory create a private `runtime.env` with `NEWAPI_IMAGE=api-manager:server`, `NEWAPI_HOST_DATA_DIR`, `AUTH_PASSWORD`, `BROWSER_WORKER_TOKEN`, `CAPTCHA_OCR_TOKEN` and `BROWSER_VNC_PASSWORD`. Use separate random secrets for each token and `AUTH_PASSWORD`. Generate each service token with `openssl rand -hex 32` and the desktop password with `openssl rand -hex 4`.

   ```sh
   docker compose --env-file runtime.env -f compose.yaml -f compose.server.yaml up -d --no-build --wait
   ```

4. From your computer open an SSH tunnel to the server.

   ```sh
   ssh -N -L 8003:127.0.0.1:8003 -L 6080:127.0.0.1:6080 user@server
   ```

   Open `http://127.0.0.1:8003` for API Manager and `http://127.0.0.1:6080/vnc.html` for the Chromium desktop. Initiate the Sub2API login in API Manager, then switch to the desktop if the site asks for interaction. Enter the desktop password when prompted. If port 8003 is already in use on your computer, choose another local port in the SSH command. The desktop is intended for the operator over SSH. The browser control and OCR ports stay on the Compose network.

## Versioned check-in scripts

Check-in script assets are isolated by `site_id` under `checkin-scripts/<site_id>/versions/<version>`. Each version has an immutable `script` file and a JSON manifest containing its byte count and SHA-256 digest. Registration rejects path traversal, NUL bytes, oversized content, and a caller-supplied digest that does not match the exact bytes. Reads and activation verify the complete digest; listings use the manifest and a cheap size check so large registries do not reread every script.

The authenticated API is content-only and never executes an entrypoint:

- `POST /api/checkin/scripts` registers `{site_id, version, script, entrypoint?, sha256?}`.
- `GET /api/checkin/scripts?site_id=<id>` lists verified versions and the active version.
- `GET /api/checkin/scripts/<site_id>/versions/<version>` reads a verified manifest and script.
- `POST /api/checkin/scripts/<site_id>/activate` (body `{version}`) or `/activate/<version>` enables a version.
- `POST /api/checkin/scripts/<site_id>/rollback` rolls back to the prior active version; an explicit version may be supplied in the body or path.

The active marker and bounded activation history are written atomically. Any future runner must add a separate allow-listed execution boundary; this registry intentionally exposes no shell or process execution method.

## Verified backups and restoration

Run from `go-backend/` with the old service stopped:

```powershell
go run ./cmd/newapi-data backup --source C:\newapi\data --target C:\newapi\backup-before-go
go run ./cmd/newapi-data verify --source C:\newapi\backup-before-go
go run ./cmd/newapi-data restore --source C:\newapi\backup-before-go --target C:\newapi\trial-data
```

Targets must not exist (even an empty directory is rejected), and cannot overlap the source. The tool covers fixed JSON files, site-configured relative account/state files and check-in scripts, verifies schema/size/SHA-256, then publishes a private staging directory atomically without replacement. It rejects root-escaping paths and links. The archive contains credentials; `.env`, code, dependencies and external configuration are excluded. Keep environment settings separately. Limits: 64 MiB per file and 512 MiB total. Integrity hashes are not signatures.

Publication is implemented for Windows and Linux/amd64; other platforms fail explicitly. A killed process may leave an unpublished `.newapi-data-stage-*` directory; it is never automatically resumed. Roll back by keeping the original stopped data directory, or restoring the checked backup to another new directory for Python. Changes made after backup are not automatically merged.

See the [follow-up report](../docs/reviews/go-management/20261106-followup/report.md) for independent audit findings, cross-language locking and backup drills. Production cutover and real upstream acceptance remain separate.

## Docker production deployment

Build frontend and static Linux Go binaries, then the minimal runtime image:

```powershell
./scripts/build-container.ps1
```

Run this from the repository root; install frontend dependencies first if needed. `.dockerignore` admits only prepared binaries and frontend assets. Compose requires `AUTH_PASSWORD` and `NEWAPI_HOST_DATA_DIR`; set `NEWAPI_AUTOMATIC=true` only when this instance is the intended task owner. The supplied Compose file binds `127.0.0.1:8003`, uses UID10001, a read-only root filesystem and the configured `/data` mount.

The user's local deployment was switched on 2026-11-07. See the [deployment report](../docs/reviews/go-management/20261107-deployment/report.md) for the actual data directory, backup, image and management commands. Earlier paragraphs describing Python as production refer to the previous validation phase.
