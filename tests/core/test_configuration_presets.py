from __future__ import annotations

from typing import Any

import pytest

from core.configuration_presets import REBALANCE_POLICY_PRESETS, RISK_POLICY_PRESETS, UNIVERSE_PRESETS, iter_presets
from core.strategy_engine.contracts import RebalancePolicy, StrategyRiskPolicy, UniverseDefinition
from core.strategy_engine.universe import UNIVERSE_FIELD_MAP


EXPECTED_UNIVERSE_PRESET_NAMES = [
    "u01_us_liquid_core",
    "u02_us_high_capacity",
    "u03_developed_market_core",
    "u04_developed_ex_us",
    "u05_broad_live_research",
    "u06_survivorship_safe_history",
    "u07_delisted_audit",
    "u08_quality_eligible_liquid",
    "u09_defensive_quality",
    "u10_quality_drawdown_pool",
    "u11_liquid_recent_winners",
    "u12_liquid_recent_losers",
    "u13_two_sided_movers",
    "u14_low_shock_stable",
    "u15_earnings_covered",
    "u16_positive_surprise",
    "u17_negative_surprise",
    "u18_event_shock_controlled",
    "u19_sector_deconcentration",
    "u20_cyclical_participation",
]

EXPECTED_REBALANCE_POLICY_PRESET_NAMES = [
    "rp01_monthly_core_close",
    "rp02_monthly_core_next_open",
    "rp03_monthly_first_day_refresh",
    "rp04_monthly_low_turnover_quality",
    "rp05_monthly_tight_drift_control",
    "rp06_monthly_momentum_rotation",
    "rp07_monthly_capacity_sensitive",
    "rp08_monthly_event_risk_buffer",
    "rp09_monthly_tax_turnover_sensitive",
    "rp10_monthly_research_agile",
    "rp11_quarterly_core_close",
    "rp12_quarterly_core_next_open",
    "rp13_quarterly_first_day_refresh",
    "rp14_quarterly_low_turnover_quality",
    "rp15_quarterly_deep_value",
    "rp16_quarterly_capacity_sensitive",
    "rp17_quarterly_sector_rotation",
    "rp18_quarterly_defensive_control",
    "rp19_quarterly_model_validation",
    "rp20_quarterly_index_aligned",
    "rp21_daily_active_rotation",
    "rp22_weekly_core_rotation",
]

EXPECTED_RISK_POLICY_PRESET_NAMES = [
    "ncb01_strategy_soft_freeze",
    "ncb02_strategy_core_band",
    "ncb03_strategy_pilot_band",
    "ncb04_strategy_defensive_band",
    "ncb05_strategy_long_short_band",
    "ncb06_catalyst_event_guarded",
    "ncb07_strategy_stress_de_risk",
]


def _walk(value: Any):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    else:
        yield value


def test_universe_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in UNIVERSE_PRESETS]

    assert names == EXPECTED_UNIVERSE_PRESET_NAMES
    assert len(names) == 20
    assert len(set(names)) == len(names)


def test_rebalance_policy_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in REBALANCE_POLICY_PRESETS]

    assert names == EXPECTED_REBALANCE_POLICY_PRESET_NAMES
    assert len(names) == 22
    assert len(set(names)) == len(names)


def test_risk_policy_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in RISK_POLICY_PRESETS]

    assert names == EXPECTED_RISK_POLICY_PRESET_NAMES
    assert len(names) == 7
    assert len(set(names)) == len(names)


def test_universe_presets_validate_against_universe_definition() -> None:
    for preset in UNIVERSE_PRESETS:
        assert preset.family == "universe"
        assert preset.config["source"] == "postgres_gold"
        UniverseDefinition.model_validate(preset.config)


def test_rebalance_policy_presets_validate_against_rebalance_policy() -> None:
    for preset in REBALANCE_POLICY_PRESETS:
        assert preset.family == "rebalancePolicy"
        validated = RebalancePolicy.model_validate(preset.config)
        assert validated.cadence in {"daily", "weekly", "monthly", "quarterly"}
        assert validated.dayRule in {"first_trading_day", "last_trading_day"}
        assert validated.anchor in {"close", "next_open"}
    assert {preset.config["cadence"] for preset in REBALANCE_POLICY_PRESETS} >= {"daily", "weekly"}


