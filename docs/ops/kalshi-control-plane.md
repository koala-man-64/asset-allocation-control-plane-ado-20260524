# Kalshi Control Plane Runbook

This is a contracts-repo-first change for Kalshi account snapshot DTOs. The control-plane owns downstream adoption, provider reads, persistence, and operator runbooks.

## Scope

The control-plane Kalshi integration lives under `/api/providers/kalshi` and supports:

- market list, market detail, and market orderbook reads
- balance, positions, fills, order list, order detail, queue positions, account API limits, and historical cutoff reads
- broker account refresh for provider-native `KalshiAccountSnapshot` plus safe generic trade-desk projections for market positions, orders, and fills
- provider-native snapshot reads through `GET /api/broker-accounts/{account_id}/kalshi/snapshot`
- provider-native order create, amend, and cancel routes behind Kalshi trade role and credential gates

Deferred for v2:

- WebSocket bridging for user orders or market streams
- RFQ, FIX, and multivariate combo workflows
- automatic historical backfill beyond explicit operator-controlled backfill flows

## Required Configuration

Set the following environment variables before using the routes:

- `KALSHI_DEMO_API_KEY_ID` and `KALSHI_DEMO_PRIVATE_KEY_PEM` for paper account onboarding and demo portfolio reads
- `KALSHI_LIVE_API_KEY_ID` and `KALSHI_LIVE_PRIVATE_KEY_PEM` for live authenticated routes

Optional controls:

- `KALSHI_TIMEOUT_SECONDS`
- `KALSHI_READ_RETRY_ATTEMPTS`
- `KALSHI_READ_RETRY_BASE_DELAY_SECONDS`
- `KALSHI_REQUIRED_ROLES`
- `KALSHI_TRADING_REQUIRED_ROLES`
- `KALSHI_DEMO_BASE_URL` only for explicit paper/demo endpoint overrides; default is `https://external-api.demo.kalshi.co/trade-api/v2`
- `KALSHI_LIVE_BASE_URL` only for explicit endpoint overrides; default is `https://external-api.kalshi.com/trade-api/v2`

Store the private keys as PEM text. Escaped `\n` sequences are accepted and normalized back to real newlines before the key is loaded.

For Container App deployment, `KALSHI_DEMO_API_KEY_ID_KEY_VAULT_URL`, `KALSHI_DEMO_PRIVATE_KEY_PEM_KEY_VAULT_URL`, `KALSHI_LIVE_API_KEY_ID_KEY_VAULT_URL`, and `KALSHI_LIVE_PRIVATE_KEY_PEM_KEY_VAULT_URL` can point the existing Kalshi Container App secrets at Azure Key Vault instead of passing literal secret values through GitHub Actions.

Credential migration note: the downloaded credential file is source-only for secure migration into GitHub secrets or Key Vault. Do not commit it, log its contents, attach it to tickets, or persist it after migration. Production account visibility must use Key Vault-backed secrets and read-only Kalshi API keys.

## Auth Model

Kalshi does not use OAuth for these routes. The API signs each authenticated request with RSA-PSS using:

1. the current millisecond timestamp
2. the uppercased HTTP method
3. the `/trade-api/v2/...` path without query parameters

The signed headers are:

- `KALSHI-ACCESS-KEY`
- `KALSHI-ACCESS-SIGNATURE`
- `KALSHI-ACCESS-TIMESTAMP`

Public market data routes still go through normal control-plane auth and the optional `KALSHI_REQUIRED_ROLES`, but they do not require exchange credentials. Authenticated portfolio and order routes require a demo or live keypair matching the requested environment.

## Market And Portfolio Routes

Read routes:

- `GET /api/providers/kalshi/markets`
- `GET /api/providers/kalshi/markets/{ticker}`
- `GET /api/providers/kalshi/markets/{ticker}/orderbook`
- `GET /api/providers/kalshi/balance`
- `GET /api/providers/kalshi/positions`
- `GET /api/providers/kalshi/orders`
- `GET /api/providers/kalshi/orders/{order_id}`
- `GET /api/providers/kalshi/orders/{order_id}/queue-position`
- `GET /api/providers/kalshi/orders/queue-positions`
- `GET /api/providers/kalshi/fills`
- `GET /api/providers/kalshi/account/limits`
- `GET /api/providers/kalshi/historical/cutoff`
- `GET /api/providers/kalshi/historical/fills`
- `GET /api/providers/kalshi/historical/orders`
- `GET /api/broker-accounts/{account_id}/kalshi/snapshot`

