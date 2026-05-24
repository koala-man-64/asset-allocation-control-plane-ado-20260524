from __future__ import annotations

import pytest

from api.service.app import create_app
from core.config_library_repository import ConfigLibraryRepository
from tests.api._client import get_test_client


@pytest.mark.asyncio
async def test_save_risk_policy_persists_strategy_risk_policy_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update({"family": family_key, "name": name, "config": config, "description": description, "metadata": metadata})
        return {"name": name, "version": 1, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/risk-policies/",
            json={
                "name": "balanced-risk",
                "status": "draft",
                "intendedUse": "validation",
                "thesis": "Scale risk down when volatility is elevated.",
                "whatToMonitor": ["portfolio drawdown"],
                "config": {
                    "regimeGate": {"blockedRegimes": ["high_volatility"]},
                    "policy": {
                        "scope": "strategy",
                        "stopLoss": {"thresholdPct": 8, "action": "reduce_exposure", "reductionPct": 50},
                        "strategyVolatilityTolerance": {
                            "metric": "realized_vol_20d",
                            "maxPct": 16,
                        },
                        "vixSpikeHalt": {
                            "threshold": 32,
                            "streakBars": 2,
                            "cooldownBars": 2,
                        },
                        "exposureLimits": {
                            "drawdownReducePct": 8,
                            "drawdownBlockPct": 12,
                        },
                    }
                },
            },
        )

    assert response.status_code == 200
    assert captured["family"] == "riskPolicy"
    assert captured["config"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert captured["config"]["policy"]["stopLoss"]["thresholdPct"] == 8
    assert captured["metadata"]["status"] == "draft"
    assert captured["metadata"]["intended_use"] == "validation"
    assert captured["metadata"]["what_to_monitor"] == ["portfolio drawdown"]
    assert captured["config"]["policy"]["strategyVolatilityTolerance"]["metric"] == "realized_vol_20d"
    assert captured["config"]["policy"]["vixSpikeHalt"] == {
        "threshold": 32.0,
        "streakBars": 2,
        "cooldownBars": 2,
    }


@pytest.mark.asyncio
async def test_save_risk_policy_accepts_defined_risk_options_with_realized_vol_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update({"family": family_key, "name": name, "config": config, "metadata": metadata})
        return {"name": name, "version": 1, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/risk-policies/",
            json={
                "name": "defined-risk-options",
                "intendedUse": "validation",
                "config": {
                    "policy": {
                        "strategyVolatilityTolerance": {
                            "metric": "realized_vol_20d",
                            "maxPct": 18,
                        },
                        "tradingPermissions": {
                            "allowedSides": ["long"],
                            "allowedAssetClasses": ["equity", "option"],
                            "optionsMode": "defined_risk_only",
                        },
                    },
                },
            },
        )

    assert response.status_code == 200
    assert captured["family"] == "riskPolicy"
    assert captured["config"]["policy"]["strategyVolatilityTolerance"] == {
        "metric": "realized_vol_20d",
        "maxPct": 18.0,
    }
    assert captured["config"]["policy"]["tradingPermissions"]["optionsMode"] == "defined_risk_only"


@pytest.mark.parametrize(
    ("config", "expected_snippet"),
    [
        (
            {"regimeGate": {"blockedRegimes": ["bad_regime"]}, "policy": {}},
            "bad_regime",
        ),
        (
            {"policy": {"unknownControl": True}},
            "unknownControl",
        ),
        (
            {
                "policy": {
                    "stopLoss": {"thresholdPct": 8},
                    "exposureLimits": {"drawdownReducePct": 7, "drawdownBlockPct": 12},
                },
            },
            "reduce_exposure stop-loss",
        ),
        (
            {
                "policy": {
                    "exposureLimits": {"drawdownReducePct": 8, "drawdownBlockPct": 6},
                },
            },
            "drawdownBlockPct must be greater than or equal to drawdownReducePct",
        ),
        (
            {
                "policy": {
                    "exposureLimits": {"dailyLossLimitPct": 5, "weeklyLossLimitPct": 3},
                },
            },
            "weeklyLossLimitPct must be greater than or equal to dailyLossLimitPct",
        ),
        (
            {
                "policy": {
                    "tradingPermissions": {
                        "allowedSides": ["long", "short"],
                        "allowedAssetClasses": ["equity"],
                        "requireBorrowLocate": False,
                    },
                },
            },
            "borrow/locate enforcement",
        ),
        (
            {
                "policy": {
                    "tradingPermissions": {
                        "allowedSides": ["long"],
                        "allowedAssetClasses": ["equity"],
                        "optionsMode": "defined_risk_only",
                    },
                },
            },
            "option in allowedAssetClasses",
        ),
        (
            {
                "policy": {
                    "overlays": {
                        "regime": [{"id": "duplicate", "trigger": "regime=high_volatility", "action": "warn"}],
                        "event": [
                            {"id": "duplicate", "trigger": "earnings_window=true", "action": "block_new_orders"}
                        ],
                    },
                },
            },
            "Duplicate risk overlay id 'duplicate'",
        ),
        (
            {
                "policy": {
                    "strategyVolatilityTolerance": {
                        "metric": "atr_14d_pct_of_close",
                        "maxPct": 8,
                    },
                },
            },
            "strategyVolatilityTolerance.metric only supports realized_vol_20d or realized_vol_60d",
        ),
    ],
)
@pytest.mark.asyncio
async def test_save_risk_policy_rejects_invalid_reusable_controls(
    config: dict[str, object],
    expected_snippet: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/risk-policies/",
            json={"name": "bad-risk-policy", "config": config},
        )

    assert response.status_code == 422
    assert expected_snippet in response.text


@pytest.mark.asyncio
async def test_save_rebalance_policy_persists_reusable_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update({"family": family_key, "name": name, "config": config, "metadata": metadata})
        return {"name": name, "version": 1, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rebalance-policies/",
            json={
                "name": "monthly_last_trading_day",
                "status": "active",
                "intendedUse": "validation",
                "thesis": "Keep drift bounded without trading through high-vol shocks.",
                "config": {
                    "regimeGate": {"blockedRegimes": ["high_volatility"]},
                    "cadence": "monthly",
                    "dayRule": "last_trading_day",
                    "anchor": "close",
                    "tradeDelayBars": 1,
                    "driftThresholdBps": 100,
                    "maxTurnoverPerRebalance": 0.25,
                },
            },
        )

    assert response.status_code == 200
    assert captured["family"] == "rebalancePolicy"
    assert captured["config"]["cadence"] == "monthly"
    assert captured["config"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert captured["metadata"]["intended_use"] == "validation"
    assert captured["metadata"]["thesis"] == "Keep drift bounded without trading through high-vol shocks."


@pytest.mark.asyncio
async def test_save_rebalance_policy_requires_reusable_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/rebalance-policies/",
            json={
                "name": "bad-rebalance",
                "config": {"frequency": "every_bar"},
            },
        )

    assert response.status_code == 422
    assert "cadence, dayRule, and anchor" in response.text


@pytest.mark.asyncio
async def test_list_exit_rule_sets_returns_rule_sets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    def fake_list_configs(
        self,
        family_key: str,
        *,
        include_archived: bool = False,
    ) -> list[dict[str, object]]:
        assert family_key == "exitRuleSet"
        assert include_archived is False
        return [
            {
                "name": "standard-exits",
                "description": "Reusable default exits",
                "version": 3,
                "archived": False,
                "usageCount": 2,
                "status": "active",
                "intendedUse": "validation",
                "thesis": "Exit losers quickly and let winners run.",
                "whatToMonitor": ["stop hit rate"],
                "updatedAt": "2026-05-05T12:00:00Z",
                "config": {"regimeGate": {"blockedRegimes": ["high_volatility"]}, "exits": [{"id": "stop"}]},
            }
        ]

    monkeypatch.setattr(ConfigLibraryRepository, "list_configs", fake_list_configs)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/exit-rule-sets/")

    assert response.status_code == 200
    assert response.json()["ruleSets"] == [
        {
            "name": "standard-exits",
            "description": "Reusable default exits",
            "version": 3,
            "archived": False,
            "usageCount": 2,
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Exit losers quickly and let winners run.",
            "whatToMonitor": ["stop hit rate"],
            "updatedAt": "2026-05-05T12:00:00Z",
            "regimeGate": {"blockedRegimes": ["high_volatility"]},
            "ruleCount": 1,
        }
    ]


@pytest.mark.asyncio
async def test_save_exit_rule_set_persists_display_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update({"family": family_key, "name": name, "config": config, "description": description})
        return {"name": name, "version": 4, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/exit-rule-sets/",
            json={
                "name": "standard-exits",
                "description": "Reusable default exits",
                "config": {
                    "intrabarConflictPolicy": "priority_order",
                    "exits": [
                        {
                            "id": "trail-10",
                            "type": "trailing_stop_pct",
                            "description": "Trail below the high-water mark to limit giveback.",
                            "visualKey": "trailing_stop_pct",
                            "value": 0.10,
                        },
                        {"id": "rank-decay-40", "type": "rank_decay", "rankThreshold": 40},
                    ],
                },
            },
        )

    assert response.status_code == 200
    assert response.json()["version"] == 4
    assert captured["family"] == "exitRuleSet"
    assert captured["description"] == "Reusable default exits"
    assert captured["config"] == {
        "intrabarConflictPolicy": "priority_order",
        "exits": [
            {
                "id": "trail-10",
                "type": "trailing_stop_pct",
                "description": "Trail below the high-water mark to limit giveback.",
                "visualKey": "trailing_stop_pct",
                "scope": "position",
                "priceField": "low",
                "value": 0.10,
                "priority": 0,
                "action": "exit_full",
                "minHoldBars": 0,
                "reference": "highest_since_entry",
            },
            {
                "id": "rank-decay-40",
                "type": "rank_decay",
                "description": "",
                "visualKey": "rank_decay",
                "scope": "position",
                "priority": 1,
                "action": "exit_full",
                "minHoldBars": 0,
                "rankThreshold": 40,
            },
        ],
    }


@pytest.mark.asyncio
async def test_get_exit_rule_set_detail_returns_display_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    revision = {
        "name": "standard-exits",
        "version": 4,
        "description": "Reusable default exits",
        "status": "active",
        "intendedUse": "validation",
        "thesis": "Exit losers quickly and let winners run.",
        "whatToMonitor": ["stop hit rate"],
        "config": {
            "regimeGate": {"blockedRegimes": ["high_volatility"]},
            "intrabarConflictPolicy": "priority_order",
            "exits": [
                {
                    "id": "time-stop-10",
                    "type": "time_stop",
                    "description": "Release stale capital after the configured holding window.",
                    "visualKey": "time_stop",
                    "value": 10,
                }
            ],
        },
    }

    monkeypatch.setattr(
        ConfigLibraryRepository,
        "get_config",
        lambda self, family_key, name: {
            "name": name,
            "description": "Reusable default exits",
            "version": 4,
            "archived": False,
            "usageCount": 2,
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Exit losers quickly and let winners run.",
            "whatToMonitor": ["stop hit rate"],
            "updatedAt": "2026-05-05T12:00:00Z",
            "config": revision["config"],
        },
    )
    monkeypatch.setattr(ConfigLibraryRepository, "get_revision", lambda self, family_key, name, version=None: revision)
    monkeypatch.setattr(ConfigLibraryRepository, "list_revisions", lambda self, family_key, name: [revision])

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.get("/api/exit-rule-sets/standard-exits/detail")

    assert response.status_code == 200
    body = response.json()
    assert body["ruleSet"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}
    assert body["ruleSet"]["ruleCount"] == 1
    assert body["activeRevision"]["config"]["exits"][0]["visualKey"] == "time_stop"
    assert body["activeRevision"]["config"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}


@pytest.mark.asyncio
async def test_save_exit_rule_set_rejects_duplicate_rule_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/exit-rule-sets/",
            json={
                "name": "bad-exits",
                "config": {
                    "exits": [
                        {"id": "stop", "type": "stop_loss_fixed", "value": 0.05},
                        {"id": "stop", "type": "take_profit_fixed", "value": 0.10},
                    ]
                },
            },
        )

    assert response.status_code == 422
    assert "Duplicate exit rule id" in response.text


