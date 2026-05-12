from __future__ import annotations

import pytest
from datetime import UTC, datetime

from api.endpoints import broker_auth_landing, etrade_callback, schwab_callback
from api.service import oauth_callback_app
from api.service.broker_connection_maintainer import ConnectionScope, LandingResolution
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
            params={"state": "missing"},
        )

    assert response.status_code == 400
    assert "Schwab Connection Failed" in response.text
    assert "missing" not in response.text


@pytest.mark.asyncio
async def test_oauth_callback_app_completes_etrade_browser_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ETRADE_SANDBOX_CONSUMER_KEY", "sandbox-key")
    monkeypatch.setenv("ETRADE_SANDBOX_CONSUMER_SECRET", "sandbox-secret")
    monkeypatch.setenv("ETRADE_CALLBACK_URL", "https://callback.example/api/providers/etrade/connect/callback")
    monkeypatch.setattr(etrade_callback, "_get_gateway", lambda request: _Gateway({"connected": True}))

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/callback",
            params={"oauth_token": "request-token", "oauth_verifier": "verifier-123"},
        )

    assert response.status_code == 200
    assert "E*TRADE Connected" in response.text
    assert "request-token" not in response.text
    assert "verifier-123" not in response.text


@pytest.mark.asyncio
async def test_oauth_callback_app_returns_etrade_browser_failure_without_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ETRADE_SANDBOX_CONSUMER_KEY", "sandbox-key")
    monkeypatch.setenv("ETRADE_SANDBOX_CONSUMER_SECRET", "sandbox-secret")
    monkeypatch.setenv("ETRADE_CALLBACK_URL", "https://callback.example/api/providers/etrade/connect/callback")

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/callback",
            params={"oauth_token": "request-token"},
        )

    assert response.status_code == 400
    assert "E*TRADE Connection Failed" in response.text
    assert "request-token" not in response.text
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.asyncio
async def test_broker_auth_landing_does_not_render_provider_authorize_url(monkeypatch: pytest.MonkeyPatch) -> None:
    class _LandingService:
        def resolve(self, *, provider: str, auth_request_id: str) -> LandingResolution:
            assert provider == "etrade"
            assert auth_request_id == "opaque-id"
            return LandingResolution(
                scope=ConnectionScope(provider="etrade", environment="sandbox"),
                provider_display_name="E*TRADE",
                callback_url="https://callback.example/api/providers/etrade/connect/callback",
                expires_at=datetime(2026, 5, 12, 14, 5, tzinfo=UTC),
            )

        def continue_to_provider(self, *, provider: str, auth_request_id: str) -> str:
            assert provider == "etrade"
            assert auth_request_id == "opaque-id"
            return "https://broker.example/authorize?token=request-token"

    monkeypatch.setattr(broker_auth_landing, "_get_landing_service", lambda request: _LandingService())
    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        landing = await client.get("/api/providers/etrade/connect/authorize/opaque-id")
        redirect = await client.post(
            "/api/providers/etrade/connect/authorize/opaque-id/continue",
            follow_redirects=False,
        )

    assert landing.status_code == 200
    assert "E*TRADE Authorization" in landing.text
    assert "https://broker.example/authorize" not in landing.text
    assert "request-token" not in landing.text
    assert "no-store" in landing.headers["cache-control"]
    assert redirect.status_code == 303
    assert redirect.headers["location"] == "https://broker.example/authorize?token=request-token"
    assert "no-store" in redirect.headers["cache-control"]
