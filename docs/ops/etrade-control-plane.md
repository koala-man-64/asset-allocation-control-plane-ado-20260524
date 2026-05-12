# E*TRADE Control Plane Runbook

This is local-only and does not require contracts repo routing.

## Scope

The control-plane E*TRADE integration lives under `/api/providers/etrade` and supports:

- sandbox and live OAuth 1.0a login
- account list, balances, portfolio, transaction history, quotes, and order list
- order preview, place, and cancel
- equities and single-leg options only

Deferred for v2:

- multi-leg option orders and spreads
- change-order APIs
- background order polling

## Required Configuration

Set the following environment variables before using the routes:

- `ETRADE_SANDBOX_CONSUMER_KEY`
- `ETRADE_SANDBOX_CONSUMER_SECRET`
- `ETRADE_LIVE_CONSUMER_KEY`
- `ETRADE_LIVE_CONSUMER_SECRET`
- `ETRADE_CALLBACK_URL` if you want browser callback completion instead of manual verifier entry
- `ETRADE_AUTH_NOTIFY_TO` if scheduled or operator-triggered auth emails should go to a fixed recipient
- `ETRADE_AUTH_LINK_BASE_URL` if the one-time email link must use a public control-plane origin different from `API_PUBLIC_BASE_URL` or `NOTIFICATIONS_APP_BASE_URL`
- `ETRADE_TOKEN_STORE_CONTAINER` (default `etrade-oauth`)
- `ETRADE_TOKEN_STORE_BLOB_NAME` (default `tokens.json`)
- `AZURE_STORAGE_ACCOUNT_NAME` for managed-identity storage access in cloud, or `AZURE_STORAGE_CONNECTION_STRING` for local break-glass runs

Optional safety controls:

- `ETRADE_TRADING_REQUIRED_ROLES`
- `ETRADE_REQUIRED_ROLES`
- `ETRADE_SESSION_EXPIRY_GUARD_SECONDS`
- `ETRADE_IDLE_RENEW_SECONDS`
- `ETRADE_PREVIEW_TTL_SECONDS`

## Callback Registration

E*TRADE does not self-serve callback registration. Per the official developer guide, you must log in to your E*TRADE account and send a secure message to Customer Service with:

- your consumer key
- the callback URL you want associated with that key

Production public callback origin. After custom-domain cutover, this should be the custom UI hostname, not the generated API hostname:

- `https://{ui-public-host}`

Register this exact callback URL for both sandbox and live keys unless a separate approved E*TRADE app requires a different key-specific URL:

- `https://{ui-public-host}/api/providers/etrade/connect/callback`

Official references:

