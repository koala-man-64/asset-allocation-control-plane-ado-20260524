from __future__ import annotations

from asset_allocation_contracts.strategy import RiskPolicyConfig

from scripts.automation.seed_reusable_strategy_configs import REBALANCE_POLICIES, RISK_POLICIES, first_pass_matrix


def test_complete_risk_policy_presets_validate_against_contract() -> None:
    expected = {
        "research_observe_only",
        "paper_controlled_pilot",
        "core_diversified_long",
        "balanced_long_short",
        "liquidity_constrained_smid",
        "catalyst_event_guarded",
        "stress_de_risk_mode",
    }

    assert expected.issubset(RISK_POLICIES)
    for name in expected:
        config = RiskPolicyConfig.model_validate(RISK_POLICIES[name]["config"])
        assert config.policy.operatingMode == name
        assert config.policy.exposureLimits is not None
        assert config.policy.tradingPermissions is not None
        assert config.policy.liquidityLimits is not None
        assert config.policy.overlays is not None
        assert config.policy.dataQualityGates is not None
        assert config.policy.audit is not None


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
