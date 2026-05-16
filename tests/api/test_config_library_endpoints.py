from __future__ import annotations

import pytest

from api.service.app import create_app
from core.config_library_repository import ConfigLibraryRepository
from core.regime_repository import RegimeRepository
from tests.api._client import get_test_client


@pytest.mark.asyncio
async def test_save_regime_policy_validates_model_revision_and_persists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        RegimeRepository,
        "get_regime_model_revision",
        lambda self, name, version=None: {"name": name, "version": version},
    )

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update(
            {"family": family_key, "name": name, "config": config, "description": description, "metadata": metadata}
        )
        return {"name": name, "version": 2, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/regime-policies/",
            json={
                "name": "observe-default",
                "description": "Observe default model",
                "config": {"modelName": "default-regime", "modelVersion": 3, "mode": "observe_only"},
            },
        )

    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert captured["family"] == "regimePolicy"
    assert captured["config"] == {"modelName": "default-regime", "modelVersion": 3, "mode": "observe_only"}
    assert captured["metadata"]["status"] == "active"
    assert captured["metadata"]["intended_use"] == "research"


@pytest.mark.asyncio
async def test_save_regime_policy_persists_activation_gate_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        RegimeRepository,
        "get_regime_model_revision",
        lambda self, name, version=None: {"name": name, "version": version},
    )

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update(
            {"family": family_key, "name": name, "config": config, "description": description, "metadata": metadata}
        )
        return {"name": name, "version": 1, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/regime-policies/",
            json={
                "name": "gate-trend",
                "description": "Activate only in trend regimes",
                "config": {
                    "modelName": "default-regime",
                    "modelVersion": 3,
                    "mode": "activation_gate",
                    "activation": {
                        "allowedRegimes": ["trending_up"],
                        "blockedRegimes": ["liquidity_stress"],
                        "honorModelHalt": True,
                        "blockWhenUnclassified": True,
                        "inactiveAction": "target_zero",
                    },
                },
            },
        )

    assert response.status_code == 200
    assert captured["family"] == "regimePolicy"
    assert captured["config"]["mode"] == "activation_gate"
    assert captured["config"]["activation"]["allowedRegimes"] == ["trending_up"]
    assert captured["config"]["activation"]["inactiveAction"] == "target_zero"


@pytest.mark.asyncio
async def test_save_risk_policy_persists_strategy_risk_policy_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://test:test@localhost:5432/asset_allocation")
    captured: dict[str, object] = {}

    def fake_save(self, family_key, *, name, config, description="", **metadata):  # type: ignore[no-untyped-def]
        captured.update({"family": family_key, "name": name, "config": config, "description": description})
        return {"name": name, "version": 1, "description": description, "config": config}

    monkeypatch.setattr(ConfigLibraryRepository, "save_config", fake_save)

    app = create_app()
    async with get_test_client(app) as client:
        response = await client.post(
            "/api/risk-policies/",
            json={
                "name": "balanced-risk",
                "config": {
                    "policy": {
                        "scope": "strategy",
                        "stopLoss": {"thresholdPct": 8, "action": "reduce_exposure", "reductionPct": 50},
                    }
                },
            },
        )

    assert response.status_code == 200
    assert captured["family"] == "riskPolicy"
    assert captured["config"]["policy"]["stopLoss"]["thresholdPct"] == 8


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
                "config": {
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
    assert captured["metadata"]["intended_use"] == "validation"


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
                "config": {
                    "intrabarConflictPolicy": "stop_first",
                    "exits": [
                        {
                            "id": "stop",
                            "type": "stop_loss_fixed",
                            "description": "Limit single-name downside when price breaches the fixed stop.",
                            "visualKey": "stop_loss_fixed",
                            "value": 0.08,
                        },
                    ],
                },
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
            "config": {
                "intrabarConflictPolicy": "stop_first",
                "exits": [
                    {
                        "id": "stop",
                        "type": "stop_loss_fixed",
                        "description": "Limit single-name downside when price breaches the fixed stop.",
                        "visualKey": "stop_loss_fixed",
                        "value": 0.08,
                    },
                ],
            },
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
                "atrColumn": None,
                "priority": 0,
                "action": "exit_full",
                "minHoldBars": 0,
                "reference": "highest_since_entry",
                "rankThreshold": None,
            },
            {
                "id": "rank-decay-40",
                "type": "rank_decay",
                "description": "",
                "visualKey": "rank_decay",
                "scope": "position",
                "priceField": None,
                "value": None,
                "atrColumn": None,
                "priority": 1,
                "action": "exit_full",
                "minHoldBars": 0,
                "reference": None,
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
        "config": {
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
            "ruleCount": 1,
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
    assert body["ruleSet"]["config"]["exits"][0]["description"] == (
        "Release stale capital after the configured holding window."
    )
    assert body["activeRevision"]["config"]["exits"][0]["visualKey"] == "time_stop"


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
    assert "unsupported_evaluator" in codes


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
