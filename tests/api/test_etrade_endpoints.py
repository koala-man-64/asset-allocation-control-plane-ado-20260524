from __future__ import annotations

import pytest

from api.service.app import create_app
from api.service.auth import AuthContext
from api.service.notification_delivery import DeliverySendResult, NotificationDeliveryClient
from tests.api._auth import install_auth_stub
from tests.api._client import get_test_client


def _configure_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("API_OIDC_AUDIENCE", "asset-allocation-api")


class _Delivery(NotificationDeliveryClient):
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    def send_email(self, *, to: str, subject: str, body: str) -> DeliverySendResult:
        self.sent.append({"to": to, "subject": subject, "body": body})
        return DeliverySendResult(provider="test-email", providerMessageId="message-1")


@pytest.mark.asyncio
async def test_etrade_preview_route_requires_trade_role(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setenv("ETRADE_TRADING_REQUIRED_ROLES", "AssetAllocation.ETrade.Trade")

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/providers/etrade/orders/preview",
            json={
                "environment": "sandbox",
                "account_key": "acct-key",
                "asset_type": "equity",
                "symbol": "AAPL",
                "side": "BUY",
                "quantity": 1,
                "price_type": "MARKET",
                "term": "GOOD_FOR_DAY",
                "session": "REGULAR",
                "all_or_none": False,
            },
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "Missing required roles: AssetAllocation.ETrade.Trade."


@pytest.mark.asyncio
async def test_etrade_callback_route_completes_without_outer_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    app.state.etrade_gateway.complete_connect_from_callback = lambda **kwargs: {  # type: ignore[method-assign]
        "environment": "sandbox",
        "connected": True,
        "oauth_token": kwargs["request_token"],
    }

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/callback?oauth_token=request-token&oauth_verifier=verifier-123"
        )

    assert response.status_code == 200
    assert "E*TRADE Connected" in response.text
    assert "request-token" not in response.text
    assert "verifier-123" not in response.text
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.asyncio
async def test_etrade_callback_route_returns_browser_failure_without_parameters() -> None:
    app = create_app()

    async with get_test_client(app) as client:
        response = await client.get("/api/providers/etrade/connect/callback?oauth_token=request-token")

    assert response.status_code == 400
    assert "E*TRADE Connection Failed" in response.text
    assert "request-token" not in response.text
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.asyncio
async def test_etrade_callback_url_route_returns_resolved_url(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setenv(
        "ETRADE_CALLBACK_URL",
        "https://ui.example.com/api/providers/etrade/connect/callback",
    )

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/callback-url",
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 200
    assert response.json() == {"callback_url": "https://ui.example.com/api/providers/etrade/connect/callback"}


@pytest.mark.asyncio
async def test_etrade_callback_url_route_returns_503_when_unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/callback-url",
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "E*TRADE callback URL is not configured. Set ETRADE_CALLBACK_URL or API_PUBLIC_BASE_URL."
    )


