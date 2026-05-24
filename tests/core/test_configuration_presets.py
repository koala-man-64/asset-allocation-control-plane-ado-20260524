from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from core.configuration_presets import (
    EXIT_RULE_SET_PRESETS,
    PROVISIONED_RANKING_SCHEMA_PRESETS,
    PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS,
    RANKING_SCHEMA_PRESETS,
    REBALANCE_POLICY_PRESETS,
    RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS,
    RISK_POLICY_PRESETS,
    STRATEGY_PRESETS,
    UNIVERSE_PRESETS,
    iter_presets,
)
from core.ranking_engine.contracts import RankingSchemaConfig
from core.ranking_engine.service import _evaluate_universe_mask, _score_rankings_dataframe
from core.strategy_engine.contracts import (
    ExitRuleSetConfig,
    RebalancePolicy,
    RiskPolicyConfig,
    StrategyConfig,
    UniverseDefinition,
)
from core.strategy_engine.universe import UNIVERSE_FIELD_MAP
from core.gold_column_lookup_catalog import expected_gold_lookup_columns


EXPECTED_UNIVERSE_PRESET_NAMES = [
    "u00_spy_benchmark",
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
    "u21_runner_pre_breakout_candidates",
    "u22_quiver_alt_data_research",
    "u23_quiver_high_liquidity_event_research",
    "u24_qmom_failed_breakout_short_candidates",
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
    "research_observe_only",
    "paper_controlled_pilot",
    "core_diversified_long",
    "core_diversified_long_defensive_nav",
    "balanced_long_short",
    "market_neutral_validation",
    "liquidity_constrained_smid",
    "catalyst_event_guarded",
    "correlation_shock_reducer",
    "sleeve_volatility_guard",
    "data_quality_quarantine",
    "stress_de_risk_mode",
    "rp_research_micro_observe_only",
    "rp_paper_momentum_breakout_guarded",
    "rp_core_quality_compounder_defensive",
    "rp_liquidity_constrained_smid_defensive",
    "rp_catalyst_event_quarantine",
    "rp_correlation_shock_deconcentrator",
    "rp_market_neutral_factor_tight",
    "rp_defined_risk_options_pilot",
    "rp_sleeve_volatility_quarantine",
    "rp_stress_reduce_only_capital_preservation",
]

EXPECTED_EXIT_RULE_SET_PRESET_NAMES = [
    "exit_research_rebalance_only",
    "exit_research_rank_decay_40",
    "exit_research_rank_decay_60",
]

EXPECTED_RANKING_SCHEMA_PRESET_NAMES = [
    "benchmark_spy_identity_rank",
    "research_quality_momentum_compounder",
    "overlay_defensive_low_vol_quality",
    "research_value_quality_blend",
    "research_deep_value_distress_watch",
    "overlay_balance_sheet_safety",
    "research_cross_sectional_momentum",
    "research_donchian_breakout",
    "research_qullamaggie_qmom_breakout",
    "research_qullamaggie_qmom_high_capacity_breakout",
    "research_runner_pre_breakout_coil",
    "research_qmom_failed_breakout_short_candidates",
    "research_runner_day0_ignition",
    "research_runner_day1_survivor",
    "research_pullback_in_uptrend",
    "research_volatility_compression_breakout",
    "research_liquid_mean_reversion",
    "research_low_drawdown_momentum",
    "research_dividend_quality_income",
    "research_free_cash_flow_value",
    "research_piotroski_deep_value",
    "research_small_cap_liquid_momentum",
    "research_mega_cap_quality_stability",
    "research_analyst_revision_momentum",
    "research_revision_breadth",
    "research_earnings_surprise_drift",
    "research_earnings_consistency",
    "overlay_earnings_risk_avoider",
    "research_high_dispersion_contrarian",
    "diagnostic_consensus_confidence",
    "overlay_liquidity_stress_avoider",
    "diagnostic_corporate_action_cleanliness",
    "research_cross_domain_regime_gated_quality_momentum",
    "research_cross_domain_analyst_earnings_confirmation",
    "research_cross_domain_dispersion_fundamental_backstop",
    "research_cross_domain_quiet_compounder_low_hype",
    "research_cross_domain_quality_value_trend_sanity",
    "overlay_cross_domain_capacity_liquid_stability",
    "research_cross_domain_contract_momentum_quality",
    "research_cross_domain_policy_spend_inflection",
    "research_quiver_alt_data_confirmation",
    "research_quiver_contract_quality",
    "research_quiver_insider_accumulation",
    "research_quiver_political_contract_convergence",
    "research_quiver_quiet_sponsorship",
    "diagnostic_quiver_crowding_risk",
    "research_quiver_innovation_sponsorship",
    "research_cross_domain_earnings_drift_macro_clearance",
    "research_cross_domain_vol_compression_before_catalyst",
    "research_cross_domain_target_dislocation_stability",
    "overlay_cross_domain_defensive_balance_sheet_risk_off",
]

EXPECTED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES = [
    "research_strategy_broken_growth_improving_internals",
    "research_strategy_quiet_compounders_pre_rerating",
    "research_strategy_analyst_dispersion_collapse",
    "research_strategy_earnings_growth_over_price_growth",
    "research_strategy_ai_augmented_deep_value_proxy",
    "research_strategy_earnings_overreaction_mean_reversion",
    "research_strategy_target_driven_momentum_continuation",
    "research_strategy_volatility_compression_expansion",
    "research_strategy_target_price_dislocation_mean_reversion",
    "research_strategy_liquidity_vacuum_rebound",
]

EXPECTED_PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES = [
    "research_strategy_broken_growth_improving_internals",
    "research_strategy_quiet_compounders_pre_rerating",
    "research_strategy_analyst_dispersion_collapse",
    "research_strategy_ai_augmented_deep_value_proxy",
    "research_strategy_target_driven_momentum_continuation",
]

