# Control-Plane Env Contract

This repo treats `.env.web` as the sync surface for GitHub variables and secrets.

Flow:

1. Review `docs/ops/env-contract.csv`.
2. Run `powershell -ExecutionPolicy Bypass -File scripts/setup-env.ps1`.
3. Inspect the preview or generated `.env.web`.
4. Run `powershell -ExecutionPolicy Bypass -File scripts/sync-all-to-azure-devops.ps1`.

Rules:

- `scripts/setup-env.ps1` only walks keys documented in `env-contract.csv`.
- Azure-backed values are auto-discovered when `az` is installed and logged in.
- Git and GitHub metadata are used for repo slug defaults where possible.
- Secrets are never fetched from Azure. Existing `.env.web` secrets are reused, and matching GitHub secret names suppress prompts so already-populated repo secrets can be preserved without re-entry.
- Protected deploy smoke tokens are minted during `deploy-prod.yml` from the Azure login identity using `API_OIDC_AUDIENCE`; rerun `scripts/ops/provision/provision_entra_oidc.ps1` after setting `AZURE_CLIENT_ID` so the deploy principal receives `AssetAllocation.Access`.
- `API_AUTH_SESSION_MODE=bearer` is the only supported API auth session mode. Browser cookies terminate at the UI edge/oauth2-proxy; the control-plane API does not parse browser cookies, create server-side sessions, or issue `Set-Cookie` for auth.
- `API_DEPLOY_MANIFEST` defaults to the internal-only VNet manifest (`deploy/app_api.yaml`). `deploy/app_api_public.yaml` is break-glass only and `deploy-prod.yml` refuses it unless `ALLOW_PUBLIC_API_INGRESS=true`.
- Broker OAuth browser redirects should use the public UI host with explicit provider callback URLs: `ETRADE_CALLBACK_URL=https://<ui-host>/api/providers/etrade/connect/callback` and `SCHWAB_APP_CALLBACK_URL=https://<ui-host>/api/providers/schwab/connect/callback`. For custom-domain cutover, set `UI_PUBLIC_HOSTNAME` to the bare UI hostname and `BROKER_CONNECTION_AUTH_LINK_BASE_URL=https://<ui-host>`. Keep the full `asset-allocation-api` app on `deploy/app_api.yaml` with private ingress.
- `API_PRIVATE_CUSTOM_HOSTNAME` is documentation/control-plane setup metadata for an optional private API custom hostname used by the UI proxy. It is not a public API base URL and must not be registered with Schwab or E*TRADE. Keep `API_PUBLIC_BASE_URL` blank unless a break-glass public API deployment is explicitly approved.
- `BROKER_CONNECTION_MAINTAINER_JOB_NAME`, `BROKER_CONNECTION_MAINTAINER_CRON_EXPRESSION`, and `deploy/job_broker_connection_maintainer.yaml` define the daily scheduled Container Apps Job that maintains broker auth state for configured accounts. It runs `scripts.ops.broker_connection_maintainer --once`, sends throttled control-plane landing links using `BROKER_CONNECTION_AUTH_LINK_BASE_URL`, refreshes provider sessions inside `BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS`, and stores only non-secret maintenance metadata in `BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER` / `BROKER_CONNECTION_MAINTAINER_STATE_BLOB_NAME`.
- `API_RUNTIME_IDENTITY_NAME` is the managed identity rendered into runtime `AZURE_CLIENT_ID`; `ACR_PULL_IDENTITY_NAME` must remain limited to image pull, and infra reconcile grants the deploy principal Managed Identity Operator on both identities.
- `ENABLE_ACR_PRIVATE_LINK=true` reconciles ACR Premium private endpoint support through `privatelink.azurecr.io`. Keep ACR public access enabled until the in-environment image-pull smoke has passed.
- `SYSTEM_*_REQUIRED_ROLES`, `RUNTIME_CONFIG_WRITE_REQUIRED_ROLES`, `JOB_OPERATE_REQUIRED_ROLES`, and `PURGE_WRITE_REQUIRED_ROLES` gate operator-only control-plane routes beyond baseline API auth. Job run triggers require baseline API auth only; `JOB_OPERATE_REQUIRED_ROLES` gates suspend, stop, and resume controls.
- `RESULTS_RECONCILE_REQUIRED_ROLES` and `STRATEGY_PUBLICATION_SIGNAL_REQUIRED_ROLES` bind results reconciliation and durable publication-signal ingestion to dedicated job app roles in addition to the `X-Caller-Job` ownership header.
- `RUN_LIVE_MASSIVE_TESTS` is an optional local opt-in flag in the managed env surface. Leave it `false` unless you intentionally want live Massive integration tests to run.
- `AI_RELAY_PROVIDER=openai` requires `AI_RELAY_API_KEY`, which is always manual input. `AI_RELAY_PROVIDER=azure_openai` uses the API runtime managed identity and requires `AZURE_OPENAI_ENDPOINT`; deploy resolves that endpoint from `AZURE_OPENAI_ACCOUNT_NAME` when the variable is blank.
- Universe draft generation has no separate feature flag. `POST /api/universes/generate-draft` is available when the AI relay is configured and the caller has both the AI relay role surface and `UNIVERSE_GENERATION_REQUIRED_ROLES`.
- E*TRADE broker credentials, Schwab OAuth client credentials, and Kalshi API key material are operator-provided GitHub secrets. The setup script never discovers or backfills broker API keys, RSA signing keys, or OAuth client secrets.
- For broker secret migration, the downloaded credential file is source-only material for creating GitHub secrets or Key Vault secrets. Do not commit it, log its contents, attach it to tickets, or persist it after the secure migration is complete.
- E*TRADE request tokens and access-token sessions are never setup or sync inputs. The control-plane obtains them through the E*TRADE OAuth connect flow and stores them in `ETRADE_TOKEN_STORE_CONTAINER` / `ETRADE_TOKEN_STORE_BLOB_NAME` using `AZURE_STORAGE_ACCOUNT_NAME` plus managed identity. `AZURE_STORAGE_CONNECTION_STRING` remains available for local break-glass/bootstrap flows.
- Schwab access and refresh tokens are never setup or sync inputs. The control-plane obtains them through the Schwab OAuth connect flow or local bootstrap, stores them in `SCHWAB_TOKEN_STORE_CONTAINER` / `SCHWAB_TOKEN_STORE_BLOB_NAME` using `AZURE_STORAGE_ACCOUNT_NAME` plus managed identity, and refreshes access tokens from that shared token store. `AZURE_STORAGE_CONNECTION_STRING` remains available for local break-glass/bootstrap flows.
- Broker connection maintainer state is not provider token material. It may contain status, failure codes, email throttle timestamps, and hashed auth request identifiers only.
- Broker write routes are active when the corresponding credentials, auth sessions, and broker trade roles are configured. Missing required broker configuration fails validation instead of silently disabling write paths.
- Kalshi account visibility remains read-only in the trade-desk account capabilities. Production Kalshi demo/live secrets should be Key Vault-backed read-only API keys. Kalshi defaults use the recommended `external-api` hosts, with `KALSHI_DEMO_BASE_URL` and `KALSHI_LIVE_BASE_URL` reserved for explicit compatibility overrides.
- `API_CORS_ALLOW_ORIGINS` should not stay blank in deployed environments. `scripts/setup-env.ps1` derives it from `UI_PUBLIC_HOSTNAME` when present, otherwise from the effective UI redirect origin and finally the live UI Container App ingress FQDN.
- `UI_AUTH_PROVIDER=oidc` is the standard deployed browser mode. `UI_AUTH_PROVIDER=password` is no longer supported.
- The parallel private runtime is controlled through the `ACA_*`, `PRIVATE_ENDPOINT_*`, `NAT_*`, `*_VNET_NAME`, and `UI_PUBLIC_HOSTNAME` vars in the env contract so the VNet-backed substrate and stable UI hostname stay explicit in source control.
- `scripts/sync-all-to-azure-devops.ps1` reads only `.env.web` and this repo-local env contract, and fails fast when the selected AI relay provider is missing required credentials or role surface.
- System Status deployment provenance and pull request sync require `SYSTEM_STATUS_AZURE_DEVOPS_PAT` through the `SYSTEM-STATUS-AZURE-DEVOPS-PAT` secret variable or `SYSTEM_STATUS_AZURE_DEVOPS_PAT_KEY_VAULT_URL` for a Key Vault-backed Container App secret. The deploy pipeline derives org/project from Azure Pipelines built-ins when the explicit env vars are blank.

Operational ownership:

- This repo owns shared Azure provisioning scripts.
- This repo owns `infra-shared-prod.yml`.
- The jobs, UI, and contracts repos must not carry shared Azure bootstrap scripts.