@pytest.mark.asyncio
async def test_etrade_email_link_sends_internal_one_time_link(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setenv("ETRADE_AUTH_NOTIFY_TO", "operator@example.com")
    monkeypatch.setenv("ETRADE_AUTH_LINK_BASE_URL", "https://control.example.com")

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"], "email": "user@example.com"},
        ),
    )
    app.state.notification_delivery_client = _Delivery()
    app.state.etrade_gateway.create_email_authorization_request = lambda **kwargs: {  # type: ignore[method-assign]
        "environment": kwargs["environment"],
        "authorization_id": "email-auth-id-123456",
        "authorization_link_expires_at": "2026-04-19T15:05:00Z",
        "request_token_expires_at": "2026-04-19T15:05:00Z",
        "callback_confirmed": True,
    }
    marked: dict[str, object] = {}
    app.state.etrade_gateway.mark_email_authorization_sent = lambda **kwargs: marked.update(kwargs) or {  # type: ignore[method-assign]
        "environment": kwargs["environment"],
        "email_sent_count": 1,
    }

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/providers/etrade/connect/email-link",
            json={"environment": "live"},
            headers={"Authorization": "Bearer placeholder"},
        )

    delivery = app.state.notification_delivery_client
    assert response.status_code == 200
    assert response.json() == {
        "environment": "live",
        "email_sent": True,
        "email_to": "operator@example.com",
        "authorization_link_expires_at": "2026-04-19T15:05:00Z",
        "request_token_expires_at": "2026-04-19T15:05:00Z",
        "callback_confirmed": True,
        "delivery_provider": "test-email",
        "provider_message_id": "message-1",
    }
    assert delivery.sent[0]["to"] == "operator@example.com"
    assert (
        "https://control.example.com/api/providers/etrade/connect/email-authorize/email-auth-id-123456"
        in delivery.sent[0]["body"]
    )
    assert "us.etrade.com" not in delivery.sent[0]["body"]
    assert "oauth_verifier" not in delivery.sent[0]["body"]
    assert marked["authorization_id"] == "email-auth-id-123456"


