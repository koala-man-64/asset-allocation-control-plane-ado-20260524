from __future__ import annotations

from dataclasses import dataclass

import pytest

from core.strategy_engine import universe as universe_service


_RUNNER_FIELD_COLUMNS = {
    "runner.distance_to_20d_high_pct": "runner_distance_to_20d_high_pct",
    "runner.distance_to_55d_high_pct": "runner_distance_to_55d_high_pct",
    "runner.base_age_days": "runner_base_age_days",
    "runner.volume_dryup_10d_50d": "runner_volume_dryup_10d_50d",
    "runner.close_location_value": "runner_close_location_value",
    "runner.range_expansion_atr": "runner_range_expansion_atr",
    "runner.days_since_breakout": "runner_days_since_breakout",
    "runner.breakout_hold_1d": "runner_breakout_hold_1d",
    "runner.failed_breakout_1d": "runner_failed_breakout_1d",
}


@dataclass
class _FakeConn:
    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        return None


class _RecordingCursor:
    query: str = ""
    params: list[object] | None = None

    def __enter__(self) -> "_RecordingCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        return None

    def execute(self, query: str, params: list[object]) -> None:
        self.query = query
        self.params = params

    def fetchall(self) -> list[tuple[str]]:
        return [("AAPL",)]


class _RecordingConn:
    def __init__(self) -> None:
        self.cursor_instance = _RecordingCursor()

    def cursor(self) -> _RecordingCursor:
        return self.cursor_instance


def test_build_table_specs_keeps_only_gold_tables_with_symbol_and_as_of() -> None:
    specs = universe_service._build_table_specs(
        [
            ("market_data", "symbol", "text", "text"),
            ("market_data", "date", "date", "date"),
            ("market_data", "close", "double precision", "float8"),
            ("market_data", "metadata", "jsonb", "jsonb"),
            ("finance_data", "symbol", "text", "text"),
            ("finance_data", "obs_date", "date", "date"),
            ("finance_data", "f_score", "integer", "int4"),
            ("orphan_table", "symbol", "text", "text"),
            ("orphan_table", "close", "double precision", "float8"),
        ]
    )

    assert sorted(specs.keys()) == ["finance_data", "market_data"]
    assert specs["market_data"].as_of_column == "date"
    assert "close" in specs["market_data"].columns
    assert "metadata" not in specs["market_data"].columns
    assert specs["finance_data"].as_of_column == "obs_date"


def test_build_table_specs_recognizes_as_of_date_tables() -> None:
    specs = universe_service._build_table_specs(
        [
            ("gold", "quiver_wall_street_bets_daily", "symbol", "text", "text"),
            ("gold", "quiver_wall_street_bets_daily", "as_of_date", "date", "date"),
            ("gold", "quiver_wall_street_bets_daily", "mention_count_90d", "integer", "int4"),
        ]
    )

    assert "quiver_wall_street_bets_daily" in specs
    assert specs["quiver_wall_street_bets_daily"].as_of_column == "as_of_date"


def test_build_table_specs_marks_timestamp_tables_as_intraday() -> None:
    specs = universe_service._build_table_specs(
        [
            ("intraday_features", "symbol", "text", "text"),
            ("intraday_features", "as_of_ts", "timestamp with time zone", "timestamptz"),
            ("intraday_features", "signal_strength", "double precision", "float8"),
        ]
    )

    assert specs["intraday_features"].as_of_column == "as_of_ts"
    assert specs["intraday_features"].as_of_kind == "intraday"


def test_build_table_specs_treats_core_symbols_as_reference_data() -> None:
    specs = universe_service._build_table_specs(
        [
            ("core", "symbols", "symbol", "text", "text"),
            ("core", "symbols", "updated_at", "timestamp with time zone", "timestamptz"),
            ("core", "symbols", "status", "text", "text"),
        ]
    )

    assert specs["symbols"].schema == "core"
    assert specs["symbols"].as_of_column == "updated_at"
    assert specs["symbols"].as_of_kind == "slower"


