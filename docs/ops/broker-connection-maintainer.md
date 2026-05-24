# Broker Connection Maintainer Runbook

This is local-only and does not require contracts repo routing.

## Purpose

`scripts.ops.broker_connection_maintainer` runs as a scheduled Container Apps Job named `asset-allocation-broker-connection-maintainer`. The production schedule runs once daily at `0 10 * * *` UTC and invokes the maintainer with `--once`.

It keeps broker authentication state usable for configured trade accounts without exposing raw token blobs to external jobs. Provider sessions/access tokens are refreshed when they expire within `BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS`, which defaults to 86,400 seconds.

External intraday jobs and UI calls should use control-plane APIs or account snapshots. Only control-plane services and this maintainer read or write provider token stores.

## Provider Model

The job discovers enabled trade accounts from Postgres, groups them into provider credential scopes, and dispatches each scope through a provider adapter registry.

Current adapters:

- E*TRADE: OAuth 1.0a, ADLS `etrade-oauth/tokens.json`, daily human authorization, maintenance renewal when the session is idle-renew due or inside the configured refresh window.
- Schwab: OAuth 2.0, ADLS `schwab-oauth/tokens.json`, refresh-token-backed access-token refresh when the access token is inside the configured refresh window, human authorization when refresh is missing or rejected.
- Alpaca: static credential health check, no OAuth email.
- Kalshi: static key/signature health check, no OAuth email.

New brokers must add an adapter, settings parser, token-store strategy, callback route when needed, tests, and this runbook section. The maintainer loop must not contain provider-specific branches for token fields, OAuth parameter names, callback paths, or expiry rules.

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
- `BROKER_CONNECTION_MAINTAINER_JOB_NAME`
- `BROKER_CONNECTION_MAINTAINER_CRON_EXPRESSION`
- `BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS`
- `BROKER_CONNECTION_MAINTAINER_EMAIL_THROTTLE_SECONDS`
- provider-specific credentials and token-store variables
- `NOTIFICATIONS_DELIVERY_PROVIDER=acs` plus ACS email settings for real email delivery, or `log` for dry-run logging

There is no per-provider enabled flag. A broker account configured in Postgres is evaluated through its registered adapter; unsupported providers produce an `unsupported_provider` outcome.

`BROKER_CONNECTION_MAINTAINER_INTERVAL_SECONDS` is retained only for local loop fallback when running without `--once`; it defaults to 86,400 seconds.

## Verification

Run one maintenance pass locally:

```powershell
python -m scripts.ops.broker_connection_maintainer --once
```

Deployment checks:

```powershell
az containerapp job show --name $env:BROKER_CONNECTION_MAINTAINER_JOB_NAME --resource-group $env:RESOURCE_GROUP --query "{type:type, triggerType:properties.configuration.triggerType, cron:properties.configuration.scheduleTriggerConfig.cronExpression, command:properties.template.containers[0].command}"
az storage blob show --account-name $env:AZURE_STORAGE_ACCOUNT_NAME --container-name $env:BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER --name $env:BROKER_CONNECTION_MAINTAINER_STATE_BLOB_NAME --auth-mode login
```

Expected result:

- resource type is `Microsoft.App/jobs`
- trigger type is `Schedule`
- cron expression is `0 10 * * *`
- command contains `--once`
- schedule config has one parallel replica and one completion
- managed identity has least-privilege access to the maintainer state blob and provider token blobs
- missing or expired human auth sends one throttled control-plane landing link email
- callback completion persists provider token material in the provider token store
- read APIs can use the renewed session afterward
- no `place` or `cancel` broker call is executed by the maintainer
