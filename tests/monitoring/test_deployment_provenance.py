from __future__ import annotations

from typing import Any, Sequence

from monitoring.deployment_provenance import collect_deployment_provenance


class FakeAdoClient:
    def __init__(
        self,
        builds: Sequence[dict[str, Any]] | Exception,
        manifests: dict[tuple[int, str], dict[str, Any] | None] | None = None,
    ) -> None:
        self._builds = builds
        self._manifests = manifests or {}
        self.definition_ids: Sequence[int] = ()
        self.manifest_requests: list[tuple[int, str]] = []

    def list_recent_runs(self, *, definition_ids: Sequence[int], top: int = 100) -> list[dict[str, Any]]:
        self.definition_ids = definition_ids
        if isinstance(self._builds, Exception):
            raise self._builds
        return list(self._builds)

    def get_release_manifest(self, *, run_id: int, artifact_name: str) -> dict[str, Any] | None:
        self.manifest_requests.append((run_id, artifact_name))
        return self._manifests.get((run_id, artifact_name))


def _build(
    *,
    definition_id: int,
    definition_name: str,
    build_id: int,
    source_version: str,
    status: str = "completed",
    result: str = "succeeded",
) -> dict[str, Any]:
    return {
        "id": build_id,
        "buildNumber": f"20260514.{build_id}",
        "status": status,
        "result": result,
        "sourceVersion": source_version,
        "sourceBranch": "refs/heads/main",
        "queueTime": "2026-05-14T01:00:00Z",
        "startTime": "2026-05-14T01:01:00Z",
        "finishTime": "2026-05-14T01:05:00Z",
        "definition": {"id": definition_id, "name": definition_name},
        "_links": {"web": {"href": f"https://dev.azure.com/example/_build/results?buildId={build_id}"}},
    }


def _manifest(
    *,
    repo: str,
    package_version: str,
    source_sha: str,
    contracts: str | None = None,
    runtime_common: str | None = None,
    control_plane: str | None = None,
    jobs: str | None = None,
    ui: str | None = None,
) -> dict[str, Any]:
    return {
        "repo": repo,
        "source_sha": source_sha,
        "artifact_uri": f"https://dev.azure.com/example/_build/results?repo={repo}",
        "package_version": package_version,
        "version_matrix": {
            "contracts": contracts,
            "runtime_common": runtime_common,
            "control_plane": control_plane,
            "jobs": jobs,
            "ui": ui,
        },
    }


def test_collect_deployment_provenance_marks_matching_live_resource_consistent() -> None:
    source_sha = "420db20a1b1a5a3d70f26c8c23e2fa82a283ca82"
    client = FakeAdoClient(
        [
            _build(
                definition_id=17,
                definition_name="asset-allocation-ui-release",
                build_id=1201,
                source_version=source_sha,
            )
        ]
    )
    payload = collect_deployment_provenance(
        resources=[
            {
                "name": "vg-aa-prod-ui",
                "resourceType": "Microsoft.App/containerApps",
                "status": "healthy",
                "azureId": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/containerApps/vg-aa-prod-ui",
                "tags": {
                    "aa_repo": "asset-allocation-ui",
                    "aa_environment": "prod",
                    "aa_source_sha": source_sha,
                    "aa_image_digest": "sha256:abc123",
                    "aa_contracts_version": "3.49.0",
                    "aa_runtime_common_version": "2.14.0",
                    "aa_package_version": "0.1.0",
                    "aa_release_pipeline": "asset-allocation-ui-release",
                    "aa_release_run_id": "1201",
                    "aa_deploy_pipeline": "asset-allocation-ui-deploy-prod",
                    "aa_deploy_run_id": "1202",
                },
            }
        ],
        checked_at="2026-05-14T02:00:00+00:00",
        env={
            "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID": "sub",
            "SYSTEM_HEALTH_ARM_RESOURCE_GROUP": "rg",
        },
        ado_client=client,
    )

    assert payload["status"] == "available"
    assert payload["result"] == "consistent"
    assert payload["summary"]["consistent"] == 1
    row = payload["resources"][0]
    assert row["resourceName"] == "vg-aa-prod-ui"
    assert row["repo"] == "asset-allocation-ui"
    assert row["artifactDigest"] == "sha256:abc123"
    assert row["packageVersion"] == "0.1.0"
    assert row["versionMatrix"]["contracts"] == "3.49.0"
    assert row["versionMatrix"]["runtimeCommon"] == "2.14.0"
    assert row["versionMatrix"]["ui"] == "0.1.0"
    assert row["latestSuccessfulRun"]["runId"] == 1201
    assert row["releaseRun"]["runId"] == 1201
    assert row["deployRun"]["runId"] == 1202
    assert row["links"][0]["href"].endswith("/containerApps/vg-aa-prod-ui/overview")
    assert 17 in client.definition_ids


