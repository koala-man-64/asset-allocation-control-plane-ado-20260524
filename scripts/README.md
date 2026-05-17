# Scripts

This directory is organized by audience first, then by intent.

## Layout

- `dev/`
  Local developer convenience scripts. Safe to run on a workstation.
- `automation/`
  CI, release, and repo-quality helpers used by workflows or local validation.
- `repo/`
  Repository maintenance and sync helpers.
- `ops/provision/`
  Azure provisioning and infrastructure reconciliation scripts.
- `ops/validate/`
  Azure environment and permission validation scripts.
- `ops/inspect/`
  Read-only or low-risk diagnostics and inspection scripts.
- `ops/data/`
  Postgres and storage data-management scripts. Some are destructive.

## Destructive Scripts

Review arguments before running anything in `ops/data/`, especially:

- `ops/data/delete_gold_tables.ps1`
- `ops/data/purge_storage_containers.ps1`
- `ops/data/reset_postgres.py`
- `ops/data/reset_postgres_from_scratch.ps1`

Provisioning scripts under `ops/provision/` also mutate shared Azure resources and should be treated as production-impacting.

## Common Entry Points

- Contract export: `python scripts/automation/export_contract_artifacts.py`
- Contract drift check: `python scripts/automation/run_quality_gate.py contract-artifacts`
- Quality gates: `python scripts/automation/run_quality_gate.py <gate>`
- Env bootstrap: `powershell -ExecutionPolicy Bypass -File .\scripts\setup-env.ps1`
- Git hook installer: `python scripts/dev/install_git_hooks.py`
If you change FastAPI request or response models, including imported shared Pydantic models, treat that as an OpenAPI contract change. Regenerate `api/contracts/*` and keep the regenerated files in the same commit as the route or model change.
- GitHub sync: `powershell -ExecutionPolicy Bypass -File .\scripts\sync-all-to-azure-devops.ps1`
- Shared Azure provision: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\provision\provision_azure.ps1`
- Entra OIDC provision: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\provision\provision_entra_oidc.ps1`
- Postgres migrations: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\data\apply_postgres_migrations.ps1`
- Preset configuration provision: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\provision\provision_configurations.ps1`
- Ranking-schema preset provision only: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\provision\provision_configurations.ps1 -Family rankingSchema`
- Rebalance-policy preset provision only: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\provision\provision_configurations.ps1 -Family rebalancePolicy`
- NAV circuit-breaker risk-policy preset provision only: `powershell -ExecutionPolicy Bypass -File .\scripts\ops\provision\provision_configurations.ps1 -Family riskPolicy`

`provision_entra_oidc.ps1` keeps app roles user-only unless a role explicitly needs service-principal assignment.
By default it grants the operator baseline/read-oriented roles only. Add `-GrantOperatorAdminRoles` for
operational write roles, and add `-GrantOperatorDestructiveRoles` only for purge-approved operator accounts.

Run `provision_configurations.ps1` after Postgres migrations. With no `-Family` argument it provisions all registered
preset families, currently universe, ranking-schema, rebalance-policy, and NAV circuit-breaker risk-policy configs. It is
safe to rerun when preset configs are unchanged; same-name rows with different config hashes fail instead of overwriting
user-edited configuration rows. Ranking-schema-only provisioning assumes the referenced universe configs already exist;
for a fresh database, run all families together or provision the universe family first.

`scripts/setup-env.ps1` always validates the AI relay provider surface. With `AI_RELAY_PROVIDER=openai`, it requires `AI_RELAY_API_KEY` unless the repo already has that GitHub secret configured. With `AI_RELAY_PROVIDER=azure_openai`, it requires `AZURE_OPENAI_ENDPOINT` and leaves `AI_RELAY_API_KEY` optional. `scripts/sync-all-to-azure-devops.ps1` preserves existing remote secrets when the local `.env.web` entry is blank.
