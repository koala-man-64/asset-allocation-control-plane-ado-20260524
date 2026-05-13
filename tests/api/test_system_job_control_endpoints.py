from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest

from api.service.app import create_app
from api.service.auth import AuthContext
from tests.api._client import get_test_client


class _FakeRunArmClient:
    execution_payload: dict[str, Any] = {"value": []}
    list_error: Exception | None = None
    start_error: Exception | None = None
    listed_urls: list[str] = []
    started_urls: list[str] = []

    def __init__(self, _cfg: Any) -> None:
        return None

    def __enter__(self) -> "_FakeRunArmClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def resource_url(self, *, provider: str, resource_type: str, name: str) -> str:
        return f"/subscriptions/sub/resourceGroups/rg/providers/{provider}/{resource_type}/{name}"

    def get_json(self, url: str):
        self.listed_urls.append(url)
        if self.list_error is not None:
            raise self.list_error
        return self.execution_payload

    def post_json(self, url: str):
        self.started_urls.append(url)
        if self.start_error is not None:
            raise self.start_error
        return {"id": f"{url}/executions/run-001", "name": "run-001"}

    @classmethod
    def reset(cls) -> None:
        cls.execution_payload = {"value": []}
        cls.list_error = None
        cls.start_error = None
        cls.listed_urls.clear()
        cls.started_urls.clear()


class _FakeAuthManager:
    def __init__(self, roles: list[str]) -> None:
        self._roles = roles

    def authenticate_request(
        self,
        headers: dict[str, str],
        cookies: dict[str, str],
        *,
        request_context: dict[str, Any] | None = None,
    ) -> AuthContext:
        return AuthContext(mode="oidc", subject="user-1", claims={"roles": self._roles})

    def authenticate_headers(
        self,
        headers: dict[str, str],
        *,
        request_context: dict[str, Any] | None = None,
    ) -> AuthContext:
        return self.authenticate_request(headers, {}, request_context=request_context)


def _set_arm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("SYSTEM_HEALTH_ARM_RESOURCE_GROUP", "rg")


def _configure_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://app:password@db.example.com:5432/app")


@pytest.mark.asyncio
async def test_trigger_job_allows_any_valid_job_when_allowlist_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/new-container-job/run")

    assert response.status_code == 202
    assert response.json()["jobName"] == "new-container-job"
    assert _FakeRunArmClient.listed_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/new-container-job/executions"
    ]
    assert _FakeRunArmClient.started_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/new-container-job/start"
    ]


@pytest.mark.asyncio
async def test_trigger_job_allows_authenticated_user_without_job_operate_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_oidc(monkeypatch)
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        app.state.auth = _FakeAuthManager(["AssetAllocation.Access"])
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/new-container-job/run")

    assert response.status_code == 202
    assert response.json()["jobName"] == "new-container-job"
    assert _FakeRunArmClient.listed_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/new-container-job/executions"
    ]
    assert _FakeRunArmClient.started_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/new-container-job/start"
    ]


