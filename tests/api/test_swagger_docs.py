from __future__ import annotations

import pytest

from api.service.app import create_app
from api.service.auth import AuthContext
from tests.api._auth import install_auth_stub
from tests.api._client import get_test_client


@pytest.mark.asyncio
async def test_swagger_routes_available_under_api_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("API_ROOT_PREFIX", raising=False)

    app = create_app()
    async with get_test_client(app) as client:
        docs = await client.get("/api/docs")
        openapi = await client.get("/api/openapi.json")
        docs_redirect = await client.get("/docs", follow_redirects=False)
        openapi_redirect = await client.get("/openapi.json", follow_redirects=False)

    assert docs.status_code == 200
    assert "text/html" in docs.headers.get("content-type", "")
    assert "Swagger UI" in docs.text

    assert openapi.status_code == 200
    body = openapi.json()
    assert body["info"]["title"] == "Asset Allocation API"
    assert "/api/ai/chat/stream" in body["paths"]
    assert "/api/intraday/watchlists" in body["paths"]
    assert "/api/system/symbol-enrichment/summary" in body["paths"]
    assert "/api/system/discovery/catalog" in body["paths"]
    assert "/api/system/discovery/datasets/{schema_name}/{table_name}" in body["paths"]
    assert "/api/system/discovery/datasets/{schema_name}/{table_name}/sample" in body["paths"]
    assert "/api/backtests/results/lookup" in body["paths"]
    assert "/api/backtests/runs" in body["paths"]
    assert "/api/backtests/{run_id}/events" in body["paths"]
    assert "/api/rankings/generate-draft" in body["paths"]
    assert "/api/strategy-risk-profiles/" in body["paths"]
    assert "/api/strategy-risk-profiles/{name}/detail" in body["paths"]
    assert "/api/internal/strategy-risk-profiles/{name}/revision" in body["paths"]
    assert "/api/providers/etrade/connect/callback-url" in body["paths"]
    assert "/api/providers/kalshi/markets" in body["paths"]
    assert "/api/providers/kalshi/markets/{ticker}" in body["paths"]
    assert "/api/providers/kalshi/markets/{ticker}/orderbook" in body["paths"]
    assert "/api/providers/kalshi/balance" in body["paths"]
    assert "/api/providers/kalshi/positions" in body["paths"]
    assert "/api/providers/kalshi/orders" in body["paths"]
    assert "/api/providers/kalshi/orders/{order_id}" in body["paths"]
    assert "/api/providers/kalshi/orders/{order_id}/amend" in body["paths"]
    assert "/api/providers/kalshi/orders/{order_id}/queue-position" in body["paths"]
    assert "/api/providers/kalshi/orders/queue-positions" in body["paths"]
    assert "/api/providers/kalshi/account/limits" in body["paths"]
    assert "/api/providers/schwab/connect/start" in body["paths"]
    assert "/api/providers/schwab/connect/callback" in body["paths"]
    assert "/api/providers/schwab/connect/callback-url" in body["paths"]
    assert "/api/providers/schwab/account-numbers" in body["paths"]
    assert "/api/providers/schwab/accounts/{account_number}/positions" in body["paths"]
    assert "/api/providers/schwab/accounts/{account_number}/orders/preview" in body["paths"]
    assert "/api/providers/kalshi/balance" in body["paths"]
    assert "/api/providers/kalshi/orders" in body["paths"]
    assert "/api/providers/kalshi/orders/queue-positions" in body["paths"]
    assert "/api/providers/kalshi/markets/{ticker}/orderbook" in body["paths"]
    assert (
        body["paths"]["/api/providers/etrade/connect/callback-url"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/ProviderCallbackUrlResponse"
    )
    assert (
        body["paths"]["/api/providers/schwab/connect/callback-url"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/ProviderCallbackUrlResponse"
    )
    ai_operation = body["paths"]["/api/ai/chat/stream"]["post"]
    assert set(ai_operation["requestBody"]["content"]) == {"application/json", "multipart/form-data"}
    assert "text/event-stream" in ai_operation["responses"]["200"]["content"]
    assert "text/event-stream" in body["paths"]["/api/backtests/{run_id}/events"]["get"]["responses"]["200"]["content"]
    assert (
        body["paths"]["/api/universes/catalog"]["get"]["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/api__endpoints__universes__UniverseCatalogResponse"
    )
    assert (
        body["paths"]["/api/strategies/universe/catalog"]["get"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ]["$ref"]
        == "#/components/schemas/api__endpoints__strategies__UniverseCatalogResponse"
    )
    assert (
        body["paths"]["/api/universes/preview"]["post"]["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/UniversePreviewResponse"
    )
    assert (
        body["paths"]["/api/strategies/universe/preview"]["post"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ]["$ref"]
        == "#/components/schemas/UniversePreviewResponse"
    )
    assert (
        body["paths"]["/api/strategies/{name}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
        == "#/components/schemas/StrategyConfig-Output"
    )
    assert body["components"]["schemas"]["StrategyDetailResponse"]["properties"]["config"]["$ref"] == (
        "#/components/schemas/StrategyConfig-Output"
    )
    assert (
        body["paths"]["/api/strategy-risk-profiles/{name}/detail"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/StrategyRiskProfileDetail"
    )
    assert body["components"]["schemas"]["UniverseConfigDetailResponse"]["properties"]["config"]["$ref"] == (
        "#/components/schemas/UniverseDefinition-Output"
    )
    assert "RankingRefreshClaimRequest" in body["components"]["schemas"]
    assert "ResultsReconcileRequest" not in body["components"]["schemas"]
    assert "DataDiscoveryCatalogResponse" in body["components"]["schemas"]
    assert "DataDiscoveryDatasetDetailResponse" in body["components"]["schemas"]
    assert "DataDiscoverySampleResponse" in body["components"]["schemas"]
    assert "requestBody" not in body["paths"]["/api/internal/results/reconcile"]["post"]

    assert docs_redirect.status_code == 307
    assert docs_redirect.headers.get("location") == "/api/docs"

    assert openapi_redirect.status_code == 307
    assert openapi_redirect.headers.get("location") == "/api/openapi.json"


@pytest.mark.asyncio
async def test_swagger_routes_available_with_root_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_ROOT_PREFIX", "asset-allocation")

    app = create_app()
    async with get_test_client(app) as client:
        docs_default = await client.get("/api/docs")
        docs_prefixed = await client.get("/asset-allocation/api/docs")
        openapi_prefixed = await client.get("/asset-allocation/api/openapi.json")
        docs_redirect = await client.get("/docs", follow_redirects=False)

    assert docs_default.status_code == 200
    assert docs_prefixed.status_code == 200
    assert openapi_prefixed.status_code == 200
    assert docs_redirect.status_code == 307
    assert docs_redirect.headers.get("location") == "/asset-allocation/api/docs"


def _configure_deployed_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")


@pytest.mark.asyncio
async def test_swagger_routes_require_auth_when_deployed(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_deployed_auth(monkeypatch)

    app = create_app()
    async with get_test_client(app) as client:
        docs = await client.get("/api/docs")
        openapi = await client.get("/api/openapi.json")
        docs_redirect = await client.get("/docs", follow_redirects=False)
        openapi_redirect = await client.get("/openapi.json", follow_redirects=False)

    assert docs.status_code == 401
    assert docs.headers.get("www-authenticate") == "Bearer"
    assert openapi.status_code == 401
    assert openapi.headers.get("www-authenticate") == "Bearer"
    assert docs_redirect.status_code == 401
    assert docs_redirect.headers.get("www-authenticate") == "Bearer"
    assert openapi_redirect.status_code == 401
    assert openapi_redirect.headers.get("www-authenticate") == "Bearer"


@pytest.mark.asyncio
async def test_swagger_routes_allow_bearer_auth_when_deployed(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_deployed_auth(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(mode="oidc", subject="user-1", claims={"roles": ["AssetAllocation.Access"]}),
    )

    async with get_test_client(app) as client:
        docs = await client.get("/api/docs", headers={"Authorization": "Bearer token"})
        openapi = await client.get("/api/openapi.json", headers={"Authorization": "Bearer token"})
        docs_redirect = await client.get("/docs", headers={"Authorization": "Bearer token"}, follow_redirects=False)
        openapi_redirect = await client.get(
            "/openapi.json",
            headers={"Authorization": "Bearer token"},
            follow_redirects=False,
        )

    assert docs.status_code == 200
    assert "Swagger UI" in docs.text
    assert openapi.status_code == 200
    assert openapi.json()["info"]["title"] == "Asset Allocation API"
    assert docs_redirect.status_code == 307
    assert docs_redirect.headers.get("location") == "/api/docs"
    assert openapi_redirect.status_code == 307
    assert openapi_redirect.headers.get("location") == "/api/openapi.json"


@pytest.mark.asyncio
async def test_swagger_routes_allow_session_cookie_when_deployed(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_deployed_auth(monkeypatch)
    monkeypatch.setenv("API_AUTH_SESSION_MODE", "cookie")
    monkeypatch.setenv("API_AUTH_SESSION_SECRET_KEYS", "test-session-secret-key-value-at-least-32-chars")

    app = create_app()

    monkeypatch.setattr(
        app.state.auth,
        "authenticate_bearer_headers",
        lambda _headers, **_kwargs: AuthContext(
            mode="oidc",
            subject="user-1",
            claims={"sub": "user-1", "roles": ["AssetAllocation.Access"]},
        ),
    )

    async with get_test_client(app) as client:
        session = await client.post("/api/auth/session", headers={"Authorization": "Bearer token"})
        docs = await client.get("/api/docs")
        openapi = await client.get("/api/openapi.json")
        docs_redirect = await client.get("/docs", follow_redirects=False)
        openapi_redirect = await client.get("/openapi.json", follow_redirects=False)

    assert session.status_code == 200
    assert session.cookies.get("aa_session_dev")
    assert docs.status_code == 200
    assert "Swagger UI" in docs.text
    assert openapi.status_code == 200
    assert openapi.json()["info"]["title"] == "Asset Allocation API"
    assert docs_redirect.status_code == 307
    assert docs_redirect.headers.get("location") == "/api/docs"
    assert openapi_redirect.status_code == 307
    assert openapi_redirect.headers.get("location") == "/api/openapi.json"
