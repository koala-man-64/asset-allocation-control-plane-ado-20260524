# Ops Scripts

## Azure OpenAI Local Status Smoke

`inspect/verify_azure_openai_status.py` verifies that this local machine can call the Azure OpenAI Responses API through Azure CLI and Entra data-plane auth. It does not use API keys.

```powershell
python .\scripts\ops\inspect\verify_azure_openai_status.py
```

Defaults target `AssetAllocationRG`, `asset-allocation-openai`, and deployment `gpt-5.4-mini`. Override them with:

```powershell
python .\scripts\ops\inspect\verify_azure_openai_status.py `
  --resource-group AssetAllocationRG `
  --account-name asset-allocation-openai `
  --deployment gpt-5.4-mini
```

If the smoke returns `401`, grant the local caller the `Cognitive Services OpenAI User` role on the Azure OpenAI resource and sign in again with the `https://cognitiveservices.azure.com/.default` scope. Subscription `Owner` alone is not enough for Azure OpenAI data-plane calls when local key auth is disabled.

## Kalshi NYC Weather Smoke Script

`kalshi_nyc_weather_smoke.py` is an operator-facing Kalshi smoke. It mirrors the env-file loading pattern used by the Schwab and broker balance tooling, then:

1. resolves today's NYC daily high-temperature market, unless you pass an explicit market ticker
2. fetches the orderbook
3. places one post-only YES limit order
4. cancels the order

By default it loads, in order, any existing copies of:

- repo `.env`
- repo `.env.web`
- `~/Projects/asset-allocation-control-plane/.env`
- `~/Projects/asset-allocation-control-plane/.env.web`

Override or extend that list with repeated `--env-file` arguments.

### Supported Credentials

Preferred environment variables:

```powershell
$env:KALSHI_LIVE_API_KEY_ID="your-live-api-key-id"
$env:KALSHI_LIVE_PRIVATE_KEY_PEM="-----BEGIN PRIVATE KEY-----`n...`n-----END PRIVATE KEY-----"
```

Legacy fallback is still accepted:

```powershell
$env:KALSHI_API_KEY_ID="your-api-key-id"
$env:KALSHI_PRIVATE_KEY_PEM="-----BEGIN PRIVATE KEY-----`n...`n-----END PRIVATE KEY-----"
```

or:

```powershell
$env:KALSHI_API_KEY_ID="your-api-key-id"
$env:KALSHI_PRIVATE_KEY_PATH="C:\path\to\kalshi-private-key.pem"
```

Optional:

```powershell
$env:KALSHI_ENV="live"
```

`KALSHI_ENV` defaults to `live`. Supported values are `prod`, `production`, and `live`.

### Run

Auto-select today's NYC weather market:

```powershell
python .\scripts\ops\kalshi_nyc_weather_smoke.py
```

Explicit market ticker:

```powershell
python .\scripts\ops\kalshi_nyc_weather_smoke.py --environment live --market-ticker KXHIGHNY-26APR25-B80
```

Custom price and env file:

```powershell
python .\scripts\ops\kalshi_nyc_weather_smoke.py --env-file .\.env --yes-price-cents 1 --count 1
```

Expected output includes the loaded env files, selected market ticker, orderbook level counts, created order ID, and cancelled order ID.

### Failure Behavior

The script exits nonzero if credentials are missing, no active market is available for the requested series or explicit ticker, order placement fails, or cancellation fails.

## Demo Broker Trading Lifecycle Smoke

`demo_trading_lifecycle_smoke.py` verifies an open-monitor-close lifecycle in demo-only broker environments. It refuses live environments and refuses to submit orders unless `--acknowledge-demo-trade` is present.

Supported provider/environment pairs:

- Alpaca `paper`
- Kalshi `demo`

Examples:

```powershell
python .\scripts\ops\demo_trading_lifecycle_smoke.py `
  --provider alpaca `
  --environment paper `
  --monitor-seconds 600 `
  --sample-interval-seconds 30 `
  --acknowledge-demo-trade
```

```powershell
python .\scripts\ops\demo_trading_lifecycle_smoke.py `
  --provider kalshi `
  --environment demo `
  --monitor-seconds 600 `
  --sample-interval-seconds 30 `
  --acknowledge-demo-trade
```

Alpaca defaults to a `SPY` paper market buy using `notional=1.00`, then sells the exact filled quantity. The script refuses to trade if an existing paper `SPY` position or open `SPY` order is present.

Kalshi defaults to demo credentials from `KALSHI_DEMO_API_KEY_ID` and `KALSHI_DEMO_PRIVATE_KEY_PEM`. If either is missing and `--non-interactive` is not set, the script prompts locally without echoing input. It selects an open demo market with liquidity and a yes/no ask at or below `$0.10`, buys one contract, monitors provider metrics, and closes with a reduce-only sell.

Output is newline-delimited JSON evidence with masked account identifiers, timestamps, order ids, sampled metric names/values, and final close status. Do not paste credentials or private keys into Azure Boards comments.

## Schwab Account-Data Smoke Script

`schwab_account_data_smoke.py` is a non-trading Schwab diagnostic. It loads the same repo/operator env files as the
broker balance smoke, reports redacted session state, and calls only account-data read paths: account numbers,
accounts, balance, positions, orders, transactions, and user preference. It never calls Schwab preview, place,
replace, or cancel routes.

```powershell
python .\scripts\ops\schwab_account_data_smoke.py --allow-reconnect-required
```

Use `--create-pending-auth` only when you want a reconnect-required failure to create or reuse a Postgres pending
authorization row. Without that flag, the script does not create pending OAuth rows.