@pytest.mark.asyncio
async def test_job_state_controls_still_require_job_operate_role(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    _set_arm_env(monkeypatch)
    _FakeRunArmClient.reset()

    app = create_app()
    app.state.auth = _FakeAuthManager(["AssetAllocation.Access"])
    async with get_test_client(app) as client:
        response = await client.post("/api/system/jobs/new-container-job/suspend")

    assert response.status_code == 403
    assert response.json() == {"detail": "Missing required roles: AssetAllocation.Jobs.Operate."}
    assert _FakeRunArmClient.listed_urls == []
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
async def test_trigger_job_still_honors_explicit_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.setenv("SYSTEM_HEALTH_ARM_JOBS", "known-job")
    _FakeRunArmClient.reset()

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/new-container-job/run")

    assert response.status_code == 404
    assert _FakeRunArmClient.listed_urls == []
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["Running", "Queued"])
async def test_trigger_job_blocks_active_execution_before_start(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()
    _FakeRunArmClient.execution_payload = {
        "value": [
            {
                "id": "/executions/bronze-market-job-exec-001",
                "name": "bronze-market-job-exec-001",
                "properties": {
                    "status": status,
                    "startTime": "2026-05-13T12:00:00Z",
                    "endTime": "",
                },
            }
        ]
    }

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/bronze-market-job/run")

    assert response.status_code == 409
    assert response.json() == {
        "detail": (
            "Job bronze-market-job already has an active execution bronze-market-job-exec-001 "
            f"with status {status}. Wait for it to finish or stop it before starting another run."
        )
    }
    assert _FakeRunArmClient.listed_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/bronze-market-job/executions"
    ]
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
async def test_trigger_job_allows_completed_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()
    _FakeRunArmClient.execution_payload = {
        "value": [
            {
                "id": "/executions/bronze-market-job-exec-001",
                "name": "bronze-market-job-exec-001",
                "properties": {
                    "status": "Succeeded",
                    "startTime": "2026-05-13T12:00:00Z",
                    "endTime": "2026-05-13T12:15:00Z",
                },
            }
        ]
    }

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/bronze-market-job/run")

    assert response.status_code == 202
    assert response.json()["jobName"] == "bronze-market-job"
    assert _FakeRunArmClient.started_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/bronze-market-job/start"
    ]


@pytest.mark.asyncio
async def test_trigger_job_blocks_older_active_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()
    _FakeRunArmClient.execution_payload = {
        "value": [
            {
                "id": "/executions/bronze-market-job-exec-002",
                "name": "bronze-market-job-exec-002",
                "properties": {
                    "status": "Succeeded",
                    "startTime": "2026-05-13T12:00:00Z",
                    "endTime": "2026-05-13T12:15:00Z",
                },
            },
            {
                "id": "/executions/bronze-market-job-exec-001",
                "name": "bronze-market-job-exec-001",
                "properties": {
                    "status": "Running",
                    "startTime": "2026-05-13T11:00:00Z",
                    "endTime": "",
                },
            },
        ]
    }

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/bronze-market-job/run")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Job bronze-market-job already has an active execution bronze-market-job-exec-001 "
        "with status Running. Wait for it to finish or stop it before starting another run."
    )
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
async def test_trigger_job_execution_list_failure_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()
    _FakeRunArmClient.list_error = RuntimeError("execution list failed")

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/bronze-market-job/run")

    assert response.status_code == 502
    assert response.json() == {"detail": "Failed to list job executions: execution list failed"}
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
async def test_trigger_job_invalid_name_short_circuits_before_arm(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/-/run")

    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid job name."}
    assert _FakeRunArmClient.listed_urls == []
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
async def test_trigger_job_missing_arm_config_short_circuits_before_arm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_SUBSCRIPTION_ID", raising=False)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_RESOURCE_GROUP", raising=False)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/bronze-market-job/run")

    assert response.status_code == 503
    assert response.json() == {"detail": "Azure job triggering is not configured."}
    assert _FakeRunArmClient.listed_urls == []
    assert _FakeRunArmClient.started_urls == []


@pytest.mark.asyncio
async def test_trigger_job_preserves_suspended_start_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_arm_env(monkeypatch)
    monkeypatch.delenv("SYSTEM_HEALTH_ARM_JOBS", raising=False)
    _FakeRunArmClient.reset()
    request = httpx.Request("POST", "https://management.azure.com/jobs/bronze-market-job/start")
    response = httpx.Response(
        400,
        json={"error": {"message": "Job is suspended by operator policy."}},
        request=request,
    )
    _FakeRunArmClient.start_error = httpx.HTTPStatusError(
        "suspended",
        request=request,
        response=response,
    )

    with patch("api.endpoints.system.AzureArmClient", _FakeRunArmClient):
        app = create_app()
        async with get_test_client(app) as client:
            response = await client.post("/api/system/jobs/bronze-market-job/run")

    assert response.status_code == 409
    assert response.json() == {
        "detail": (
            "Job is suspended. Resume it, then trigger again. "
            "(Job is suspended by operator policy.)"
        )
    }
    assert _FakeRunArmClient.listed_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/bronze-market-job/executions"
    ]
    assert _FakeRunArmClient.started_urls == [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/bronze-market-job/start"
    ]
