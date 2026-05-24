from __future__ import annotations

from datetime import date

import pandas as pd

from core.ranking_engine.naming import build_scoped_identifier, slugify_strategy_output_table
from core.ranking_engine.service import (
    _apply_transforms,
    compute_strategy_rankings_for_screener,
    _compute_rankings_dataframe,
    _evaluate_universe_mask,
    _load_table_frames,
    _merge_frames,
    _write_rankings_to_platinum,
)
from core.ranking_engine.contracts import RankingSchemaConfig
from core.strategy_engine import universe as universe_service
from core.strategy_engine.contracts import StrategyConfig


def test_slugify_strategy_output_table_normalizes_invalid_characters() -> None:
    assert slugify_strategy_output_table("My Strategy / 2026") == "my_strategy_2026"


def test_build_scoped_identifier_stays_within_postgres_limit() -> None:
    identifier = build_scoped_identifier("x" * 63, "symbol", "date", "idx")

    assert len(identifier) <= 63
    assert identifier.endswith("_idx")


def test_apply_transforms_runs_in_order() -> None:
    series = pd.Series([1.0, 2.0, 3.0])
    dates = pd.Series([date(2026, 3, 7), date(2026, 3, 7), date(2026, 3, 7)])
    transformed = _apply_transforms(
        series,
        dates,
        [
            type("Transform", (), {"type": "negate", "params": {}})(),
            type("Transform", (), {"type": "abs", "params": {}})(),
            type("Transform", (), {"type": "percentile_rank", "params": {}})(),
        ],
    )

    assert transformed.tolist() == [1 / 3, 2 / 3, 1.0]


def test_evaluate_universe_mask_handles_nested_groups() -> None:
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
                            "field": "returns.return_20d",
                            "operator": "gt",
                            "value": 0.1,
                        },
                    ],
                },
            ],
        },
    }
    frame = pd.DataFrame(
        {
            "market_data__close": [12.0, 9.0, 15.0],
            "finance_data__piotroski_f_score": [5, 8, 6],
            "market_data__return_20d": [0.05, 0.2, 0.15],
        }
    )

    mask = _evaluate_universe_mask(frame, universe["root"])

    assert mask.tolist() == [False, False, True]


def test_compute_rankings_dataframe_uses_strategy_universe_only(monkeypatch) -> None:
    strategy_universe = universe_service._normalize_universe_definition(
        {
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
    )
    monkeypatch.setattr(
        "core.ranking_engine.service.universe_service._load_gold_table_specs",
        lambda _dsn: {},
    )
    monkeypatch.setattr("core.ranking_engine.service._resolve_strategy_universe", lambda _dsn, _config: strategy_universe)
    monkeypatch.setattr(
        "core.ranking_engine.service._load_table_frames",
        lambda _dsn, **kwargs: {
            "market_data": pd.DataFrame(
                {
                    "date": [date(2026, 3, 7), date(2026, 3, 7), date(2026, 3, 7)],
                    "symbol": ["AAPL", "MSFT", "TSLA"],
                    "market_data__close": [20.0, 22.0, 5.0],
                    "market_data__return_20d": [0.3, 0.2, 0.9],
                }
            ),
            "finance_data": pd.DataFrame(
                {
                    "date": [date(2026, 3, 7), date(2026, 3, 7), date(2026, 3, 7)],
                    "symbol": ["AAPL", "MSFT", "TSLA"],
                    "finance_data__piotroski_f_score": [8, 6, 9],
                }
            ),
        },
    )

    ranked = _compute_rankings_dataframe(
        "postgresql://test:test@localhost:5432/asset_allocation",
        strategy_config=StrategyConfig.model_validate(
            {
                "universeConfigName": "large-cap-quality",
                "rebalance": "monthly",
                "longOnly": True,
                "topN": 20,
                "lookbackWindow": 63,
                "holdingPeriod": 21,
                "costModel": "default",
                "intrabarConflictPolicy": "stop_first",
                "exits": [],
            }
        ),
        ranking_schema=RankingSchemaConfig.model_validate(
            {
                "groups": [
                    {
                        "name": "quality",
                        "weight": 1,
                        "factors": [
                            {
                                "name": "momentum",
                                "table": "market_data",
                                "column": "return_20d",
                                "weight": 1,
                                "direction": "desc",
                                "missingValuePolicy": "exclude",
                                "transforms": [],
                            }
                        ],
                        "transforms": [],
                    }
                ],
                "overallTransforms": [],
            }
        ),
        start_date=date(2026, 3, 7),
        end_date=date(2026, 3, 7),
    )

    assert ranked.to_dict("records") == [
        {
            "date": date(2026, 3, 7),
            "symbol": "AAPL",
            "score": 0.3,
            "rank": 1,
        },
        {
            "date": date(2026, 3, 7),
            "symbol": "MSFT",
            "score": 0.2,
            "rank": 2,
        },
    ]


class _FakeCursor:
    def __init__(self) -> None:
        self.execute_calls: list[tuple[str, tuple[object, ...] | None]] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, sql: str, params=None) -> None:
        self.execute_calls.append((sql, params))


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor


class _ResultCursor(_FakeCursor):
    def __init__(self, *, rows: list[tuple[object, ...]], columns: list[str]) -> None:
        super().__init__()
        self._rows = rows
        self.description = [type("Description", (), {"name": name})() for name in columns]

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self._rows)


def test_load_table_frames_uses_declared_schema_and_preserves_universe_field_types(monkeypatch) -> None:
    cursor = _ResultCursor(
        rows=[
            (
                "AAPL",
                "US",
                None,
                3_000_000_000.0,
                "Technology",
                True,
            )
        ],
        columns=[
            "symbol",
            "__ranking_value_0",
            "__ranking_value_1",
            "__ranking_value_2",
            "__ranking_value_3",
            "__ranking_value_4",
        ],
    )
    monkeypatch.setattr("core.ranking_engine.service.connect", lambda _dsn: _FakeConnection(cursor))

    table_spec = universe_service.UniverseTableSpec(
        schema="core",
        name="symbols",
        as_of_column="updated_at",
        columns={
            "symbol": universe_service.UniverseColumnSpec(
                name="symbol",
                data_type="text",
                value_kind="string",
                operators=("eq",),
            ),
            "updated_at": universe_service.UniverseColumnSpec(
                name="updated_at",
                data_type="timestamp with time zone",
                value_kind="datetime",
                operators=("eq",),
            ),
            "sector": universe_service.UniverseColumnSpec(
                name="sector",
                data_type="text",
                value_kind="string",
                operators=("eq", "in", "not_in", "is_null", "is_not_null"),
            ),
            "status": universe_service.UniverseColumnSpec(
                name="status",
                data_type="text",
                value_kind="string",
                operators=("eq", "in", "not_in", "is_null", "is_not_null"),
            ),
            "country": universe_service.UniverseColumnSpec(
                name="country",
                data_type="text",
                value_kind="string",
                operators=("eq", "in", "not_in", "is_null", "is_not_null"),
            ),
            "delisting_date": universe_service.UniverseColumnSpec(
                name="delisting_date",
                data_type="text",
                value_kind="string",
                operators=("eq", "in", "not_in", "is_null", "is_not_null"),
            ),
            "market_cap": universe_service.UniverseColumnSpec(
                name="market_cap",
                data_type="numeric",
                value_kind="number",
                operators=("eq", "gt", "gte", "lt", "lte"),
            ),
        },
    )

    frames = _load_table_frames(
        "postgresql://test:test@localhost:5432/asset_allocation",
        table_specs={"symbols": table_spec},
        required_columns={"symbols": {"sector", "status", "country", "delisting_date", "market_cap"}},
        start_date=date(2026, 3, 1),
        end_date=date(2026, 3, 7),
    )

    sql, params = cursor.execute_calls[0]
    frame = frames["symbols"]

    assert 'FROM "core"."symbols"' in sql
    assert 'FROM "gold"."symbols"' not in sql
    assert "WHERE" not in sql
    assert params == ()
    assert "date" not in frame.columns
    assert frame.loc[0, "symbols__sector"] == "Technology"
    assert frame.loc[0, "symbols__country"] == "US"
    assert bool(frame.loc[0, "symbols__status"]) is True
    assert pd.isna(frame.loc[0, "symbols__delisting_date"])
    assert frame.loc[0, "symbols__market_cap"] == 3_000_000_000.0