def test_collect_deployment_provenance_surfaces_stale_and_running_states() -> None:
    live_sha = "1111111111111111111111111111111111111111"
    latest_sha = "2222222222222222222222222222222222222222"
    client = FakeAdoClient(
        [
            _build(
                definition_id=13,
                definition_name="asset-allocation-jobs-release",
                build_id=1501,
                source_version=latest_sha,
            ),
            _build(
                definition_id=14,
                definition_name="asset-allocation-jobs-deploy-prod",
                build_id=1502,
                source_version=latest_sha,
                status="inProgress",
                result="unknown",
            ),
        ]
    )

    payload = collect_deployment_provenance(
        resources=[
            {
                "name": "bronze-market-job",
                "resourceType": "Microsoft.App/jobs",
                "status": "healthy",
                "tags": {
                    "aa_repo": "asset-allocation-jobs",
                    "aa_source_sha": live_sha,
                    "aa_image_digest": "sha256:job",
                },
            }
        ],
        checked_at="2026-05-14T02:00:00+00:00",
        env={
            "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID": "sub",
            "SYSTEM_HEALTH_ARM_RESOURCE_GROUP": "rg",
        },
        ado_client=client,
    )

    assert payload["result"] == "running"
    assert payload["resources"][0]["result"] == "running"


def test_collect_deployment_provenance_populates_latest_package_versions() -> None:
    contracts_sha = "3333333333333333333333333333333333333333"
    runtime_sha = "4444444444444444444444444444444444444444"
    client = FakeAdoClient(
        [
            _build(
                definition_id=2,
                definition_name="asset-allocation-contracts-release",
                build_id=2201,
                source_version=contracts_sha,
            ),
            _build(
                definition_id=5,
                definition_name="asset-allocation-runtime-common-release",
                build_id=5201,
                source_version=runtime_sha,
            ),
        ],
        manifests={
            (2201, "contracts-release"): _manifest(
                repo="asset-allocation-contracts",
                package_version="3.49.0",
                source_sha=contracts_sha,
                contracts="3.49.0",
            ),
            (5201, "runtime-common-release"): _manifest(
                repo="asset-allocation-runtime-common",
                package_version="2.14.0",
                source_sha=runtime_sha,
                contracts="3.49.0",
                runtime_common="2.14.0",
            ),
        },
    )

    payload = collect_deployment_provenance(
        resources=[],
        checked_at="2026-05-14T02:00:00+00:00",
        env={
            "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID": "sub",
            "SYSTEM_HEALTH_ARM_RESOURCE_GROUP": "rg",
        },
        ado_client=client,
    )

    assert payload["latestPackages"][0]["repo"] == "asset-allocation-contracts"
    assert payload["latestPackages"][0]["version"] == "3.49.0"
    assert payload["latestPackages"][0]["versionMatrix"]["contracts"] == "3.49.0"
    assert payload["latestPackages"][1]["repo"] == "asset-allocation-runtime-common"
    assert payload["latestPackages"][1]["version"] == "2.14.0"
    assert payload["latestPackages"][1]["versionMatrix"]["contracts"] == "3.49.0"
    assert payload["latestPackages"][1]["versionMatrix"]["runtimeCommon"] == "2.14.0"
    assert (2201, "contracts-release") in client.manifest_requests
    assert (5201, "runtime-common-release") in client.manifest_requests


