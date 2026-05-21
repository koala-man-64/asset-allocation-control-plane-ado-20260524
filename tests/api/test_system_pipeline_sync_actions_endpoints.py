from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from api.service.app import create_app
from api.service.auth import AuthContext
from tests.api._client import get_test_client


class _FakePipelineClient:
    definitions_payload: list[dict[str, Any]] = []
    build_payload: dict[str, Any] = {}
    timeline_payload: dict[str, Any] = {"records": []}
    approvals_payload: list[dict[str, Any]] = []
    approval_update_payload: dict[str, Any] = {"value": []}
    queued_payload: dict[str, Any] = {}
    canceled_payload: dict[str, Any] = {}
    queue_calls: list[dict[str, Any]] = []
    cancel_calls: list[dict[str, Any]] = []
    timeline_calls: list[dict[str, Any]] = []
    approval_query_calls: list[dict[str, Any]] = []
    approval_update_calls: list[dict[str, Any]] = []

    def __init__(self, _cfg: Any) -> None:
        return None

    def list_definitions(self) -> list[dict[str, Any]]:
        return list(self.definitions_payload)

    def get_build(self, *, build_id: int) -> dict[str, Any]:
        return dict(self.build_payload)

    def get_build_timeline(self, *, build_id: int) -> dict[str, Any]:
        self.timeline_calls.append({"build_id": build_id})
        return dict(self.timeline_payload)

    def list_pipeline_approvals(
        self,
        *,
        approval_ids: list[str] | None = None,
        state: str | None = None,
        top: int = 100,
    ) -> list[dict[str, Any]]:
        self.approval_query_calls.append(
            {
                "approval_ids": list(approval_ids or []),
                "state": state,
                "top": top,
            }
        )
        return list(self.approvals_payload)

    def approve_pipeline_approval(self, *, approval_id: str, comment: str | None = None) -> dict[str, Any]:
        self.approval_update_calls.append({"approval_id": approval_id, "comment": comment})
        return dict(self.approval_update_payload)

    def queue_pipeline(
        self,
        *,
        pipeline_id: int,
        source_branch: str | None = None,
        repository_id: str | None = None,
        repository_name: str | None = None,
        repository_type: str | None = None,
    ) -> dict[str, Any]:
        self.queue_calls.append(
            {
                "pipeline_id": pipeline_id,
                "source_branch": source_branch,
                "repository_id": repository_id,
                "repository_name": repository_name,
                "repository_type": repository_type,
            }
        )
        return dict(self.queued_payload)

    def cancel_run(self, *, run_id: int) -> dict[str, Any]:
        self.cancel_calls.append({"run_id": run_id})
        return dict(self.canceled_payload)

    @classmethod
    def reset(cls) -> None:
        cls.definitions_payload = [
            {
                "id": 44,
                "name": "asset-allocation-ui-deploy",
                "repository": {
                    "name": "asset-allocation-ui",
                    "defaultBranch": "refs/heads/main",
                },
            }
        ]
        cls.build_payload = {
            "id": 1960,
            "buildNumber": "asset-allocation-ui-deploy-20260521.1",
            "status": "completed",
            "result": "failed",
            "sourceBranch": "refs/heads/main",
            "definition": {"id": 44, "name": "asset-allocation-ui-deploy"},
            "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
            "_links": {"web": {"href": "https://dev.azure.com/org/project/_build/results?buildId=1960"}},
        }
        cls.timeline_payload = {"records": []}
        cls.approvals_payload = []
        cls.approval_update_payload = {"value": []}
        cls.queued_payload = {
            "id": 1961,
            "buildNumber": "asset-allocation-ui-deploy-20260521.2",
            "_links": {"web": {"href": "https://dev.azure.com/org/project/_build/results?buildId=1961"}},
        }
        cls.canceled_payload = {
            "id": 1960,
            "buildNumber": "asset-allocation-ui-deploy-20260521.1",
            "_links": {"web": {"href": "https://dev.azure.com/org/project/_build/results?buildId=1960"}},
        }
        cls.queue_calls.clear()
        cls.cancel_calls.clear()
        cls.timeline_calls.clear()
        cls.approval_query_calls.clear()
        cls.approval_update_calls.clear()


class _FakeAuthManager:
    def __init__(self, *, roles: list[str], username: str) -> None:
        self._roles = roles
        self._username = username

    def authenticate_request(
        self,
        headers: dict[str, str],
        cookies: dict[str, str],
        *,
        request_context: dict[str, Any] | None = None,
    ) -> AuthContext:
        return AuthContext(
            mode="oidc",
            subject=self._username,
            claims={
                "roles": self._roles,
                "preferred_username": self._username,
                "email": self._username,
                "name": "Rudy Prokes",
            },
        )

    def authenticate_headers(
        self,
        headers: dict[str, str],
        *,
        request_context: dict[str, Any] | None = None,
    ) -> AuthContext:
        return self.authenticate_request(headers, {}, request_context=request_context)


def _configure_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://app:password@db.example.com:5432/app")


def _app_with_operate_role() -> Any:
    app = create_app()
    app.state.auth = _FakeAuthManager(
        roles=["AssetAllocation.System.Operate"],
        username="rdprokes@example.com",
    )
    return app


