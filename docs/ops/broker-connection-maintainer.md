# Broker Connection Maintainer Runbook

This is local-only and does not require contracts repo routing.

## Purpose

`scripts.ops.broker_connection_maintainer` runs as a no-ingress Container App worker. It keeps broker authentication state usable for configured trade accounts without exposing raw token blobs to external jobs.

External intraday jobs and UI calls should use control-plane APIs or account snapshots. Only control-plane services and this maintainer read or write provider token stores.

## Provider Model

The worker discovers enabled trade accounts from Postgres, groups them into provider credential scopes, and dispatches each scope through a provider adapter registry.

Current adapters:

- E*TRADE: OAuth 1.0a, ADLS `etrade-oauth/tokens.json`, daily human authorization, intraday idle-session renewal through read-only calls.
- Schwab: OAuth 2.0, ADLS `schwab-oauth/tokens.json`, refresh-token-backed access-token refresh, human authorization when refresh is missing or rejected.
- Alpaca: static credential health check, no OAuth email.
- Kalshi: static key/signature health check, no OAuth email.

New brokers must add an adapter, settings parser, token-store strategy, callback route when needed, tests, and this runbook section. The worker loop must not contain provider-specific branches for token fields, OAuth parameter names, callback paths, or expiry rules.

## Public Auth Surface

Only the UI Container App should be public for broker auth. It proxies `/api/providers/{schwab,etrade}/connect/callback` to the private API and preserves the broker query string. Keep the thin OAuth callback Container App only as a temporary fallback until UI-proxied callbacks are live-validated.

Landing route:

- `GET /api/providers/{provider}/connect/authorize/{auth_request_id}`
- `POST /api/providers/{provider}/connect/authorize/{auth_request_id}/continue`

Callback routes:

- `GET /api/providers/etrade/connect/callback`
- `GET /api/providers/schwab/connect/callback`

The landing page uses `Cache-Control: no-store` and `X-Robots-Tag: noindex, nofollow`. It does not render broker token material or the broker authorize URL. The POST continue route resolves the active pending broker authorization server-side and redirects.

## State And Secrets

Provider tokens remain in provider token blobs:

- E*TRADE: `ETRADE_TOKEN_STORE_CONTAINER` / `ETRADE_TOKEN_STORE_BLOB_NAME`
- Schwab: `SCHWAB_TOKEN_STORE_CONTAINER` / `SCHWAB_TOKEN_STORE_BLOB_NAME`

Maintainer state is separate:

- `BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER`
- `BROKER_CONNECTION_MAINTAINER_STATE_BLOB_NAME`

Maintainer state stores email throttle timestamps, last status, last auth request hash, last failure code, and schema version. It must not store broker passwords, cookies, MFA codes, raw auth request IDs, provider authorize URLs, access tokens, refresh tokens, or token secrets.

## Required Environment

- `POSTGRES_DSN`
- `BROKER_CONNECTION_AUTH_LINK_BASE_URL` set to the public UI origin
- `AZURE_STORAGE_ACCOUNT_NAME`
- `AZURE_CLIENT_ID`
- `BROKER_CONNECTION_NOTIFY_TO`
- `BROKER_CONNECTION_MAINTAINER_INTERVAL_SECONDS`
- `BROKER_CONNECTION_MAINTAINER_EMAIL_THROTTLE_SECONDS`
- provider-specific credentials and token-store variables
- `NOTIFICATIONS_DELIVERY_PROVIDER=acs` plus ACS email settings for real email delivery, or `log` for dry-run logging

There is no per-provider enabled flag. A broker account configured in Postgres is evaluated through its registered adapter; unsupported providers produce an `unsupported_provider` outcome.

## Verification

Run one maintenance pass locally:

```powershell
python -m scripts.ops.broker_connection_maintainer --once
```

Deployment checks:

```powershell
az containerapp show --name $env:BROKER_CONNECTION_MAINTAINER_APP_NAME --resource-group $env:RESOURCE_GROUP --query "properties.configuration.ingress"
az storage blob show --account-name $env:AZURE_STORAGE_ACCOUNT_NAME --container-name $env:BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER --name $env:BROKER_CONNECTION_MAINTAINER_STATE_BLOB_NAME --auth-mode login
```

Expected result:

- worker has no ingress
- exactly one active replica
- managed identity has least-privilege access to the maintainer state blob and provider token blobs
- missing or expired human auth sends one throttled control-plane landing link email
- callback completion persists provider token material in the provider token store
- read APIs can use the renewed session afterward
- no `place` or `cancel` broker call is executed by the maintainer
