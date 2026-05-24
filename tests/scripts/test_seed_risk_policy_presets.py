from __future__ import annotations

from asset_allocation_contracts.strategy import RiskPolicyConfig

from scripts.automation.seed_reusable_strategy_configs import REBALANCE_POLICIES, RISK_POLICIES, first_pass_matrix


def test_complete_risk_policy_presets_validate_against_contract() -> None:
    expected_modes = {
        "research_observe_only": "research_observe_only",
        "paper_controlled_pilot": "paper_controlled_pilot",
        "core_diversified_long": "core_diversified_long",
        "core_diversified_long_defensive_nav": "core_diversified_long",
        "balanced_long_short": "balanced_long_short",
        "market_neutral_validation": "balanced_long_short",
        "liquidity_constrained_smid": "liquidity_constrained_smid",
        "catalyst_event_guarded": "catalyst_event_guarded",
        "correlation_shock_reducer": "core_diversified_long",
        "sleeve_volatility_guard": "core_diversified_long",
        "data_quality_quarantine": "stress_de_risk_mode",
        "stress_de_risk_mode": "stress_de_risk_mode",
        "rp_research_micro_observe_only": "research_observe_only",
        "rp_paper_momentum_breakout_guarded": "paper_controlled_pilot",
        "rp_core_quality_compounder_defensive": "core_diversified_long",
        "rp_liquidity_constrained_smid_defensive": "liquidity_constrained_smid",
        "rp_catalyst_event_quarantine": "catalyst_event_guarded",
        "rp_correlation_shock_deconcentrator": "core_diversified_long",
        "rp_market_neutral_factor_tight": "balanced_long_short",
        "rp_defined_risk_options_pilot": "paper_controlled_pilot",
        "rp_sleeve_volatility_quarantine": "core_diversified_long",
        "rp_stress_reduce_only_capital_preservation": "stress_de_risk_mode",
    }

    assert set(RISK_POLICIES) == set(expected_modes)
    for name, expected_mode in expected_modes.items():
        config = RiskPolicyConfig.model_validate(RISK_POLICIES[name]["config"])
        assert config.policy.operatingMode == expected_mode
        assert config.policy.stopLoss is not None
        assert config.policy.exposureLimits is not None
        assert config.policy.tradingPermissions is not None
        assert config.policy.liquidityLimits is not None
        assert config.policy.overlays is not None
        assert config.policy.vixSpikeHalt is not None
        assert config.policy.dataQualityGates is not None
        assert config.policy.audit is not None
        assert config.policy.vixSpikeHalt.threshold == 32
        assert config.policy.vixSpikeHalt.streakBars == 2
        assert config.policy.vixSpikeHalt.cooldownBars == 2
        assert config.policy.tradingPermissions.allowLiveOrders is False
        assert config.policy.tradingPermissions.requireOrderConfirmation is True
        assert config.policy.tradingPermissions.requireDifferentApprover is True
        assert config.policy.audit.requirePolicySnapshotHash is True
        assert config.policy.audit.recordTriggeredOverlays is True
        if config.policy.strategyVolatilityTolerance is not None:
            assert config.policy.strategyVolatilityTolerance.metric in {"realized_vol_20d", "realized_vol_60d"}


def test_first_pass_matrix_uses_complete_core_risk_policy() -> None:
    rows = first_pass_matrix()

    assert rows
    assert {row["config"]["riskPolicyName"] for row in rows} == {"core_diversified_long"}
    assert len(rows) == 48
    assert {row["config"]["rebalance"] for row in rows} == {"daily", "weekly", "monthly", "quarterly"}


def test_seed_rebalance_policies_include_daily_and_weekly_configs() -> None:
    assert {"daily_last_trading_day", "weekly_last_trading_day"}.issubset(REBALANCE_POLICIES)
    assert REBALANCE_POLICIES["daily_last_trading_day"]["config"]["frequency"] == "daily"
    assert REBALANCE_POLICIES["weekly_last_trading_day"]["config"]["frequency"] == "weekly"
