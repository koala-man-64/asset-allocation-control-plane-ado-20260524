from __future__ import annotations

from collections import defaultdict
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_migration_number_duplicates_are_known_legacy_only() -> None:
    migrations_dir = _repo_root() / "deploy" / "sql" / "postgres" / "migrations"
    grouped: dict[str, list[str]] = defaultdict(list)
    for path in sorted(migrations_dir.glob("*.sql")):
        prefix = path.name.split("_", 1)[0]
        grouped[prefix].append(path.name)

    duplicates = {prefix: names for prefix, names in grouped.items() if len(names) > 1}

    assert duplicates == {
        "0039": [
            "0039_government_signals.sql",
            "0039_portfolio_workspace.sql",
            "0039_symbol_enrichment.sql",
        ],
        "0040": [
            "0040_add_gold_market_corporate_action_columns.sql",
            "0040_intraday_monitor.sql",
        ],
        "0043": [
            "0043_add_gold_market_liquidity_features.sql",
            "0043_broker_account_configuration.sql",
            "0043_portfolio_notional_allocations.sql",
            "0043_portfolio_schedule_fields.sql",
        ],
        "0044": [
            "0044_intraday_watchlist_events.sql",
            "0044_notifications.sql",
        ],
        "0045": [
            "0045_backtest_policy_events.sql",
            "0045_strategy_risk_profiles.sql",
        ],
        "0047": [
            "0047_reusable_rebalance_policy_configs.sql",
            "0047_strategy_publication_reconcile.sql",
        ],
        "0064": [
            "0064_generated_strategy_provenance.sql",
            "0064_intraday_watchlist_symbol_removal_events.sql",
        ],
    }


def test_move_public_tables_to_core_handles_prior_public_symbols_shape() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0016_move_public_tables_to_core.sql"
    text = migration.read_text(encoding="utf-8")

    assert "IF to_regclass('public.symbols') IS NOT NULL THEN" in text, (
        "0016 must only move public.symbols when the prior table still exists"
    )
    assert "information_schema.columns" in text, (
        "0016 must inspect prior public.symbols columns before referencing them"
    )
    assert "column_name = 'source_alpha_vantage'" in text, "0016 must detect the prior source_alpha_vantage column"
    assert "column_name = 'source_alphavantage'" in text, (
        "0016 must tolerate environments where source_alphavantage exists instead"
    )
    assert "EXECUTE format($symbols_move$" in text, (
        "0016 must build the public.symbols move dynamically to avoid invalid column references"
    )
    assert "COALESCE(source_alpha_vantage, source_alphavantage, FALSE)" not in text, (
        "0016 must not statically reference both previous source columns in the SELECT list"
    )


def test_regime_monitor_seed_uses_canonical_v2_semantics() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0026_regime_monitor.sql"
    text = migration.read_text(encoding="utf-8")

    assert '"highVolEnterThreshold": 28.0' in text
    assert '"highVolExitThreshold": 28.0' in text
    assert '"highVolExitThreshold": 25.0' not in text


def test_apply_postgres_migrations_streams_file_inputs_to_docker_psql() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "data" / "apply_postgres_migrations.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[Alias("MigrationsDir")]' in text, (
        "apply_postgres_migrations must keep the MigrationsDir alias used by provisioning scripts"
    )
    assert '$Dsn = Get-EnvValue -Path (Join-Path $RepoRoot ".env") -Key "POSTGRES_DSN"' in text, (
        "apply_postgres_migrations must load POSTGRES_DSN from .env when the process env is empty"
    )
    assert "[string[]]$Only = @()" in text
    assert '[string]$From = ""' in text
    assert '[string]$To = ""' in text
    assert "[switch]$DryRun" in text
    assert "[switch]$BaselineExisting" in text
    assert "function Invoke-NativeCommandCapture" in text
    assert "1> $stdoutPath 2> $stderrPath" in text
    assert '$ErrorActionPreference = "Continue"' in text
    assert "Windows PowerShell turns native stderr into ErrorRecords" in text
    assert "function Format-NativeCommandOutput" in text
    assert "CREATE TABLE IF NOT EXISTS core.schema_migrations" in text
    assert "checksum_sha256 TEXT NOT NULL" in text
    assert "Use either -Only or -From/-To, not both." in text
    assert "Migration selector '$Selector' is ambiguous." in text
    assert "No migration matched selector '$Selector'." in text
    assert '$action = if ($BaselineExisting) { "Would baseline" } else { "Would apply" }' in text
    assert 'Write-Host "$action migration $($migration.Name)"' in text
    assert "Skipping already $($entry.Status) migration" in text
    assert "Applied migration '$($migration.Name)' checksum changed." in text
    assert "Cannot baseline existing database because required schema objects are missing" in text
    assert "[System.IO.Path]::IsPathRooted($Path)" in text, (
        "apply_postgres_migrations must accept absolute migration directories from callers"
    )
    assert '$dockerArgs += "-f"' in text, "apply_postgres_migrations must preserve -f when rewriting Docker psql args"
    assert '$dockerArgs += "-"' in text, "apply_postgres_migrations must rewrite Docker file inputs to stdin"
    assert 'Invoke-NativeCommandCapture -Command "docker" -Arguments $dockerArgs -InputPath $dockerStdinPath' in text, (
        "apply_postgres_migrations must stream migration SQL into dockerized psql"
    )
    assert "2>&1" not in text, "apply_postgres_migrations must not redirect psql stderr into PowerShell's error stream"
    assert "return @($result.Stdout)" in text, (
        "apply_postgres_migrations queries must ignore benign psql notices on stderr"
    )
    assert text.count("if ($result.ExitCode -ne 0)") >= 3, (
        "apply_postgres_migrations must fail fast on native and Dockerized psql failures"
    )
    assert 'throw "psql failed for migration $Path with exit code $($result.ExitCode).' in text


