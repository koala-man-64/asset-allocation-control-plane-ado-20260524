from __future__ import annotations

import pytest

from api.endpoints import etrade_callback, schwab_callback
from api.service import oauth_callback_app
from tests.api._client import get_test_client


class _Gateway:
    def __init__(self, response: object) -> None:
        self.response = response

    def complete_connect_from_callback(self, **kwargs: object) -> object:
        return self.response

    def close(self) -> None:
        return None


class _FailingGateway:
    def complete_connect_from_callback(self, **kwargs: object) -> object:
        raise RuntimeError("callback failed")


@pytest.mark.asyncio
async def test_oauth_callback_app_exposes_only_provider_callbacks_and_health(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHWAB_CLIENT_ID", "client-id")
    monkeypatch.setenv("SCHWAB_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("SCHWAB_APP_CALLBACK_URL", "https://callback.example/api/providers/schwab/connect/callback")
    monkeypatch.setattr(schwab_callback, "_get_gateway", lambda request: _Gateway({"connected": True}))
    monkeypatch.setattr(
        etrade_callback,
        "_get_gateway",
        lambda request: _Gateway({"environment": "sandbox", "connected": True}),
    )

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        schwab_callback_response = await client.get(
            "/api/providers/schwab/connect/callback",
            params={"code": "auth-code-123"},
        )
        etrade_callback_response = await client.get(
            "/api/providers/etrade/connect/callback",
            params={"oauth_token": "request-token-123", "oauth_verifier": "verifier-123"},
        )
        docs_response = await client.get("/docs")
        accounts_response = await client.get("/api/providers/schwab/account-numbers")
        etrade_session_response = await client.get("/api/providers/etrade/session")
        broker_response = await client.get("/api/broker-accounts")

    assert schwab_callback_response.status_code == 200
    assert "Schwab Connected" in schwab_callback_response.text
    assert "auth-code-123" not in schwab_callback_response.text
    assert etrade_callback_response.status_code == 200
    assert "E*TRADE Connected" in etrade_callback_response.text
    assert "request-token-123" not in etrade_callback_response.text
    assert "verifier-123" not in etrade_callback_response.text
    assert docs_response.status_code == 404
    assert accounts_response.status_code == 404
    assert etrade_session_response.status_code == 404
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


@pytest.mark.asyncio
async def test_oauth_callback_app_returns_browser_failure_for_etrade_callback_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(etrade_callback, "_get_gateway", lambda request: _FailingGateway())

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/callback",
            params={"oauth_token": "request-token-123", "oauth_verifier": "verifier-123"},
        )

    assert response.status_code == 400
    assert "E*TRADE Connection Failed" in response.text
    assert "request-token-123" not in response.text
    assert "verifier-123" not in response.text


@pytest.mark.asyncio
async def test_oauth_callback_app_honors_root_prefix_for_etrade_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_ROOT_PREFIX", "asset-allocation")
    monkeypatch.setattr(
        etrade_callback,
        "_get_gateway",
        lambda request: _Gateway({"environment": "sandbox", "connected": True}),
    )

    app = oauth_callback_app.create_app()

    async with get_test_client(app) as client:
        prefixed_response = await client.get(
            "/asset-allocation/api/providers/etrade/connect/callback",
            params={"oauth_token": "request-token-123", "oauth_verifier": "verifier-123"},
        )
        unprefixed_response = await client.get(
            "/api/providers/etrade/connect/callback",
            params={"oauth_token": "request-token-123", "oauth_verifier": "verifier-123"},
        )

    assert prefixed_response.status_code == 200
    assert "E*TRADE Connected" in prefixed_response.text
    assert unprefixed_response.status_code == 404