EXPECTED_STRATEGY_PRESET_NAMES = [
    "benchmark_spy_buy_hold",
    "research_qullamaggie_qmom_breakout_long_strategy",
    "research_qullamaggie_qmom_capacity_long_strategy",
    "research_runner_pre_breakout_coil_long_strategy",
    "research_runner_day0_ignition_long_strategy",
    "research_runner_day1_survivor_long_strategy",
    "research_quiver_alt_data_confirmation_strategy",
    "research_quiver_contract_quality_strategy",
    "research_quiver_insider_accumulation_strategy",
    "research_quiver_political_contract_convergence_strategy",
    "research_quiver_quiet_sponsorship_strategy",
    "diagnostic_quiver_crowding_risk_strategy",
    "research_quiver_innovation_sponsorship_strategy",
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


def _all_ranking_schema_presets():
    yield from RANKING_SCHEMA_PRESETS
    yield from RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS


def _ranking_preset_config(name: str) -> dict[str, Any]:
    for preset in _all_ranking_schema_presets():
        if preset.name == name:
            return preset.config
    raise AssertionError(f"Missing ranking preset {name}")


def _universe_preset_config(name: str) -> dict[str, Any]:
    for preset in UNIVERSE_PRESETS:
        if preset.name == name:
            return preset.config
    raise AssertionError(f"Missing universe preset {name}")


def _strategy_preset_config(name: str) -> dict[str, Any]:
    for preset in STRATEGY_PRESETS:
        if preset.name == name:
            return preset.config
    raise AssertionError(f"Missing strategy preset {name}")


def _risk_policy_preset_config(name: str) -> dict[str, Any]:
    for preset in RISK_POLICY_PRESETS:
        if preset.name == name:
            return preset.config
    raise AssertionError(f"Missing risk policy preset {name}")


def _ranking_factor(config: dict[str, Any], factor_name: str) -> dict[str, Any]:
    for group in config["groups"]:
        for factor in group["factors"]:
            if factor["name"] == factor_name:
                return factor
    raise AssertionError(f"Missing ranking factor {factor_name}")


def _neutral_ranking_frame(config: dict[str, Any], symbols: list[str]) -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-05-14").date()] * len(symbols),
            "symbol": symbols,
        }
    )
    for group in config["groups"]:
        for factor in group["factors"]:
            frame[f"{factor['table']}__{factor['column']}"] = 1.0
    return frame


def test_universe_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in UNIVERSE_PRESETS]

    assert names == EXPECTED_UNIVERSE_PRESET_NAMES
    assert len(names) == 25
    assert len(set(names)) == len(names)


def test_rebalance_policy_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in REBALANCE_POLICY_PRESETS]

    assert names == EXPECTED_REBALANCE_POLICY_PRESET_NAMES
    assert len(names) == 22
    assert len(set(names)) == len(names)


def test_risk_policy_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in RISK_POLICY_PRESETS]

    assert names == EXPECTED_RISK_POLICY_PRESET_NAMES
    assert len(names) == 22
    assert len(set(names)) == len(names)


def test_exit_rule_set_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in EXIT_RULE_SET_PRESETS]

    assert names == EXPECTED_EXIT_RULE_SET_PRESET_NAMES
    assert len(names) == 3
    assert len(set(names)) == len(names)


def test_ranking_schema_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in RANKING_SCHEMA_PRESETS]

    assert names == EXPECTED_RANKING_SCHEMA_PRESET_NAMES
    assert len(names) == 51
    assert len(set(names)) == len(names)


def test_research_strategy_ranking_schema_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS]

    assert names == EXPECTED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES
    assert len(names) == 10
    assert len(set(names)) == len(names)
    assert all(name.startswith("research_strategy_") for name in names)


def test_published_research_strategy_ranking_schema_presets_match_expected_subset() -> None:
    names = [preset.name for preset in PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS]

    assert names == EXPECTED_PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES
    assert len(names) == 5
    assert len(set(names)) == len(names)


def test_strategy_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in STRATEGY_PRESETS]

    assert names == EXPECTED_STRATEGY_PRESET_NAMES
    assert len(names) == 13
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
        assert set(preset.config) <= {"policy", "regimeGate"}
        validated_config = RiskPolicyConfig.model_validate(preset.config)
        validated = validated_config.policy
        assert validated.enabled is True
        assert validated.scope in {"strategy", "sleeve"}
        assert validated.operatingMode is not None
        assert validated.stopLoss is not None
        assert validated.exposureLimits is not None
        assert validated.tradingPermissions is not None
        assert validated.liquidityLimits is not None
        assert validated.overlays is not None
        assert validated.dataQualityGates is not None
        assert validated.audit is not None
        assert validated.tradingPermissions.allowLiveOrders is False
        assert validated.tradingPermissions.requireOrderConfirmation is True
        assert validated.tradingPermissions.requireDifferentApprover is True
        assert validated.audit.requirePolicySnapshotHash is True
        assert validated.audit.recordTriggeredOverlays is True
        if validated.stopLoss.enabled:
            assert validated.stopLoss.thresholdPct == validated.exposureLimits.drawdownReducePct
        if validated.strategyVolatilityTolerance is not None:
            assert validated.strategyVolatilityTolerance.metric in {"realized_vol_20d", "realized_vol_60d"}
        if validated_config.regimeGate is not None:
            assert validated_config.regimeGate.blockedRegimes


def test_exit_rule_set_presets_validate_against_exit_rule_set_config() -> None:
    for preset in EXIT_RULE_SET_PRESETS:
        assert preset.family == "exitRuleSet"
        validated = ExitRuleSetConfig.model_validate(preset.config)
        assert validated.intrabarConflictPolicy in {"stop_first", "priority_order"}
        for rule in validated.exits:
            assert rule.type == "rank_decay"
            assert rule.action == "exit_full"
            assert rule.rankThreshold in {40, 60}
            assert rule.priority is not None


