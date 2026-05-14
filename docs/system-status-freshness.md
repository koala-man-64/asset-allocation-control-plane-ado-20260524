# System Status Freshness Contract

- The system status page reads a single authoritative payload from `GET /api/system/status-view`.
- `systemHealth` in that payload is live-refreshed for the page query cadence.
- Medallion-domain job runtime state and status inside that payload are overlaid from a live Azure job execution/resource check on every status-view request, using the same anchored-active-execution behavior as the console stream.
- `metadataSnapshot` in that payload is served from the persisted snapshot document, not from a bulk live metadata scan.
- Metadata-changing artifact publishers must write through the shared domain artifact publish path so the persisted snapshot documents are refreshed on every successful publish.
- Manual job triggers still use client-side optimistic overrides until the backend catches up and the status view reflects the run.
- Metadata-changing actions emit `DOMAIN_METADATA_SNAPSHOT_CHANGED`, which invalidates the status view and legacy snapshot queries.

## Deployment Provenance

- `deploymentProvenance` in the status-view payload reports production deployed-version consistency for Azure Container Apps and Container App Jobs.
- Live Azure resource tags are the source of truth for deployed repo, source SHA, image digest, release run, deploy run, and environment.
- Azure DevOps pipeline runs are comparison evidence only. A latest successful run does not prove what is live unless the deployed resource provenance matches it.
- The collector reads ARM resource tags from `systemHealth.resources`, then compares them with the latest successful release/deploy pipeline runs for the production repos.
- Consistency values are:
  - `consistent`: live resource provenance matches the latest successful deployment lineage.
  - `stale`: the live source SHA or digest is older/different than the latest successful run.
  - `mismatch`: stamped resource values disagree with each other, such as release SHA versus live source SHA.
  - `running`: a newer release or deploy run is queued/in progress, so the live resource may legitimately lag.
  - `unknown`: required resource tags or pipeline evidence are missing.
  - `unavailable` / `error`: ARM or Azure DevOps evidence could not be collected.
- Required ARM settings: `SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID` and `SYSTEM_HEALTH_ARM_RESOURCE_GROUP`.
- Required Azure DevOps settings: `SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL`, `SYSTEM_STATUS_AZURE_DEVOPS_PROJECT`, and `SYSTEM_STATUS_AZURE_DEVOPS_PAT`. The generic `AZURE_DEVOPS_*` equivalents are accepted for local/operator reuse.
- Missing or failing ARM/Azure DevOps credentials must appear as explicit payload warnings/errors while the rest of System Status remains usable.