def test_kalshi_account_snapshot_migration_is_provider_native_and_idempotent() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0055_kalshi_account_snapshots.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.kalshi_account_snapshots" in text
    assert "snapshot_payload jsonb NOT NULL" in text
    assert "provider_environment text NOT NULL CHECK (provider_environment IN ('demo', 'live'))" in text
    assert "subaccount integer NOT NULL CHECK (subaccount BETWEEN 0 AND 32)" in text
    assert "PRIMARY KEY REFERENCES core.trade_accounts" in text
    assert "ON core.kalshi_account_snapshots USING gin (snapshot_payload)" in text
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.kalshi_account_snapshots" in text


def test_intraday_on_demand_refresh_migration_adds_config_table_and_trigger_kind() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0056_intraday_on_demand_refresh.sql"
    text = migration.read_text(encoding="utf-8")

    assert "core.intraday_on_demand_symbols" in text
    assert "PRIMARY KEY REFERENCES core.symbols(symbol)" in text
    assert "'on_demand'" in text
    assert "idx_core_intraday_refresh_batches_symbols_gin" in text
    assert "On-demand intraday refresh" in text


def test_intraday_refresh_domains_migration_scopes_watchlists_status_and_claims() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0062_intraday_refresh_domains.sql"
    text = migration.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS refresh_domains jsonb" in text
    assert "chk_core_intraday_watchlists_refresh_domains" in text
    assert "ADD COLUMN IF NOT EXISTS domain text NOT NULL DEFAULT 'market'" in text
    assert "last_successful_refresh_at" in text
    assert "PRIMARY KEY (watchlist_id, domain, symbol)" in text
    assert "idx_core_intraday_refresh_batches_status_domain_created" in text


def test_drop_ranking_schema_universe_config_name_migration_is_scoped_jsonb_cleanup() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root
        / "deploy"
        / "sql"
        / "postgres"
        / "migrations"
        / "0063_drop_ranking_schema_universe_config_name.sql"
    )
    text = migration.read_text(encoding="utf-8")

    assert "BEGIN;" in text
    assert "COMMIT;" in text
    assert "UPDATE core.ranking_schemas" in text
    assert "UPDATE core.ranking_schema_revisions" in text
    assert "config = config - 'universeConfigName'" in text
    assert "config ? 'universeConfigName'" in text
    assert "UPDATE core.strategies" not in text
    assert "UPDATE core.strategy_revisions" not in text


def test_generated_strategy_provenance_migration_enforces_one_record_per_revision() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root
        / "deploy"
        / "sql"
        / "postgres"
        / "migrations"
        / "0064_generated_strategy_provenance.sql"
    )
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.generated_strategy_provenance" in text
    assert "generation_request_id TEXT NOT NULL" in text
    assert "prompt_fingerprint TEXT NOT NULL" in text
    assert "prompt_summary TEXT NOT NULL" in text
    assert "source_context JSONB NOT NULL DEFAULT '[]'::jsonb" in text
    assert "output_fingerprint TEXT NOT NULL" in text
    assert "assumptions JSONB NOT NULL DEFAULT '[]'::jsonb" in text
    assert "warnings JSONB NOT NULL DEFAULT '[]'::jsonb" in text
    assert "unresolved_requirements JSONB NOT NULL DEFAULT '[]'::jsonb" in text
    assert "FOREIGN KEY (strategy_name, strategy_version)" in text
    assert "REFERENCES core.strategy_revisions(strategy_name, version)" in text
    assert "UNIQUE (strategy_name, strategy_version)" in text
    assert "idx_core_generated_strategy_provenance_generation_request" in text