def test_ranking_schema_presets_validate_against_ranking_schema_config() -> None:
    for preset in _all_ranking_schema_presets():
        assert preset.family == "rankingSchema"
        assert "universeConfigName" not in preset.config
        validated = RankingSchemaConfig.model_validate(preset.config)
        assert validated.groups
        assert validated.overallTransforms


def test_strategy_presets_validate_against_strategy_config() -> None:
    known_universes = {preset.name for preset in UNIVERSE_PRESETS}
    known_rankings = {preset.name for preset in RANKING_SCHEMA_PRESETS}
    known_exit_rule_sets = {preset.name for preset in EXIT_RULE_SET_PRESETS}

    for preset in STRATEGY_PRESETS:
        assert preset.family == "strategy"
        validated = StrategyConfig.model_validate(preset.config)
        assert validated.universeConfigName in known_universes
        assert validated.rankingSchemaName in known_rankings
        if validated.exitRuleSetName is not None:
            assert validated.exitRuleSetName in known_exit_rule_sets
        assert validated.longOnly is True
        assert validated.costModel == "default"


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


def test_risk_policy_presets_use_static_supported_complete_control_values() -> None:
    allowed_policy_keys = {
        "enabled",
        "operatingMode",
        "scope",
        "stopLoss",
        "takeProfit",
        "reentry",
        "exposureLimits",
        "strategyVolatilityTolerance",
        "tradingPermissions",
        "liquidityLimits",
        "overlays",
        "vixSpikeHalt",
        "dataQualityGates",
        "audit",
    }
    allowed_stop_actions = {"reduce_exposure", "liquidate", "freeze_buys"}
    allowed_take_profit_actions = {"reduce_exposure", "rebalance_to_target"}
    allowed_overlay_actions = {
        "warn",
        "reduce_exposure",
        "freeze_buys",
        "block_new_orders",
        "reduce_only",
        "liquidate",
    }

    for preset in RISK_POLICY_PRESETS:
        policy = preset.config["policy"]
        assert set(policy) <= allowed_policy_keys
        assert policy["scope"] in {"strategy", "sleeve"}
        if "stopLoss" in policy:
            stop_loss = policy["stopLoss"]
            assert stop_loss["basis"] == f"{policy['scope']}_nav_drawdown"
            assert 0 < stop_loss["thresholdPct"] <= 100
            assert stop_loss["action"] in allowed_stop_actions
            if stop_loss["action"] == "reduce_exposure":
                assert 0 < stop_loss["reductionPct"] <= 100
            assert stop_loss["thresholdPct"] == policy["exposureLimits"]["drawdownReducePct"]
        if "takeProfit" in policy:
            take_profit = policy["takeProfit"]
            assert take_profit["basis"] == f"{policy['scope']}_nav_gain"
            assert 0 < take_profit["thresholdPct"] <= 100
            assert take_profit["action"] in allowed_take_profit_actions
            if take_profit["action"] == "reduce_exposure":
                assert 0 < take_profit["reductionPct"] <= 100
        assert policy["exposureLimits"]["drawdownBlockPct"] >= policy["exposureLimits"]["drawdownReducePct"]
        assert policy["exposureLimits"]["weeklyLossLimitPct"] >= policy["exposureLimits"]["dailyLossLimitPct"]
        assert policy["tradingPermissions"]["allowedSides"]
        assert policy["tradingPermissions"]["allowedAssetClasses"]
        assert policy["tradingPermissions"]["allowLiveOrders"] is False
        assert policy["tradingPermissions"]["requireOrderConfirmation"] is True
        assert policy["tradingPermissions"]["requireDifferentApprover"] is True
        if "short" in policy["tradingPermissions"]["allowedSides"]:
            assert policy["tradingPermissions"]["requireBorrowLocate"] is True
        if policy["tradingPermissions"]["optionsMode"] != "blocked":
            assert "option" in policy["tradingPermissions"]["allowedAssetClasses"]
        if policy.get("strategyVolatilityTolerance"):
            assert policy["strategyVolatilityTolerance"]["metric"] in {"realized_vol_20d", "realized_vol_60d"}
        assert policy["vixSpikeHalt"] == {"threshold": 32, "streakBars": 2, "cooldownBars": 2}
        for rules in policy["overlays"].values():
            for rule in rules:
                assert rule["action"] in allowed_overlay_actions
                assert 0 <= rule.get("cooldownBars", 0)
                if "exposureReductionPct" in rule:
                    assert 0 < rule["exposureReductionPct"] <= 100
        assert policy["dataQualityGates"]["requireSymbolIdentityLock"] is True
        assert policy["dataQualityGates"]["corporateActionPolicy"] == "freeze"
        assert policy["dataQualityGates"]["requiredAdjustmentStatuses"]
        assert policy["dataQualityGates"]["minCoveragePct"] >= 95
        assert policy["audit"]["requirePolicySnapshotHash"] is True
        assert policy["audit"]["recordTriggeredOverlays"] is True
        assert not any(
            isinstance(value, str) and ("${" in value or "}" in value)
            for value in _walk(policy)
        ), preset.name


