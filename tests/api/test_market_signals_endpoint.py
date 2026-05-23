from __future__ import annotations

import pytest

from api.service.app import create_app
from core import market_signals_repository as repo_module
from tests.api._client import get_test_client


def _activity_response() -> repo_module.SignalActivityScreenResponse:
    return repo_module.SignalActivityScreenResponse.model_validate(
        {
            "plots": [
                {
                    "source": "congressional_trading",
                    "label": "Congressional Trading",
                    "size_unit": "usd_midpoint_proxy",
                    "points": [
                        {
                            "source": "congressional_trading",
                            "activity_date": "2026-04-18",
                            "date_basis": "filed_at",
                            "activity_count": 1,
                            "size_value": 8000.5,
                            "size_unit": "usd_midpoint_proxy",
                            "active_symbol_count": 1,
                            "mapped_symbol_count": 1,
                            "buy_count": 1,
                            "amount_lower_usd_sum": 1001,
                            "amount_upper_usd_sum": 15000,
                            "amount_midpoint_proxy_usd_sum": 8000.5,
                            "quality_flags": ["amount_range_midpoint_proxy"],
                        }
                    ],
                },
                {
                    "source": "insider_trading",
                    "label": "Insider Trading",
                    "size_unit": "usd_notional_proxy",
                    "points": [
                        {
                            "source": "insider_trading",
                            "activity_date": "2026-04-18",
                            "date_basis": "as_of_date",
                            "activity_count": 2,
                            "size_value": 50000,
                            "size_unit": "usd_notional_proxy",
                            "active_symbol_count": 1,
                            "buy_count": 2,
                            "notional_proxy_usd": 50000,
                            "quality_flags": ["notional_proxy"],
                        }
                    ],
                },
                {
                    "source": "wall_street_bets",
                    "label": "WallStreetBets",
                    "size_unit": "mentions",
                    "points": [
                        {
                            "source": "wall_street_bets",
                            "activity_date": "2026-04-18",
                            "date_basis": "event_time",
                            "activity_count": 12,
                            "size_value": 12,
                            "size_unit": "mentions",
                            "active_symbol_count": 1,
                            "mention_count": 12,
                            "quality_flags": ["mentions_not_dollars"],
                        }
                    ],
                },
            ],
            "events": [
                {
                    "event_id": "congress-1",
                    "source": "congressional_trading",
                    "activity_date": "2026-04-18",
                    "date_basis": "filed_at",
                    "symbol": "AAPL",
                    "activity_type": "purchase",
                    "activity_label": "Purchase",
                    "size_value": 8000.5,
                    "size_unit": "usd_midpoint_proxy",
                    "amount_lower_usd": 1001,
                    "amount_upper_usd": 15000,
                    "mapping_status": "mapped",
                    "quality_flags": ["amount_range_midpoint_proxy"],
                }
            ],
            "freshness": [
                {"source": "congressional_trading", "latest_activity_date": "2026-04-18"},
                {"source": "insider_trading", "latest_activity_date": "2026-04-18"},
                {"source": "wall_street_bets", "latest_activity_date": "2026-04-18"},
            ],
            "data_quality": [
                {"source": "congressional_trading", "row_count": 1},
                {"source": "insider_trading", "row_count": 1},
                {"source": "wall_street_bets", "row_count": 1, "quality_flags": ["mentions_not_dollars"]},
            ],
            "total_events": 1,
            "limit": 50,
            "offset": 0,
        }
    )


@pytest.mark.asyncio
async def test_market_signals_activity_endpoint_calls_typed_repository(monkeypatch):
    calls: list[dict[str, object]] = []

    def _fake(self, **kwargs):
        calls.append(kwargs)
        return _activity_response()

    monkeypatch.setattr(repo_module.MarketSignalsRepository, "get_activity", _fake)
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://user:pass@localhost/db")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get(
            "/api/market-signals/activity",
            params={
                "sources": ["congressional_trading", "insider_trading", "wall_street_bets"],
                "from": "2026-04-01",
                "to_date": "2026-04-30",
                "symbol": "aapl",
                "minimum_size": "10",
                "limit": "50",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert [plot["source"] for plot in payload["plots"]] == [
        "congressional_trading",
        "insider_trading",
        "wall_street_bets",
    ]
    assert payload["events"][0]["amount_lower_usd"] == 1001
    assert calls[0]["symbol"] == "aapl"
    assert calls[0]["minimum_size"] == 10
    assert calls[0]["limit"] == 50


@pytest.mark.asyncio
async def test_market_signals_activity_endpoint_maps_repository_validation_errors(monkeypatch):
    def _fake(self, **_kwargs):
        raise ValueError("Unsupported Market Signals source")

    monkeypatch.setattr(repo_module.MarketSignalsRepository, "get_activity", _fake)
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://user:pass@localhost/db")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/market-signals/activity", params={"sources": "bad-source"})

    assert response.status_code == 400
    assert "Unsupported Market Signals source" in response.json()["detail"]
