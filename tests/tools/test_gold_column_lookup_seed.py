from __future__ import annotations

import json
from pathlib import Path

from core.gold_column_lookup_catalog import SUPPORTED_GOLD_LOOKUP_TABLES, expected_gold_lookup_columns


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _seed_path() -> Path:
    return _repo_root() / "core" / "metadata" / "gold_column_lookup_seed.json"


def _load_seed_entries() -> list[dict[str, object]]:
    payload = json.loads(_seed_path().read_text(encoding="utf-8"))
    entries = payload.get("entries") or []
    assert isinstance(entries, list), "gold_column_lookup_seed.json must contain an entries array."
    return [entry for entry in entries if isinstance(entry, dict)]


def test_gold_column_lookup_seed_contains_expected_tables() -> None:
    entries = _load_seed_entries()
    observed_tables = {str(entry.get("table_name") or "").strip() for entry in entries}
    for table_name in SUPPORTED_GOLD_LOOKUP_TABLES:
        assert table_name in observed_tables, f"Missing seed entries for table {table_name!r}."


def test_gold_column_lookup_seed_has_full_column_coverage() -> None:
    entries = _load_seed_entries()
    observed = {
        (str(entry.get("table_name") or "").strip(), str(entry.get("column_name") or "").strip())
        for entry in entries
    }

    missing: list[tuple[str, str]] = []
    for table_name, columns in expected_gold_lookup_columns().items():
        for column_name in columns:
            key = (table_name, column_name)
            if key not in observed:
                missing.append(key)

    assert not missing, f"Seed coverage is missing lookup rows: {missing[:10]}"


def test_gold_column_lookup_seed_approved_rows_do_not_use_placeholders() -> None:
    entries = _load_seed_entries()
    offenders: list[str] = []

    for entry in entries:
        schema_name = str(entry.get("schema_name") or "").strip()
        status = str(entry.get("status") or "").strip().lower()
        description = str(entry.get("description") or "").strip()
        table_name = str(entry.get("table_name") or "").strip()
        column_name = str(entry.get("column_name") or "").strip()

        assert schema_name == "gold", f"Seed schema_name must be 'gold' for {table_name}.{column_name}"
        if status == "approved" and description.lower().startswith("todo: describe"):
            offenders.append(f"{table_name}.{column_name}")

    assert not offenders, f"Approved rows cannot keep placeholder descriptions: {offenders[:10]}"


def test_gold_column_lookup_seed_includes_curated_daily_liquidity_rows() -> None:
    entries = _load_seed_entries()
    market_rows = {
        str(entry.get("column_name") or "").strip(): entry
        for entry in entries
        if str(entry.get("table_name") or "").strip() == "market_data"
    }

    for column_name in (
        "dist_prev_week_high_atr",
        "position_in_20d_range",
        "swept_sr_resistance_1",
        "bars_since_bearish_sweep",
        "amihud_20d",
        "liquidity_stress_score",
    ):
        row = market_rows[column_name]
        assert str(row.get("status") or "").strip().lower() == "reviewed"
        assert not str(row.get("description") or "").strip().lower().startswith("todo: describe")


def test_gold_column_lookup_seed_includes_curated_qmom_research_rows() -> None:
    entries = _load_seed_entries()
    market_rows = {
        str(entry.get("column_name") or "").strip(): entry
        for entry in entries
        if str(entry.get("table_name") or "").strip() == "market_data"
    }

    for column_name in (
        "qmom_adr_pct_20d",
        "qmom_volume_ratio_1d_50d",
        "qmom_range_contraction_5d_20d",
        "qmom_breakout_close_above_20d_high",
        "qmom_breakout_distance_20d_pct",
        "qmom_trend_filter",
        "qmom_daily_research_score",
    ):
        row = market_rows[column_name]
        assert str(row.get("status") or "").strip().lower() == "reviewed"
        assert "research" in str(row.get("description") or "").strip().lower()


def test_gold_column_lookup_seed_includes_curated_runner_discovery_rows() -> None:
    entries = _load_seed_entries()
    market_rows = {
        str(entry.get("column_name") or "").strip(): entry
        for entry in entries
        if str(entry.get("table_name") or "").strip() == "market_data"
    }

    for column_name in (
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
        row = market_rows[column_name]
        assert str(row.get("status") or "").strip().lower() == "reviewed"
        assert "runner-discovery" in str(row.get("description") or "").strip().lower()


def test_gold_column_lookup_seed_includes_curated_quiver_rows() -> None:
    entries = _load_seed_entries()
    quiver_rows = {
        (str(entry.get("table_name") or "").strip(), str(entry.get("column_name") or "").strip()): entry
        for entry in entries
        if str(entry.get("table_name") or "").strip().startswith("quiver_")
    }

    expected_tables = {
        "quiver_political_trading_daily",
        "quiver_government_contracts_daily",
        "quiver_insider_trading_daily",
        "quiver_institutional_holding_changes_daily",
        "quiver_wall_street_bets_daily",
        "quiver_patents_daily",
        "quiver_congress_holdings_daily",
    }
    observed_tables = {table_name for table_name, _column_name in quiver_rows}
    assert expected_tables <= observed_tables

    for key, row in quiver_rows.items():
        table_name, column_name = key
        assert str(row.get("status") or "").strip().lower() == "reviewed", f"{table_name}.{column_name}"
        assert row.get("source_job") == "tasks.quiver_data.gold_quiver_data"
        assert not str(row.get("description") or "").strip().lower().startswith("todo: describe")
        if column_name not in {"as_of_date", "symbol"}:
            assert "quiver" in str(row.get("calculation_notes") or "").strip().lower()