def test_diversified_risk_policy_presets_cover_distinct_control_surfaces() -> None:
    research = _risk_policy_preset_config("rp_research_micro_observe_only")["policy"]
    momentum = _risk_policy_preset_config("rp_paper_momentum_breakout_guarded")
    core = _risk_policy_preset_config("rp_core_quality_compounder_defensive")["policy"]
    smid = _risk_policy_preset_config("rp_liquidity_constrained_smid_defensive")
    catalyst = _risk_policy_preset_config("rp_catalyst_event_quarantine")
    deconcentrator = _risk_policy_preset_config("rp_correlation_shock_deconcentrator")
    market_neutral = _risk_policy_preset_config("rp_market_neutral_factor_tight")["policy"]
    options = _risk_policy_preset_config("rp_defined_risk_options_pilot")
    sleeve = _risk_policy_preset_config("rp_sleeve_volatility_quarantine")["policy"]
    stress = _risk_policy_preset_config("rp_stress_reduce_only_capital_preservation")

    assert research["exposureLimits"]["maxGrossExposurePct"] == 40
    assert research["dataQualityGates"]["maxQuoteAgeSeconds"] == 300
    assert momentum["policy"]["strategyVolatilityTolerance"] == {
        "metric": "realized_vol_20d",
        "maxPct": 30,
    }
    assert momentum["regimeGate"] == {"blockedRegimes": ["high_volatility", "liquidity_stress"]}
    assert core["exposureLimits"]["maxCorrelatedClusterPct"] == 38
    assert core["strategyVolatilityTolerance"] == {"metric": "realized_vol_60d", "maxPct": 22}
    assert smid["policy"]["liquidityLimits"]["maxAdvParticipationPct"] == 2.5
    assert smid["regimeGate"] == {"blockedRegimes": ["liquidity_stress"]}
    assert catalyst["regimeGate"] == {"blockedRegimes": ["liquidity_stress", "unclassified"]}
    assert deconcentrator["policy"]["exposureLimits"]["maxThemePct"] == 20
    assert deconcentrator["policy"]["exposureLimits"]["maxFactorBetaAbs"] == 0.35
    assert market_neutral["exposureLimits"]["maxNetExposurePct"] == 30
    assert market_neutral["tradingPermissions"]["allowedSides"] == ["long", "short"]
    assert options["policy"]["tradingPermissions"]["allowedAssetClasses"] == ["equity", "option"]
    assert options["policy"]["tradingPermissions"]["optionsMode"] == "defined_risk_only"
    assert options["policy"]["strategyVolatilityTolerance"] == {
        "metric": "realized_vol_20d",
        "maxPct": 18,
    }
    assert sleeve["scope"] == "sleeve"
    assert sleeve["strategyVolatilityTolerance"] == {"metric": "realized_vol_20d", "maxPct": 18}
    assert stress["policy"]["tradingPermissions"]["reduceOnly"] is True
    assert stress["regimeGate"] == {"blockedRegimes": ["high_volatility", "liquidity_stress", "unclassified"]}


