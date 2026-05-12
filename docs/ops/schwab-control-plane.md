# Schwab Control Plane Runbook

This is local-only and does not require contracts repo routing.

## Scope

The control-plane Schwab integration lives under `/api/providers/schwab` and supports:

- OAuth connect, callback, session, and disconnect
- account numbers, accounts, account balance, positions, and user preference metadata
- order list, order detail, preview, place, replace, and cancel
- account transaction history and transaction detail

Deferred for v2:

- persistent encrypted broker token storage
- background order polling
- a normalized cross-broker broker DTO
- a generic `close-position` endpoint

## Required Configuration

Set the following environment variables before using the routes:

- `SCHWAB_CLIENT_ID`
- `SCHWAB_CLIENT_SECRET`
- `SCHWAB_APP_CALLBACK_URL` set to the public UI-host callback URL
- `POSTGRES_DSN`
- `AZURE_STORAGE_ACCOUNT_NAME`
- `GMAIL_FROM_ADDRESS`
- `SCHWAB_REAUTH_NOTIFY_TO`
- `GMAIL_APP_PASSWORD`

Optional controls:

- `SCHWAB_TIMEOUT_SECONDS`
- `SCHWAB_PENDING_AUTH_TTL_SECONDS` (default `600`)
- `SCHWAB_REQUIRED_ROLES`
- `SCHWAB_TRADING_REQUIRED_ROLES`
- `SCHWAB_TRADING_ENABLED=true` only when preview, place, replace, and cancel should be allowed
- `SCHWAB_TOKEN_STORE_CONTAINER` (default `schwab-oauth`)
- `SCHWAB_TOKEN_STORE_BLOB_NAME` (default `tokens.json`)

## Cloud Callback Architecture

Do not expose the full control-plane API just to complete Schwab OAuth. The main API remains internal. Schwab browser redirects land on the public UI Container App, which proxies the callback path to the private API:

- Public Container App: `asset-allocation-ui`
- Private API Container App: `asset-allocation-api`
- Route: `GET /api/providers/schwab/connect/callback`
- UI proxy: forwards `/api/` paths to the private API and preserves the callback query string

Use the UI public host. After custom-domain cutover, this should be the custom UI hostname, not the generated API hostname. Register this exact Schwab app callback URL:

- `https://{ui-public-host}/api/providers/schwab/connect/callback`

Set `SCHWAB_APP_CALLBACK_URL` to that exact value in Azure DevOps variables and the Schwab Developer Portal. Do not use `127.0.0.1`, a Container App Job URL, the internal API URL, the thin callback app after UI validation, or the break-glass public API URL for cloud operation.

Credential migration note: the downloaded credential file is source-only for secure migration into GitHub secrets or Key Vault. Do not commit it, log its contents, attach it to tickets, or persist it after migration.

Schwab's Trader API production authorize URL template is:

- `https://api.schwabapi.com/v1/oauth/authorize?client_id={CONSUMER_KEY}&redirect_uri={APP_CALLBACK_URL}`

Do not add `response_type` or `state` to Schwab's authorize URL. The control plane still creates a durable Postgres pending state and returns it from `connect/start`; that local state is for manual completion and ambiguity checks, not for Schwab's authorize request.

## Auth Flow

Cloud cellphone/browser flow:

1. Account Operations discovery or reconnect detects Schwab is not connected.
2. The API or `schwab-token-refresh` job creates or reuses the single active row in `core.schwab_oauth_pending_authorizations`.
3. The operator receives an email with the Schwab `authorize_url`.
4. The operator opens the link on any browser, including a cellphone.
5. Schwab redirects the browser to `GET /api/providers/schwab/connect/callback?code=...` on the public UI host.
6. The UI proxy forwards the callback to the private API; the API consumes the pending row, exchanges the code, and writes tokens to `schwab-oauth/tokens.json`.
7. Verify with `GET /api/providers/schwab/session` or Account Operations.

Manual API flow:

1. `POST /api/providers/schwab/connect/start`
2. Open the returned `authorize_url`
3. Approve the app on Schwab
4. Schwab redirects to `GET /api/providers/schwab/connect/callback?code=...`
5. Verify with `GET /api/providers/schwab/session`

Manual code fallback:

1. `POST /api/providers/schwab/connect/start`
2. Open the returned `authorize_url`
3. Copy the returned OAuth code from the callback URL
4. `POST /api/providers/schwab/connect/complete` with `{"code":"...","state":"..."}`

