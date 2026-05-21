from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from api.service.app import create_app
from api.service.auth import AuthContext
from tests.api._client import get_test_client


class _FakePullRequestClient:
    reviewers_payload: list[dict[str, Any]] = []
    build_payload: dict[str, Any] = {}
    policy_evaluations_payload: list[dict[str, Any]] = []
    requeued_policy_payload: dict[str, Any] = {
        "evaluationId": "eval-1",
        "status": "queued",
        "context": {"buildId": 1960},
    }
    vote_calls: list[dict[str, Any]] = []
    queue_calls: list[dict[str, Any]] = []
    policy_evaluation_calls: list[dict[str, Any]] = []
    requeue_policy_calls: list[dict[str, Any]] = []

    def __init__(self, _cfg: Any) -> None:
        return None

    def list_pull_request_reviewers(self, *, repository_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        return list(self.reviewers_payload)

    def set_pull_request_reviewer_vote(
        self,
        *,
        repository_id: str,
        pull_request_id: int,
        reviewer_id: str,
        vote: int,
    ) -> dict[str, Any]:
        self.vote_calls.append(
            {
                "repository_id": repository_id,
                "pull_request_id": pull_request_id,
                "reviewer_id": reviewer_id,
                "vote": vote,
            }
        )
        return {"id": reviewer_id, "vote": vote}

    def get_build(self, *, build_id: int) -> dict[str, Any]:
        return dict(self.build_payload)

    def list_policy_evaluations(self, *, project_id: str, pull_request_id: int) -> list[dict[str, Any]]:
        self.policy_evaluation_calls.append(
            {
                "project_id": project_id,
                "pull_request_id": pull_request_id,
            }
        )
        return list(self.policy_evaluations_payload)

    def requeue_policy_evaluation(self, *, evaluation_id: str) -> dict[str, Any]:
        self.requeue_policy_calls.append({"evaluation_id": evaluation_id})
        return dict(self.requeued_policy_payload)

    def queue_build(
        self,
        *,
        definition_id: int,
        source_branch: str,
        repository_id: str | None = None,
        repository_name: str | None = None,
        repository_type: str | None = None,
    ) -> dict[str, Any]:
        self.queue_calls.append(
            {
                "definition_id": definition_id,
                "source_branch": source_branch,
                "repository_id": repository_id,
                "repository_name": repository_name,
                "repository_type": repository_type,
            }
        )
        return dict(self.queued_payload)

    @classmethod
    def reset(cls) -> None:
        cls.reviewers_payload = []
        cls.build_payload = {}
        cls.policy_evaluations_payload = []
        cls.requeued_policy_payload = {
            "evaluationId": "eval-1",
            "status": "queued",
            "context": {"buildId": 1960},
        }
        cls.vote_calls.clear()
        cls.queue_calls.clear()
        cls.policy_evaluation_calls.clear()
        cls.requeue_policy_calls.clear()


class _FakeAuthManager:
    def __init__(self, *, roles: list[str], username: str, display_name: str) -> None:
        self._roles = roles
        self._username = username
        self._display_name = display_name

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
                "name": self._display_name,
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


@pytest.mark.asyncio
async def test_approve_pull_request_votes_for_current_reviewer(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePullRequestClient.reset()
    _FakePullRequestClient.reviewers_payload = [
        {
            "id": "reviewer-1",
            "displayName": "Rudy Prokes",
            "uniqueName": "rdprokes@example.com",
            "vote": 0,
            "isRequired": True,
        }
    ]

    with patch("api.endpoints.system.azure_devops_pull_request_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPullRequestClient",
        _FakePullRequestClient,
    ):
        app = create_app()
        app.state.auth = _FakeAuthManager(
            roles=["AssetAllocation.System.Operate"],
            username="rdprokes@example.com",
            display_name="Rudy Prokes",
        )
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pull-request-sync/repo-ui/280/approve",
                json={"reviewerUniqueName": "rdprokes@example.com"},
            )

    assert response.status_code == 200
    assert response.json()["action"] == "approve"
    assert _FakePullRequestClient.vote_calls == [
        {
            "repository_id": "repo-ui",
            "pull_request_id": 280,
            "reviewer_id": "reviewer-1",
            "vote": 10,
        }
    ]


@pytest.mark.asyncio
async def test_approve_pull_request_rejects_non_matching_reviewer(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePullRequestClient.reset()
    _FakePullRequestClient.reviewers_payload = [
        {
            "id": "reviewer-1",
            "displayName": "Another Reviewer",
            "uniqueName": "other@example.com",
            "vote": 0,
            "isRequired": True,
        }
    ]

    with patch("api.endpoints.system.azure_devops_pull_request_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPullRequestClient",
        _FakePullRequestClient,
    ):
        app = create_app()
        app.state.auth = _FakeAuthManager(
            roles=["AssetAllocation.System.Operate"],
            username="rdprokes@example.com",
            display_name="Rudy Prokes",
        )
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pull-request-sync/repo-ui/280/approve",
                json={"reviewerUniqueName": "other@example.com"},
            )

    assert response.status_code == 403
    assert response.json()["detail"] == "Pull request approval is only allowed for the current reviewer session."
    assert _FakePullRequestClient.vote_calls == []


@pytest.mark.asyncio
async def test_retry_pull_request_validation_queues_new_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _FakePullRequestClient.reset()
    _FakePullRequestClient.build_payload = {
        "id": 1958,
        "buildNumber": "asset-allocation-ui-ci-20260517.1",
        "status": "completed",
        "result": "failed",
        "sourceBranch": "refs/pull/280/merge",
        "definition": {
            "id": 44,
            "name": "asset-allocation-ui-ci",
            "project": {"id": "project-1"},
        },
        "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
    }
    _FakePullRequestClient.policy_evaluations_payload = [
        {
            "evaluationId": "eval-1",
            "status": "rejected",
            "context": {
                "buildDefinitionId": 44,
                "buildId": 1958,
            },
            "configuration": {
                "settings": {
                    "buildDefinitionId": 44,
                }
            },
        }
    ]

    with patch("api.endpoints.system.azure_devops_pull_request_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPullRequestClient",
        _FakePullRequestClient,
    ):
        app = create_app()
        app.state.auth = _FakeAuthManager(
            roles=["AssetAllocation.System.Operate"],
            username="rdprokes@example.com",
            display_name="Rudy Prokes",
        )
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pull-request-sync/repo-ui/280/retry",
                json={"runId": 1958},
            )

    assert response.status_code == 202
    assert response.json()["action"] == "retry-stage"
    assert response.json()["runId"] == 1960
    assert response.json()["message"] == "Queued the pull request build policy evaluation."
    assert _FakePullRequestClient.policy_evaluation_calls == [
        {
            "project_id": "project-1",
            "pull_request_id": 280,
        }
    ]
    assert _FakePullRequestClient.requeue_policy_calls == [{"evaluation_id": "eval-1"}]
    assert _FakePullRequestClient.queue_calls == []