def test_ranking_schema_presets_use_static_supported_factor_values() -> None:
    allowed_factor_refs = {
        ("earnings_data", "beat_rate_8q"),
        ("earnings_data", "days_since_earnings"),
        ("earnings_data", "days_until_next_earnings"),
        ("earnings_data", "has_upcoming_earnings"),
        ("earnings_data", "is_earnings_day"),
        ("earnings_data", "surprise_mean_4q"),
        ("earnings_data", "surprise_pct"),
        ("earnings_data", "surprise_std_8q"),
        ("finance_data", "cash_ratio"),
        ("finance_data", "current_ratio"),
        ("finance_data", "debt_to_equity"),
        ("finance_data", "dividend_yield"),
        ("finance_data", "earnings_per_share"),
        ("finance_data", "ev_to_sales"),
        ("finance_data", "ev_to_ebitda"),
        ("finance_data", "free_cash_flow"),
        ("finance_data", "market_cap"),
        ("finance_data", "pe_ratio"),
        ("finance_data", "piotroski_f_score"),
        ("finance_data", "price_to_book"),
        ("finance_data", "price_to_cash_flow"),
        ("finance_data", "price_to_free_cash_flow"),
        ("finance_data", "price_to_sales"),
        ("finance_data", "quick_ratio"),
        ("finance_data", "return_on_assets"),
        ("finance_data", "return_on_equity"),
        ("government_signal_issuer_daily", "contract_award_count_30d"),
        ("government_signal_issuer_daily", "contract_award_count_90d"),
        ("government_signal_issuer_daily", "contract_cancellation_count_90d"),
        ("government_signal_issuer_daily", "contract_obligation_delta_usd_30d"),
        ("government_signal_issuer_daily", "contract_obligation_delta_usd_90d"),
        ("government_signal_issuer_daily", "contract_outlay_delta_usd_90d"),
        ("government_signal_issuer_daily", "contract_protest_count_90d"),
        ("government_signal_issuer_daily", "contract_termination_count_90d"),
        ("government_signal_issuer_daily", "contract_unique_awarding_agencies_90d"),
        ("quiver_congress_holdings_daily", "active_days_30d"),
        ("quiver_congress_holdings_daily", "active_days_90d"),
        ("quiver_congress_holdings_daily", "holding_count_30d"),
        ("quiver_congress_holdings_daily", "holding_count_90d"),
        ("quiver_government_contracts_daily", "award_amount_30d"),
        ("quiver_government_contracts_daily", "award_amount_90d"),
        ("quiver_government_contracts_daily", "award_count_30d"),
        ("quiver_government_contracts_daily", "award_count_90d"),
        ("quiver_government_contracts_daily", "large_award_flag_30d"),
        ("quiver_government_contracts_daily", "large_award_flag_90d"),
        ("quiver_insider_trading_daily", "buy_count_30d"),
        ("quiver_insider_trading_daily", "buy_count_90d"),
        ("quiver_insider_trading_daily", "notional_proxy_30d"),
        ("quiver_insider_trading_daily", "notional_proxy_90d"),
        ("quiver_insider_trading_daily", "sell_count_30d"),
        ("quiver_insider_trading_daily", "sell_count_90d"),
        ("quiver_institutional_holding_changes_daily", "abs_change_pct_30d"),
        ("quiver_institutional_holding_changes_daily", "abs_change_pct_90d"),
        ("quiver_institutional_holding_changes_daily", "breadth_30d"),
        ("quiver_institutional_holding_changes_daily", "breadth_90d"),
        ("quiver_institutional_holding_changes_daily", "held_normalized_30d"),
        ("quiver_institutional_holding_changes_daily", "held_normalized_90d"),
        ("quiver_institutional_holding_changes_daily", "net_change_pct_30d"),
        ("quiver_institutional_holding_changes_daily", "net_change_pct_90d"),
        ("quiver_patents_daily", "active_days_30d"),
        ("quiver_patents_daily", "active_days_90d"),
        ("quiver_patents_daily", "patent_count_30d"),
        ("quiver_patents_daily", "patent_count_90d"),
        ("quiver_political_trading_daily", "house_count_30d"),
        ("quiver_political_trading_daily", "house_count_90d"),
        ("quiver_political_trading_daily", "net_amount_proxy_30d"),
        ("quiver_political_trading_daily", "net_amount_proxy_90d"),
        ("quiver_political_trading_daily", "purchase_count_30d"),
        ("quiver_political_trading_daily", "purchase_count_90d"),
        ("quiver_political_trading_daily", "sale_count_30d"),
        ("quiver_political_trading_daily", "sale_count_90d"),
        ("quiver_political_trading_daily", "senate_count_30d"),
        ("quiver_political_trading_daily", "senate_count_90d"),
        ("quiver_wall_street_bets_daily", "active_days_30d"),
        ("quiver_wall_street_bets_daily", "active_days_90d"),
        ("quiver_wall_street_bets_daily", "mentions_30d"),
        ("quiver_wall_street_bets_daily", "mentions_90d"),
        ("market_data", "above_donchian_high_20d"),
        ("market_data", "above_sma_50"),
        ("market_data", "amihud_20d"),
        ("market_data", "amihud_z_252d"),
        ("market_data", "bb_width_20d"),
        ("market_data", "close"),
        ("market_data", "compression_score"),
        ("market_data", "crosses_above_donchian_high_20d"),
        ("market_data", "crosses_above_donchian_high_55d"),
        ("market_data", "dist_donchian_high_20d_atr"),
        ("market_data", "dividend_amount"),
        ("market_data", "dollar_volume_20d"),
        ("market_data", "dollar_volume_z_252d"),
        ("market_data", "drawdown_1y"),
        ("market_data", "fib_in_value_zone"),
        ("market_data", "gap_atr"),
        ("market_data", "is_dividend_day"),
        ("market_data", "is_split_day"),
        ("market_data", "liquidity_stress_score"),
        ("market_data", "position_in_20d_range"),
        ("market_data", "qmom_adr_pct_20d"),
        ("market_data", "qmom_breakout_close_above_20d_high"),
        ("market_data", "qmom_breakout_distance_20d_pct"),
        ("market_data", "qmom_daily_research_score"),
        ("market_data", "qmom_range_contraction_5d_20d"),
        ("market_data", "qmom_trend_filter"),
        ("market_data", "qmom_volume_ratio_1d_50d"),
        ("market_data", "range_20"),
        ("market_data", "return_1d"),
        ("market_data", "return_5d"),
        ("market_data", "return_20d"),
        ("market_data", "return_60d"),
        ("market_data", "sma_20_gt_sma_50"),
        ("market_data", "sma_50_gt_sma_200"),
        ("market_data", "split_coefficient"),
        ("market_data", "runner_base_age_days"),
        ("market_data", "runner_breakout_hold_1d"),
        ("market_data", "runner_close_location_value"),
        ("market_data", "runner_days_since_breakout"),
        ("market_data", "runner_distance_to_20d_high_pct"),
        ("market_data", "runner_distance_to_55d_high_pct"),
        ("market_data", "runner_failed_breakout_1d"),
        ("market_data", "runner_range_expansion_atr"),
        ("market_data", "runner_volume_dryup_10d_50d"),
        ("market_data", "sr_in_support_1_zone"),
        ("market_data", "sr_support_1_dist_atr"),
        ("market_data", "sr_support_1_strength"),
        ("market_data", "trend_50_200"),
        ("market_data", "true_range"),
        ("market_data", "vol_20d"),
        ("market_data", "vol_60d"),
        ("market_data", "volume_pct_rank_252d"),
        ("market_data", "volume_z_20d"),
        ("price_target_data", "disp_abs"),
        ("price_target_data", "disp_norm"),
        ("price_target_data", "disp_norm_change_30d"),
        ("price_target_data", "disp_std_norm"),
        ("price_target_data", "disp_z"),
        ("price_target_data", "rev_intensity"),
        ("price_target_data", "rev_net"),
        ("price_target_data", "rev_ratio"),
        ("price_target_data", "tp_cnt_est"),
        ("price_target_data", "tp_cnt_est_rev_down"),
        ("price_target_data", "tp_cnt_est_rev_up"),
        ("price_target_data", "tp_mean_change_30d"),
        ("price_target_data", "tp_mean_slope_90d"),
    }
    allowed_transform_types = {
        "percentile_rank",
        "zscore",
        "minmax",
        "clip",
        "winsorize",
        "coalesce",
        "log1p",
        "negate",
        "abs",
    }

    for preset in _all_ranking_schema_presets():
        config = preset.config
        assert set(config) == {"groups", "overallTransforms"}
        for group in config["groups"]:
            assert group["weight"] > 0
            for factor in group["factors"]:
                assert (factor["table"], factor["column"]) in allowed_factor_refs
                assert factor["direction"] in {"asc", "desc"}
                assert factor["missingValuePolicy"] in {"exclude", "zero"}
                assert factor["weight"] > 0
        transforms = [
            node
            for node in _walk(config)
            if isinstance(node, dict) and set(node) == {"type", "params"}
        ]
        assert transforms
        assert {transform["type"] for transform in transforms} <= allowed_transform_types
        assert not any(
            isinstance(value, str) and ("${" in value or "}" in value)
            for value in _walk(config)
        ), preset.name