def test_risk_policy_presets_validate_against_strategy_risk_policy() -> None:
    for preset in RISK_POLICY_PRESETS:
        assert preset.family == "riskPolicy"
        assert set(preset.config) == {"policy"}
        validated = StrategyRiskPolicy.model_validate(preset.config["policy"])
        assert validated.enabled is True
        assert validated.scope == "strategy"
        # These are reusable NAV circuit-breaker overlays, not complete operating-mode risk policies.
        assert validated.operatingMode is None
        assert validated.stopLoss is not None or validated.takeProfit is not None


def test_universe_presets_only_use_supported_fields_and_literal_values() -> None:
    supported_fields = set(UNIVERSE_FIELD_MAP)

    for preset in UNIVERSE_PRESETS:
        fields = {
            str(node["field"])
            for node in _walk(preset.config)
            if isinstance(node, dict) and node.get("kind") == "condition"
        }
        assert fields <= supported_fields
        assert not any(
            isinstance(value, str) and ("${" in value or "}" in value)
            for value in _walk(preset.config)
        ), preset.name


def test_rebalance_policy_presets_use_static_supported_values() -> None:
    required_keys = {
        "cadence",
        "dayRule",
        "anchor",
        "tradeDelayBars",
        "driftThresholdBps",
        "maxTurnoverPerRebalance",
    }
    for preset in REBALANCE_POLICY_PRESETS:
        config = preset.config
        config_keys = set(config)
        assert config_keys == required_keys or config_keys == required_keys | {"frequency"}
        assert config["cadence"] in {"daily", "weekly", "monthly", "quarterly"}
        if "frequency" in config:
            assert config["frequency"] == config["cadence"]
        assert config["dayRule"] in {"first_trading_day", "last_trading_day"}
        assert config["anchor"] in {"close", "next_open"}
        assert isinstance(config["tradeDelayBars"], int)
        assert isinstance(config["driftThresholdBps"], int)
        assert 0 <= config["maxTurnoverPerRebalance"] <= 1
        assert not any(
            isinstance(value, str) and ("${" in value or "}" in value)
            for value in _walk(config)
        ), preset.name


def test_risk_policy_presets_use_static_supported_nav_circuit_values() -> None:
    allowed_policy_keys = {"enabled", "scope", "stopLoss", "takeProfit", "reentry"}
    allowed_stop_actions = {"reduce_exposure", "liquidate", "freeze_buys"}
    allowed_take_profit_actions = {"reduce_exposure", "rebalance_to_target"}

    for preset in RISK_POLICY_PRESETS:
        policy = preset.config["policy"]
        assert set(policy) <= allowed_policy_keys
        assert policy["scope"] == "strategy"
        if "stopLoss" in policy:
            stop_loss = policy["stopLoss"]
            assert stop_loss["basis"] == f"{policy['scope']}_nav_drawdown"
            assert 0 < stop_loss["thresholdPct"] <= 100
            assert stop_loss["action"] in allowed_stop_actions
            if stop_loss["action"] == "reduce_exposure":
                assert 0 < stop_loss["reductionPct"] <= 100
        if "takeProfit" in policy:
            take_profit = policy["takeProfit"]
            assert take_profit["basis"] == f"{policy['scope']}_nav_gain"
            assert 0 < take_profit["thresholdPct"] <= 100
            assert take_profit["action"] in allowed_take_profit_actions
            if take_profit["action"] == "reduce_exposure":
                assert 0 < take_profit["reductionPct"] <= 100
        assert not any(
            isinstance(value, str) and ("${" in value or "}" in value)
            for value in _walk(policy)
        ), preset.name


def test_earnings_surprise_thresholds_are_decimal_ratios() -> None:
    thresholds: set[float] = set()
    for preset in UNIVERSE_PRESETS:
        for node in _walk(preset.config):
            if (
                isinstance(node, dict)
                and node.get("kind") == "condition"
                and node.get("field") == "earnings.surprise_pct"
                and "value" in node
            ):
                thresholds.add(float(node["value"]))

    assert {0.05, -0.05, 0.10, -0.10} <= thresholds
    assert all(abs(value) < 1 for value in thresholds)


def test_iter_presets_defaults_to_all_registered_families_and_rejects_unknown_family() -> None:
    assert iter_presets() == (*UNIVERSE_PRESETS, *REBALANCE_POLICY_PRESETS, *RISK_POLICY_PRESETS)
    assert iter_presets(["rebalancePolicy"]) == REBALANCE_POLICY_PRESETS
    assert iter_presets(["riskPolicy"]) == RISK_POLICY_PRESETS

    with pytest.raises(ValueError, match="Unknown preset configuration family"):
        iter_presets(["universe", "ranking"])