def test_gold_sync_migration_rebuilds_incompatible_gold_tables_without_backup_renames() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0019_gold_postgres_sync.sql"
    text = migration.read_text(encoding="utf-8")

    assert "DROP TABLE gold.market_data;" in text
    assert "DROP TABLE gold.finance_data;" in text
    assert "DROP TABLE gold.earnings_data;" in text
    assert "DROP TABLE gold.price_target_data;" in text
    assert "ALTER TABLE gold.market_data RENAME TO" not in text
    assert "_0006" not in text


def test_cleanup_migration_drops_noncanonical_gold_tables() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0029_drop_noncanonical_gold_tables.sql"
    text = migration.read_text(encoding="utf-8")

    assert "FROM pg_tables" not in text
    assert "JOIN pg_namespace n" in text
    assert "n.nspname = 'gold'" in text
    assert "c.relname NOT IN (" in text
    assert "'government_signal_congress_events'" in text
    assert "'government_signal_contract_events'" in text
    assert "'government_signal_issuer_daily'" in text
    assert "'government_signal_agency_daily'" in text
    assert "'government_signal_alerts'" in text
    assert "'column_lookup'" in text
    assert "'regime_macro_inputs_daily'" in text
    assert "pg_depend" in text
    assert "pg_rewrite" in text
    assert "DROP VIEW IF EXISTS %I.%I" in text
    assert "DROP MATERIALIZED VIEW IF EXISTS %I.%I" in text
    assert "DROP TABLE IF EXISTS gold.%I" in text
    assert "CASCADE" not in text


def test_drop_forward_pe_migration_rebuilds_finance_view_before_column_drop() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0028_drop_forward_pe_from_gold_finance.sql"
    text = migration.read_text(encoding="utf-8")

    assert "DROP VIEW IF EXISTS gold.finance_data_by_date;" in text
    assert "ALTER TABLE IF EXISTS gold.finance_data" in text
    assert "DROP COLUMN IF EXISTS forward_pe;" in text
    assert "CREATE OR REPLACE VIEW gold.finance_data_by_date AS" in text
    assert "SELECT * FROM gold.finance_data;" in text
    assert "GRANT SELECT ON TABLE gold.finance_data_by_date TO backtest_service;" in text


def test_alpha_vantage_source_unification_migration_drops_legacy_alias_column() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0030_unify_alpha_vantage_symbol_source.sql"
    text = migration.read_text(encoding="utf-8")

    assert "ALTER TABLE core.symbols ADD COLUMN IF NOT EXISTS source_alpha_vantage BOOLEAN;" in text
    assert "column_name = 'source_alphavantage'" in text
    assert "COALESCE(source_alpha_vantage, source_alphavantage, FALSE)" in text
    assert "DROP COLUMN source_alphavantage" in text


def test_remove_core_symbols_status_migration_drops_redundant_column() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0061_remove_core_symbols_status.sql"
    text = migration.read_text(encoding="utf-8")

    assert "p.listing_status_norm AS status" in text
    assert "DROP INDEX IF EXISTS core.idx_core_symbols_status" in text
    assert "ALTER TABLE IF EXISTS core.symbols DROP COLUMN IF EXISTS status" in text
    assert "ALTER TABLE IF EXISTS public.symbols DROP COLUMN IF EXISTS status" in text


def test_gold_column_lookup_migration_defines_constraints_and_indexes() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0031_gold_column_lookup.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS gold.column_lookup" in text
    assert "PRIMARY KEY (schema_name, table_name, column_name)" in text
    assert "CHECK (schema_name = 'gold')" in text
    assert "calculation_type IN ('source', 'derived_sql', 'derived_python', 'external', 'manual')" in text
    assert "status IN ('draft', 'reviewed', 'approved')" in text
    assert "idx_gold_column_lookup_schema_table" in text
    assert "idx_gold_column_lookup_status" in text
    assert "USING GIN (calculation_dependencies)" in text


def test_add_gold_finance_ratio_columns_migration_rebuilds_view_and_adds_ratio_columns() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0033_add_gold_finance_ratio_columns.sql"
    text = migration.read_text(encoding="utf-8")

    assert "DROP VIEW IF EXISTS gold.finance_data_by_date;" in text
    assert "ALTER TABLE IF EXISTS gold.finance_data" in text
    assert "ADD COLUMN IF NOT EXISTS price_to_book DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS current_ratio DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS free_cash_flow DOUBLE PRECISION" in text
    assert "CREATE OR REPLACE VIEW gold.finance_data_by_date AS" in text
    assert "SELECT * FROM gold.finance_data;" in text
    assert "GRANT SELECT ON TABLE gold.finance_data_by_date TO backtest_service;" in text


