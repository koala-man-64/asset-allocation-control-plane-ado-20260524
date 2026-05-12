from __future__ import annotations

import logging

import pytest

from api.service.kalshi_gateway import KalshiGateway
from api.service.settings import KalshiSettings


def _settings_with_live_only() -> KalshiSettings:
    return KalshiSettings(
        live_api_key_id="live-key",
        live_private_key_pem="live-private-key",
    )


def test_gateway_resolves_environment_specific_credentials() -> None:
    settings = KalshiSettings(
        demo_api_key_id="demo-key",
        demo_private_key_pem="demo-private-key",
        live_api_key_id="live-key",
        live_private_key_pem="live-private-key",
    )
    gateway = KalshiGateway(settings)

    demo = gateway._provider_config_for("demo")
    live = gateway._provider_config_for("live")

    assert demo.api_key_id == "demo-key"
    assert demo.private_key_pem == "demo-private-key"
    assert live.api_key_id == "live-key"
    assert live.private_key_pem == "live-private-key"


def test_gateway_keeps_unconfigured_environment_explicit() -> None:
    gateway = KalshiGateway(_settings_with_live_only())

    demo = gateway._provider_config_for("demo")

    assert demo.api_key_id is None
    assert demo.private_key_pem is None


def test_gateway_logs_trade_audit_entries(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = KalshiGateway(_settings_with_live_only())

    class _FakeClient:
        last_request_id = "req-123"

        def create_order(self, order):
            return {"order": {"order_id": "order-1", "ticker": order["ticker"]}}

    monkeypatch.setattr(gateway, "_client_for", lambda environment: _FakeClient())

    with caplog.at_level(logging.INFO, logger="asset-allocation.api.kalshi"):
        payload = gateway.create_order(
            environment="live",
            order={"ticker": "KXTEST-24JAN01-T1", "yes_price_dollars": "0.45", "count": 1},
            subject="user-123",
        )

    assert payload["order"]["order_id"] == "order-1"
    assert any("Kalshi trade audit" in record.message for record in caplog.records)


def test_gateway_exposes_read_only_fills_and_historical_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = KalshiGateway(_settings_with_live_only())
    calls: list[tuple[str, dict[str, object]]] = []

    class _FakeClient:
        last_request_id = "req-123"

        def list_fills(self, **kwargs):
            calls.append(("fills", kwargs))
            return {"fills": [], "cursor": ""}

        def get_historical_cutoff(self):
            calls.append(("cutoff", {}))
            return {"trades_created_ts": "2026-01-02T00:00:00Z", "orders_updated_ts": "2026-01-03T00:00:00Z"}

        def list_historical_fills(self, **kwargs):
            calls.append(("historical_fills", kwargs))
            return {"fills": [], "cursor": ""}

        def list_historical_orders(self, **kwargs):
            calls.append(("historical_orders", kwargs))
            return {"orders": [], "cursor": ""}

    monkeypatch.setattr(gateway, "_client_for", lambda environment: _FakeClient())

    gateway.list_fills(environment="live", subject="operator", limit=50)
    gateway.get_historical_cutoff(environment="live", subject="operator")
    gateway.list_historical_fills(environment="live", subject="operator", order_id="order-1")
    gateway.list_historical_orders(environment="live", subject="operator", status="canceled")

    assert calls == [
        ("fills", {"limit": 50}),
        ("cutoff", {}),
        ("historical_fills", {"order_id": "order-1"}),
        ("historical_orders", {"status": "canceled"}),
    ]


def test_gateway_logs_event_order_audit_entries(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = KalshiGateway(_settings_with_live_only())

    class _FakeClient:
        last_request_id = "req-456"

        def create_event_order(self, order):
            return {
                "order_id": "order-2",
                "fill_count": "1.00",
                "remaining_count": "0.00",
                "client_order_id": order["client_order_id"],
            }

    monkeypatch.setattr(gateway, "_client_for", lambda environment: _FakeClient())

    with caplog.at_level(logging.INFO, logger="asset-allocation.api.kalshi"):
        payload = gateway.create_event_order(
            environment="live",
            order={
                "ticker": "KXTEST-24JAN01-T1",
                "side": "bid",
                "count": "1.00",
                "price": "0.4500",
                "client_order_id": "client-1",
            },
            subject="user-123",
        )

    assert payload["order_id"] == "order-2"
    assert any("Kalshi trade audit" in record.message for record in caplog.records)
