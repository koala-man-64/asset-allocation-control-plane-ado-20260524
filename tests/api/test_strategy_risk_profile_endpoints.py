from __future__ import annotations

import pytest

from api.service.app import create_app
from core.strategy_risk_profile_repository import StrategyRiskProfileRepository
from tests.api._client import get_test_client


def _balanced_profile() -> dict:
    return {
        "name": "balanced",
        "description": "System preset",
        "presetClass": "balanced",
        "version": 1,
        "isSystem": True,
        "updatedAt": "2026-04-26T00:00:00Z",
        "usageCount": 6,
        "regimeGate": {"blockedRegimes": ["high_volatility"]},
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
    }


@pytest.mark.asyncio
async def test_list_strategy_risk_profiles_returns_repo_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "list_strategy_risk_profiles",
        lambda self: [{k: v for k, v in _balanced_profile().items() if k != "config"}],
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/strategy-risk-profiles/")

    assert response.status_code == 200
    assert response.json()[0]["name"] == "balanced"
    assert response.json()[0]["usageCount"] == 6
    assert response.json()[0]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}


@pytest.mark.asyncio
async def test_get_strategy_risk_profile_detail_returns_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "get_strategy_risk_profile",
        lambda self, name: _balanced_profile(),
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/strategy-risk-profiles/balanced/detail")

    assert response.status_code == 200
    payload = response.json()
    assert payload["config"]["positionPolicy"]["maxOpenPositions"] == 20
    assert payload["config"]["positionPolicy"]["positionVolatilityTolerance"]["metric"] == "realized_vol_20d"
    assert payload["config"]["positionPolicy"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert payload["regimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert payload["isSystem"] is True


@pytest.mark.asyncio
async def test_save_strategy_risk_profile_returns_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    def fake_save(self, *, name, description, config):  # type: ignore[no-untyped-def]
        return {
            "name": name,
            "description": description,
            "presetClass": config["presetClass"],
            "version": 3,
            "isSystem": False,
            "config": config,
        }

    monkeypatch.setattr(StrategyRiskProfileRepository, "save_strategy_risk_profile", fake_save)

    payload = {
        "name": "balanced-clone",
        "description": "Desk-adjusted clone",
        "config": {
            "presetClass": "balanced",
            "positionPolicy": {
                "regimeGate": {"blockedRegimes": ["high_volatility"]},
                "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                "maxOpenPositions": 18,
                "positionVolatilityTolerance": {
                    "metric": "atr_14d_pct_of_close",
                    "maxPct": 12,
                },
            },
        },
    }

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post("/api/strategy-risk-profiles/", json=payload)

    assert response.status_code == 200
    assert response.json()["version"] == 3


@pytest.mark.asyncio
async def test_delete_strategy_risk_profile_rejects_system_preset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "get_strategy_risk_profile",
        lambda self, name: _balanced_profile(),
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.delete("/api/strategy-risk-profiles/balanced")

    assert response.status_code == 409
    assert "system preset" in response.text


@pytest.mark.asyncio
async def test_delete_strategy_risk_profile_rejects_referenced_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "get_strategy_risk_profile",
        lambda self, name: {**_balanced_profile(), "isSystem": False},
    )
    monkeypatch.setattr(
        StrategyRiskProfileRepository,
        "get_strategy_risk_profile_references",
        lambda self, name: {"strategies": ["mom-spy-res"]},
    )

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.delete("/api/strategy-risk-profiles/balanced")

    assert response.status_code == 409
    assert "mom-spy-res" in response.text