def test_backtest_results_cutover_migration_creates_result_tables_and_drops_legacy_columns() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0034_backtest_results_postgres_cutover.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.backtest_run_summary" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_timeseries" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_rolling_metrics" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_trades" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_selection_trace" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_regime_trace" in text
    assert "ADD COLUMN IF NOT EXISTS results_ready_at TIMESTAMPTZ" in text
    assert "ADD COLUMN IF NOT EXISTS results_schema_version SMALLINT NOT NULL DEFAULT 1" in text
    assert "period_return DOUBLE PRECISION" in text
    assert "window_periods INTEGER" in text
    assert "ALTER TABLE core.backtest_timeseries" in text
    assert "ALTER TABLE core.backtest_rolling_metrics" in text
    assert "DROP COLUMN IF EXISTS summary_json" in text
    assert "DROP COLUMN IF EXISTS artifact_manifest_path" in text
    assert "DROP COLUMN IF EXISTS output_dir" in text
    assert "DROP COLUMN IF EXISTS adls_container" in text
    assert "DROP COLUMN IF EXISTS adls_prefix" in text


def test_backtest_summary_metrics_v3_migration_adds_cost_and_exposure_columns() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0035_backtest_summary_metrics_v3.sql"
    text = migration.read_text(encoding="utf-8")

    assert "gross_total_return DOUBLE PRECISION" in text
    assert "gross_annualized_return DOUBLE PRECISION" in text
    assert "total_commission DOUBLE PRECISION" in text
    assert "total_slippage_cost DOUBLE PRECISION" in text
    assert "total_transaction_cost DOUBLE PRECISION" in text
    assert "cost_drag_bps DOUBLE PRECISION" in text
    assert "avg_gross_exposure DOUBLE PRECISION" in text
    assert "avg_net_exposure DOUBLE PRECISION" in text
    assert "sortino_ratio DOUBLE PRECISION" in text
    assert "calmar_ratio DOUBLE PRECISION" in text


def test_backtest_position_analytics_v4_migration_adds_closed_position_surface() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0036_backtest_position_analytics_v4.sql"
    text = migration.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS closed_positions INTEGER" in text
    assert "ADD COLUMN IF NOT EXISTS hit_rate DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS expectancy_return DOUBLE PRECISION" in text
    assert "ALTER TABLE IF EXISTS core.backtest_trades" in text
    assert "ADD COLUMN IF NOT EXISTS position_id TEXT" in text
    assert "ADD COLUMN IF NOT EXISTS trade_role TEXT" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_closed_positions" in text
    assert "holding_period_bars INTEGER NOT NULL DEFAULT 0" in text
    assert "average_cost DOUBLE PRECISION NOT NULL" in text
    assert "realized_pnl DOUBLE PRECISION NOT NULL" in text
    assert "total_transaction_cost DOUBLE PRECISION NOT NULL DEFAULT 0" in text
    assert "idx_backtest_closed_positions_run_closed_at" in text
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.backtest_closed_positions TO backtest_service;" in text


def test_results_freshness_migration_creates_refresh_tables_and_canonical_run_columns() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0037_results_freshness.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.ranking_refresh_state" in text
    assert "CHECK (status IN ('idle', 'dirty', 'claimed', 'failed'))" in text
    assert "CREATE TABLE IF NOT EXISTS core.canonical_backtest_targets" in text
    assert "ADD COLUMN IF NOT EXISTS canonical_target_id TEXT" in text
    assert "ADD COLUMN IF NOT EXISTS canonical_fingerprint TEXT" in text


def test_backtest_rebalance_read_surface_v8_migration_adds_residual_weights_and_data_quality_table() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0057_backtest_rebalance_read_surface_v8.sql"
    )
    text = migration.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS requested_residual_cash_weight DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS executed_residual_cash_weight DOUBLE PRECISION" in text
    assert "ALTER TABLE core.backtest_trades" in text
    assert "ADD COLUMN IF NOT EXISTS requested_target_weight DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS executed_target_weight DOUBLE PRECISION" in text
    assert "ALTER TABLE core.backtest_policy_events" in text
    assert "backtest_policy_events_target_weights_check" in text
    assert "CREATE TABLE IF NOT EXISTS core.backtest_data_quality_events" in text
    assert "idx_backtest_data_quality_events_run_bar_seq" in text
    assert "idx_backtest_data_quality_events_run_severity" in text
    assert "REFERENCES core.runs(run_id) ON DELETE CASCADE" in text


def test_backtest_benchmark_attribution_v9_migration_adds_jsonb_summary_surface() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0065_backtest_benchmark_attribution_v9.sql"
    )
    text = migration.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS benchmark_attribution_json JSONB" in text
    assert "backtest_run_summary_benchmark_attribution_json_check" in text
    assert "jsonb_typeof(benchmark_attribution_json) = 'object'" in text


