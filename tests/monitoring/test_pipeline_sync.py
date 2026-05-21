from __future__ import annotations

from typing import Any

from monitoring.pipeline_sync import collect_pipeline_sync


class _FakePipelineClient:
    def __init__(
        self,
        *,
        definitions: list[dict[str, Any]],
        builds: list[dict[str, Any]],
        timelines: dict[int, dict[str, Any]] | None = None,
        approvals: list[dict[str, Any]] | None = None,
    ) -> None:
        self._definitions = definitions
        self._builds = builds
        self._timelines = timelines or {}
        self._approvals = approvals or []
        self.timeline_calls: list[int] = []
        self.approval_calls: list[dict[str, Any]] = []

    def list_definitions(self, *, name_prefix: str = "asset-allocation-", top: int = 250) -> list[dict[str, Any]]:
        return [
            definition
            for definition in self._definitions
            if str(definition.get("name") or "").startswith(name_prefix)
        ]

    def list_recent_runs(self, *, definition_ids: list[int], top: int = 250) -> list[dict[str, Any]]:
        requested = set(definition_ids)
        return [
            build
            for build in self._builds
            if int((build.get("definition") or {}).get("id") or 0) in requested
        ]

    def get_build_timeline(self, *, build_id: int) -> dict[str, Any]:
        self.timeline_calls.append(build_id)
        return dict(self._timelines.get(build_id, {"records": []}))

    def list_pipeline_approvals(
        self,
        *,
        approval_ids: list[str] | None = None,
        state: str | None = None,
        top: int = 100,
    ) -> list[dict[str, Any]]:
        self.approval_calls.append(
            {
                "approval_ids": list(approval_ids or []),
                "state": state,
                "top": top,
            }
        )
        requested = set(approval_ids or [])
        return [approval for approval in self._approvals if approval.get("id") in requested]


def _definition(pipeline_id: int, name: str) -> dict[str, Any]:
    return {
        "id": pipeline_id,
        "name": name,
        "path": "\\asset-allocation",
        "repository": {
            "name": name.rsplit("-", 1)[0],
            "defaultBranch": "refs/heads/main",
        },
        "_links": {"web": {"href": f"https://dev.azure.com/org/project/_build?definitionId={pipeline_id}"}},
    }


def _build(
    *,
    run_id: int,
    definition_id: int,
    definition_name: str,
    status: str,
    result: str | None = None,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "buildNumber": f"{definition_name}-20260521.{run_id}",
        "status": status,
        "result": result,
        "reason": "manual",
        "sourceBranch": "refs/heads/main",
        "sourceVersion": "0123456789abcdef",
        "queueTime": f"2026-05-21T12:{run_id % 60:02d}:00Z",
        "startTime": f"2026-05-21T12:{run_id % 60:02d}:30Z",
        "finishTime": "2026-05-21T12:45:00Z" if status == "completed" else None,
        "definition": {"id": definition_id, "name": definition_name},
        "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
        "_links": {"web": {"href": f"https://dev.azure.com/org/project/_build/results?buildId={run_id}"}},
    }


def test_collect_pipeline_sync_missing_credentials_returns_unavailable() -> None:
    payload = collect_pipeline_sync(
        checked_at="2026-05-21T12:00:00+00:00",
        env={},
    )

    assert payload["status"] == "unavailable"
    assert payload["result"] == "unavailable"
    assert payload["summary"]["totalPipelines"] == 0
    assert "SYSTEM_STATUS_AZURE_DEVOPS_PAT" in payload["errors"][0]


def test_collect_pipeline_sync_projects_failed_stage_and_pending_approval() -> None:
    failed_build = _build(
        run_id=101,
        definition_id=44,
        definition_name="asset-allocation-ui-deploy",
        status="completed",
        result="failed",
    )
    running_build = _build(
        run_id=102,
        definition_id=45,
        definition_name="asset-allocation-control-plane-ci",
        status="inProgress",
    )
    client = _FakePipelineClient(
        definitions=[
            _definition(44, "asset-allocation-ui-deploy"),
            _definition(45, "asset-allocation-control-plane-ci"),
            {"id": 1000, "name": "unrelated-pipeline"},
        ],
        builds=[failed_build, running_build],
        timelines={
            101: {
                "records": [
                    {
                        "type": "Stage",
                        "name": "Deploy prod",
                        "state": "completed",
                        "result": "failed",
                    },
                    {
                        "type": "Checkpoint.Approval",
                        "name": "Production approval",
                        "state": "inProgress",
                        "identifier": "approval-1",
                    },
                ]
            },
            102: {"records": []},
        },
        approvals=[
            {
                "id": "approval-1",
                "status": "pending",
                "instructions": "Confirm production deployment.",
                "steps": [
                    {
                        "status": "pending",
                        "assignedApprover": {
                            "displayName": "Rudy Prokes",
                            "uniqueName": "rdprokes@example.com",
                        },
                    }
                ],
            }
        ],
    )

    payload = collect_pipeline_sync(
        checked_at="2026-05-21T12:00:00+00:00",
        env={
            "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/org",
            "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT": "project",
        },
        ado_client=client,
    )

    assert payload["status"] == "available"
    assert payload["result"] == "blocked"
    assert payload["summary"] == {
        "totalPipelines": 2,
        "healthy": 0,
        "running": 1,
        "failed": 0,
        "pendingApprovals": 1,
        "blocked": 1,
        "unknown": 0,
        "unavailable": 0,
        "error": 0,
    }

    ui_row = next(row for row in payload["pipelines"] if row["pipelineId"] == 44)
    assert ui_row["repo"] == "asset-allocation-ui"
    assert ui_row["pipelineType"] == "deploy"
    assert ui_row["latestRun"]["runId"] == 101
    assert ui_row["failedStages"][0]["name"] == "Deploy prod"
    assert ui_row["failedStages"][0]["action"]["kind"] == "retry-stage"
    assert ui_row["pendingApprovals"][0]["approvalId"] == "approval-1"
    assert ui_row["pendingApprovals"][0]["action"]["kind"] == "approve-check"
    assert {action["kind"] for action in ui_row["actions"]} >= {
        "open",
        "queue",
        "retry-run",
        "retry-stage",
        "approve-check",
    }

    control_plane_row = next(row for row in payload["pipelines"] if row["pipelineId"] == 45)
    assert control_plane_row["repo"] == "asset-allocation-control-plane"
    assert control_plane_row["pipelineType"] == "ci"
    assert control_plane_row["activeRuns"][0]["runId"] == 102
    assert any(action["kind"] == "cancel" for action in control_plane_row["actions"])
