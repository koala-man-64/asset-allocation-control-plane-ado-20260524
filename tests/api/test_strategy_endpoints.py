from __future__ import annotations

import logging

import pytest

from api.endpoints import strategies as strategy_endpoints
from api.service.app import create_app
from core.strategy_risk_profile_repository import StrategyRiskProfileRepository
from core.strategy_repository import StrategyRepository
from core.universe_repository import UniverseRepository
from tests.api._client import get_test_client


def _sample_universe_payload() -> dict:
    return {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "market.close",
                    "operator": "gt",
                    "value": 10,
                }
            ],
        },
    }


def _generated_strategy_payload() -> dict:
    return {
        "name": "generated-quality-momentum",
        "description": "Human-reviewed generated draft.",
        "config": {
            "universeConfigName": "large-cap-quality",
            "rebalance": "monthly",
            "longOnly": True,
            "topN": 20,
            "lookbackWindow": 63,
            "holdingPeriod": 21,
            "costModel": "default",
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
        "provenance": {
            "generationRequestId": "genreq-123",
            "promptFingerprint": "sha256:prompt-abcdef1234567890",
            "promptSummary": "Redacted summary of the requested strategy.",
            "sourceContext": ["strategy workspace draft"],
            "model": "strategy-draft-v1",
            "generatedAt": "2026-05-24T12:00:00Z",
            "outputFingerprint": "sha256:output-abcdef1234567890",
            "assumptions": ["monthly rebalance"],
            "warnings": ["Review liquidity filters before backtest."],
            "unresolvedRequirements": ["Confirm benchmark."],
        },
    }


def _set_test_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "POSTGRES_DSN",
        "postgresql://" + "test" + ":" + "test" + "@localhost:5432/asset_allocation",
    )