Write routes:

- `POST /api/providers/kalshi/orders`
- `POST /api/providers/kalshi/orders/{order_id}/amend`
- `DELETE /api/providers/kalshi/orders/{order_id}`

All provider routes retain the `environment=demo|live` request field. Broker account onboarding exposes Kalshi paper accounts through the shared `environment=paper` account contract and maps that to Kalshi `demo` provider calls internally. The control-plane stores Kalshi's provider-shaped snapshot intact and projects only market positions, orders, and fills into shared trade-desk tables. Event positions remain provider-native inside the Kalshi snapshot.

## Refresh, Persistence, And Degraded Domains

Kalshi broker-account refresh reads balance, positions, orders, fills, account limits, and historical cutoff in one account refresh flow.

- Balance failure fails the refresh and marks the account unreadable.
- Positions, orders, fills, account limits, and historical cutoff failures persist the successful domains and mark the failed domain degraded in `KalshiAccountSnapshot.freshness`.
- A degraded optional domain leaves the trade account in `review`; it is not considered healthy until the failed domain succeeds in a later refresh.
- Provider-native data is written atomically to `core.kalshi_account_snapshots` with the generic account, position, order, and fill projections.
- Normal refresh fetches current/recent live pages until cursor exhaustion. Historical backfill is explicit operator work.

Historical routing policy: use UTC timestamps. Fills before `historical_cutoff.trades_created_ts` must use `GET /api/providers/kalshi/historical/fills`; fills at or after the cutoff use `GET /api/providers/kalshi/fills`. Orders canceled or fully executed before `historical_cutoff.orders_updated_ts` must use `GET /api/providers/kalshi/historical/orders`; resting orders remain available through `GET /api/providers/kalshi/orders`.

## Fixed-Point Handling

Kalshi uses fixed-point dollar strings (`*_dollars`) and fixed-point contract strings (`*_fp`). The control-plane:

- validates price fields at up to 4 decimal places
- validates contract count fields at up to 2 decimal places
- keeps prediction-market order intent explicit with `side=yes|no` and `action=buy|sell`
- preserves Kalshi-native flags such as `post_only`, `reduce_only`, `buy_max_cost`, `self_trade_prevention_type`, `cancel_order_on_pause`, and `order_group_id`

Use `reduce_only` when the intention is to flatten or shrink existing exposure instead of opening fresh exposure on the same market.

## Role Model

- all routes require normal operator auth and any optional `KALSHI_REQUIRED_ROLES`
- create, amend, and cancel additionally require `KALSHI_TRADING_REQUIRED_ROLES`
- create, amend, and cancel require a configured keypair for the requested `demo` or `live` environment

Create, amend, and cancel routes are active when Kalshi credentials and `KALSHI_TRADING_REQUIRED_ROLES` are configured. Account operations should project connected Kalshi paper and live accounts as execution-capable for provider-native routes. The generic equity trade ticket still remains unavailable because Kalshi markets are prediction-market contracts, not equities or ETFs.

Keep live credentials unset only when live prediction-market order flow has no named owner for write reconciliation and rollback. When live trading is approved, provide Key Vault-backed live credentials and the required Kalshi trade role instead of disabling the account capability. Demo credentials can be supplied locally for controlled verification without enabling a separate feature flag.

## Demo Smoke Evidence

Before declaring AB#155 release-ready, run a read-only demo smoke with read-only demo credentials and attach masked output to Azure Boards:

- balance: cents balance and portfolio value, masked subaccount, request id when present
- positions, orders, fills: row counts, cursor exhaustion, freshness state
- account limits: usage tier and read/write bucket capacities
- historical cutoff: UTC cutoff fields
- no-secrets evidence: logs and output must not include API key ids, signatures, PEM blocks, or raw private key values

## Ambiguous Write Recovery

The gateway does not retry Kalshi write calls after timeout or network failure. If a write outcome is unknown:

1. Do not resend the request blindly.
2. Call `GET /api/providers/kalshi/orders` for the relevant market, time window, and subaccount.
3. Call `GET /api/providers/kalshi/orders/{order_id}` or `GET /api/providers/kalshi/orders/queue-positions` when the original order id is known.
4. Re-read `GET /api/providers/kalshi/positions` and `GET /api/providers/kalshi/balance`.
5. Submit a new request only after reconciliation confirms the original action did not take effect.