def test_collect_deployment_provenance_uses_release_manifest_for_resource_version_fallback() -> None:
    source_sha = "5555555555555555555555555555555555555555"
    client = FakeAdoClient(
        [
            _build(
                definition_id=8,
                definition_name="asset-allocation-control-plane-release",
                build_id=8201,
                source_version=source_sha,
            )
        ],
        manifests={
            (8201, "control-plane-release"): _manifest(
                repo="asset-allocation-control-plane",
                package_version="0.2.0",
                source_sha=source_sha,
                contracts="3.49.0",
                runtime_common="2.14.0",
                control_plane="0.2.0",
            )
        },
    )

    payload = collect_deployment_provenance(
        resources=[
            {
                "name": "asset-allocation-api",
                "resourceType": "Microsoft.App/containerApps",
                "status": "healthy",
                "tags": {
                    "aa_repo": "asset-allocation-control-plane",
                    "aa_source_sha": source_sha,
                    "aa_release_run_id": "8201",
                },
            }
        ],
        checked_at="2026-05-14T02:00:00+00:00",
        env={
            "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID": "sub",
            "SYSTEM_HEALTH_ARM_RESOURCE_GROUP": "rg",
        },
        ado_client=client,
    )

    row = payload["resources"][0]
    assert row["packageVersion"] == "0.2.0"
    assert row["versionMatrix"]["contracts"] == "3.49.0"
    assert row["versionMatrix"]["runtimeCommon"] == "2.14.0"
    assert row["versionMatrix"]["controlPlane"] == "0.2.0"
    assert (8201, "control-plane-release") in client.manifest_requests


def test_collect_deployment_provenance_warns_when_manifest_fallback_is_unavailable() -> None:
    source_sha = "6666666666666666666666666666666666666666"
    payload = collect_deployment_provenance(
        resources=[
            {
                "name": "asset-allocation-ui",
                "resourceType": "Microsoft.App/containerApps",
                "status": "healthy",
                "tags": {
                    "aa_repo": "asset-allocation-ui",
                    "aa_source_sha": source_sha,
                    "aa_release_run_id": "1701",
                },
            }
        ],
        checked_at="2026-05-14T02:00:00+00:00",
        env={
            "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID": "sub",
            "SYSTEM_HEALTH_ARM_RESOURCE_GROUP": "rg",
        },
        ado_client=FakeAdoClient([], manifests={(1701, "ui-release"): None}),
    )

    row = payload["resources"][0]
    assert row["packageVersion"] is None
    assert row["versionMatrix"]["contracts"] is None
    assert any("release-manifest.json was unavailable" in item for item in row["warnings"])


def test_collect_deployment_provenance_reports_missing_credentials_loudly() -> None:
    payload = collect_deployment_provenance(
        resources=[],
        checked_at="2026-05-14T02:00:00+00:00",
        env={},
        ado_client=None,
    )

    assert payload["status"] == "unavailable"
    assert payload["result"] == "unavailable"
    assert any("Azure ARM resource provenance is unavailable" in item for item in payload["errors"])
    assert any("Azure DevOps pipeline state is unavailable" in item for item in payload["errors"])


def test_collect_deployment_provenance_marks_missing_tags_unknown() -> None:
    payload = collect_deployment_provenance(
        resources=[
            {
                "name": "asset-allocation-api",
                "resourceType": "Microsoft.App/containerApps",
                "status": "healthy",
                "tags": {},
            }
        ],
        checked_at="2026-05-14T02:00:00+00:00",
        env={
            "SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID": "sub",
            "SYSTEM_HEALTH_ARM_RESOURCE_GROUP": "rg",
        },
        ado_client=FakeAdoClient([]),
    )

    assert payload["status"] == "partial"
    assert payload["result"] == "unknown"
    assert payload["resources"][0]["result"] == "unknown"
    assert payload["resources"][0]["links"][0]["href"].endswith(
        "/containerApps/asset-allocation-api/overview"
    )
    assert "Live resource source SHA tag is missing." in payload["resources"][0]["warnings"]