@pytest.mark.asyncio
async def test_queue_pipeline_validates_allowlist_and_queues(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePipelineClient.reset()

    with patch("api.endpoints.system.azure_devops_pipeline_sync_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPipelineSyncClient",
        _FakePipelineClient,
    ):
        app = _app_with_operate_role()
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pipeline-sync/44/queue",
                json={"pipelineId": 44, "sourceBranch": "refs/heads/main"},
            )

    assert response.status_code == 202
    assert response.json()["action"] == "queue"
    assert response.json()["runId"] == 1961
    assert _FakePipelineClient.queue_calls == [
        {
            "pipeline_id": 44,
            "source_branch": "refs/heads/main",
            "repository_id": None,
            "repository_name": None,
            "repository_type": None,
        }
    ]


@pytest.mark.asyncio
async def test_queue_pipeline_rejects_non_default_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePipelineClient.reset()

    with patch("api.endpoints.system.azure_devops_pipeline_sync_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPipelineSyncClient",
        _FakePipelineClient,
    ):
        app = _app_with_operate_role()
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pipeline-sync/44/queue",
                json={"pipelineId": 44, "sourceBranch": "refs/heads/feature"},
            )

    assert response.status_code == 409
    assert response.json()["detail"] == "Pipeline queue source branch must match the definition default branch."
    assert _FakePipelineClient.queue_calls == []


@pytest.mark.asyncio
async def test_retry_pipeline_run_requires_failed_completed_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePipelineClient.reset()
    _FakePipelineClient.build_payload["result"] = "succeeded"

    with patch("api.endpoints.system.azure_devops_pipeline_sync_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPipelineSyncClient",
        _FakePipelineClient,
    ):
        app = _app_with_operate_role()
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pipeline-sync/44/runs/1960/retry",
                json={"pipelineId": 44, "runId": 1960},
            )

    assert response.status_code == 409
    assert response.json()["detail"] == "Only failed or canceled completed pipeline runs can be retried."
    assert _FakePipelineClient.queue_calls == []


@pytest.mark.asyncio
async def test_retry_pipeline_stage_queues_replacement_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePipelineClient.reset()
    _FakePipelineClient.timeline_payload = {
        "records": [
            {
                "type": "Stage",
                "name": "Deploy prod",
                "state": "completed",
                "result": "failed",
            }
        ]
    }

    with patch("api.endpoints.system.azure_devops_pipeline_sync_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPipelineSyncClient",
        _FakePipelineClient,
    ):
        app = _app_with_operate_role()
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pipeline-sync/44/runs/1960/retry-stage",
                json={"pipelineId": 44, "runId": 1960, "stageName": "Deploy prod"},
            )

    assert response.status_code == 202
    assert response.json()["action"] == "retry-stage"
    assert response.json()["stageName"] == "Deploy prod"
    assert response.json()["warnings"]
    assert _FakePipelineClient.timeline_calls == [{"build_id": 1960}]
    assert _FakePipelineClient.queue_calls == [
        {
            "pipeline_id": 44,
            "source_branch": "refs/heads/main",
            "repository_id": "repo-ui",
            "repository_name": "asset-allocation-ui",
            "repository_type": "TfsGit",
        }
    ]


@pytest.mark.asyncio
async def test_approve_pipeline_check_patches_pending_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePipelineClient.reset()
    _FakePipelineClient.build_payload["status"] = "inProgress"
    _FakePipelineClient.build_payload["result"] = None
    _FakePipelineClient.timeline_payload = {
        "records": [
            {
                "type": "Checkpoint.Approval",
                "name": "Production approval",
                "state": "inProgress",
                "identifier": "approval-1",
            }
        ]
    }
    _FakePipelineClient.approvals_payload = [{"id": "approval-1", "status": "pending"}]
    _FakePipelineClient.approval_update_payload = {"value": [{"id": "approval-1", "status": "approved"}]}

    with patch("api.endpoints.system.azure_devops_pipeline_sync_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPipelineSyncClient",
        _FakePipelineClient,
    ):
        app = _app_with_operate_role()
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pipeline-sync/44/runs/1960/approve-check",
                json={
                    "pipelineId": 44,
                    "runId": 1960,
                    "approvalId": "approval-1",
                    "comment": "Approve deploy.",
                },
            )

    assert response.status_code == 200
    assert response.json()["action"] == "approve-check"
    assert response.json()["approvalStatus"] == "approved"
    assert _FakePipelineClient.approval_query_calls == [
        {"approval_ids": ["approval-1"], "state": None, "top": 1}
    ]
    assert _FakePipelineClient.approval_update_calls == [
        {"approval_id": "approval-1", "comment": "Approve deploy."}
    ]


@pytest.mark.asyncio
async def test_pipeline_actions_require_operate_role(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePipelineClient.reset()

    with patch("api.endpoints.system.azure_devops_pipeline_sync_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPipelineSyncClient",
        _FakePipelineClient,
    ):
        app = create_app()
        app.state.auth = _FakeAuthManager(roles=[], username="rdprokes@example.com")
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pipeline-sync/44/queue",
                json={"pipelineId": 44},
            )

    assert response.status_code in {401, 403}
    assert _FakePipelineClient.queue_calls == []