def test_ranking_schema_factor_refs_exist_in_gold_lookup_catalog() -> None:
    supported_columns = expected_gold_lookup_columns()
    missing = sorted(
        f"{factor['table']}.{factor['column']}"
        for preset in _all_ranking_schema_presets()
        for group in preset.config["groups"]
        for factor in group["factors"]
        if factor["column"] not in supported_columns.get(factor["table"], ())
    )

    assert missing == []


def test_spy_benchmark_presets_define_single_symbol_buy_hold_baseline() -> None:
    universe = UniverseDefinition.model_validate(_universe_preset_config("u00_spy_benchmark"))
    ranking = RankingSchemaConfig.model_validate(_ranking_preset_config("benchmark_spy_identity_rank"))
    strategy = StrategyConfig.model_validate(_strategy_preset_config("benchmark_spy_buy_hold"))
    symbol_field = UNIVERSE_FIELD_MAP["security.symbol"]

    clause = universe.root.clauses[0]
    assert clause.field == "security.symbol"
    assert clause.operator == "eq"
    assert clause.value == "SPY"
    assert symbol_field.schema == "core"
    assert symbol_field.table == "symbols"
    assert symbol_field.column == "symbol"
    assert [(factor.table, factor.column) for group in ranking.groups for factor in group.factors] == [
        ("market_data", "close")
    ]
    assert strategy.universeConfigName == "u00_spy_benchmark"
    assert strategy.rankingSchemaName == "benchmark_spy_identity_rank"
    assert strategy.topN == 1
    assert strategy.longOnly is True
    assert strategy.rebalance == "monthly"
    assert strategy.lookbackWindow == 1
    assert strategy.holdingPeriod == 252
    assert strategy.costModel == "default"
    assert strategy.intrabarConflictPolicy == "stop_first"
    assert strategy.exits == []


def test_ranking_schema_presets_avoid_ascending_log_clip_and_abs_transform_traps() -> None:
    unsafe_after_engine_ascending = {"abs", "clip", "log1p"}

    offenders = []
    for preset in _all_ranking_schema_presets():
        for group in preset.config["groups"]:
            for factor in group["factors"]:
                if factor["direction"] != "asc":
                    continue
                transform_types = {transform["type"] for transform in factor["transforms"]}
                blocked = sorted(transform_types & unsafe_after_engine_ascending)
                if blocked:
                    offenders.append(f"{preset.name}.{factor['name']}:{','.join(blocked)}")

    assert offenders == []


def test_quiver_quiet_sponsorship_ranks_low_wsb_attention_higher() -> None:
    config = _ranking_preset_config("research_quiver_quiet_sponsorship")
    schema = RankingSchemaConfig.model_validate(config)
    frame = _neutral_ranking_frame(config, ["QUIET", "LOUD"])
    frame.loc[frame["symbol"] == "QUIET", "quiver_wall_street_bets_daily__mentions_30d"] = 1
    frame.loc[frame["symbol"] == "QUIET", "quiver_wall_street_bets_daily__mentions_90d"] = 3
    frame.loc[frame["symbol"] == "QUIET", "quiver_wall_street_bets_daily__active_days_90d"] = 1
    frame.loc[frame["symbol"] == "LOUD", "quiver_wall_street_bets_daily__mentions_30d"] = 1200
    frame.loc[frame["symbol"] == "LOUD", "quiver_wall_street_bets_daily__mentions_90d"] = 5000
    frame.loc[frame["symbol"] == "LOUD", "quiver_wall_street_bets_daily__active_days_90d"] = 60

    ranked = _score_rankings_dataframe(frame, schema)

    assert ranked.iloc[0]["symbol"] == "QUIET"
    assert ranked.iloc[0]["rank"] == 1


def test_quiver_crowding_risk_ranks_high_wsb_and_liquidity_stress_higher() -> None:
    config = _ranking_preset_config("diagnostic_quiver_crowding_risk")
    schema = RankingSchemaConfig.model_validate(config)
    frame = _neutral_ranking_frame(config, ["RISK", "CALM"])
    frame.loc[frame["symbol"] == "RISK", "quiver_wall_street_bets_daily__mentions_30d"] = 2500
    frame.loc[frame["symbol"] == "RISK", "quiver_wall_street_bets_daily__mentions_90d"] = 9000
    frame.loc[frame["symbol"] == "RISK", "quiver_wall_street_bets_daily__active_days_30d"] = 25
    frame.loc[frame["symbol"] == "RISK", "market_data__liquidity_stress_score"] = 0.95
    frame.loc[frame["symbol"] == "RISK", "market_data__amihud_z_252d"] = 3.0
    frame.loc[frame["symbol"] == "RISK", "market_data__dollar_volume_20d"] = 15_000_000
    frame.loc[frame["symbol"] == "CALM", "quiver_wall_street_bets_daily__mentions_30d"] = 4
    frame.loc[frame["symbol"] == "CALM", "quiver_wall_street_bets_daily__mentions_90d"] = 10
    frame.loc[frame["symbol"] == "CALM", "quiver_wall_street_bets_daily__active_days_30d"] = 2
    frame.loc[frame["symbol"] == "CALM", "market_data__liquidity_stress_score"] = 0.05
    frame.loc[frame["symbol"] == "CALM", "market_data__amihud_z_252d"] = -0.5
    frame.loc[frame["symbol"] == "CALM", "market_data__dollar_volume_20d"] = 300_000_000

    ranked = _score_rankings_dataframe(frame, schema)

    assert ranked.iloc[0]["symbol"] == "RISK"
    assert ranked.iloc[0]["rank"] == 1