- [Developer Guides](https://developer.etrade.com/getting-started/developer-guides)
- [Get Request Token](https://apisb.etrade.com/docs/api/authorization/request_token.html)
- [Authorize Application](https://apisb.etrade.com/docs/api/authorization/authorize.html)

When `ETRADE_CALLBACK_URL` is set to the public UI-host callback URL, the control-plane requests the token with that callback URL and requires `oauth_callback_confirmed=true`. Without a callback URL, local break-glass flows fall back to `oauth_callback=oob` and require manual verifier entry. Do not set E*TRADE callback registration to the private API FQDN, a Container App Job, the thin callback app after UI validation, or the break-glass public API URL.

Use separate sandbox and live keys. The same callback path can be used for both because the control-plane matches callbacks by the pending request token.

Credential migration note: the downloaded credential file is source-only for secure migration into GitHub secrets or Key Vault. Do not commit it, log its contents, attach it to tickets, or persist it after migration.

## Auth Flow

Browser callback flow:

1. `POST /api/providers/etrade/connect/start` with `{"environment":"sandbox"}` or `{"environment":"live"}`, or let the broker connection maintainer send the operator landing link when reauthorization is required
2. Open the returned `authorize_url`
3. Approve the app on E*TRADE
4. E*TRADE redirects to `GET /api/providers/etrade/connect/callback?oauth_token=...&oauth_verifier=...`
5. Verify with `GET /api/providers/etrade/session`

Broker connection maintainer email flow:

1. The no-ingress broker connection maintainer detects an expired or missing E*TRADE session for a configured account.
2. It creates a hashed auth request in `BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER` / `BROKER_CONNECTION_MAINTAINER_STATE_BLOB_NAME`.
3. It emails a control-plane landing link: `/api/providers/etrade/connect/authorize/{auth_request_id}`.
4. The landing page redirects to E*TRADE only after the operator clicks Continue.
5. The public UI host proxies the callback to the private API, which completes the verifier callback and stores the resulting access-token session in the E*TRADE token blob.

Email-link operator flow:

1. Configure notification delivery with `NOTIFICATIONS_DELIVERY_PROVIDER=acs` for real email delivery, or leave `log` for dry-run evidence.
2. Set `ETRADE_AUTH_NOTIFY_TO` for a fixed operator recipient, or rely on the authenticated user's `email`, `preferred_username`, or `upn` claim.
3. Set `ETRADE_AUTH_LINK_BASE_URL` to the public authenticated control-plane origin when `API_PUBLIC_BASE_URL` is not the operator-facing URL.
4. `POST /api/providers/etrade/connect/email-link` with `{"environment":"sandbox"}` or `{"environment":"live"}`.
5. Open the emailed internal one-time control-plane link. The link requires normal control-plane auth and then redirects to E*TRADE.
6. Log in to E*TRADE and approve the app.
7. E*TRADE redirects to the configured callback URL, the gateway exchanges the verifier for access-token material, and the token store persists the session.

The email body must contain only the internal control-plane link and redacted timing/context. Do not email E*TRADE passwords, OAuth verifiers, access tokens, token secrets, account keys, or account numbers.

Manual verifier fallback:

1. `POST /api/providers/etrade/connect/start`
2. Open the returned `authorize_url`
3. Copy the verifier shown by E*TRADE
4. `POST /api/providers/etrade/connect/complete` with `{"environment":"sandbox","verifier":"..."}` or live

## Session Semantics

The gateway persists E*TRADE OAuth request tokens and access-token sessions in the ADLS-backed token store. Token material is not written to Postgres, `.env`, `.env.web`, setup output, or GitHub sync input.

- Request tokens expire after 5 minutes.
- Access tokens go inactive after 2 hours of no API activity.
- Access tokens expire at midnight US Eastern and must be reacquired after that.
- Read calls renew idle sessions automatically when safe to do so.
- Preview, place, and cancel are blocked when the session is idle or too close to the Eastern-midnight expiry guard window.
- Existing pre-durable in-memory sessions cannot be migrated; reconnect E*TRADE once after deploying the durable-token-store change.

Verify the durable token-store blob after the first successful connect:

```powershell
az storage blob show --account-name assetallocstorage001 --container-name etrade-oauth --name tokens.json --auth-mode login
```

Official references:

- [Get Request Token](https://apisb.etrade.com/docs/api/authorization/request_token.html)
- [Get Access Token](https://apisb.etrade.com/docs/api/authorization/get_access_token.html)
- [Renew Access Token](https://apisb.etrade.com/docs/api/authorization/renew_access_token.html)
- [Revoke Access Token](https://apisb.etrade.com/docs/api/authorization/revoke_access_token.html)

## Accounts And Portfolio

The account list and portfolio routes can return HTTP `204 No Content` when E*TRADE returns no data:

- `GET /api/providers/etrade/accounts`
- `GET /api/providers/etrade/accounts/{account_key}/portfolio`

The balance route defaults `real_time_nav=false` unless you explicitly opt in with the query parameter.

Official references:

- [Accounts API](https://apisb.etrade.com/docs/api/account/api-account-v1.html)
- [Balance API](https://apisb.etrade.com/docs/api/account/api-balance-v1.html)

## Transaction History

Use the transaction routes for account activity history:

- `GET /api/providers/etrade/accounts/{account_key}/transactions`
- `GET /api/providers/etrade/accounts/{account_key}/transactions/{transaction_id}`

Supported query parameters on the list route:

- `environment`
- `startDate` and `endDate` together, formatted as `YYYY-MM-DD` for the control-plane route
- `sortOrder`
- `marker`
- `count`
- `transactionGroup`

Use `transactionGroup=TRADES` when you specifically want trade history. Supported local group filters are:

- `TRADES`
- `WITHDRAWALS`
- `CASH`

The control-plane normalizes those filters to the broker paths and returns the raw broker JSON payload.

If E*TRADE returns no matching transactions, the control-plane responds with HTTP `204 No Content` instead of an empty JSON body.

Official reference:

- [Transaction API](https://apisb.etrade.com/docs/api/account/api-transaction-v1.html)

## Order Workflow

Use the control-plane order flow exactly in this sequence:

1. `POST /api/providers/etrade/orders/preview`
2. Read the returned `preview_id`
3. `POST /api/providers/etrade/orders/place` with that `preview_id`

The gateway caches preview payloads for 3 minutes and will only place from the cached preview payload. That guarantees the place request matches the previewed request.

Official reference:

- [Order API](https://apisb.etrade.com/docs/api/order/api-order-v1.html)

## Ambiguous Write Recovery

The client never auto-retries place or cancel. If the connection drops or times out after a write attempt, the response is treated as `unknown_submission_state`.

Recovery procedure:

1. Do not resend the original write blindly.
2. Call `GET /api/providers/etrade/orders` for the same account and expected date range.
3. Reconcile whether the order was placed or canceled.
4. Only submit a new request after reconciliation confirms the original action did not take effect.

Sandbox warning:

- sandbox responses are stored examples and can differ from the exact request payload
- use sandbox to validate wire shape and auth flow only, not live execution semantics

## Role Model

The E*TRADE routes sit behind the existing control-plane auth boundary.

- read routes require normal operator auth and any optional `ETRADE_REQUIRED_ROLES`
- preview, place, and cancel additionally require `ETRADE_TRADING_REQUIRED_ROLES`

The callback route is intentionally exempt from the normal bearer-token requirement because E*TRADE redirects a plain browser request there. It is constrained by the pending request-token match instead.