def test_merge_frames_applies_core_reference_data_by_symbol() -> None:
    frames = {
        "symbols": pd.DataFrame(
            {
                "symbol": ["AAPL", "MSFT"],
                "symbols__country": ["US", "US"],
                "symbols__sector": ["Technology", "Technology"],
            }
        ),
        "market_data": pd.DataFrame(
            {
                "date": [date(2026, 3, 7), date(2026, 3, 7)],
                "symbol": ["AAPL", "MSFT"],
                "market_data__close": [190.0, 410.0],
            }
        ),
    }

    merged = _merge_frames(frames)

    assert merged[["date", "symbol", "symbols__country", "symbols__sector"]].to_dict("records") == [
        {
            "date": date(2026, 3, 7),
            "symbol": "AAPL",
            "symbols__country": "US",
            "symbols__sector": "Technology",
        },
        {
            "date": date(2026, 3, 7),
            "symbol": "MSFT",
            "symbols__country": "US",
            "symbols__sector": "Technology",
        },
    ]


def test_load_table_frames_aliases_required_key_columns(monkeypatch) -> None:
    cursor = _ResultCursor(
        rows=[(date(2026, 3, 7), "aapl", date(2026, 3, 7), "aapl")],
        columns=["date", "symbol", "__ranking_value_0", "__ranking_value_1"],
    )
    monkeypatch.setattr("core.ranking_engine.service.connect", lambda _dsn: _FakeConnection(cursor))

    table_spec = universe_service.UniverseTableSpec(
        schema="gold",
        name="market_data",
        as_of_column="date",
        columns={
            "date": universe_service.UniverseColumnSpec(
                name="date",
                data_type="date",
                value_kind="date",
                operators=("eq", "is_not_null"),
            ),
            "symbol": universe_service.UniverseColumnSpec(
                name="symbol",
                data_type="text",
                value_kind="string",
                operators=("eq",),
            ),
        },
    )

    frames = _load_table_frames(
        "postgresql://test:test@localhost:5432/asset_allocation",
        table_specs={"market_data": table_spec},
        required_columns={"market_data": {"date", "symbol"}},
        start_date=date(2026, 3, 7),
        end_date=date(2026, 3, 7),
    )

    sql, _params = cursor.execute_calls[0]
    frame = frames["market_data"]

    assert '"date" AS date' in sql
    assert '"symbol" AS symbol' in sql
    assert '"date" AS "__ranking_value_0"' in sql
    assert '"symbol" AS "__ranking_value_1"' in sql
    assert not frame.columns.duplicated().any()
    assert frame.columns.tolist() == ["date", "symbol", "market_data__date", "market_data__symbol"]
    assert frame.loc[0, "date"] == date(2026, 3, 7)
    assert frame.loc[0, "symbol"] == "AAPL"
    assert frame.loc[0, "market_data__date"] == date(2026, 3, 7)
    assert frame.loc[0, "market_data__symbol"] == "aapl"