def test_gold_market_qmom_research_migration_adds_columns_and_refreshes_view() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0058_add_gold_market_qmom_research_columns.sql"
    text = migration.read_text(encoding="utf-8")

    for column in (
        "qmom_adr_pct_20d",
        "qmom_volume_ratio_1d_50d",
        "qmom_range_contraction_5d_20d",
        "qmom_breakout_close_above_20d_high",
        "qmom_breakout_distance_20d_pct",
        "qmom_trend_filter",
        "qmom_daily_research_score",
    ):
        assert f"ADD COLUMN IF NOT EXISTS {column} " in text

    assert "Non-executable Qullamaggie-style research score" in text
    assert "CREATE OR REPLACE VIEW gold.market_data_by_date AS" in text
    assert "SELECT * FROM gold.market_data;" in text


def test_gold_market_runner_discovery_migration_adds_columns_and_refreshes_view() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0059_add_gold_market_runner_discovery_columns.sql"
    text = migration.read_text(encoding="utf-8")

    for column in (
        "runner_distance_to_20d_high_pct",
        "runner_distance_to_55d_high_pct",
        "runner_base_age_days",
        "runner_volume_dryup_10d_50d",
        "runner_close_location_value",
        "runner_range_expansion_atr",
        "runner_days_since_breakout",
        "runner_breakout_hold_1d",
        "runner_failed_breakout_1d",
    ):
        assert f"ADD COLUMN IF NOT EXISTS {column} " in text

    assert "Runner-discovery research input" in text
    assert "CREATE OR REPLACE VIEW gold.market_data_by_date AS" in text
    assert "SELECT * FROM gold.market_data;" in text


def test_ranking_schema_library_metadata_migration_is_idempotent() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root
        / "deploy"
        / "sql"
        / "postgres"
        / "migrations"
        / "0060_ranking_schema_library_metadata.sql"
    )
    text = migration.read_text(encoding="utf-8")

    assert "ALTER TABLE IF EXISTS core.ranking_schemas" in text
    assert "ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT FALSE" in text
    assert "ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active'" in text
    assert "ADD COLUMN IF NOT EXISTS intended_use TEXT NOT NULL DEFAULT 'research'" in text
    assert "ADD COLUMN IF NOT EXISTS thesis TEXT NOT NULL DEFAULT ''" in text
    assert "ADD COLUMN IF NOT EXISTS what_to_monitor JSONB NOT NULL DEFAULT '[]'::jsonb" in text
    assert "ALTER TABLE IF EXISTS core.ranking_schema_revisions" in text
    assert "UPDATE core.ranking_schema_revisions" in text
    assert "WHERE status = 'published';" in text


def test_backtest_request_fingerprint_migration_adds_lookup_columns_and_indexes() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0038_backtest_request_fingerprints.sql"
    text = migration.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS config_fingerprint TEXT" in text
    assert "ADD COLUMN IF NOT EXISTS request_fingerprint TEXT" in text
    assert "idx_core_runs_request_fingerprint_submitted_at" in text
    assert "request_fingerprint IS NOT NULL" in text
    assert "idx_core_runs_config_fingerprint_submitted_at" in text
    assert "config_fingerprint IS NOT NULL" in text


def test_symbol_enrichment_migration_creates_profile_tables_and_current_view() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0039_symbol_enrichment.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.symbol_profiles" in text
    assert "CREATE TABLE IF NOT EXISTS core.symbol_profile_history" in text
    assert "CREATE TABLE IF NOT EXISTS core.symbol_profile_overrides" in text
    assert "CREATE TABLE IF NOT EXISTS core.symbol_cleanup_runs" in text


def test_schwab_oauth_pending_authorizations_migration_enforces_one_active_request() -> None:
    migration = (
        _repo_root() / "deploy" / "sql" / "postgres" / "migrations" / "0051_schwab_oauth_pending_authorizations.sql"
    )
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.schwab_oauth_pending_authorizations" in text
    assert "authorize_url TEXT NOT NULL" in text
    assert "email_sent_at TIMESTAMPTZ" in text
    assert "WHERE status = 'pending'" in text
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_schwab_oauth_pending_authorizations_one_pending" in text


def test_default_regime_multilabel_cutover_migration_rewrites_schema_and_strategy_policy() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0041_default_regime_multilabel_cutover.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS gold.regime_macro_inputs_daily" in text
    assert "ADD COLUMN IF NOT EXISTS qqq_close DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS rsi_14d DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS display_name TEXT" in text
    assert "ADD COLUMN IF NOT EXISTS signal_state TEXT" in text
    assert "ADD PRIMARY KEY (as_of_date, model_name, model_version, regime_code)" in text
    assert "ADD PRIMARY KEY (model_name, model_version, regime_code)" in text
    assert "ADD COLUMN IF NOT EXISTS transition_type TEXT" in text
    assert "ADD PRIMARY KEY (model_name, model_version, effective_from_date, regime_code, transition_type)" in text
    assert "RENAME COLUMN regime_code TO primary_regime_code" in text
    assert "ADD COLUMN IF NOT EXISTS active_regimes_json JSONB" in text
    assert "ADD COLUMN IF NOT EXISTS signals_json JSONB" in text
    assert "jsonb_build_object(" in text
    assert "'mode', 'observe_only'" in text
    assert '"activationThreshold": 0.6' in text
    assert "'5edb792d2703cf163163b133fa2ccbca'" in text