def test_quiver_political_convergence_drops_rows_without_political_fields() -> None:
    config = _ranking_preset_config("research_quiver_political_contract_convergence")
    schema = RankingSchemaConfig.model_validate(config)
    frame = _neutral_ranking_frame(config, ["HASCONTRACT", "HASLIQUIDITY"])
    political_columns = [
        f"{factor['table']}__{factor['column']}"
        for group in config["groups"]
        for factor in group["factors"]
        if factor["table"] == "quiver_political_trading_daily"
    ]
    frame[political_columns] = pd.NA

    ranked = _score_rankings_dataframe(frame, schema)

    assert ranked.empty


def test_pullback_support_distance_scores_nearer_support_higher() -> None:
    config = _ranking_preset_config("research_pullback_in_uptrend")
    factor = _ranking_factor(config, "sr_support_1_dist_atr")

    assert factor["direction"] == "desc"
    assert [transform["type"] for transform in factor["transforms"]] == ["abs", "minmax", "negate"]


def test_corporate_action_cleanliness_does_not_score_amounts_after_ascending_negation() -> None:
    config = _ranking_preset_config("diagnostic_corporate_action_cleanliness")
    flag_group = next(group for group in config["groups"] if group["name"] == "corporate_action_flags")

    assert {factor["name"] for factor in flag_group["factors"]} == {"is_split_day", "is_dividend_day"}


def test_qullamaggie_qmom_preset_uses_atomic_research_fields_not_composite_signal() -> None:
    config = _ranking_preset_config("research_qullamaggie_qmom_breakout")
    factor_names = {
        factor["name"]
        for group in config["groups"]
        for factor in group["factors"]
    }

    assert "qmom_daily_research_score" not in factor_names
    assert {
        "qmom_breakout_close_above_20d_high",
        "qmom_breakout_distance_20d_pct",
        "qmom_range_contraction_5d_20d",
        "qmom_trend_filter",
        "qmom_volume_ratio_1d_50d",
        "qmom_adr_pct_20d",
    } <= factor_names


def test_qullamaggie_high_capacity_variant_reuses_qmom_fields_with_capacity_universe() -> None:
    broad = _ranking_preset_config("research_qullamaggie_qmom_breakout")
    capacity = _ranking_preset_config("research_qullamaggie_qmom_high_capacity_breakout")

    assert "universeConfigName" not in broad
    assert "universeConfigName" not in capacity
    assert capacity["groups"] == broad["groups"]


def test_qmom_strategy_variations_compose_reusable_component_configs() -> None:
    expected_refs = {
        "research_qullamaggie_qmom_breakout_long_strategy": {
            "universe": "u01_us_liquid_core",
            "ranking": "research_qullamaggie_qmom_breakout",
            "rebalance": "rp22_weekly_core_rotation",
            "riskPolicy": "research_observe_only",
            "exitPolicy": "exit_research_rank_decay_40",
        },
        "research_qullamaggie_qmom_capacity_long_strategy": {
            "universe": "u02_us_high_capacity",
            "ranking": "research_qullamaggie_qmom_high_capacity_breakout",
            "rebalance": "rp07_monthly_capacity_sensitive",
            "riskPolicy": "research_observe_only",
            "exitPolicy": "exit_research_rank_decay_40",
        },
        "research_runner_pre_breakout_coil_long_strategy": {
            "universe": "u21_runner_pre_breakout_candidates",
            "ranking": "research_runner_pre_breakout_coil",
            "rebalance": "rp21_daily_active_rotation",
            "riskPolicy": "research_observe_only",
            "exitPolicy": "exit_research_rank_decay_40",
        },
        "research_runner_day0_ignition_long_strategy": {
            "universe": "u01_us_liquid_core",
            "ranking": "research_runner_day0_ignition",
            "rebalance": "rp21_daily_active_rotation",
            "riskPolicy": "research_observe_only",
            "exitPolicy": "exit_research_rank_decay_40",
        },
        "research_runner_day1_survivor_long_strategy": {
            "universe": "u01_us_liquid_core",
            "ranking": "research_runner_day1_survivor",
            "rebalance": "rp22_weekly_core_rotation",
            "riskPolicy": "research_observe_only",
            "exitPolicy": "exit_research_rank_decay_60",
        },
    }

    for strategy_name, refs in expected_refs.items():
        config = _strategy_preset_config(strategy_name)

        assert config["longOnly"] is True
        assert {
            family: ref["name"]
            for family, ref in config["componentRefs"].items()
        } == refs
        assert config["universeConfigName"] == refs["universe"]
        assert config["rankingSchemaName"] == refs["ranking"]
        assert config["riskPolicyName"] == refs["riskPolicy"]
        assert config["exitRuleSetName"] == refs["exitPolicy"]


def test_qmom_failed_breakout_short_candidates_stay_ranking_only_until_contract_supports_shorts() -> None:
    universe = UniverseDefinition.model_validate(_universe_preset_config("u24_qmom_failed_breakout_short_candidates"))
    ranking = _ranking_preset_config("research_qmom_failed_breakout_short_candidates")
    factor_names = {
        factor["name"]
        for group in ranking["groups"]
        for factor in group["factors"]
    }

    assert "universeConfigName" not in ranking
    assert any(
        clause.field == "runner.failed_breakout_1d" and clause.operator == "eq" and clause.value == 1
        for clause in universe.root.clauses
    )
    assert {
        "runner_failed_breakout_1d",
        "runner_breakout_hold_1d",
        "runner_days_since_breakout",
        "qmom_breakout_distance_20d_pct",
        "qmom_volume_ratio_1d_50d",
    } <= factor_names
    assert not any("short" in preset.name for preset in STRATEGY_PRESETS)