def test_compute_strategy_rankings_for_screener_handles_default_universe_key_columns(monkeypatch) -> None:
    cursor = _ResultCursor(
        rows=[(date(2026, 3, 7), "AAPL", date(2026, 3, 7), 25_000_000.0)],
        columns=["date", "symbol", "__ranking_value_0", "__ranking_value_1"],
    )
    table_spec = universe_service.UniverseTableSpec(
        schema="gold",
        name="market_data",
        as_of_column="date",
        columns={
            "date": universe_service.UniverseColumnSpec(
                name="date",
                data_type="date",
                value_kind="date",
                operators=("eq", "is_not_null"),
            ),
            "symbol": universe_service.UniverseColumnSpec(
                name="symbol",
                data_type="text",
                value_kind="string",
                operators=("eq",),
            ),
            "dollar_volume_20d": universe_service.UniverseColumnSpec(
                name="dollar_volume_20d",
                data_type="double precision",
                value_kind="number",
                operators=("eq", "gt", "gte", "lt", "lte"),
            ),
        },
    )
    strategy_universe = universe_service._normalize_universe_definition(
        {
            "source": "postgres_gold",
            "root": {
                "kind": "group",
                "operator": "and",
                "clauses": [
                    {"kind": "condition", "field": "market.trade_date", "operator": "is_not_null"},
                    {"kind": "condition", "field": "market.timestamp", "operator": "is_not_null"},
                ],
            },
        }
    )
    ranking_schema = RankingSchemaConfig.model_validate(
        {
            "universeConfigName": "diagnostic-consensus-confidence",
            "groups": [
                {
                    "name": "liquidity",
                    "weight": 1,
                    "factors": [
                        {
                            "name": "dollar_volume_20d",
                            "table": "market_data",
                            "column": "dollar_volume_20d",
                            "weight": 1,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        }
    )

    monkeypatch.setattr("core.ranking_engine.service.connect", lambda _dsn: _FakeConnection(cursor))
    monkeypatch.setattr(
        "core.ranking_engine.service.universe_service._load_gold_table_specs",
        lambda _dsn: {"market_data": table_spec},
    )
    monkeypatch.setattr(
        "core.ranking_engine.service._load_strategy",
        lambda _dsn, _strategy_name: {
            "config": StrategyConfig.model_validate(
                {
                    "universeConfigName": "large-cap-quality",
                    "rebalance": "monthly",
                    "longOnly": True,
                    "topN": 20,
                    "lookbackWindow": 63,
                    "holdingPeriod": 21,
                    "costModel": "default",
                    "intrabarConflictPolicy": "stop_first",
                    "exits": [],
                }
            )
        },
    )
    monkeypatch.setattr("core.ranking_engine.service._resolve_strategy_universe", lambda _dsn, _config: strategy_universe)

    ranked = compute_strategy_rankings_for_screener(
        "postgresql://test:test@localhost:5432/asset_allocation",
        strategy_name="quality-trend",
        ranking_schema=ranking_schema,
        as_of_date=date(2026, 3, 7),
    )

    assert not ranked.empty
    assert ranked.to_dict("records") == [
        {
            "date": date(2026, 3, 7),
            "symbol": "AAPL",
            "score": 25_000_000.0,
            "rank": 1,
            "ranking_component__0": 25_000_000.0,
        }
    ]


def test_write_rankings_to_platinum_copies_score_and_rank(monkeypatch) -> None:
    cursor = _FakeCursor()
    copied: dict[str, object] = {}
    monkeypatch.setattr("core.ranking_engine.service.connect", lambda _dsn: _FakeConnection(cursor))
    monkeypatch.setattr(
        "core.ranking_engine.service.copy_rows",
        lambda _cur, *, table, columns, rows: copied.update(
            {
                "table": table,
                "columns": columns,
                "rows": list(rows),
            }
        ),
    )

    row_count = _write_rankings_to_platinum(
        "postgresql://test:test@localhost:5432/asset_allocation",
        table_name="mom_spy_res",
        ranked=pd.DataFrame(
            [
                {
                    "date": date(2026, 3, 7),
                    "symbol": "AAPL",
                    "score": 0.91,
                    "rank": 1,
                }
            ]
        ),
        start_date=date(2026, 3, 7),
        end_date=date(2026, 3, 7),
    )

    assert row_count == 1
    assert copied["columns"] == ("date", "symbol", "rank", "score", "last_updated_date")
    assert copied["rows"][0][:4] == (date(2026, 3, 7), "AAPL", 1, 0.91)