def test_catalog_table_name_filter_excludes_noncanonical_gold_tables() -> None:
    assert universe_service._is_catalog_table_name("market_data")
    assert not universe_service._is_catalog_table_name("market_data_backup")
    assert not universe_service._is_catalog_table_name("market_data_by_date")


def test_list_gold_universe_catalog_returns_public_fields(monkeypatch) -> None:
    specs = universe_service._build_table_specs(
        [
            ("gold", "market_data", "symbol", "text", "text"),
            ("gold", "market_data", "date", "date", "date"),
            ("gold", "market_data", "close", "double precision", "float8"),
            ("gold", "market_data", "return_20d", "double precision", "float8"),
            ("core", "symbols", "symbol", "text", "text"),
            ("core", "symbols", "updated_at", "timestamp with time zone", "timestamptz"),
            ("core", "symbols", "status", "text", "text"),
        ]
    )

    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    catalog = universe_service.list_gold_universe_catalog("postgresql://test")

    assert catalog["source"] == "postgres_gold"
    assert [field["id"] for field in catalog["fields"]] == [
        "market.close",
        "market.timestamp",
        "market.trade_date",
        "returns.return_20d",
        "security.is_active",
        "security.symbol",
    ]
    assert catalog["fields"][0]["label"] == "Close Price"
    assert catalog["fields"][4]["valueKind"] == "boolean"
    assert catalog["fields"][5]["valueKind"] == "string"
    assert all("label" in field and "valueKind" in field and "operators" in field for field in catalog["fields"])


def test_security_symbol_field_resolves_against_core_symbols_symbol() -> None:
    field = universe_service.UNIVERSE_FIELD_MAP["security.symbol"]

    assert field.schema == "core"
    assert field.table == "symbols"
    assert field.column == "symbol"
    assert field.operators == ("eq", "ne", "in", "not_in", "is_null", "is_not_null")


def test_runner_fields_resolve_to_published_gold_market_columns() -> None:
    for field_id, column_name in _RUNNER_FIELD_COLUMNS.items():
        field = universe_service.UNIVERSE_FIELD_MAP[field_id]

        assert field.schema == "gold"
        assert field.table == "market_data"
        assert field.column == column_name


def test_list_gold_universe_catalog_returns_runner_fields(monkeypatch) -> None:
    rows = [
        ("gold", "market_data", "symbol", "text", "text"),
        ("gold", "market_data", "date", "date", "date"),
        *[
            ("gold", "market_data", column_name, "double precision", "float8")
            for column_name in _RUNNER_FIELD_COLUMNS.values()
        ],
    ]
    specs = universe_service._build_table_specs(rows)

    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    catalog = universe_service.list_gold_universe_catalog("postgresql://test")

    fields_by_id = {field["id"]: field for field in catalog["fields"]}
    assert _RUNNER_FIELD_COLUMNS.keys() <= fields_by_id.keys()
    assert fields_by_id["runner.base_age_days"]["valueKind"] == "number"
    assert fields_by_id["runner.breakout_hold_1d"]["operators"] == [
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "is_null",
        "is_not_null",
    ]


def test_list_gold_universe_catalog_returns_alternative_data_fields(monkeypatch) -> None:
    specs = {
        table_name: universe_service.UniverseTableSpec(
            schema="gold",
            name=table_name,
            as_of_column="as_of_date",
            columns={
                "as_of_date": universe_service.UniverseColumnSpec(
                    name="as_of_date",
                    data_type="date",
                    value_kind="date",
                    operators=universe_service._NUMBER_OPERATORS,
                )
            },
        )
        for table_name in (
            "quiver_wall_street_bets_daily",
            "quiver_insider_trading_daily",
            "quiver_political_trading_daily",
            "quiver_government_contracts_daily",
            "quiver_institutional_holding_changes_daily",
            "quiver_patents_daily",
            "quiver_congress_holdings_daily",
        )
    }

    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    fields = {field["id"] for field in universe_service.list_gold_universe_catalog("postgresql://test")["fields"]}

    assert {
        "alternative.wall_street_bets_observed_date",
        "alternative.insider_trading_observed_date",
        "alternative.congressional_trading_observed_date",
        "alternative.government_contract_observed_date",
        "alternative.institutional_holding_observed_date",
        "alternative.patent_observed_date",
        "alternative.congress_holding_observed_date",
    }.issubset(fields)


