from __future__ import annotations

import json

import pytest

from scripts.ops.data import sync_gold_column_lookup as sync


class _FakeCursor:
    def __init__(self, conn: "_FakeConn") -> None:
        self._conn = conn
        self._rows: list[tuple] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        return None

    def execute(self, query: str, params: list[object]) -> None:
        self._conn.executed.append((query, params))
        if "information_schema.columns" in query:
            self._rows = [
                ("gold", "market_data", "runner_base_age_days", "integer", "YES"),
                ("gold", "market_data", "runner_breakout_hold_1d", "integer", "YES"),
            ]
        elif "FROM gold.column_lookup" in query:
            self._rows = []
        else:
            self._rows = []

    def executemany(self, query: str, rows: list[dict[str, object]]) -> None:
        self._conn.upsert_query = query
        self._conn.upsert_rows.extend(rows)

    def fetchall(self) -> list[tuple]:
        return self._rows


class _FakeConn:
    def __init__(self) -> None:
        self.executed: list[tuple[str, list[object]]] = []
        self.upsert_rows: list[dict[str, object]] = []
        self.upsert_query = ""
        self.committed = False

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        self.committed = True


def test_build_lookup_row_preserves_existing_curated_description_by_default() -> None:
    row = sync._build_lookup_row(  # type: ignore[attr-defined]
        live_row={
            "schema_name": "gold",
            "table_name": "market_data",
            "column_name": "close",
            "data_type": "double precision",
            "is_nullable": True,
        },
        existing={
            "description": "Existing curated description",
            "calculation_type": "source",
            "calculation_notes": "Existing note",
            "calculation_expression": None,
            "calculation_dependencies": [],
            "source_job": "tasks.market_data.gold_market_data",
            "status": "reviewed",
        },
        seed={
            "description": "Seed description should not override",
            "calculation_type": "derived_python",
        },
        updated_by="test",
        force_metadata=False,
    )

    assert row["description"] == "Existing curated description"
    assert row["calculation_type"] == "source"
    assert row["status"] == "reviewed"


def test_build_lookup_row_uses_placeholder_for_new_columns_without_seed() -> None:
    row = sync._build_lookup_row(  # type: ignore[attr-defined]
        live_row={
            "schema_name": "gold",
            "table_name": "market_data",
            "column_name": "new_feature",
            "data_type": "double precision",
            "is_nullable": True,
        },
        existing=None,
        seed=None,
        updated_by="test",
        force_metadata=False,
    )

    assert row["description"].startswith("TODO: Describe gold.market_data.new_feature")
    assert row["status"] == "draft"


def test_build_lookup_row_rejects_approved_placeholder() -> None:
    with pytest.raises(sync.PostgresError, match="Approved metadata cannot use placeholder description"):
        sync._build_lookup_row(  # type: ignore[attr-defined]
            live_row={
                "schema_name": "gold",
                "table_name": "market_data",
                "column_name": "close",
                "data_type": "double precision",
                "is_nullable": True,
            },
            existing={
                "description": "TODO: Describe gold.market_data.close.",
                "calculation_type": "source",
                "calculation_notes": None,
                "calculation_expression": None,
                "calculation_dependencies": [],
                "source_job": "tasks.market_data.gold_market_data",
                "status": "approved",
            },
            seed=None,
            updated_by="test",
            force_metadata=False,
        )


def test_build_lookup_row_uses_seeded_liquidity_metadata_for_new_columns() -> None:
    row = sync._build_lookup_row(  # type: ignore[attr-defined]
        live_row={
            "schema_name": "gold",
            "table_name": "market_data",
            "column_name": "liquidity_stress_score",
            "data_type": "double precision",
            "is_nullable": True,
        },
        existing=None,
        seed={
            "description": "Composite daily liquidity gate.",
            "calculation_type": "derived_python",
            "calculation_expression": "amihud_z_252d - dollar_volume_z_252d + abs(gap_atr)",
            "calculation_dependencies": ["amihud_z_252d", "dollar_volume_z_252d", "gap_atr"],
            "source_job": "tasks.market_data.gold_market_data",
            "status": "reviewed",
        },
        updated_by="test",
        force_metadata=False,
    )

    assert row["description"] == "Composite daily liquidity gate."
    assert row["calculation_type"] == "derived_python"
    assert row["calculation_dependencies"] == ["amihud_z_252d", "dollar_volume_z_252d", "gap_atr"]
    assert row["status"] == "reviewed"


def test_load_seed_rows_applies_table_defaults(tmp_path) -> None:
    seed_path = tmp_path / "seed.json"
    seed_path.write_text(
        json.dumps(
            {
                "table_defaults": {
                    "market_data": {
                        "source_job": "tasks.market_data.gold_market_data",
                        "status": "reviewed",
                    }
                },
                "entries": [
                    {
                        "table_name": "market_data",
                        "column_name": "runner_base_age_days",
                        "description": "Runner-discovery base age.",
                        "calculation_type": "derived_python",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    rows = sync._load_seed_rows(seed_path)  # type: ignore[attr-defined]

    row = rows[("gold", "market_data", "runner_base_age_days")]
    assert row["source_job"] == "tasks.market_data.gold_market_data"
    assert row["status"] == "reviewed"
    assert row["description"] == "Runner-discovery base age."


def test_sync_gold_column_lookup_upserts_seeded_runner_rows(tmp_path) -> None:
    seed_path = tmp_path / "seed.json"
    seed_path.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "schema_name": "gold",
                        "table_name": "market_data",
                        "column_name": "runner_base_age_days",
                        "description": "Runner-discovery base age.",
                        "calculation_type": "derived_python",
                        "calculation_dependencies": ["runner_distance_to_20d_high_pct"],
                        "source_job": "tasks.market_data.gold_market_data",
                        "status": "reviewed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    fake_conn = _FakeConn()

    summary = sync.sync_gold_column_lookup(  # type: ignore[attr-defined]
        dsn="postgresql://test",
        seed_path=seed_path,
        tables=("market_data",),
        updated_by="test",
        connect_fn=lambda _dsn: fake_conn,
    )

    assert summary["live_columns"] == 2
    assert summary["upserted_rows"] == 2
    assert summary["seeded_rows"] == 1
    assert fake_conn.committed
    seeded_row = next(row for row in fake_conn.upsert_rows if row["column_name"] == "runner_base_age_days")
    assert seeded_row["description"] == "Runner-discovery base age."
    assert seeded_row["calculation_dependencies"] == ["runner_distance_to_20d_high_pct"]
    assert seeded_row["status"] == "reviewed"
    draft_row = next(row for row in fake_conn.upsert_rows if row["column_name"] == "runner_breakout_hold_1d")
    assert str(draft_row["description"]).startswith("TODO: Describe gold.market_data.runner_breakout_hold_1d")


def test_sync_gold_column_lookup_dry_run_does_not_write(tmp_path) -> None:
    seed_path = tmp_path / "seed.json"
    seed_path.write_text(json.dumps({"entries": []}), encoding="utf-8")
    fake_conn = _FakeConn()

    summary = sync.sync_gold_column_lookup(  # type: ignore[attr-defined]
        dsn="postgresql://test",
        seed_path=seed_path,
        tables=("market_data",),
        updated_by="test",
        dry_run=True,
        connect_fn=lambda _dsn: fake_conn,
    )

    assert summary["would_upsert_rows"] == 2
    assert summary["upserted_rows"] == 0
    assert fake_conn.upsert_rows == []
    assert not fake_conn.committed