@pytest.mark.asyncio
async def test_etrade_email_link_falls_back_to_authenticated_email_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setenv("API_PUBLIC_BASE_URL", "https://api.example.com")

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"], "preferred_username": "operator@example.com"},
        ),
    )
    app.state.notification_delivery_client = _Delivery()
    app.state.etrade_gateway.create_email_authorization_request = lambda **kwargs: {  # type: ignore[method-assign]
        "environment": kwargs["environment"],
        "authorization_id": "email-auth-id-123456",
        "authorization_link_expires_at": None,
        "request_token_expires_at": None,
        "callback_confirmed": True,
    }
    app.state.etrade_gateway.mark_email_authorization_sent = lambda **kwargs: {}  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/providers/etrade/connect/email-link",
            json={"environment": "sandbox"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 200
    assert response.json()["email_to"] == "operator@example.com"
    assert (
        "https://api.example.com/api/providers/etrade/connect/email-authorize/email-auth-id-123456"
        in (app.state.notification_delivery_client.sent[0]["body"])
    )


@pytest.mark.asyncio
async def test_etrade_email_authorize_redirect_consumes_link(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )
    consumed: dict[str, object] = {}
    app.state.etrade_gateway.consume_email_authorization_request = lambda **kwargs: consumed.update(kwargs) or {  # type: ignore[method-assign]
        "environment": "live",
        "authorize_url": "https://us.etrade.com/e/t/etws/authorize?key=consumer&token=request-token",
    }

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/connect/email-authorize/email-auth-id-123456",
            headers={"Authorization": "Bearer placeholder"},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == "https://us.etrade.com/e/t/etws/authorize?key=consumer&token=request-token"
    assert response.headers["cache-control"] == "no-store"
    assert consumed["authorization_id"] == "email-auth-id-123456"


@pytest.mark.asyncio
async def test_etrade_preview_route_calls_gateway_when_role_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setenv("ETRADE_TRADING_REQUIRED_ROLES", "AssetAllocation.ETrade.Trade")

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access", "AssetAllocation.ETrade.Trade"]},
        ),
    )
    app.state.etrade_gateway.preview_order = lambda **kwargs: {  # type: ignore[method-assign]
        "environment": kwargs["environment"],
        "preview_id": "2785277279",
        "response": {"ok": True},
    }

    async with get_test_client(app) as client:
        response = await client.post(
            "/api/providers/etrade/orders/preview",
            json={
                "environment": "sandbox",
                "account_key": "acct-key",
                "asset_type": "equity",
                "symbol": "AAPL",
                "side": "BUY",
                "quantity": 1,
                "price_type": "MARKET",
                "term": "GOOD_FOR_DAY",
                "session": "REGULAR",
                "all_or_none": False,
            },
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 200
    assert response.json()["preview_id"] == "2785277279"


@pytest.mark.asyncio
async def test_etrade_accounts_route_returns_204(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )
    app.state.etrade_gateway.list_accounts = lambda **kwargs: None  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/accounts",
            params={"environment": "sandbox"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 204
    assert response.text == ""


@pytest.mark.asyncio
async def test_etrade_balance_route_defaults_real_time_nav_to_false(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )
    captured: dict[str, object] = {}

    def _get_balance(**kwargs):
        captured.update(kwargs)
        return {"BalanceResponse": {"accountId": "1"}}

    app.state.etrade_gateway.get_balance = _get_balance  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/accounts/acct-key/balance",
            params={"environment": "sandbox"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 200
    assert response.json() == {"BalanceResponse": {"accountId": "1"}}
    assert captured["real_time_nav"] is False


@pytest.mark.asyncio
async def test_etrade_balance_route_allows_real_time_nav_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )
    captured: dict[str, object] = {}

    def _get_balance(**kwargs):
        captured.update(kwargs)
        return {"BalanceResponse": {"accountId": "1"}}

    app.state.etrade_gateway.get_balance = _get_balance  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/accounts/acct-key/balance",
            params={"environment": "sandbox", "real_time_nav": "true"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 200
    assert captured["real_time_nav"] is True


@pytest.mark.asyncio
async def test_etrade_orders_route_returns_204(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )
    app.state.etrade_gateway.list_orders = lambda **kwargs: None  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/orders",
            params={"environment": "sandbox", "account_key": "acct-key"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 204
    assert response.text == ""


@pytest.mark.asyncio
async def test_etrade_portfolio_route_returns_204(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )
    app.state.etrade_gateway.get_portfolio = lambda **kwargs: None  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/accounts/acct-key/portfolio",
            params={"environment": "sandbox"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 204
    assert response.text == ""


@pytest.mark.asyncio
async def test_etrade_transactions_route_uses_read_access_only(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)
    monkeypatch.setenv("ETRADE_TRADING_REQUIRED_ROLES", "AssetAllocation.ETrade.Trade")

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )

    captured: dict[str, object] = {}

    def _list_transactions(**kwargs):
        captured.update(kwargs)
        return {"TransactionDetailsResponse": {"Transaction": []}}

    app.state.etrade_gateway.list_transactions = _list_transactions  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/accounts/acct-key/transactions",
            params={
                "environment": "sandbox",
                "startDate": "2026-04-01",
                "endDate": "2026-04-19",
                "sortOrder": "desc",
                "marker": "12345",
                "count": 25,
                "transactionGroup": "trades",
            },
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 200
    assert response.json() == {"TransactionDetailsResponse": {"Transaction": []}}
    assert captured == {
        "environment": "sandbox",
        "account_key": "acct-key",
        "subject": "user-123",
        "start_date": "2026-04-01",
        "end_date": "2026-04-19",
        "sort_order": "desc",
        "marker": "12345",
        "count": 25,
        "transaction_group": "trades",
    }


@pytest.mark.asyncio
async def test_etrade_transaction_details_route_returns_204(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch)

    app = create_app()
    install_auth_stub(
        monkeypatch,
        app.state.auth,
        auth_context=AuthContext(
            mode="oidc",
            subject="user-123",
            claims={"roles": ["AssetAllocation.Access"]},
        ),
    )

    captured: dict[str, object] = {}

    def _get_transaction_details(**kwargs):
        captured.update(kwargs)
        return None

    app.state.etrade_gateway.get_transaction_details = _get_transaction_details  # type: ignore[method-assign]

    async with get_test_client(app) as client:
        response = await client.get(
            "/api/providers/etrade/accounts/acct-key/transactions/123",
            params={"environment": "sandbox", "storeId": "store-1"},
            headers={"Authorization": "Bearer placeholder"},
        )

    assert response.status_code == 204
    assert response.text == ""
    assert captured == {
        "environment": "sandbox",
        "account_key": "acct-key",
        "transaction_id": "123",
        "subject": "user-123",
        "store_id": "store-1",
    }