def test_preview_gold_universe_combines_nested_and_or_groups(monkeypatch) -> None:
    universe = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "market.close",
                    "operator": "gt",
                    "value": 10,
                },
                {
                    "kind": "group",
                    "operator": "or",
                    "clauses": [
                        {
                            "kind": "condition",
                            "field": "quality.piotroski_f_score",
                            "operator": "gte",
                            "value": 7,
                        },
                        {
                            "kind": "condition",
                            "field": "earnings.surprise_pct",
                            "operator": "gt",
                            "value": 0,
                        },
                    ],
                },
            ],
        },
    }

    specs = {
        "market_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="market_data",
            as_of_column="date",
            columns={
                "close": universe_service.UniverseColumnSpec(
                    name="close",
                    data_type="double precision",
                    value_kind="number",
                    operators=universe_service._NUMBER_OPERATORS,
                )
            },
        ),
        "finance_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="finance_data",
            as_of_column="obs_date",
            columns={
                "piotroski_f_score": universe_service.UniverseColumnSpec(
                    name="piotroski_f_score",
                    data_type="integer",
                    value_kind="number",
                    operators=universe_service._NUMBER_OPERATORS,
                )
            },
        ),
        "earnings_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="earnings_data",
            as_of_column="date",
            columns={
                "surprise_pct": universe_service.UniverseColumnSpec(
                    name="surprise_pct",
                    data_type="double precision",
                    value_kind="number",
                    operators=universe_service._NUMBER_OPERATORS,
                )
            },
        ),
    }

    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    monkeypatch.setattr(universe_service, "connect", lambda _dsn: _FakeConn())

    condition_results = {
        "market.close": {"AAPL", "MSFT"},
        "quality.piotroski_f_score": {"AAPL"},
        "earnings.surprise_pct": {"MSFT", "NVDA"},
    }

    monkeypatch.setattr(
        universe_service,
        "_fetch_condition_symbols",
        lambda _conn, _table_spec, field_spec, _condition: set(
            condition_results[field_spec.field_id]
        ),
    )
    monkeypatch.setattr(
        universe_service,
        "_load_preview_rows",
        lambda _conn, symbols: (
            [
                {
                    "symbol": "AAPL",
                    "name": "Apple Inc.",
                    "sector": "Technology",
                    "industry": "Consumer Electronics",
                    "country": "US",
                    "close": 182.31,
                    "volume": 1300000,
                },
                {
                    "symbol": "MSFT",
                    "name": "Microsoft Corp.",
                    "sector": "Technology",
                    "industry": "Software",
                    "country": "US",
                    "close": 421.03,
                    "volume": 990000,
                },
            ][: len(symbols)],
            "2026-05-16",
        ),
    )

    preview = universe_service.preview_gold_universe("postgresql://test", universe, sample_limit=2)

    assert preview["symbolCount"] == 2
    assert preview["sampleSymbols"] == ["AAPL", "MSFT"]
    assert preview["fieldsUsed"] == [
        "earnings.surprise_pct",
        "market.close",
        "quality.piotroski_f_score",
    ]
    assert preview["warnings"] == []
    assert preview["rows"][0]["symbol"] == "AAPL"
    assert preview["rowCount"] == 2
    assert preview["previewLimit"] == 2
    assert preview["truncated"] is False
    assert preview["asOf"] == "2026-05-16"


