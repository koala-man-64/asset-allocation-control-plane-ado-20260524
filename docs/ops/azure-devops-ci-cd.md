# Azure DevOps CI/CD

Control-plane owns the production API image, shared Azure infrastructure pipeline entry points, and the Azure DevOps bootstrap scripts for the five-repo migration.

## Pipelines

- `azure-pipelines/ci.yml`: PR and `main` ruff, pytest, and Docker API image build.
- `azure-pipelines/security.yml`: PR, `main`, and weekly dependency audit.
- `azure-pipelines/release.yml`: CI-triggered ACR release to `prod-acr-release`, publishing `control-plane-release`.
- `azure-pipelines/deploy-prod.yml`: release-triggered production deploy gated by `prod-control-plane`.
- `azure-pipelines/infra-shared-prod.yml`: manual shared infrastructure deployment gated by `prod-infra`.

## Required Azure DevOps Resources

Create these once with `scripts/azure-devops/bootstrap-project.ps1`.

- Feed: `asset-allocation-packages`
- Variable groups: `vg-aa-prod-shared`, `vg-aa-prod-control-plane`, `vg-aa-prod-jobs`, `vg-aa-prod-ui`, `vg-aa-packaging`
- Key Vault-backed groups: `vg-aa-prod-secrets-runtime`, `vg-aa-prod-secrets-packaging`, `vg-aa-prod-secrets-crossrepo`
- Environments: `prod-package-release`, `prod-acr-release`, `prod-infra`, `prod-control-plane`, `prod-jobs`, `prod-ui`, `prod-rollback`

Service connections must use workload identity federation where Azure DevOps and Azure support it:

- `sc-asset-allocation-prod-acr-push`
- `sc-asset-allocation-prod-deploy`
- `sc-asset-allocation-prod-infra`
- `sc-asset-allocation-package-publish`

To provision the Azure-side production Key Vault, managed identities, workload identity federation service connections, federated credentials, RBAC assignments, and linked Key Vault variable groups, run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/azure-devops/bootstrap-project.ps1 `
  -ProvisionAzureResources `
  -CreatePipelines
```

The default production vault name is `kv-aa-prod-rdprokes`; pass `-KeyVaultName` if a different globally unique vault name is required. Bootstrap creates a non-sensitive `bootstrap-placeholder` secret so Azure DevOps can create linked Key Vault variable groups before real production secrets are loaded.

The script is idempotent. By default, service connections are not authorized for every pipeline; authorize only the pipelines that use each connection, or pass `-AuthorizeServiceConnectionsForAllPipelines` during bootstrap when the project security model intentionally allows that broader access.

After bootstrap, finalize cutover from the local repo `.env` files:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/azure-devops/finalize-migration-cutover.ps1 `
  -IgnoreUndocumentedKeys
```

`finalize-migration-cutover.ps1` is the Azure DevOps equivalent of the old GitHub env sync. It creates any missing variable groups, syncs `variable` values into Azure DevOps variable groups, syncs `secret`/`keyvault` values into Key Vault without printing values, selects those secrets in the Key Vault-backed variable groups, authorizes the exact pipelines that need each service connection / variable group / environment, adds production environment approval, branch-control, and exclusive-lock checks, and configures `main` branch policies for all five asset-allocation repos.

Use `-ProvisionAzureResources -CreatePipelines` when running the finalize script against a freshly created project that has not already run bootstrap with those switches. Use `-DryRun` to verify mapping and REST payloads without changing Azure DevOps or Key Vault.

## Release and Deploy Contract

Release publishes an immutable image digest in `release-manifest.json`. Deploy pipelines read the manifest, deploy by digest, capture the previous image, verify the live image digest, run health checks, and publish deployment evidence.

Control-plane release is driven only by the `asset-allocation-control-plane-ci` pipeline resource after successful `main` CI. Production deploy is driven by the `asset-allocation-control-plane-release` resource.

## Package Prerequisites

Control-plane depends on both `asset-allocation-contracts` and `asset-allocation-runtime-common`. CI, security, and release now expose `ContractsPrerequisite` followed by `RuntimeCommonPrerequisite` before validation or image publication.

Deploy keeps production approval separate. The deploy pipeline validates the retained `control-plane-release` manifest has `version_matrix.contracts` and `version_matrix.runtime_common` before entering `prod-control-plane`; it does not resolve new package versions during deployment.

Recovery order for prerequisite failures is upstream-first: publish contracts first, then runtime-common, then rerun the blocked control-plane workflow. Do not bypass this by changing release or deploy trigger sources.
