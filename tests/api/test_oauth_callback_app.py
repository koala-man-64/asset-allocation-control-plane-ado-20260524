from __future__ import annotations

import pytest

from api.endpoints import schwab_callback
from api.service import oauth_callback_app
from tests.api._client import get_test_client


class _Gateway:
    def __init__(self, response: object) -> None:
        self.response = response

    def complete_connect_from_callback(self, **kwargs: object) -> object:
        return self.response

    def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_oauth_callback_app_exposes_only_callback_and_health(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHWAB_CLIENT_ID", "client-id")
    monkeypatch.setenv("SCHWAB_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("SCHWAB_APP_CALLBACK_URL", "https://callback.example/api/providers/schwab/connect/callback")
    monkeypatch.setattr(schwab_callback, "_get_gateway", lambda request: _Gateway({"connected": True}))

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        callback_response = await client.get(
            "/api/providers/schwab/connect/callback",
            params={"code": "auth-code-123"},
        )
        docs_response = await client.get("/docs")
        accounts_response = await client.get("/api/providers/schwab/account-numbers")
        broker_response = await client.get("/api/broker-accounts")

    assert callback_response.status_code == 200
    assert "Schwab Connected" in callback_response.text
    assert "auth-code-123" not in callback_response.text
    assert docs_response.status_code == 404
    assert accounts_response.status_code == 404
    assert broker_response.status_code == 404


@pytest.mark.asyncio
async def test_oauth_callback_app_returns_browser_failure_without_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHWAB_CLIENT_ID", "client-id")
    monkeypatch.setenv("SCHWAB_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("SCHWAB_APP_CALLBACK_URL", "https://callback.example/api/providers/schwab/connect/callback")

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/schwab/connect/callback",
            params={"code": "auth-code-123", "state": "missing"},
        )

    assert response.status_code == 400
    assert "Schwab Connection Failed" in response.text
    assert "auth-code-123" not in response.text
