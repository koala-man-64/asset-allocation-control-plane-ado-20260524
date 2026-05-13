# Schwab OAuth Automation — Implementation Plan

**Status:** Superseded for cloud operation; local break-glass only
**Branch:** `AA-SCHWAB-OAUTH-AUTOMATION-20260506`
**Authored:** 2026-05-06
**Owner:** rdprokes@gmail.com
**Classification:** Local-only change. No shared cross-repo data contract is modified; `tokens.json` is consumed only by code in this repo (`schwab/*`, `scripts/ops/*`).

Cloud Schwab OAuth completion now uses the public UI callback proxy documented in [docs/ops/schwab-control-plane.md](../ops/schwab-control-plane.md), which forwards provider callback paths to the private control-plane API. The loopback/paste flow in this plan is retained only as local emergency recovery.

---

## 1. Problem and Goal

The Schwab Trader API uses OAuth 2.0 Authorization Code grant. The interactive `authorize` endpoint always 302s to Schwab's hosted login UI (`sws-gateway.schwab.com/ui/host/`), which means a real human must log in and consent. Today, [schwab/bootstrap_token.py](../../schwab/bootstrap_token.py) requires the operator to copy/paste the redirected callback URL by hand, and there is no unattended path to keep the access token fresh inside Schwab's 7-day refresh-token window.

Goal: an end-to-end automation that

1. eliminates copy/paste during interactive bootstrap,
2. keeps the access token continuously fresh inside the 7-day window without operator action,
3. emails the operator with the auth link during bootstrap and with a re-auth warning before refresh-token expiry,
4. runs both **locally** (operator laptop) and from an **Azure Container App Job** sharing one source-of-truth token store.

Non-goal: zero-touch operation. Schwab's 7-day refresh-token cap and lack of `client_credentials` grant make weekly human consent unavoidable. We minimize friction, we do not eliminate it.

## 2. Hard Facts About Schwab OAuth

