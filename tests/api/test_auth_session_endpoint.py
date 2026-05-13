from __future__ import annotations

import pytest

from api.service.app import create_app
from api.service.auth import AuthContext, AuthError
from tests.api._client import get_test_client


@pytest.mark.asyncio
async def test_auth_session_endpoint_returns_anonymous_local_session() -> None:
    app = create_app()

    async with get_test_client(app) as client:
        resp = await client.get("/api/auth/session")

    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get_list("set-cookie") == []
    assert resp.json() == {
        "authMode": "anonymous",
        "subject": "anonymous",
        "displayName": None,
        "username": None,
        "requiredRoles": [],
        "grantedRoles": [],
    }


@pytest.mark.asyncio
async def test_auth_session_endpoint_returns_bearer_oidc_claim_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")
    monkeypatch.setenv("API_OIDC_REQUIRED_ROLES", "AssetAllocation.Access,Another.Role")

    app = create_app()

    async with get_test_client(app) as client:
        monkeypatch.setattr(
            app.state.auth,
            "authenticate_request",
            lambda _headers, _cookies, **_kwargs: AuthContext(
                mode="oidc",
                subject="user-123",
                claims={
                    "name": "Ada Lovelace",
                    "preferred_username": "ada@example.com",
                    "roles": ["Another.Role", "AssetAllocation.Access", "Another.Role"],
                },
            ),
        )
        resp = await client.get("/api/auth/session", headers={"Authorization": "Bearer token"})

    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get_list("set-cookie") == []
    assert resp.json() == {
        "authMode": "oidc",
        "subject": "user-123",
        "displayName": "Ada Lovelace",
        "username": "ada@example.com",
        "requiredRoles": ["AssetAllocation.Access", "Another.Role"],
        "grantedRoles": ["Another.Role", "AssetAllocation.Access"],
    }


@pytest.mark.asyncio
async def test_auth_session_endpoint_rejects_cookie_without_bearer_in_deployed_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")

    app = create_app()

    async with get_test_client(app) as client:
        resp = await client.get(
            "/api/auth/session",
            headers={"Cookie": "_oauth2_proxy=edge-session; asset_allocation_session=legacy"},
        )

    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"
    assert resp.headers.get_list("set-cookie") == []
    assert resp.json() == {"detail": "Unauthorized."}


@pytest.mark.asyncio
async def test_auth_session_endpoint_propagates_forbidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")

    app = create_app()

    async with get_test_client(app) as client:
        monkeypatch.setattr(
            app.state.auth,
            "authenticate_request",
            lambda _headers, _cookies, **_kwargs: (_ for _ in ()).throw(
                AuthError(status_code=403, detail="Missing required roles: AssetAllocation.Access.")
            ),
        )
        resp = await client.get("/api/auth/session", headers={"Authorization": "Bearer token"})

    assert resp.status_code == 403
    assert resp.json() == {"detail": "Missing required roles: AssetAllocation.Access."}


@pytest.mark.asyncio
async def test_auth_session_no_longer_creates_or_deletes_backend_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")

    app = create_app()

    async with get_test_client(app) as client:
        post_resp = await client.post("/api/auth/session", headers={"Authorization": "Bearer token"})
        delete_resp = await client.delete("/api/auth/session", headers={"Authorization": "Bearer token"})

    assert post_resp.status_code == 405
    assert delete_resp.status_code == 405
    assert post_resp.headers.get_list("set-cookie") == []
    assert delete_resp.headers.get_list("set-cookie") == []


@pytest.mark.asyncio
async def test_control_plane_auth_route_methods_do_not_emit_set_cookie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")

    app = create_app()

    async with get_test_client(app) as client:
        responses = [
            await client.get("/api/auth/session"),
            await client.post("/api/auth/session", headers={"Authorization": "Bearer token"}),
            await client.delete("/api/auth/session", headers={"Authorization": "Bearer token"}),
        ]

    assert [response.status_code for response in responses] == [401, 405, 405]
    assert all(response.headers.get_list("set-cookie") == [] for response in responses)


@pytest.mark.asyncio
async def test_realtime_ticket_accepts_bearer_without_csrf(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")

    app = create_app()

    async with get_test_client(app) as client:
        monkeypatch.setattr(
            app.state.auth,
            "authenticate_request",
            lambda _headers, _cookies, **_kwargs: AuthContext(
                mode="oidc",
                subject="user-123",
                claims={"sub": "user-123", "roles": ["AssetAllocation.Access"]},
            ),
        )
        resp = await client.post("/api/realtime/ticket", headers={"Authorization": "Bearer token"})

    assert resp.status_code == 200
    assert isinstance(resp.json().get("ticket"), str)