@pytest.mark.asyncio
async def test_save_strategy_persists_universe_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    captured: dict[str, object] = {}

    def fake_save(self, *, name, config, strategy_type="configured", description=""):  # type: ignore[no-untyped-def]
        captured.update(
            {
                "name": name,
                "config": config,
                "strategy_type": strategy_type,
                "description": description,
            }
        )

    monkeypatch.setattr(StrategyRepository, "save_strategy", fake_save)
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {"name": name, "config": _sample_universe_payload()},
    )

    payload = {
        "name": "mom-spy-res",
        "type": "configured",
        "description": "Structured universe strategy",
        "config": {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 20,
            "lookbackWindow": 63,
            "holdingPeriod": 21,
            "costModel": "default",
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/", json=payload)

    assert response.status_code == 200
    assert captured["name"] == "mom-spy-res"
    assert captured["strategy_type"] == "configured"
    assert captured["description"] == "Structured universe strategy"
    assert captured["config"] == {**payload["config"], "regimeGates": {}}


@pytest.mark.asyncio
async def test_save_generated_strategy_persists_provenance_and_returns_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_test_postgres(monkeypatch)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        StrategyRepository,
        "save_strategy",
        lambda self, **kwargs: captured.update(kwargs)
        or {"version": 7, "provenance_id": "generated-quality-momentum:7:abcdef1234567890"},
    )
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {"name": name, "config": _sample_universe_payload()},
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/generated", json=_generated_strategy_payload())

    assert response.status_code == 200
    body = response.json()
    assert captured["name"] == "generated-quality-momentum"
    assert captured["strategy_type"] == "configured"
    assert captured["description"] == "Human-reviewed generated draft."
    assert captured["actor"] == "anonymous"
    provenance = captured["generated_provenance"]
    assert isinstance(provenance, dict)
    assert provenance["generationRequestId"] == "genreq-123"
    assert provenance["promptFingerprint"] == "sha256:prompt-abcdef1234567890"
    assert body["strategyVersion"] == 7
    assert body["strategyRef"] == {"strategyName": "generated-quality-momentum", "strategyVersion": 7}
    assert body["provenanceStatus"] == "recorded"
    assert body["reviewStatus"] == "pending_review"
    assert body["backtestHandoff"]["strategyRef"] == body["strategyRef"]
    assert body["backtestHandoff"]["validationPath"] == "/api/backtests/validation"
    assert body["backtestHandoff"]["runPath"] == "/api/backtests/runs"


@pytest.mark.asyncio
async def test_save_generated_strategy_rejects_invalid_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_test_postgres(monkeypatch)
    monkeypatch.setattr(UniverseRepository, "get_universe_config", lambda self, name: None)

    payload = _generated_strategy_payload()
    payload["config"]["universeConfigName"] = "missing-universe"

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/generated", json=payload)

    assert response.status_code == 400
    assert "Universe config 'missing-universe' not found." in response.text


@pytest.mark.asyncio
async def test_save_generated_strategy_rejects_invalid_provenance(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_test_postgres(monkeypatch)

    payload = _generated_strategy_payload()
    payload["provenance"]["promptFingerprint"] = "too-short"

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/generated", json=payload)

    assert response.status_code == 422
    assert "promptFingerprint" in response.text


@pytest.mark.asyncio
async def test_save_generated_strategy_requires_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_DSN", raising=False)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/generated", json=_generated_strategy_payload())

    assert response.status_code == 503
    assert "Postgres is required" in response.text


@pytest.mark.asyncio
async def test_save_generated_strategy_does_not_log_prompt_summary(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _set_test_postgres(monkeypatch)
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {"name": name, "config": _sample_universe_payload()},
    )
    monkeypatch.setattr(
        StrategyRepository,
        "save_strategy",
        lambda self, **kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )
    payload = _generated_strategy_payload()
    summary = "DO-NOT-LOG" + "-GENERATED-SUMMARY"
    payload["provenance"]["promptSummary"] = summary

    app = create_app()
    with caplog.at_level(logging.ERROR, logger=strategy_endpoints.logger.name):
        async with get_test_client(app) as client:
            response = await client.post("/api/strategies/generated", json=payload)

    assert response.status_code == 500
    assert summary not in caplog.text
    assert "generated-quality-momentum" in caplog.text


@pytest.mark.asyncio
async def test_save_strategy_injects_risk_profile_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    captured: dict[str, object] = {}

    def fake_save(self, *, name, config, strategy_type="configured", description=""):  # type: ignore[no-untyped-def]
        captured.update(
            {
                "name": name,
                "config": config,
                "strategy_type": strategy_type,
                "description": description,
            }
        )

    monkeypatch.setattr(StrategyRepository, "save_strategy", fake_save)
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {"name": name, "config": _sample_universe_payload()},
    )
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "get_strategy_risk_profile",
        lambda self, name: {
            "name": name,
            "description": "System preset",
            "presetClass": "balanced",
            "version": 1,
            "isSystem": True,
            "config": {
                "presetClass": "balanced",
                "positionPolicy": {
                    "regimeGate": {"blockedRegimes": ["high_volatility"]},
                    "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                    "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                    "maxOpenPositions": 20,
                    "positionVolatilityTolerance": {
                        "metric": "realized_vol_20d",
                        "maxPct": 18,
                    },
                },
            },
            "usageCount": 4,
        },
    )

    payload = {
        "name": "mom-spy-res",
        "type": "configured",
        "description": "Structured universe strategy",
        "config": {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 20,
            "lookbackWindow": 63,
            "holdingPeriod": 21,
            "costModel": "default",
            "riskProfileName": "balanced",
            "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/", json=payload)

    assert response.status_code == 200
    saved_config = captured["config"]
    assert isinstance(saved_config, dict)
    assert saved_config["riskProfileName"] == "balanced"
    assert saved_config["positionPolicy"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert saved_config["positionPolicy"]["maxOpenPositions"] == 20
    assert saved_config["positionPolicy"]["positionVolatilityTolerance"]["maxPct"] == 18


@pytest.mark.asyncio
async def test_save_strategy_rejects_position_policy_gate_without_regime_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {"name": name, "config": _sample_universe_payload()},
    )
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "get_strategy_risk_profile",
        lambda self, name: {
            "name": name,
            "description": "System preset",
            "presetClass": "balanced",
            "version": 1,
            "isSystem": True,
            "config": {
                "presetClass": "balanced",
                "positionPolicy": {
                    "regimeGate": {"blockedRegimes": ["high_volatility"]},
                    "maxOpenPositions": 20,
                },
            },
            "usageCount": 4,
        },
    )

    payload = {
        "name": "mom-spy-res",
        "type": "configured",
        "description": "Structured universe strategy",
        "config": {
            "universeConfigName": "large-cap-quality",
            "rankingSchemaName": "quality",
            "riskProfileName": "balanced",
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/", json=payload)

    assert response.status_code == 400
    assert "positionPolicy.regimeGate requires regimeSource" in response.text


@pytest.mark.asyncio
async def test_save_strategy_rejects_unknown_risk_profile_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        UniverseRepository,
        "get_universe_config",
        lambda self, name: {"name": name, "config": _sample_universe_payload()},
    )
    monkeypatch.setattr(StrategyRiskProfileRepository, "get_strategy_risk_profile", lambda self, name: None)

    payload = {
        "name": "mom-spy-res",
        "type": "configured",
        "description": "Structured universe strategy",
        "config": {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 20,
            "lookbackWindow": 63,
            "holdingPeriod": 21,
            "costModel": "default",
            "riskProfileName": "missing-profile",
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/", json=payload)

    assert response.status_code == 400
    assert "Strategy risk profile 'missing-profile' not found." in response.text


@pytest.mark.asyncio
async def test_save_strategy_rejects_unknown_universe_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(UniverseRepository, "get_universe_config", lambda self, name: None)

    payload = {
        "name": "mom-spy-res",
        "type": "configured",
        "description": "Structured universe strategy",
        "config": {
            "universeConfigName": "missing-universe",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 20,
            "lookbackWindow": 63,
            "holdingPeriod": 21,
            "costModel": "default",
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategies/", json=payload)

    assert response.status_code == 400
    assert "Universe config 'missing-universe' not found." in response.text


@pytest.mark.asyncio
async def test_get_strategy_detail_round_trips_structured_universe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    strategy_payload = {
        "name": "mom-spy-res",
        "type": "configured",
        "description": "Structured universe strategy",
        "updated_at": "2026-03-08T00:00:00Z",
        "config": {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 20,
            "lookbackWindow": 63,
            "holdingPeriod": 21,
            "costModel": "default",
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
    }

    monkeypatch.setattr(StrategyRepository, "get_strategy", lambda self, name: strategy_payload)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/strategies/mom-spy-res/detail")

    assert response.status_code == 200
    assert response.json()["config"]["universeConfigName"] == "large-cap-quality"


@pytest.mark.asyncio
async def test_universe_catalog_endpoint_returns_gold_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    monkeypatch.setattr(
        strategy_endpoints,
        "list_gold_universe_catalog",
        lambda _dsn: {
            "source": "postgres_gold",
            "fields": [
                {
                    "id": "market.close",
                    "label": "Market Close",
                    "valueKind": "number",
                    "operators": ["eq", "gt"],
                }
            ],
        },
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/strategies/universe/catalog")

    assert response.status_code == 200
    payload = response.json()
    assert payload["fields"][0]["id"] == "market.close"


@pytest.mark.asyncio
async def test_universe_preview_endpoint_maps_validation_errors_to_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    def fake_preview(_dsn: str, _universe, *, sample_limit: int = 25):  # type: ignore[no-untyped-def]
        raise ValueError("Unknown universe field 'unknown.metric'.")

    monkeypatch.setattr(strategy_endpoints, "preview_gold_universe", fake_preview)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/strategies/universe/preview",
            json={"universe": _sample_universe_payload(), "sampleLimit": 10},
        )

    assert response.status_code == 400
    assert "Unknown universe field" in response.text


@pytest.mark.asyncio
async def test_universe_preview_endpoint_returns_preview_rows_and_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    def fake_preview(_dsn: str, _universe, *, sample_limit: int = 25):  # type: ignore[no-untyped-def]
        return {
            "source": "postgres_gold",
            "symbolCount": 3,
            "sampleSymbols": ["AAPL", "MSFT"],
            "fieldsUsed": ["market.close"],
            "warnings": [],
            "rows": [
                {
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "sector": "Technology",
                    "industry": "Consumer Electronics",
                    "country": "US",
                    "close": 182.31,
                    "volume": 1300000,
                },
                {
                    "symbol": "MSFT",
                    "name": "Microsoft Corp.",
                    "sector": "Technology",
                    "industry": "Software",
                    "country": "US",
                    "close": 421.03,
                    "volume": 990000,
                },
            ],
            "rowCount": 3,
            "previewLimit": sample_limit,
            "truncated": True,
            "asOf": "2026-05-16",
        }

    monkeypatch.setattr(strategy_endpoints, "preview_gold_universe", fake_preview)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/strategies/universe/preview",
            json={"universe": _sample_universe_payload(), "sampleLimit": 2},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["symbolCount"] == 3
    assert payload["rowCount"] == 3
    assert payload["previewLimit"] == 2
    assert payload["truncated"] is True
    assert payload["rows"][0]["symbol"] == "AAPL"