@pytest.mark.asyncio
async def test_preview_exit_rule_set_returns_diagnostics_without_persisting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/exit-rule-sets/preview",
            json={
                "config": {
                    "intrabarConflictPolicy": "stop_first",
                    "exits": [
                        {
                            "id": "stop",
                            "type": "stop_loss_fixed",
                            "value": 0.08,
                            "priority": 1,
                        },
                        {
                            "id": "stop",
                            "type": "take_profit_fixed",
                            "value": 0.15,
                            "priority": 1,
                        },
                        {
                            "id": "rank-decay",
                            "type": "rank_decay",
                            "rankThreshold": 40,
                        },
                    ],
                },
                "sampleBar": {"low": 91.0, "high": 116.0, "close": 100.0},
                "samplePosition": {"entry_price": 100.0, "highest_since_entry": 116.0, "rank": 55},
            },
        )

    assert response.status_code == 200
    body = response.json()
    codes = {diagnostic["code"] for diagnostic in body["diagnostics"]}
    assert body["verdict"] == "block"
    assert "duplicate_rule_id" in codes
    assert "duplicate_priority" in codes
    assert "intrabar_conflict_candidate" in codes
    assert "unsupported_evaluator" not in codes


@pytest.mark.asyncio
async def test_exit_policy_pin_impact_reports_rule_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/exit-rule-sets/pin-impact",
            json={
                "strategyName": "quality-trend",
                "strategyVersion": 4,
                "currentExitPolicyName": "lifecycle-exits",
                "currentExitPolicyVersion": 2,
                "proposedExitPolicyName": "lifecycle-exits",
                "proposedExitPolicyVersion": 3,
                "currentConfig": {
                    "intrabarConflictPolicy": "stop_first",
                    "exits": [
                        {"id": "stop", "type": "stop_loss_fixed", "value": 0.05},
                    ],
                },
                "proposedConfig": {
                    "intrabarConflictPolicy": "stop_first",
                    "exits": [
                        {"id": "stop", "type": "stop_loss_fixed", "value": 0.08},
                        {"id": "target", "type": "take_profit_fixed", "value": 0.15},
                    ],
                },
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["changedRuleCount"] == 2
    impacts = {impact["ruleId"]: impact["changeType"] for impact in body["ruleImpacts"]}
    assert impacts["stop"] == "modified"
    assert impacts["target"] == "added"
    assert body["diagnostics"][0]["code"] == "pin_revision_changed"