@pytest.mark.asyncio
async def test_retry_pull_request_validation_rejects_stale_policy_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_oidc(monkeypatch)
    _FakePullRequestClient.reset()
    _FakePullRequestClient.build_payload = {
        "id": 1958,
        "buildNumber": "asset-allocation-ui-ci-20260517.1",
        "status": "completed",
        "result": "failed",
        "sourceBranch": "refs/pull/280/merge",
        "definition": {
            "id": 44,
            "name": "asset-allocation-ui-ci",
            "project": {"id": "project-1"},
        },
        "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
    }
    _FakePullRequestClient.policy_evaluations_payload = [
        {
            "evaluationId": "eval-1",
            "status": "approved",
            "context": {
                "buildDefinitionId": 44,
                "buildId": 1960,
            },
            "configuration": {
                "settings": {
                    "buildDefinitionId": 44,
                }
            },
        }
    ]

    with patch("api.endpoints.system.azure_devops_pull_request_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPullRequestClient",
        _FakePullRequestClient,
    ):
        app = create_app()
        app.state.auth = _FakeAuthManager(
            roles=["AssetAllocation.System.Operate"],
            username="rdprokes@example.com",
            display_name="Rudy Prokes",
        )
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pull-request-sync/repo-ui/280/retry",
                json={"runId": 1958},
            )

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Validation run is no longer the current policy evaluation. "
        "Refresh pull request sync before retrying."
    )
    assert _FakePullRequestClient.requeue_policy_calls == []
    assert _FakePullRequestClient.queue_calls == []


@pytest.mark.asyncio
async def test_retry_pull_request_validation_requires_failed_or_canceled_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_oidc(monkeypatch)
    _FakePullRequestClient.reset()
    _FakePullRequestClient.build_payload = {
        "id": 1958,
        "buildNumber": "asset-allocation-ui-ci-20260517.1",
        "status": "completed",
        "result": "succeeded",
        "sourceBranch": "refs/pull/280/merge",
        "definition": {
            "id": 44,
            "name": "asset-allocation-ui-ci",
            "project": {"id": "project-1"},
        },
        "repository": {"id": "repo-ui", "name": "asset-allocation-ui", "type": "TfsGit"},
    }

    with patch("api.endpoints.system.azure_devops_pull_request_config_from_env", return_value=object()), patch(
        "api.endpoints.system.AzureDevOpsPullRequestClient",
        _FakePullRequestClient,
    ):
        app = create_app()
        app.state.auth = _FakeAuthManager(
            roles=["AssetAllocation.System.Operate"],
            username="rdprokes@example.com",
            display_name="Rudy Prokes",
        )
        async with get_test_client(app) as client:
            response = await client.post(
                "/api/system/pull-request-sync/repo-ui/280/retry",
                json={"runId": 1958},
            )

    assert response.status_code == 409
    assert response.json()["detail"] == "Only failed or canceled validation runs can be retried."
    assert _FakePullRequestClient.queue_calls == []
