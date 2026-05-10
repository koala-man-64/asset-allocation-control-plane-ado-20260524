from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import pytest

from api.service.app import create_app
from core.config_library_repository import ConfigLibraryRepository
from core.option_strategy_approval_repository import OptionStrategyApprovalRepository
from tests.api._client import get_test_client


def _long_call_config() -> dict[str, Any]:
    contract = {
        "underlyingSymbol": "AAPL",
        "optionSymbol": "AAPL260117C00190000",
        "expirationDate": date(2026, 1, 17).isoformat(),
        "strikePrice": 190,
        "right": "call",
    }
    quote = {
        "snapshotId": "fixture:AAPL260117C00190000",
        "contract": contract,
        "asOf": datetime(2026, 1, 16, 20, 0, tzinfo=timezone.utc).isoformat(),
        "bid": 5.0,
        "ask": 5.2,
        "impliedVolatility": 0.31,
        "delta": 0.54,
        "gamma": 0.02,
        "theta": -0.01,
        "vega": 0.08,
        "openInterest": 1200,
        "volume": 250,
        "quoteAgeSeconds": 60,
        "feed": "opra",
        "provider": "alpaca",
    }
    return {
        "legGroup": {
            "groupId": "option-config-1",
            "strategyId": "long_call",
            "underlyingSymbol": "AAPL",
            "legs": [
                {
                    "legId": "long-call",
                    "contract": contract,
                    "side": "long",
                    "quantity": 1,
                    "ratio": 1,
                    "role": "long_call",
                    "premium": 5.1,
                }
            ],
        },
        "dataQualityGates": {"maxQuoteAgeSeconds": 900},
        "chainSnapshot": {
            "snapshotId": "fixture:AAPL:2026-01-16T20:00:00Z",
            "provider": "alpaca",
            "underlyingSymbol": "AAPL",
            "asOf": datetime(2026, 1, 16, 20, 0, tzinfo=timezone.utc).isoformat(),
            "quotes": [quote],
            "totalContractCount": 1,
            "pageCount": 1,
            "paginationComplete": True,
            "chainComplete": True,
            "missingQuoteCount": 0,
            "missingGreeksCount": 0,
            "maxQuoteAgeSeconds": 60,
            "feed": "opra",
        },
    }


@pytest.mark.asyncio
async def test_option_strategy_ladder_exposes_v1_support_flags() -> None:
    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/option-strategies/ladder")

    assert response.status_code == 200
    templates = {item["strategyId"]: item for item in response.json()["templates"]}
    assert templates["covered_call"]["support"]["researchBacktestSupported"] is True
    assert templates["covered_call"]["support"]["liveSubmitSupported"] is False
    assert templates["calendar_spread"]["support"]["researchBacktestSupported"] is False
    assert templates["calendar_spread"]["support"]["blockedReason"]


@pytest.mark.asyncio
async def test_option_strategy_validation_returns_research_approval_and_live_block() -> None:
    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/option-strategies/validation",
            json={"config": _long_call_config(), "intendedUse": "research"},
        )

    body = response.json()
    assert response.status_code == 200
    assert body["blocked"] is False
    assert body["riskEvaluation"]["approvedForResearchBacktest"] is True
    assert body["riskEvaluation"]["approvedForLiveSubmit"] is False
    assert body["liveSubmitSupported"] is False


@pytest.mark.asyncio
async def test_option_strategy_validation_blocks_non_research_intent() -> None:
    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/option-strategies/validation",
            json={"config": _long_call_config(), "intendedUse": "production_candidate"},
        )

    body = response.json()
    assert response.status_code == 200
    assert body["blocked"] is True
    assert any("research-only" in reason for reason in body["blockReasons"])


@pytest.mark.asyncio
async def test_save_option_strategy_persists_research_config_and_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, Any] = {}
    audit_events: list[dict[str, Any]] = []

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update(
            {"family": family_key, "name": name, "config": config, "description": description, "metadata": metadata}
        )
        return {"name": name, "version": 1, "config": config}

    def fake_audit(self, **kwargs):  # type: ignore[no-untyped-def]
        audit_events.append(kwargs)
        return {"eventId": "audit-1", "blocked": kwargs["blocked"], "eventType": kwargs["event_type"]}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)
    monkeypatch.setattr(OptionStrategyApprovalRepository, "save_event", fake_audit)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/option-strategies/",
            json={
                "name": "aapl-long-call",
                "description": "Research long call config",
                "intendedUse": "research",
                "config": _long_call_config(),
            },
        )

    body = response.json()
    assert response.status_code == 200
    assert body["version"] == 1
    assert captured["family"] == "optionStrategy"
    assert captured["config"]["legGroup"]["strategyId"] == "long_call"
    assert captured["config"]["validation"]["riskEvaluation"]["approvedForResearchBacktest"] is True
    assert captured["metadata"]["intended_use"] == "research"
    assert audit_events[0]["event_type"] == "save"
    assert audit_events[0]["blocked"] is False


@pytest.mark.asyncio
async def test_save_option_strategy_rejects_non_research_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    audit_events: list[dict[str, Any]] = []
    monkeypatch.setattr(OptionStrategyApprovalRepository, "save_event", lambda self, **kwargs: audit_events.append(kwargs) or {"eventId": "audit-1"})

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/option-strategies/",
            json={
                "name": "bad-prod-option",
                "intendedUse": "production_candidate",
                "config": _long_call_config(),
            },
        )

    assert response.status_code == 400
    assert "research-only" in response.text
    assert audit_events[0]["event_type"] == "save_block"
    assert audit_events[0]["blocked"] is True