def test_preview_gold_universe_warns_when_no_symbols_match(monkeypatch) -> None:
    universe = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "market.close",
                    "operator": "gt",
                    "value": 10,
                }
            ],
        },
    }

    specs = {
        "market_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="market_data",
            as_of_column="date",
            columns={
                "close": universe_service.UniverseColumnSpec(
                    name="close",
                    data_type="double precision",
                    value_kind="number",
                    operators=universe_service._NUMBER_OPERATORS,
                )
            },
        )
    }

    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    monkeypatch.setattr(universe_service, "connect", lambda _dsn: _FakeConn())
    monkeypatch.setattr(universe_service, "_fetch_condition_symbols", lambda *_args, **_kwargs: set())
    monkeypatch.setattr(universe_service, "_load_preview_rows", lambda _conn, _symbols: ([], None))

    preview = universe_service.preview_gold_universe("postgresql://test", universe)

    assert preview["symbolCount"] == 0
    assert preview["sampleSymbols"] == []
    assert preview["warnings"] == ["Universe preview matched zero symbols."]
    assert preview["rows"] == []
    assert preview["rowCount"] == 0
    assert preview["previewLimit"] == 25
    assert preview["truncated"] is False
    assert preview["asOf"] is None


def test_fetch_condition_symbols_renders_regex_candidate_sql_without_formatting_error() -> None:
    conn = _RecordingConn()
    table_spec = universe_service.UniverseTableSpec(
        schema="core",
        name="symbols",
        as_of_column="updated_at",
        columns={
            "delisting_date": universe_service.UniverseColumnSpec(
                name="delisting_date",
                data_type="text",
                value_kind="string",
                operators=universe_service._STRING_OPERATORS,
            )
        },
    )
    universe = universe_service._normalize_universe_definition(
        {
            "source": "postgres_gold",
            "root": {
                "kind": "group",
                "operator": "and",
                "clauses": [
                    {
                        "kind": "condition",
                        "field": "security.delisted_at",
                        "operator": "is_not_null",
                    }
                ],
            },
        }
    )
    condition = universe.root.clauses[0]

    symbols = universe_service._fetch_condition_symbols(
        conn,
        table_spec,
        universe_service.UNIVERSE_FIELD_MAP["security.delisted_at"],
        condition,
    )

    assert symbols == {"AAPL"}
    assert "{column}" not in conn.cursor_instance.query
    assert '"delisting_date"' in conn.cursor_instance.query
    assert "^\\d{4}-\\d{2}-\\d{2}$" in conn.cursor_instance.query


def test_preview_gold_universe_rejects_unknown_field_id() -> None:
    universe = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "unknown.metric",
                    "operator": "eq",
                    "value": 1,
                }
            ],
        },
    }

    try:
        universe_service.preview_gold_universe("postgresql://test", universe)
        raise AssertionError("Expected preview_gold_universe to fail.")
    except ValueError as exc:
        assert "Unknown universe field 'unknown.metric'." in str(exc)


def test_publicize_universe_definition_preserves_public_field_conditions() -> None:
    universe = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "security.is_active",
                    "operator": "eq",
                    "value": True,
                },
                {
                    "kind": "condition",
                    "field": "market.close",
                    "operator": "gte",
                    "value": 5,
                },
            ],
        },
    }

    publicized = universe_service._publicize_universe_definition(universe)

    assert publicized == universe


def test_publicize_universe_definition_converts_legacy_table_column_conditions() -> None:
    universe = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "table": "market_data",
                    "column": "close",
                    "operator": "gte",
                    "value": 5,
                }
            ],
        },
    }

    publicized = universe_service._publicize_universe_definition(universe)

    assert publicized["root"]["clauses"][0] == {
        "kind": "condition",
        "operator": "gte",
        "field": "market.close",
        "value": 5,
    }


def test_validate_universe_definition_support_rejects_unavailable_contract_field(monkeypatch) -> None:
    universe = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "field": "returns.return_126d",
                    "operator": "gt",
                    "value": 0,
                }
            ],
        },
    }
    specs = universe_service._build_table_specs(
        [
            ("gold", "market_data", "symbol", "text", "text"),
            ("gold", "market_data", "date", "date", "date"),
            ("gold", "market_data", "close", "double precision", "float8"),
            ("gold", "market_data", "return_20d", "double precision", "float8"),
        ]
    )

    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)

    with pytest.raises(ValueError, match="returns\\.return_126d"):
        universe_service.validate_universe_definition_support("postgresql://test", universe)
