from __future__ import annotations

from typing import Any

import pytest

from api.endpoints import system
from api.service.app import create_app
from api.service.auth import AuthContext
from tests.api._client import get_test_client


class _FakeAuthManager:
    def __init__(self, *, username: str, display_name: str) -> None:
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
                "roles": ["AssetAllocation.Access"],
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
async def test_status_view_projects_pull_request_approval_for_current_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setattr(system, "_utc_timestamp", lambda: "2026-05-17T12:00:00+00:00")
    monkeypatch.setattr(
        system,
        "_resolve_system_health_payload",
        lambda request, refresh=False: (
            {
                "overall": "healthy",
                "dataLayers": [],
                "recentJobs": [],
                "alerts": [],
                "resources": [],
            },
            False,
            False,
        ),
    )
    monkeypatch.setattr(
        system,
        "_resolve_deployment_provenance_payload",
        lambda system_health_payload, refresh=False: (
            {
                "checkedAt": "2026-05-17T12:00:00+00:00",
                "status": "available",
                "result": "consistent",
                "summary": {"totalResources": 0},
                "resources": [],
                "links": [],
                "warnings": [],
                "errors": [],
            },
            False,
            False,
        ),
    )
    monkeypatch.setattr(
        system,
        "_resolve_pull_request_sync_payload",
        lambda refresh=False: (
            {
                "checkedAt": "2026-05-17T12:00:00+00:00",
                "status": "available",
                "result": "synced",
                "summary": {"totalPullRequests": 1},
                "pullRequests": [
                    {
                        "repo": "asset-allocation-ui",
                        "repositoryId": "repo-ui",
                        "pullRequestId": 280,
                        "title": "AB#996 Add inline PR actions",
                        "status": "active",
                        "isDraft": False,
                        "sourceRefName": "refs/heads/feature",
                        "targetRefName": "refs/heads/main",
                        "mergeStatus": "succeeded",
                        "result": "synced",
                        "workItems": [],
                        "commits": [],
                        "stages": [
                            {
                                "name": "asset-allocation-ui-ci",
                                "status": "failed",
                                "result": "failed",
                                "runId": 1958,
                                "runName": "asset-allocation-ui-ci-20260517.1",
                                "pipelineName": "asset-allocation-ui-ci",
                                "action": {
                                    "kind": "retry-stage",
                                    "label": "Retry validation run",
                                    "links": [],
                                },
                                "links": [],
                                "warnings": [],
                            }
                        ],
                        "_reviewers": [
                            {
                                "id": "reviewer-1",
                                "displayName": "Rudy Prokes",
                                "uniqueName": "rdprokes@example.com",
                                "vote": 0,
                                "isRequired": True,
                                "hasDeclined": False,
                                "links": [],
                            }
                        ],
                        "links": [{"label": "Pull request", "href": "https://dev.azure.com/example/pr/280"}],
                        "warnings": [],
                        "errors": [],
                    }
                ],
                "links": [],
                "warnings": [],
                "errors": [],
            },
            False,
            False,
        ),
    )
    monkeypatch.setattr(
        system,
        "_build_domain_metadata_snapshot_payload",
        lambda **kwargs: {"version": 1, "updatedAt": None, "entries": {}, "warnings": []},
    )

    app = create_app()
    app.state.auth = _FakeAuthManager(
        username="rdprokes@example.com",
        display_name="Rudy Prokes",
    )
    async with get_test_client(app) as client:
        response = await client.get("/api/system/status-view")

    assert response.status_code == 200
    payload = response.json()
    assert payload["pullRequestSync"]["summary"]["approvalRequired"] == 1
    assert payload["pullRequestSync"]["summary"]["failedStages"] == 1
    approval = payload["pullRequestSync"]["pullRequests"][0]["approval"]
    assert approval["requiresUserApproval"] is True
    assert approval["reviewerUniqueName"] == "rdprokes@example.com"
    assert approval["action"]["disabledReason"] is None