def test_government_signals_migration_creates_serving_tables_and_mapping_state() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0039_government_signals.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.government_signal_source_state" in text
    assert "CREATE TABLE IF NOT EXISTS core.government_signal_entity_map" in text
    assert "CREATE TABLE IF NOT EXISTS core.government_signal_mapping_overrides" in text
    assert "CREATE TABLE IF NOT EXISTS gold.government_signal_congress_events" in text
    assert "CREATE TABLE IF NOT EXISTS gold.government_signal_contract_events" in text
    assert "CREATE TABLE IF NOT EXISTS gold.government_signal_issuer_daily" in text
    assert "CREATE TABLE IF NOT EXISTS gold.government_signal_agency_daily" in text
    assert "CREATE TABLE IF NOT EXISTS gold.government_signal_alerts" in text
    assert "CREATE OR REPLACE VIEW gold.government_signal_congress_events_by_date AS" in text
    assert "CREATE OR REPLACE VIEW gold.government_signal_contract_events_by_date AS" in text
    assert "CREATE OR REPLACE VIEW gold.government_signal_issuer_daily_by_date AS" in text
    assert "GRANT SELECT ON TABLE gold.government_signal_issuer_daily TO backtest_service;" in text


def test_add_gold_market_liquidity_features_migration_rebuilds_view_and_adds_columns() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0043_add_gold_market_liquidity_features.sql"
    text = migration.read_text(encoding="utf-8")

    assert "ADD COLUMN IF NOT EXISTS dist_prev_week_high_atr DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS position_in_20d_range DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS swept_sr_resistance_1 INTEGER" in text
    assert "ADD COLUMN IF NOT EXISTS bars_since_bearish_sweep INTEGER" in text
    assert "ADD COLUMN IF NOT EXISTS amihud_20d DOUBLE PRECISION" in text
    assert "ADD COLUMN IF NOT EXISTS liquidity_stress_score DOUBLE PRECISION" in text
    assert "CREATE OR REPLACE VIEW gold.market_data_by_date AS" in text
    assert "SELECT * FROM gold.market_data;" in text


def test_provision_azure_postgres_uses_valid_do_block_sql_for_app_user_creation() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_postgres.ps1"
    text = script.read_text(encoding="utf-8")

    assert "function ConvertTo-SqlLiteral" in text, (
        "provision_azure_postgres must escape SQL string literals when building role SQL"
    )
    assert "DO \\$\\$" not in text, "provision_azure_postgres must not emit backslash-escaped DO block delimiters"
    assert "DO $$" in text, "provision_azure_postgres must emit literal DO block delimiters for psql"
    assert "$sqlTemplate = @'" in text, (
        "provision_azure_postgres should build the role-creation SQL from a single-quoted here-string template"
    )


def test_provision_azure_postgres_migrations_are_non_destructive_by_default() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_postgres.ps1"
    text = script.read_text(encoding="utf-8")

    assert "[bool]$ResetBeforeMigrations = $false" in text
    assert "[switch]$Force" in text
    assert "ResetBeforeMigrations is destructive." in text
    assert "-Force:$Force" in text
    assert "DROP TABLE IF EXISTS public.schema_migrations" not in text
    assert "Expected core.trade_accounts to exist after migrations." in text
    assert "Expected core.broker_account_configurations to exist after migrations." in text
    assert "Expected core.broker_account_configuration_audit to exist after migrations." in text


def test_interactive_postgres_provisioning_defaults_reset_to_no_and_passes_force_only_when_selected() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_interactive.ps1"
    text = script.read_text(encoding="utf-8")

    assert "$resetBeforeMigrations = $false" in text
    assert 'Get-YesNo "Reset repo-owned Postgres objects before applying migrations?" $false' in text
    assert "$postgresArgs.Add('-ResetBeforeMigrations:$true')" in text
    assert "$postgresArgs.Add('-Force')" in text
    assert "$postgresArgs.Add('-ResetBeforeMigrations:$false')" not in text


