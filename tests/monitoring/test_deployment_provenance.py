from __future__ import annotations

from typing import Any, Sequence

from monitoring.deployment_provenance import collect_deployment_provenance


class FakeAdoClient:
    def __init__(self, builds: Sequence[dict[str, Any]] | Exception) -> None:
        self._builds = builds
        self.definition_ids: Sequence[int] = ()

    def list_recent_runs(self, *, definition_ids: Sequence[int], top: int = 100) -> list[dict[str, Any]]:
        self.definition_ids = definition_ids
        if isinstance(self._builds, Exception):
            raise self._builds
        return list(self._builds)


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