The browser callback accepts Schwab's no-state redirect by consuming the one active pending authorization row. The repository enforces one global active pending Schwab request because the callback may omit `state`. The manual complete route rejects missing, expired, or mismatched local state. Tokens are written to the shared ADLS-backed token store and never written back to `.env`, `.env.web`, setup output, or GitHub sync input. If a broker route is called without an active session, the API returns a reconnect-required response with a Schwab authorization URL. The scheduled job and API read paths refresh access tokens when they are within 15 minutes of expiry, so the 10-minute job cadence has before-expiry margin instead of waiting for expiration.

## Refresh Job Behavior

`schwab-token-refresh` is outbound-only. It does not listen for callbacks and does not block waiting for an operator browser. On a missing, expired, or rejected refresh token it:

1. creates or reuses the single active pending authorization row in Postgres,
2. emails the operator the Schwab authorization link,
3. exits with reauth-required status code `2`.

The public UI host completes the browser redirect later by proxying the callback route to the private API, which writes the shared token store.

## Local Bootstrap Break-Glass

One-time setup:

1. Enable Gmail 2-Step Verification for the sender account.
2. Create a Gmail App Password and set `GMAIL_APP_PASSWORD`.
3. Set `GMAIL_FROM_ADDRESS`, `SCHWAB_REAUTH_NOTIFY_TO`, `AZURE_STORAGE_CONNECTION_STRING`, `SCHWAB_CLIENT_ID`, `SCHWAB_CLIENT_SECRET`, and `SCHWAB_APP_CALLBACK_URL=https://127.0.0.1:8182` in local `.env`.
4. Run `pwsh scripts/ops/provision/provision_azure.ps1` to create the `schwab-oauth` container and refresh job when the control-plane image is available.
5. Run `python -m schwab.bootstrap_token`.
6. Open the emailed or printed Schwab authorization link, accept the local certificate warning, and complete consent.
7. Verify that `schwab-oauth/tokens.json` exists in the storage account.

Emergency local reauth:

1. Prefer Account Operations or the scheduled refresh job email in cloud.
2. If the public UI callback path is unavailable, run `python -m schwab.bootstrap_token` on the laptop.
3. Complete Schwab consent in the browser.
4. The API and scheduled refresh job use the updated token on their next read or 10-minute tick.

Missed email or expired token recovery:

1. Run `python -m schwab.bootstrap_token --mode loopback`.
2. If the listener cannot bind or the browser cannot complete the local callback, run `python -m schwab.bootstrap_token --mode paste` and paste the redirected callback URL.
3. Confirm `GET /api/providers/schwab/session` reports `connected=true` after the token store is updated.

## Account And Trading Routes

Read routes:

- `GET /api/providers/schwab/account-numbers`
- `GET /api/providers/schwab/accounts`
- `GET /api/providers/schwab/accounts/{account_number}`
- `GET /api/providers/schwab/accounts/{account_number}/balance`
- `GET /api/providers/schwab/accounts/{account_number}/positions`
- `GET /api/providers/schwab/accounts/{account_number}/transactions`
- `GET /api/providers/schwab/accounts/{account_number}/transactions/{transaction_id}`
- `GET /api/providers/schwab/orders`
- `GET /api/providers/schwab/accounts/{account_number}/orders`
- `GET /api/providers/schwab/accounts/{account_number}/orders/{order_id}`
- `GET /api/providers/schwab/user-preference`

Write routes:

- `POST /api/providers/schwab/accounts/{account_number}/orders/preview`
- `POST /api/providers/schwab/accounts/{account_number}/orders`
- `PUT /api/providers/schwab/accounts/{account_number}/orders/{order_id}`
- `DELETE /api/providers/schwab/accounts/{account_number}/orders/{order_id}`

The control-plane forwards provider-shaped Schwab order bodies. It does not normalize orders into a shared broker contract.

## Role Model

- read routes require normal operator auth and any optional `SCHWAB_REQUIRED_ROLES`
- write routes additionally require `SCHWAB_TRADING_ENABLED=true`
- write routes additionally require `SCHWAB_TRADING_REQUIRED_ROLES`

Production broker read roles should be explicit when the integration is enabled. Keep `SCHWAB_TRADING_ENABLED=false` until live broker trading has an operational owner, rollback procedure, and reconciliation workflow.

## Ambiguous Write Recovery

The gateway does not retry Schwab write calls after provider auth failure, timeout, or network failure. If a write outcome is unknown:

1. Do not resend the request blindly.
2. Call `GET /api/providers/schwab/accounts/{account_number}/orders` for the relevant date range.
3. Reconcile whether the order was accepted, replaced, or canceled.
4. Submit a new request only after reconciliation confirms the original action did not take effect.
