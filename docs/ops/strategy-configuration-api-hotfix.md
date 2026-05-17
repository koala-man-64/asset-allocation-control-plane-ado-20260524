# Strategy Configuration API Hotfix

## Scope

This hotfix repairs reusable strategy configuration library schema drift for these canonical API paths:

- `/api/universes/`
- `/api/rankings/`
- `/api/exit-rule-sets/`
- `/api/risk-policies/`
- `/api/rebalance-policies/`

It does not introduce `/api/universe-configs/` or `/api/ranking-configs/` compatibility aliases.

## Migration

Apply `deploy/sql/postgres/migrations/0050_reusable_config_library_schema_repair.sql`.

The migration is forward-only and idempotent. It creates missing reusable configuration library tables when absent, repairs missing metadata columns with `ADD COLUMN IF NOT EXISTS`, normalizes legacy `published` revision status values to `active`, and restores read grants for `backtest_service` when that role exists.

## Deployment Smoke

After the API deploy and migration run, probe with an authenticated session:

```powershell
curl.exe -f -sS "$env:API_BASE_URL/api/universes/"
curl.exe -f -sS "$env:API_BASE_URL/api/rankings/"
curl.exe -f -sS "$env:API_BASE_URL/api/exit-rule-sets/"
```

Expected result: non-404 and non-500 responses. If auth is missing, 401 is acceptable evidence that the route exists.

For the UI, open `/strategy-configurations` and confirm the browser network trace has no requests to `/api/universe-configs/`, `/api/ranking-configs/`, or `/api/regime-policies/`.

## Rollback

Do not roll back by editing or deleting already-shipped migrations. If the deploy must be reverted, roll back the application image first. Leave the repair migration in place unless a separate database incident review identifies a concrete data issue, because the migration only creates/repairs schema expected by the current API repository.