@pytest.mark.parametrize(
    ("preset_name", "required_factors"),
    [
        (
            "research_runner_pre_breakout_coil",
            {
                "runner_distance_to_20d_high_pct",
                "runner_distance_to_55d_high_pct",
                "runner_base_age_days",
                "runner_volume_dryup_10d_50d",
                "qmom_breakout_close_above_20d_high",
            },
        ),
        (
            "research_runner_day0_ignition",
            {
                "qmom_breakout_close_above_20d_high",
                "runner_range_expansion_atr",
                "runner_close_location_value",
                "qmom_volume_ratio_1d_50d",
            },
        ),
        (
            "research_runner_day1_survivor",
            {
                "runner_breakout_hold_1d",
                "runner_failed_breakout_1d",
                "runner_days_since_breakout",
                "runner_close_location_value",
            },
        ),
    ],
)
def test_runner_discovery_presets_use_governed_daily_fields(preset_name: str, required_factors: set[str]) -> None:
    config = _ranking_preset_config(preset_name)
    factor_names = {
        factor["name"]
        for group in config["groups"]
        for factor in group["factors"]
    }

    assert required_factors <= factor_names
    assert "qmom_daily_research_score" not in factor_names


def test_runner_pre_breakout_coil_scores_proximity_without_rewarding_breakouts() -> None:
    config = _ranking_preset_config("research_runner_pre_breakout_coil")
    distance_20d = _ranking_factor(config, "runner_distance_to_20d_high_pct")
    distance_55d = _ranking_factor(config, "runner_distance_to_55d_high_pct")
    breakout_flag = _ranking_factor(config, "qmom_breakout_close_above_20d_high")

    assert "universeConfigName" not in config
    assert [transform["type"] for transform in distance_20d["transforms"]] == ["abs", "minmax", "negate"]
    assert [transform["type"] for transform in distance_55d["transforms"]] == ["abs", "minmax", "negate"]
    assert breakout_flag["direction"] == "asc"


def test_runner_pre_breakout_universe_excludes_tiny_breakout_rows() -> None:
    universe = UniverseDefinition.model_validate(_universe_preset_config("u21_runner_pre_breakout_candidates"))
    candidates = pd.DataFrame(
        {
            "symbol": ["COIL", "TINY"],
            "market_data__date": [pd.Timestamp("2026-05-14").date(), pd.Timestamp("2026-05-14").date()],
            "market_data__close": [9.95, 10.01],
            "market_data__dollar_volume_20d": [8_000_000.0, 8_000_000.0],
            "market_data__qmom_breakout_close_above_20d_high": [0, 1],
            "market_data__runner_distance_to_20d_high_pct": [-0.005, 0.001],
            "market_data__runner_distance_to_55d_high_pct": [-0.02, -0.02],
            "market_data__runner_base_age_days": [22, 22],
            "market_data__runner_volume_dryup_10d_50d": [0.5, 0.5],
            "symbols__status": [True, True],
            "symbols__sector": ["Technology", "Technology"],
            "symbols__delisting_date": [pd.NaT, pd.NaT],
            "symbols__country": ["US", "US"],
        }
    )

    mask = _evaluate_universe_mask(candidates, universe.root)

    assert candidates.loc[mask, "symbol"].tolist() == ["COIL"]


def test_runner_pre_breakout_coil_ranks_near_below_high_above_extended_breakout() -> None:
    schema = RankingSchemaConfig.model_validate(_ranking_preset_config("research_runner_pre_breakout_coil"))
    ranked = _score_rankings_dataframe(
        pd.DataFrame(
            {
                "date": [pd.Timestamp("2026-05-14").date(), pd.Timestamp("2026-05-14").date()],
                "symbol": ["COIL", "EXTD"],
                "market_data__runner_distance_to_20d_high_pct": [-0.01, 0.2],
                "market_data__runner_distance_to_55d_high_pct": [-0.02, 0.22],
                "market_data__qmom_breakout_close_above_20d_high": [0, 1],
                "market_data__runner_base_age_days": [30, 30],
                "market_data__runner_volume_dryup_10d_50d": [0.45, 0.45],
                "market_data__qmom_range_contraction_5d_20d": [0.4, 0.4],
                "market_data__return_60d": [0.5, 0.5],
                "market_data__qmom_trend_filter": [1, 1],
                "market_data__dollar_volume_20d": [20_000_000.0, 20_000_000.0],
                "market_data__liquidity_stress_score": [0.1, 0.1],
            }
        ),
        schema,
    )

    assert ranked.iloc[0]["symbol"] == "COIL"
    assert ranked.iloc[0]["rank"] == 1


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
    assert iter_presets() == (
        *UNIVERSE_PRESETS,
        *PROVISIONED_RANKING_SCHEMA_PRESETS,
        *REBALANCE_POLICY_PRESETS,
        *RISK_POLICY_PRESETS,
        *EXIT_RULE_SET_PRESETS,
        *STRATEGY_PRESETS,
    )
    assert iter_presets(["rankingSchema"]) == PROVISIONED_RANKING_SCHEMA_PRESETS
    assert iter_presets(["strategy"]) == STRATEGY_PRESETS
    assert iter_presets(["rebalancePolicy"]) == REBALANCE_POLICY_PRESETS
    assert iter_presets(["riskPolicy"]) == RISK_POLICY_PRESETS
    assert iter_presets(["exitRuleSet"]) == EXIT_RULE_SET_PRESETS
    provisioned_research_strategy_names = {
        preset.name
        for preset in iter_presets(["rankingSchema"])
        if preset.name.startswith("research_strategy_")
    }
    assert provisioned_research_strategy_names == set(EXPECTED_PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES)
    assert not {
        "research_strategy_earnings_growth_over_price_growth",
        "research_strategy_earnings_overreaction_mean_reversion",
        "research_strategy_volatility_compression_expansion",
        "research_strategy_target_price_dislocation_mean_reversion",
        "research_strategy_liquidity_vacuum_rebound",
    } & provisioned_research_strategy_names

    with pytest.raises(ValueError, match="Unknown preset configuration family"):
        iter_presets(["universe", "ranking"])
