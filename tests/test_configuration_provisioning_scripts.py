from __future__ import annotations

from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_configuration_provisioner_wrapper_resolves_dsn_and_delegates_to_python_helper() -> None:
    script = _repo_root() / "scripts" / "ops" / "provision" / "provision_configurations.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$Dsn = ""' in text
    assert "[string[]]$Family = @()" in text
    assert "POSTGRES_DSN" in text
    assert '".env", ".env.web"' in text
    assert "Import-EnvFile" in text
    assert "[Environment]::SetEnvironmentVariable" in text
    assert "$env:POSTGRES_DSN = $resolvedDsn" in text
    assert "provision_configurations.py" in text
    assert '"--family"' in text
    assert "all registered families" in text
    assert "Preset configuration provisioning failed." in text


def test_configuration_provisioner_python_helper_fails_fast_on_missing_universe_tables() -> None:
    helper = _repo_root() / "scripts" / "ops" / "provision" / "provision_configurations.py"
    text = helper.read_text(encoding="utf-8")

    assert "to_regclass" in text
    assert "core.universe_configs" in text
    assert "core.universe_config_revisions" in text
    assert "core.ranking_schemas" in text
    assert "core.ranking_schema_revisions" in text
    assert "core.strategies" in text
    assert "core.strategy_revisions" in text
    assert "core.rebalance_policy_configs" in text
    assert "core.rebalance_policy_config_revisions" in text
    assert "core.risk_policy_configs" in text
    assert "core.risk_policy_config_revisions" in text
    assert "core.exit_rule_sets" in text
    assert "core.exit_rule_set_revisions" in text
    assert "information_schema.columns" in text
    assert "config_hash" in text
    assert "published_at" in text
    assert "Postgres migrations first" in text
    assert "create_universe_config_if_missing" in text
    assert "create_ranking_schema_if_missing" in text
    assert "create_strategy_if_missing" in text
    assert "_assert_ranking_schema_factor_refs_supported" in text
    assert "universe_config_name = str(normalized_config.get(\"universeConfigName\") or \"\")" not in text
    assert "references missing universe" not in text
    assert "create_config_if_missing" in text
    assert "rankingSchema" in text
    assert "strategy" in text
    assert "rebalancePolicy" in text
    assert "riskPolicy" in text
    assert "exitRuleSet" in text


def test_configuration_provisioner_normalizes_family_order_for_dependencies() -> None:
    from scripts.ops.provision import provision_configurations as provisioner

    assert provisioner._normalize_requested_families(["rankingSchema", "universe"]) == [
        "universe",
        "rankingSchema",
    ]
    assert provisioner._normalize_requested_families(["strategy", "rankingSchema", "universe"]) == [
        "universe",
        "rankingSchema",
        "strategy",
    ]
    assert provisioner._normalize_requested_families(["strategy", "exitRuleSet", "rankingSchema", "universe"]) == [
        "universe",
        "rankingSchema",
        "exitRuleSet",
        "strategy",
    ]


def test_configuration_provisioner_defaults_to_all_registered_families(monkeypatch) -> None:
    from scripts.ops.provision import provision_configurations as provisioner

    schema_checks: list[list[str]] = []
    ranking_names: list[str] = []
    strategy_names: list[str] = []
    library_families: list[str] = []

    def fake_schema_check(_dsn: str, families: list[str]) -> None:
        schema_checks.append(families)

    def fake_universe_create(self, *, name, config, description=""):  # type: ignore[no-untyped-def]
        return {"name": name, "version": 1, "description": description, "config": config, "created": False}

    def fake_config_create(self, family_key, *, name, config, description="", **_metadata):  # type: ignore[no-untyped-def]
        library_families.append(family_key)
        return {"name": name, "version": 1, "description": description, "config": config, "created": False}

    def fake_ranking_create(self, *, name, config, description=""):  # type: ignore[no-untyped-def]
        ranking_names.append(name)
        return {"name": name, "version": 1, "description": description, "config": config, "created": False}

    def fake_strategy_create(self, *, name, config, description="", strategy_type="configured"):  # type: ignore[no-untyped-def]
        strategy_names.append(name)
        return {"name": name, "version": 1, "description": description, "config": config, "created": False}

    monkeypatch.setattr(provisioner, "_assert_family_schema_exists", fake_schema_check)
    monkeypatch.setattr(
        "core.universe_repository.UniverseRepository.create_universe_config_if_missing",
        fake_universe_create,
    )
    monkeypatch.setattr(
        "core.ranking_repository.RankingRepository.create_ranking_schema_if_missing",
        fake_ranking_create,
    )
    monkeypatch.setattr(
        "core.strategy_repository.StrategyRepository.create_strategy_if_missing",
        fake_strategy_create,
    )
    monkeypatch.setattr(
        "core.config_library_repository.ConfigLibraryRepository.create_config_if_missing",
        fake_config_create,
    )

    summary = provisioner.provision_preset_configurations("postgresql://user:pass@localhost/db")

    assert schema_checks == [["universe", "rankingSchema", "rebalancePolicy", "riskPolicy", "exitRuleSet", "strategy"]]
    assert summary["families"] == ["universe", "rankingSchema", "rebalancePolicy", "riskPolicy", "exitRuleSet", "strategy"]
    assert summary["created"] == 0
    assert summary["skipped"] == 141
    assert len(ranking_names) == 56
    assert ranking_names[0] == "benchmark_spy_identity_rank"
    assert "research_qullamaggie_qmom_breakout" in ranking_names
    assert "research_qullamaggie_qmom_high_capacity_breakout" in ranking_names
    assert "research_runner_pre_breakout_coil" in ranking_names
    assert "research_qmom_failed_breakout_short_candidates" in ranking_names
    assert "research_runner_day0_ignition" in ranking_names
    assert "research_runner_day1_survivor" in ranking_names
    assert "research_strategy_broken_growth_improving_internals" in ranking_names
    assert "research_strategy_quiet_compounders_pre_rerating" in ranking_names
    assert "research_strategy_analyst_dispersion_collapse" in ranking_names
    assert "research_strategy_ai_augmented_deep_value_proxy" in ranking_names
    assert "research_strategy_target_driven_momentum_continuation" in ranking_names
    assert "research_strategy_earnings_growth_over_price_growth" not in ranking_names
    assert "research_strategy_earnings_overreaction_mean_reversion" not in ranking_names
    assert "research_strategy_volatility_compression_expansion" not in ranking_names
    assert "research_strategy_target_price_dislocation_mean_reversion" not in ranking_names
    assert "research_strategy_liquidity_vacuum_rebound" not in ranking_names
    assert ranking_names[-1] == "research_strategy_target_driven_momentum_continuation"
    assert strategy_names == [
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
    assert library_families == ["rebalancePolicy"] * 22 + ["riskPolicy"] * 22 + ["exitRuleSet"] * 3