- Only Authorization Code grant is supported. No `client_credentials`, no password grant.
- Access tokens last ~30 minutes. Refresh tokens last ~7 days and **cannot be renewed past that window** — re-auth requires real human login + consent every 7 days.
- Authorize URL: `https://api.schwabapi.com/v1/oauth/authorize` with only `client_id` and `redirect_uri` query params (Schwab generates its own `state`; see [schwab/client.py:107-114](../../schwab/client.py#L107-L114)).
- Token URL: `https://api.schwabapi.com/v1/oauth/token` with HTTP Basic auth using `client_id:client_secret` and form body `grant_type=authorization_code&code=...&redirect_uri=...`.
- The `redirect_uri` MUST exactly match a value pre-registered in the Schwab Developer Portal app. Multiple URIs can be registered per app.
- For installed/desktop apps, the only allowed non-public redirect is `https://127.0.0.1:<port>` (RFC 8252 loopback).

## 3. Locked Architecture Decisions

| # | Decision | Rationale | Tradeoffs |
|---|---|---|---|
| D1 | **Loopback HTTPS listener** for interactive bootstrap, NOT embedded webview or headless automation | RFC 8252 standard; no vendor browser fragility; works with Schwab's prod consent UI; smallest secret-storage surface | One-time browser security warning per cert rotation |
| D2 | **Token store = single blob `tokens.json` in existing storage account `assetallocstorage001`, new dedicated container `schwab-oauth`** | Reuses existing storage + existing `BlobStorageClient` + existing MI plumbing; container-scoped RBAC keeps least privilege; no new resource type to provision | Single-blob lease contention model; no per-version history (acceptable — not a historical artifact) |
| D3 | **`DefaultAzureCredential` everywhere; no connection string in new code** | Operator leaked the storage account key in conversation; routing around it removes the secret from the new system | Local dev requires `az login`; CI without Azure cannot run integration tests without a fixture |
| D4 | **Gmail SMTP App Password as ONE channel** for both auth-link and re-auth warning | Simple; supersedes earlier "console-only warning" decision | App Password lives in `.env` and Container App secret; rotate per security policy |
| D5 | **Container App Job schedule every 10 minutes** | Schwab access tokens last 30 min; 10-min cadence gives 3 attempts before expiry | 144 invocations/day; cost negligible at Container App Job pricing |
| D6 | **Bootstrap is LOCAL ONLY; Container App Job runs refresh only** | Interactive consent cannot run headless; clean separation removes any temptation to add a public callback service | Operator laptop required for weekly re-auth (accepted) |
| D7 | **Self-signed loopback cert with 7-day rotation, accept browser "Not secure" warning** | Matches re-auth cadence; warning is one click per re-auth | Out of scope: per-machine root CA install |
| D8 | **Headless login automation permanently dropped** | Storing username + password + TOTP seed = full account-takeover blast radius if leaked; likely violates Schwab developer agreement; high maintenance cost against undocumented adversarial UI | None worth reconsidering |

## 4. End-to-End Architecture

```
LOCAL LAPTOP                                      AZURE
─────────────                                     ─────
$ python -m schwab.bootstrap_token                Container App Job: schwab-token-refresh
                                                  Schedule: */10 * * * *
  1. Build authorize URL                          Identity: JobControlIdentityName MI
  2. EmailNotifier.send_auth_link  ───────► 📧 ───► (operator opens email on laptop)
  3. Start LoopbackCallbackListener                Command: python -m scripts.ops.schwab_refresh
       https://127.0.0.1:8182 (self-signed)
  4. wait_for_code(timeout=300)                    ┌─ acquire blob lease
  5. exchange_authorization_code                   ├─ load tokens.json
  6. TokenStore.save  ────────────► 🗄️ ◄──────────┼─ if access < 60s left → refresh
                                     │             ├─ compare old vs new refresh_token
                                     │             ├─ save (release lease)
        assetallocstorage001         │             └─ if refresh < 24h: 📧 reauth warning
        container: schwab-oauth                       (idempotent via last_warning_sent_at)
        blob:      tokens.json
        auth:      DefaultAzureCredential
                   ├─ local: az login user identity
                   └─ cloud: Container App MI
```

## 5. Locked Configuration

### 5.1 New env vars (added to [docs/ops/env-contract.csv](../ops/env-contract.csv))

| Name | Class | GitHub Storage | Source of Truth | Template | Default | Notes |
|---|---|---|---|---|---|---|
| `GMAIL_APP_PASSWORD` | secret | secret | secret_store | true | (empty) | 16-char Gmail App Password for SMTP. Requires Google account 2SV. |
| `GMAIL_FROM_ADDRESS` | deploy_var | var | deploy_config | true | `rdprokes@gmail.com` | SMTP envelope sender. |
| `SCHWAB_REAUTH_NOTIFY_TO` | deploy_var | var | deploy_config | true | `rdprokes@gmail.com` | Recipient of auth link and re-auth warnings. |
| `SCHWAB_TOKEN_STORE_CONTAINER` | deploy_var | var | deploy_config | true | `schwab-oauth` | Blob container for the token store. |
| `SCHWAB_TOKEN_STORE_BLOB_NAME` | deploy_var | var | deploy_config | true | `tokens.json` | Blob name for the token store. |

`AZURE_STORAGE_ACCOUNT_NAME=assetallocstorage001` already exists in the contract and is the storage account both local and cloud will use.

### 5.2 Storage layout

- Account: `assetallocstorage001`
- Container: `schwab-oauth` (new — provisioned by `provision_azure.ps1`)
- Blob: `tokens.json`
- Schema (JSON):
  ```json
  {
    "access_token": "...",
    "refresh_token": "...",
    "id_token": "...",
    "token_type": "Bearer",
    "scope": "...",
    "expires_in": 1800,
    "obtained_at": "2026-05-06T22:06:30Z",
    "refresh_token_obtained_at": "2026-05-06T22:06:30Z",
    "last_warning_sent_at": null
  }
  ```
- Auth: `DefaultAzureCredential` everywhere. Local = `az login`; cloud = Container App user-assigned MI (`asset-allocation-job-control-mi`).

### 5.3 RBAC (least privilege, container-scoped)

- Role: `Storage Blob Data Contributor`
- Scope: `/subscriptions/.../storageAccounts/assetallocstorage001/blobServices/default/containers/schwab-oauth`
- Principals:
  1. `JOB_CONTROL_IDENTITY_NAME` (cloud)
  2. Signed-in operator user (local) — via `az ad signed-in-user show --query id -o tsv`

## 6. New and Modified Files

### 6.1 New files

| Path | Purpose |
|---|---|
| `schwab/loopback_listener.py` | One-shot HTTPS listener bound to 127.0.0.1:8182. Refuses if port busy (no fallback port — Schwab requires the exact registered URI). |
| `schwab/loopback_cert.py` | Generates/rotates self-signed cert for `CN=127.0.0.1`, `SAN=IP:127.0.0.1`, 8-day validity, 7-day rotation. Stored under `%LOCALAPPDATA%\asset-allocation\schwab\`. |
| `schwab/token_store.py` | `TokenStore` over existing `BlobStorageClient` (MI-only). Lease-protected read-modify-write. |
| `schwab/notify_email.py` | `EmailNotifier` over `smtplib.SMTP` + STARTTLS (Gmail). `send_auth_link()`, `send_reauth_warning(hours)`. Idempotency in caller. |
| `schwab/refresh.py` | `RefreshDaemon.run_once() -> int`. Lease-protected; exit 0 (no-op or success), 1 (transient), 2 (reauth required). |
| `scripts/ops/schwab_refresh.py` | Thin CLI: `python -m scripts.ops.schwab_refresh`. Constructs deps from env, calls `RefreshDaemon().run_once()`, propagates exit code. |

### 6.2 Modified files (with line touchpoints)

| Path | Change |
|---|---|
| [schwab/bootstrap_token.py:22-38](../../schwab/bootstrap_token.py#L22-L38), [:63-94](../../schwab/bootstrap_token.py#L63-L94) | Add `bootstrap_tokens_via_loopback(...)` and `--mode {loopback,paste}` flag (default `loopback`); emit auth link via email; persist via `TokenStore` (NOT `.env`). Paste mode preserved as fallback. |
| [docs/ops/env-contract.csv](../ops/env-contract.csv) | Append 5 new rows from §5.1 (place near other Schwab/secret rows alphabetically). |
| [.env.template](../../.env.template) | Add the 5 new env vars with default values where applicable. Add header comment near Schwab section noting `AZURE_STORAGE_CONNECTION_STRING` is unused by new code paths. |
| [scripts/setup-env.ps1](../../scripts/setup-env.ps1) | No code change expected — script reads env-contract.csv generically. Verify by running `--DryRun`. |
| [scripts/sync-all-to-azure-devops.ps1](../../scripts/sync-all-to-azure-devops.ps1) | No code change expected — same generic CSV read. Verify by running `--DryRun`. |
| [scripts/ops/provision/provision_azure.ps1](../../scripts/ops/provision/provision_azure.ps1) | (PROVISION-1) Add `schwab-oauth` to default `StorageContainers`; create-if-missing block; two `Storage Blob Data Contributor` role assignments scoped to the container. (DEPLOY-1) Add `schwab-token-refresh` Container App Job: schedule `*/10 * * * *`, parallelism 1, replica timeout 120s, MI = JobControl, command `python -m scripts.ops.schwab_refresh`, env wired per §5. |
| Existing operator doc (likely [docs/ops/schwab-control-plane.md](../ops/schwab-control-plane.md)) | (DOCS-1) Append three sections: one-time setup, weekly re-auth, missed-email recovery. |

### 6.3 Files explicitly NOT modified

- [schwab/client.py](../../schwab/client.py) — already exposes everything the new code needs (`build_authorization_url`, `extract_authorization_code`, `exchange_authorization_code`, `refresh_access_token`).
- [schwab/config.py](../../schwab/config.py) — no new config fields needed.
- [core/blob_storage.py](../../core/blob_storage.py) — already supports MI-only path at lines 39-44 when `AZURE_STORAGE_ACCOUNT_NAME` is set and connection string is absent. Reuse as-is.

## 7. Work Items (dependency-ordered)

| ID | Title | Owner | Priority | Depends-on |
|---|---|---|---|---|
| AA-SCHWAB-OAUTH-PREREQ-1 | Enable Gmail 2SV + create App Password | USER | P0 | — |
| AA-SCHWAB-OAUTH-PREREQ-2 | Rotate leaked storage key (DEFERRED — operator declined) | USER | DEFERRED | — |
| AA-SCHWAB-OAUTH-ENV-1 | Add 5 new env vars to env-contract.csv + .env.template; verify both PowerShell scripts pick them up | Implementation | P0 | — |
| AA-SCHWAB-OAUTH-PROVISION-1 | Add `schwab-oauth` container + container-scoped RBAC to `provision_azure.ps1` | DevOps | P0 | — |
| AA-SCHWAB-OAUTH-TOKENSTORE-1 | Implement `schwab/token_store.py` | Implementation | P0 | PROVISION-1 |
| AA-SCHWAB-OAUTH-LOOPBACK-1 | Implement `schwab/loopback_cert.py` | Implementation | P0 | — |
| AA-SCHWAB-OAUTH-LOOPBACK-2 | Implement `schwab/loopback_listener.py` | Implementation | P0 | LOOPBACK-1 |
| AA-SCHWAB-OAUTH-EMAIL-1 | Implement `schwab/notify_email.py` | Implementation | P0 | PREREQ-1, ENV-1 |
| AA-SCHWAB-OAUTH-BOOTSTRAP-1 | Wire loopback mode into `schwab/bootstrap_token.py` | Implementation | P0 | TOKENSTORE-1, LOOPBACK-2, EMAIL-1 |
| **MILESTONE A** | **Local bootstrap end-to-end works (operator can run `python -m schwab.bootstrap_token` and see tokens land in blob)** | — | — | BOOTSTRAP-1 |
| AA-SCHWAB-OAUTH-REFRESH-1 | Implement `schwab/refresh.py` (`RefreshDaemon.run_once()`) | Implementation | P0 | TOKENSTORE-1, EMAIL-1 |
| AA-SCHWAB-OAUTH-REFRESH-2 | CLI entry `scripts/ops/schwab_refresh.py` | Implementation | P0 | REFRESH-1 |
| AA-SCHWAB-OAUTH-DEPLOY-1 | Add `schwab-token-refresh` Container App Job to provisioning | DevOps | P0 | REFRESH-2, PROVISION-1 |
| AA-SCHWAB-OAUTH-DOCS-1 | Operator runbook in existing ops doc | Hygiene | P1 | BOOTSTRAP-1, REFRESH-2, DEPLOY-1 |
| AA-SCHWAB-OAUTH-QA-1 | End-to-end test plan (12 rows, §10) | QA | P0 | All implementation items |
| **MILESTONE B** | **Cloud refresh runs unattended, weekly re-auth flow proven end-to-end** | — | — | QA-1 |

### 7.1 Critical path

`PREREQ-1` → `ENV-1` → `EMAIL-1` ─┐
`PROVISION-1` → `TOKENSTORE-1` ──┼─→ `BOOTSTRAP-1` → **MILESTONE A**
`LOOPBACK-1` → `LOOPBACK-2` ──────┘
                                  ↓
                                  `REFRESH-1` → `REFRESH-2` → `DEPLOY-1` → `QA-1` → **MILESTONE B**

## 8. Acceptance Criteria + Definition of Done

### AA-SCHWAB-OAUTH-PREREQ-1 — Gmail 2SV + App Password
- AC1: Google account `rdprokes@gmail.com` shows "2-Step Verification: On".
- AC2: A 16-char App Password labeled `asset-allocation-schwab` exists.
- AC3: Value present in local `.env` as `GMAIL_APP_PASSWORD=...`; `.env` confirmed in `.gitignore`.
- DoD: User confirms in writing; no value committed to git.

### AA-SCHWAB-OAUTH-ENV-1 — Env contract + template + script verification
- AC1: 5 new rows in [docs/ops/env-contract.csv](../ops/env-contract.csv) per §5.1.
- AC2: 5 new lines in [.env.template](../../.env.template) with defaults from §5.1.
- AC3: `pwsh scripts/setup-env.ps1 -DryRun` runs clean and recognizes all 5 new keys.
- AC4: `pwsh scripts/sync-all-to-azure-devops.ps1 -DryRun` runs clean and recognizes all 5 new keys.
- AC5: [tests/test_env_contract.py](../../tests/test_env_contract.py) passes (no contract drift).
- DoD: AC1-5 pass.

### AA-SCHWAB-OAUTH-PROVISION-1 — Provisioning script update
- AC1: `provision_azure.ps1` default `StorageContainers` includes `schwab-oauth`.
- AC2: Idempotent create-if-missing block runs for `schwab-oauth`.
- AC3: Two role assignments scoped to the container resource ID: `Storage Blob Data Contributor` to (a) `JobControlIdentityName` principal, (b) `(az ad signed-in-user show --query id -o tsv)`.
- AC4: Re-running the script is a no-op.
- AC5: [tests/test_azure_provisioning_scripts.py](../../tests/test_azure_provisioning_scripts.py) passes.
- DoD: AC1-5 pass; manual end-to-end run succeeds twice; `az role assignment list --scope <container>` shows both principals.

### AA-SCHWAB-OAUTH-TOKENSTORE-1 — `schwab/token_store.py`
- AC1: `TokenStore(account_name=None, container="schwab-oauth", blob_name="tokens.json")` constructor; defaults to env var `AZURE_STORAGE_ACCOUNT_NAME`.
- AC2: Internally uses existing `BlobStorageClient(account_name=..., container_name=container, ensure_container_exists=False)`; relies on PROVISION-1 for container creation.
- AC3: Methods: `load() -> StoredTokens | None`, `save(tokens, *, obtained_at, refresh_token_obtained_at, last_warning_sent_at=None) -> None`, `clear() -> None`.
- AC4: `StoredTokens` dataclass mirrors `SchwabOAuthTokens` plus the three timestamp fields; serialized as JSON.
- AC5: `with self._lease(duration=30): ...` wraps every read-modify-write.
- AC6: Unit tests cover: missing blob (returns None), round-trip, lease contention.
- DoD: AC1-6 pass; no use of `AZURE_STORAGE_CONNECTION_STRING`; no local file caching.

### AA-SCHWAB-OAUTH-LOOPBACK-1 — `schwab/loopback_cert.py`
- AC1: Generates RSA-2048 self-signed cert: `subject=CN=127.0.0.1`, `SAN=IP:127.0.0.1`, `NotBefore=now-5m`, `NotAfter=now+8d`.
- AC2: Stored under `%LOCALAPPDATA%\asset-allocation\schwab\loopback_cert.{pem,key}`; ACL-restricted on Windows (best effort).
- AC3: `ensure_cert(rotation_days=7) -> tuple[Path, Path]` regenerates if missing or older than 7 days.
- AC4: Uses `cryptography` if importable; raises actionable error with install hint otherwise. (Verify dep exists in [pyproject.toml](../../pyproject.toml) during implementation.)
- AC5: Unit tests cover: first generation, no-op when fresh, regeneration when stale.
- DoD: AC1-5 pass; manual `openssl x509 -in loopback_cert.pem -noout -text` shows correct SAN.

### AA-SCHWAB-OAUTH-LOOPBACK-2 — `schwab/loopback_listener.py`
- AC1: `LoopbackCallbackListener(host="127.0.0.1", port=8182)`.
- AC2: `start()` binds `http.server.ThreadingHTTPServer` wrapped in `ssl.SSLContext.wrap_socket` with cert from LOOPBACK-1.
- AC3: Refuses to start with `LoopbackPortBusyError` if port is in use — NO fallback port.
- AC4: `wait_for_code(timeout=300) -> str` blocks until callback hit; returns `code` query param; raises `LoopbackTimeoutError` past timeout.
- AC5: Single-shot — server shuts down after first request regardless of success.
- AC6: Success page returns minimal HTML "You may close this tab."; non-`code` requests get HTTP 400.
- AC7: Unit tests cover happy path (mocked client), timeout, port-busy.
- DoD: AC1-7 pass; manual run shows browser successfully completes flow after one-time security warning.

### AA-SCHWAB-OAUTH-EMAIL-1 — `schwab/notify_email.py`
- AC1: `EmailNotifier(from_address, to_address, app_password, host="smtp.gmail.com", port=587)`; reads from env by default (`GMAIL_FROM_ADDRESS`, `SCHWAB_REAUTH_NOTIFY_TO`, `GMAIL_APP_PASSWORD`).
- AC2: `send_auth_link(authorize_url) -> None` — subject "Schwab auth link (expires soon)", plain-text body containing the URL.
- AC3: `send_reauth_warning(hours_remaining) -> None` — subject "Schwab refresh token expires in <Nh>", plain-text body explaining weekly re-auth.
- AC4: Idempotency lives in the caller (RefreshDaemon consults `last_warning_sent_at` and skips if too recent).
- AC5: Unit tests stub `smtplib.SMTP`; verify STARTTLS, login, sendmail args.
- DoD: AC1-5 pass; one manual end-to-end send to `rdprokes@gmail.com` confirmed received during QA.

### AA-SCHWAB-OAUTH-BOOTSTRAP-1 — `schwab/bootstrap_token.py` loopback mode
- AC1: New `bootstrap_tokens_via_loopback(*, env_file=None, listener_timeout=300, emit_email=True) -> SchwabBootstrapResult`.
- AC2: Touchpoints: lines 22-38 (add new function alongside existing `bootstrap_tokens_from_callback`) and 41-94 (extend parser + `main()`).
- AC3: New flags: `--mode {loopback,paste}` (default `loopback`); `--no-email` for offline runs.
- AC4: Loopback flow: build authorize URL → `EmailNotifier.send_auth_link(url)` (unless `--no-email`) → also print URL to stdout → start `LoopbackCallbackListener` → `wait_for_code(timeout)` → `client.exchange_authorization_code(code)` → `TokenStore.save(...)` with `obtained_at = refresh_token_obtained_at = now()`.
- AC5: Paste mode preserved unchanged for fallback; both modes write through `TokenStore`, NOT `.env`.
- AC6: Tokens NEVER printed to stdout/log.
- AC7: Unit tests cover argparse default mode, loopback happy path with mocked listener+client+store, `--no-email` skips notifier.
- DoD: AC1-7 pass; manual end-to-end bootstrap with real Schwab redirect succeeds and writes `schwab-oauth/tokens.json`.

### AA-SCHWAB-OAUTH-REFRESH-1 — `schwab/refresh.py`
- AC1: `RefreshDaemon(token_store, schwab_client_factory, notifier, *, access_buffer_seconds=900, refresh_warn_hours=24, now=utcnow)`.
- AC2: `run_once() -> int`: returns `0` no-op or successful refresh; `1` transient (network/5xx); `2` reauth-required (Schwab 401 OR `refresh_token_obtained_at + 7d <= now`).
- AC3: Acquires blob lease for entire load → decide → refresh → save sequence.
- AC4: Decide refresh: if `obtained_at + expires_in - access_buffer_seconds <= now`, call `client.refresh_access_token(stored.refresh_token)`. The default buffer is 15 minutes so a 10-minute job cadence refreshes before expiry with schedule margin.
- AC5: After refresh, compare returned `refresh_token` to old; only update `refresh_token_obtained_at = now()` when string differs.
- AC6: Warning: if `refresh_token_obtained_at + 7d - now <= refresh_warn_hours`, call `notifier.send_reauth_warning(hours)` subject to idempotency rule (skip if `last_warning_sent_at` < 12h ago AND threshold has not crossed downward, e.g., 24h → 6h); persist `last_warning_sent_at`.
- AC7: Exit-2 path also fires `send_reauth_warning(0)` once.
- AC8: Structured JSON logging on every decision (NEVER token values).
- AC9: Unit tests cover: no-op when fresh, refresh-needed happy path, refresh-token rotation handled, Schwab 401 → exit 2 + email, network error → exit 1 + no save, lease contention → exit 1.
- DoD: AC1-9 pass; manual run against live Schwab succeeds; second run within window is no-op.

### AA-SCHWAB-OAUTH-REFRESH-2 — `scripts/ops/schwab_refresh.py`
- AC1: Single `main()` constructs deps from env (`AZURE_STORAGE_ACCOUNT_NAME`, Schwab config, Gmail config) and invokes `RefreshDaemon().run_once()`; `sys.exit(rc)`.
- AC2: No additional flags in v1.
- DoD: `python -m scripts.ops.schwab_refresh` runs locally and in container; exit code propagates.

### AA-SCHWAB-OAUTH-DEPLOY-1 — Container App Job
- AC1: Provisioning adds (or updates) Container App Job `schwab-token-refresh` with: trigger `Schedule`, cron `*/10 * * * *`, parallelism 1, replica timeout 120s, retry 1.
- AC2: Identity = user-assigned MI = `JobControlIdentityName`.
- AC3: Image = same image used by other ops jobs (reuse, do NOT introduce new image).
- AC4: Command = `python -m scripts.ops.schwab_refresh`.
- AC5: Env vars: `AZURE_STORAGE_ACCOUNT_NAME=assetallocstorage001`, `SCHWAB_CLIENT_ID`, `SCHWAB_CLIENT_SECRET`, `SCHWAB_APP_CALLBACK_URL`, `SCHWAB_TOKEN_STORE_CONTAINER`, `SCHWAB_TOKEN_STORE_BLOB_NAME`, `GMAIL_FROM_ADDRESS`, `SCHWAB_REAUTH_NOTIFY_TO`, secret-mounted `GMAIL_APP_PASSWORD`. NO storage connection string.
- AC6: Re-running provisioning is a no-op.
- DoD: Job visible in Azure portal; first scheduled execution observed within 10 min; refresh succeeds end-to-end.

### AA-SCHWAB-OAUTH-DOCS-1 — Operator runbook
- AC1: Three sections appended to existing operator doc: one-time setup, weekly re-auth, missed-email recovery (skeleton in §9).
- AC2: NO new `.md` file created.
- DoD: Operator can follow each section unaided to a successful outcome.

### AA-SCHWAB-OAUTH-QA-1 — End-to-end QA
- See §10 test matrix.
- DoD: All matrix rows green; evidence (logs, blob ETags, received emails) captured in the work-item ledger.

## 9. Operator Runbook (skeleton, lands in existing ops doc)

### 9.1 One-time setup (do once)
1. Enable Gmail 2-Step Verification on `rdprokes@gmail.com`.
2. Create Gmail App Password labeled `asset-allocation-schwab`; copy 16-char value.
3. Run `az login` on local machine.
4. Populate local `.env`: `GMAIL_APP_PASSWORD=...`, `GMAIL_FROM_ADDRESS=rdprokes@gmail.com`, `SCHWAB_REAUTH_NOTIFY_TO=rdprokes@gmail.com`, `AZURE_STORAGE_ACCOUNT_NAME=assetallocstorage001`.
5. Run `pwsh scripts/ops/provision/provision_azure.ps1` to create container + RBAC.
6. Run `python -m schwab.bootstrap_token` (loopback mode is default).
7. Click email link OR copy URL from terminal; complete Schwab consent in browser; click through one-time security warning.
8. Verify: `az storage blob show --account-name assetallocstorage001 --container-name schwab-oauth --name tokens.json --auth-mode login` returns metadata.
9. Deploy Container App Job via provisioning; wait 10 min; check job logs.

### 9.2 Weekly re-auth (every ~7 days)
1. Receive email "Schwab refresh token expires in Nh".
2. On laptop: `az login` if needed; `python -m schwab.bootstrap_token`.
3. Click email link, complete consent. Done — Container App Job will pick up new tokens on next 10-min tick.

### 9.3 Missed email / tokens expired
1. Run `python -m schwab.bootstrap_token --mode loopback` from laptop.
2. If loopback listener fails (port busy, cert error), fall back: `python -m schwab.bootstrap_token --mode paste`, paste full redirected URL.
3. Container App Job will pick up new tokens on next 10-min tick.

## 10. End-to-End QA Test Matrix (AA-SCHWAB-OAUTH-QA-1)

| # | Scenario | Steps | Expected | Evidence |
|---|---|---|---|---|
| 1 | First-run bootstrap | Fresh `schwab-oauth` container; run `python -m schwab.bootstrap_token` | Email received with auth URL; browser flow completes; `tokens.json` blob created; access + refresh tokens populated; `obtained_at` and `refresh_token_obtained_at` set to now | Blob ETag, email screenshot, log lines |
| 2 | Refresh happy path (no-op) | Run `python -m scripts.ops.schwab_refresh` immediately after #1 | Exit 0; "no refresh needed" log; blob ETag unchanged | Stdout, ETag |
| 3 | Refresh happy path (refresh needed) | Manually edit `obtained_at` to 31 min ago via test helper (or wait); run refresh | Exit 0; access_token rotated; `obtained_at` updated; `refresh_token_obtained_at` unchanged unless Schwab rotated refresh too | New ETag, decoded JWT exp |
| 4 | Refresh ×3 over 30 min via Container App Job | Deploy job; observe 3 consecutive 10-min ticks | All exit 0; tokens stay valid; no warning email | Job execution logs |
| 5 | Re-auth warning at 24h | Set `refresh_token_obtained_at` to 6d-1h ago; run refresh | Exit 0; warning email sent; `last_warning_sent_at` recorded; immediate second run does NOT re-send | Email + blob diff |
| 6 | Reauth-required (refresh token expired) | Set `refresh_token_obtained_at` to 8d ago; run refresh | Exit 2; warning email sent; tokens not modified | Exit code, log, email |
| 7 | Reauth-required (Schwab 401 on refresh) | Inject 401 via test fixture | Exit 2; warning email sent | Test output |
| 8 | Lease contention | Run two refresh processes simultaneously | One exits 0, other exits 1 with informative log; no corrupted blob | Both logs, blob integrity |
| 9 | Loopback port busy | Bind 8182 separately; run bootstrap | Bootstrap exits non-zero with `LoopbackPortBusyError`; suggests `--mode paste` | Stderr |
| 10 | Cert rotation | Set cert mtime to 8 days ago; run bootstrap | New cert generated; bootstrap proceeds (browser shows fresh warning once) | File mtime, manual click-through |
| 11 | Paste-mode fallback | Run `--mode paste` with manual URL | Tokens written to blob (not `.env`) | Blob, no `.env` diff |
| 12 | MI auth in Container App Job | Deploy + observe first run | Job authenticates without connection string; reads + writes blob | Job log "Initializing BlobStorageClient with Managed Identity" |

## 11. Risks and Mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Leaked storage account key remains active (operator declined rotation) | High | High | New code path does NOT consume the key (D3); operator accepted the residual risk |
| `GMAIL_APP_PASSWORD` leaks via committed `.env` | Medium | Medium | Verify `.env` in `.gitignore` during BOOTSTRAP-1; provisioning mounts as Container App secret, not plain env; document rotation in runbook |
| Concurrent refresh: local manual run vs Container App Job race | Low | Medium | 30s blob lease on read-modify-write in TOKENSTORE-1 + REFRESH-1; lease conflict → exit 1, retried next 10-min tick |
| Schwab consent UI changes break the redirect parsing | Low | High | Code uses standard `?code=` parsing (existing `SchwabClient.extract_authorization_code`); paste-mode fallback remains |
| Container App Job MI lacks container-scoped RBAC at first deploy | Medium | High | PROVISION-1 must run before DEPLOY-1; first job execution will fail loudly with 403 — runbook includes the fix command |
| Browser refuses self-signed cert (HSTS, strict policy) | Low | Medium | 127.0.0.1 not subject to HSTS by default; if blocked, paste-mode fallback exists |
| Cert rotation drift causes warning every run | Low | Low | 7-day rotation matches re-auth cadence; one click-through per re-auth, acceptable |
| Email delivery failure silently hides re-auth warning | Medium | High | RefreshDaemon also writes WARN-level structured log on every warning attempt; runbook includes log-check step; missed-email recovery uses paste mode |
| Schwab adds an additional consent or device-trust screen | Low | Medium | Configurable listener timeout (default 300s); clear error message points to `--mode paste` fallback |
| Antivirus flags listener process | Low | Low | Port 8182 unprivileged; document the behavior in `--help` |

## 12. Out of Scope (explicit non-goals)

- Azure Key Vault for token storage (use blob storage; revisit only if multi-app sharing emerges)
- Headless login automation (Selenium/Playwright + TOTP from vault)
- Embedded webview (pywebview/playwright-headed)
- Public-internet OAuth callback service or any inbound networking on the Container App Job
- Per-machine root CA install for the loopback cert
- Multi-Schwab-account / multi-tenant token storage
- Automated Gmail App Password rotation
- Automated storage account key rotation
- Migrating the rest of the codebase off `AZURE_STORAGE_CONNECTION_STRING` (only the new code path is MI-only)
- A new top-level `.md` runbook file (runbook content goes into the existing operator doc)

## 13. Phasing

### Phase 1 (gets to MILESTONE A — local bootstrap end-to-end)
ENV-1 → PROVISION-1 (container + RBAC only, NOT the deploy job) → TOKENSTORE-1 → LOOPBACK-1 → LOOPBACK-2 → EMAIL-1 → BOOTSTRAP-1

### Phase 2 (gets to MILESTONE B — full automation)
REFRESH-1 → REFRESH-2 → DEPLOY-1 → DOCS-1 → QA-1

## 14. Reference Material

- Authoritative project workflow: [AGENTS.md](../../AGENTS.md)
- Existing Schwab module: [schwab/](../../schwab/)
- Existing blob client: [core/blob_storage.py](../../core/blob_storage.py)
- Existing provisioning: [scripts/ops/provision/provision_azure.ps1](../../scripts/ops/provision/provision_azure.ps1)
- Existing env contract: [docs/ops/env-contract.csv](../ops/env-contract.csv)
- RFC 8252 — OAuth 2.0 for Native Apps (loopback redirect): https://datatracker.ietf.org/doc/html/rfc8252
- Schwab Trader API developer portal: https://developer.schwab.com
- Diagnostic that produced the original 302 evidence: [scripts/ops/schwab_mod.py](../../scripts/ops/schwab_mod.py)