def test_provision_azure_postgres_uses_unqualified_index_names_in_supporting_index_sql() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_postgres.ps1"
    text = script.read_text(encoding="utf-8")

    assert "CREATE INDEX IF NOT EXISTS platinum.idx_" not in text, (
        "provision_azure_postgres must not schema-qualify index names in CREATE INDEX IF NOT EXISTS statements"
    )
    assert "CREATE INDEX IF NOT EXISTS public.idx_" not in text, (
        "provision_azure_postgres must not schema-qualify public index names in CREATE INDEX IF NOT EXISTS statements"
    )
    assert "CREATE INDEX IF NOT EXISTS idx_platinum_strategies_type ON platinum.strategies(type);" in text
    assert "CREATE INDEX IF NOT EXISTS idx_public_strategies_type ON public.strategies(type);" in text


def test_provision_azure_postgres_auto_falls_back_to_dockerized_psql_when_local_psql_is_missing() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_postgres.ps1"
    text = script.read_text(encoding="utf-8")

    assert "Local psql is not installed; falling back to Dockerized psql." in text, (
        "provision_azure_postgres should automatically switch to Dockerized psql when local psql is unavailable"
    )
    assert "$UseDockerPsql = $true" in text, (
        "provision_azure_postgres must enable UseDockerPsql after detecting docker fallback"
    )


def test_portfolio_workspace_migration_creates_revisioned_domain_and_materialization_tables() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0039_portfolio_workspace.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.portfolio_definitions" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_revisions" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_accounts" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_account_revisions" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_assignments" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_ledger_events" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_rebalance_proposals" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_snapshots" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_history" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_positions" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_alerts" in text
    assert "CREATE TABLE IF NOT EXISTS core.portfolio_materialization_state" in text
    assert "FOREIGN KEY (portfolio_name, portfolio_version)" in text
    assert "FOREIGN KEY (account_id, account_version)" in text
    assert "status IN ('dirty', 'claimed', 'failed', 'idle')" in text
    assert "uq_core_portfolio_assignments_active_account" in text


def test_portfolio_notional_allocations_migration_adds_revision_mode_columns() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0043_portfolio_notional_allocations.sql"
    text = migration.read_text(encoding="utf-8")

    assert "ALTER TABLE IF EXISTS core.portfolio_revisions" in text
    assert "ADD COLUMN IF NOT EXISTS allocation_mode TEXT NOT NULL DEFAULT 'percent'" in text
    assert "ADD COLUMN IF NOT EXISTS allocatable_capital DOUBLE PRECISION" in text
    assert "allocation_mode IN ('percent', 'notional_base_ccy')" in text
    assert "allocatable_capital IS NULL" in text
    assert "allocatable_capital > 0" in text
    assert "allocation_mode = 'percent'" in text
    assert "allocatable_capital IS NOT NULL" in text


def test_notifications_migration_creates_request_delivery_token_and_audit_tables() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0044_notifications.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.notification_requests" in text
    assert "CREATE TABLE IF NOT EXISTS core.notification_recipients" in text
    assert "CREATE TABLE IF NOT EXISTS core.notification_delivery_attempts" in text
    assert "CREATE TABLE IF NOT EXISTS core.notification_action_tokens" in text
    assert "CREATE TABLE IF NOT EXISTS core.notification_audit_events" in text
    assert "UNIQUE (source_repo, idempotency_key)" in text
    assert "token_hash text NOT NULL UNIQUE" in text
    assert "raw_token" not in text.lower()
    assert "WHERE status = 'pending'" in text
    assert "decision_status IN ('not_required', 'pending', 'approved', 'denied', 'expired')" in text


def test_backtest_policy_events_migration_creates_diagnostics_table_without_jsonb_indexes() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0045_backtest_policy_events.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.backtest_policy_events" in text
    assert "PRIMARY KEY (run_id, event_seq)" in text
    assert "bar_ts TIMESTAMPTZ NOT NULL" in text
    assert "scope TEXT NOT NULL" in text
    assert "policy_type TEXT NOT NULL" in text
    assert "decision TEXT NOT NULL" in text
    assert "reason_code TEXT NOT NULL" in text
    assert "details JSONB NOT NULL DEFAULT '{}'::jsonb" in text
    assert "idx_backtest_policy_events_run_bar_seq" in text
    assert "USING GIN" not in text


def test_strategy_publication_reconcile_migration_creates_durable_signal_table() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0047_strategy_publication_reconcile.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.strategy_publication_reconcile_signals" in text
    assert "PRIMARY KEY (job_key, source_fingerprint)" in text
    assert "CHECK (status IN ('pending', 'processed', 'error'))" in text
    assert "claimed_by TEXT" in text
    assert "attempt_count INTEGER NOT NULL DEFAULT 0" in text
    assert "idx_core_strategy_publication_reconcile_pending" in text
    assert "FOR UPDATE SKIP LOCKED" not in text
    assert "uq_core_runs_canonical_target_fingerprint_active" in text
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE core.strategy_publication_reconcile_signals" in text


