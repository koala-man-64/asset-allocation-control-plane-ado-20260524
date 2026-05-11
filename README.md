# Asset Allocation Control Plane

Runtime-owned control-plane repository for:
- `api/` FastAPI transport and operator endpoints
- `monitoring/` health, status, and Azure diagnostics
- control-plane-side `core/` runtime modules

Local development installs versioned shared packages rather than sibling repos:

```powershell
python -m pip install asset-allocation-contracts==3.23.0
python -m pip install asset-allocation-runtime-common==3.8.2 --no-deps
python -m pytest tests/api tests/monitoring -q
```

Refresh the shared package pins with Codex:

```powershell
.\scripts\refresh_shared_dependencies_with_codex.ps1
.\scripts\refresh_shared_dependencies_with_codex.ps1 -ExecutionMode full-auto
```

The wrapper stores the generated prompt, console log, and final Codex summary under `artifacts/codex/shared-dependency-refresh/<timestamp>/`.

Contract artifacts can be regenerated locally with:

```powershell
python scripts/automation/export_contract_artifacts.py
```

Verify that tracked artifacts are current without rewriting files:

```powershell
python scripts/automation/run_quality_gate.py contract-artifacts
```

Install the opt-in local hook guard for this clone:

```powershell
python scripts/dev/install_git_hooks.py
```

OpenAPI-facing route model changes are contract changes. If you change request or response models, including imported shared Pydantic models used directly in FastAPI route signatures, regenerate `api/contracts/*` and commit those files in the same change.

## AI Relay

Route model changes for this area are contracts-repo-first. Provider configuration is local-only when `/api/ai/chat/stream` and `asset_allocation_contracts.ai_chat` payloads stay unchanged. The control-plane exposes `POST /api/ai/chat/stream`, an authenticated Server-Sent Events relay backed by the OpenAI v1 Responses API surface for single-turn prompt execution with optional file attachments.

- Auth requires the route-specific role `AssetAllocation.AiRelay.Use`.
- Requests support `application/json` when no files are sent and `multipart/form-data` with a JSON `request` part plus repeated `files` parts when attachments are included.
- Responses stream typed SSE events: `started`, `status`, `reasoning_summary_delta`, `output_text_delta`, `completed`, and `error`.
- Runtime configuration is disabled by default. Enable it with `AI_RELAY_ENABLED=true`. Use `AI_RELAY_PROVIDER=azure_openai` plus `AZURE_OPENAI_ENDPOINT` for managed-identity Azure OpenAI, or `AI_RELAY_PROVIDER=openai` plus `AI_RELAY_API_KEY` for the direct OpenAI API-key path.
- AI request and stream event models are imported from `asset-allocation-contracts`; regenerate `api/contracts/*` whenever those shared route models change.

## Operations

Canonical workflows live under `azure-pipelines/`.

- `ci.yml` is the required validation path for PRs and `main`.
- `security.yml` runs scheduled or manual dependency audits and uploads SARIF for runtime dependency findings.
- `release.yml` builds the API image, exports contract artifacts, writes `release-manifest.json`, and dispatches the manifest digest to prod deploy.
- `deploy-prod.yml` is the only runtime deploy path for `asset-allocation-api`; normal deploys require a release run ID, guarded rollbacks require an explicit digest, source SHA, and reason, and `control_plane_released` is sent to jobs only after prod verification succeeds.
- `infra-shared-prod.yml` is the only workflow allowed to mutate shared Azure runtime substrate.
- `scripts/setup-env.ps1` builds repo-local `.env.web` using contract defaults and existing values.
- `scripts/sync-all-to-azure-devops.ps1` syncs the `.env.web` surface into repo vars and secrets.
- `DEPLOYMENT_SETUP.md` is the canonical deploy and operate runbook.

## Trade Desk Operations

This is local-only adoption of published shared contracts; contract field ownership remains in `asset-allocation-contracts`.

- Canonical operator trading routes are under `/api/trade-accounts/*`. Provider routes under `/api/providers/alpaca/*` remain diagnostics.
- `GET /api/trade-accounts/{account_id}/activities` returns `TradeBlotterResponse` rows persisted from Alpaca account activities during broker refresh.
- Alpaca manual submit/cancel goes through the existing trade-desk gates before provider writes: role checks, account readiness, freshness, kill switches, environment flags, account allowlists, idempotency, confirmation token, and account policy checks.
- Live execution remains disabled by default. Keep `TRADE_DESK_LIVE_EXECUTION_ENABLED=false` and `TRADE_DESK_LIVE_KILL_SWITCH=true` until an approved live-trading release explicitly changes them; live account and role allowlists are still required.
- Ambiguous Alpaca write failures are recorded as `unknown_reconcile_required` with `reconciliationRequired=true`; operators must refresh/reconcile provider state before retrying.

## Backtesting Operations

Backtest lifecycle state is owned here and the shared payloads live in `asset-allocation-contracts`.

- `GET /api/internal/backtests/ready` is the authenticated, non-mutating readiness check for trusted backtest consumers. It validates auth and Postgres connectivity before a job attempts claim or dispatch.
- `POST /api/internal/backtests/runs/reconcile` is the internal recovery endpoint used by the jobs repo scheduled reconcile task.
- Reconcile dispatches old queued runs that never received an execution, re-dispatches queued runs whose recorded ACA execution is missing or terminal, and fails stale running runs when no active execution still exists.
- Backtest read responses expose additive v4 metadata where needed. Summary payloads include cost-drag, exposure, and closed-position quality metrics; timeseries points expose `period_return`; rolling points expose `window_periods`; trades expose `position_id` and `trade_role`; and `GET /api/backtests/{run_id}/positions/closed` returns the flat-to-flat position lifecycle surface.
- `monitoring/system_health.py` continues to be the operator surface. The API discovers Container App Jobs from the configured resource group by default; `SYSTEM_HEALTH_ARM_JOBS` is only an optional narrowing override. Backtest-specific queue depth, oldest queued age, running count, stale heartbeat count, dispatch-failure proxy count, and completion duration signals are attached to the `backtests-job` resource when that job is discovered or explicitly listed.