def test_trade_account_kalshi_seed_support_migration_widens_provider_checks_and_adds_key_guard() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0049_trade_account_kalshi_seed_support.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE" not in text
    assert "DROP TABLE" not in text
    assert "trade_accounts_provider_check" in text
    assert "trade_orders_provider_check" in text
    assert "trade_desk_audit_events_provider_check" in text
    assert "CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi'))" in text
    assert "uq_trade_accounts_provider_environment_key" in text
    assert "ON core.trade_accounts (provider, environment, provider_account_key)" in text
    assert "WHERE provider_account_key IS NOT NULL" in text


def test_trade_blotter_activity_migration_creates_provider_event_ledger() -> None:
    repo_root = _repo_root()
    migration = repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0054_trade_blotter_activity.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.trade_blotter_activity" in text
    assert "provider IN ('alpaca', 'etrade', 'schwab', 'kalshi')" in text
    assert "'settlement'" in text
    assert "'deposit'" in text
    assert "'withdrawal'" in text
    assert "event_payload jsonb NOT NULL" in text
    assert "uq_trade_blotter_activity_provider_event" in text
    assert "ON core.trade_blotter_activity (account_id, provider, provider_event_id)" in text
    assert "idx_trade_blotter_activity_account_occurred" in text
    assert "retained for at least seven years" in text


def test_reusable_config_library_schema_repair_migration_is_idempotent() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0050_reusable_config_library_schema_repair.sql"
    )
    text = migration.read_text(encoding="utf-8")

    for table in [
        "core.regime_policy_configs",
        "core.risk_policy_configs",
        "core.exit_rule_sets",
        "core.rebalance_policy_configs",
        "core.regime_policy_config_revisions",
        "core.risk_policy_config_revisions",
        "core.exit_rule_set_revisions",
        "core.rebalance_policy_config_revisions",
    ]:
        assert f"CREATE TABLE IF NOT EXISTS {table}" in text

    for table in [
        "core.regime_policy_configs",
        "core.risk_policy_configs",
        "core.exit_rule_sets",
        "core.rebalance_policy_configs",
        "core.regime_policy_config_revisions",
        "core.risk_policy_config_revisions",
        "core.exit_rule_set_revisions",
        "core.rebalance_policy_config_revisions",
    ]:
        assert f"ALTER TABLE IF EXISTS {table}" in text

    for column in [
        "ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active'",
        "ADD COLUMN IF NOT EXISTS intended_use TEXT NOT NULL DEFAULT 'research'",
        "ADD COLUMN IF NOT EXISTS thesis TEXT NOT NULL DEFAULT ''",
        "ADD COLUMN IF NOT EXISTS what_to_monitor JSONB NOT NULL DEFAULT '[]'::jsonb",
    ]:
        assert column in text

    assert "UPDATE core.exit_rule_set_revisions SET status = 'active' WHERE status = 'published';" in text
    assert "CREATE INDEX IF NOT EXISTS idx_core_exit_rule_sets_updated_at" in text
    assert "GRANT SELECT ON TABLE core.exit_rule_sets TO backtest_service;" in text


def test_option_strategy_configuration_library_migration_is_idempotent() -> None:
    repo_root = _repo_root()
    migration = (
        repo_root / "deploy" / "sql" / "postgres" / "migrations" / "0052_option_strategy_configuration_library.sql"
    )
    text = migration.read_text(encoding="utf-8")

    for table in [
        "core.option_strategy_configs",
        "core.option_strategy_config_revisions",
        "core.option_strategy_approval_audit",
    ]:
        assert f"CREATE TABLE IF NOT EXISTS {table}" in text

    assert "PRIMARY KEY (strategy_name, version)" in text
    assert "CREATE INDEX IF NOT EXISTS idx_core_option_strategy_configs_updated_at" in text
    assert "CREATE INDEX IF NOT EXISTS idx_core_option_strategy_approval_audit_name_created" in text
    assert "GRANT SELECT ON TABLE core.option_strategy_configs TO backtest_service;" in text
    assert "GRANT SELECT ON TABLE core.option_strategy_approval_audit TO backtest_service;" in text


def test_trade_account_activities_migration_creates_blotter_table_indexes_and_grants() -> None:
    migration = _repo_root() / "deploy" / "sql" / "postgres" / "migrations" / "0053_trade_account_activities.sql"
    text = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS core.trade_account_activities" in text
    assert "provider_activity_id text" in text
    assert "provider_activity_type text" in text
    assert "CHECK (provider IN ('alpaca', 'etrade', 'schwab', 'kalshi'))" in text
    assert "event_type IN (" in text
    assert "uq_trade_account_activities_provider_activity" in text
    assert "idx_trade_account_activities_account_occurred" in text
    assert "idx_trade_account_activities_provider_order" in text
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE core.trade_account_activities TO backtest_service;" in text
