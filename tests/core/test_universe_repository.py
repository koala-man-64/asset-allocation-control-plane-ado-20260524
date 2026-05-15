from __future__ import annotations

import json

import pytest

from core.universe_repository import UniverseRepository, _stable_config_hash


class _FakeCursor:
    def __init__(self, *, fetchone_results=None, fetchall_result=None, fetchall_results=None) -> None:
        self.fetchone_results = list(fetchone_results or [])
        self.fetchall_results = list(fetchall_results or ([] if fetchall_result is None else [fetchall_result]))
        self.execute_calls: list[tuple[str, tuple[object, ...] | None]] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, sql: str, params=None) -> None:
        self.execute_calls.append((sql, params))

    def fetchone(self):
        if self.fetchone_results:
            return self.fetchone_results.pop(0)
        return None

    def fetchall(self):
        if self.fetchall_results:
            return self.fetchall_results.pop(0)
        return []


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor


def test_save_universe_config_increments_version(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[(2,)])
    monkeypatch.setattr("core.universe_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = UniverseRepository("postgresql://user:pass@localhost/db")
    saved = repo.save_universe_config(
        name="large-cap-quality",
        description="Universe",
        config={"source": "postgres_gold"},
    )

    assert saved["version"] == 3
    upsert_sql, upsert_params = cursor.execute_calls[1]
    assert "INSERT INTO core.universe_configs" in upsert_sql
    assert upsert_params == (
        "large-cap-quality",
        "Universe",
        3,
        json.dumps({"source": "postgres_gold"}),
    )


def test_create_universe_config_if_missing_inserts_current_row_and_revision(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[None])
    monkeypatch.setattr("core.universe_repository.connect", lambda _dsn: _FakeConnection(cursor))

    config = {"source": "postgres_gold", "root": {"kind": "group", "operator": "and", "clauses": []}}
    repo = UniverseRepository("postgresql://user:pass@localhost/db")
    saved = repo.create_universe_config_if_missing(
        name="u01_us_liquid_core",
        description="US liquid core",
        config=config,
    )

    assert saved == {
        "name": "u01_us_liquid_core",
        "version": 1,
        "description": "US liquid core",
        "config": config,
        "created": True,
    }
    assert len(cursor.execute_calls) == 3
    current_sql, current_params = cursor.execute_calls[1]
    revision_sql, revision_params = cursor.execute_calls[2]
    payload = json.dumps(config)
    assert "INSERT INTO core.universe_configs" in current_sql
    assert current_params == ("u01_us_liquid_core", "US liquid core", payload)
    assert "INSERT INTO core.universe_config_revisions" in revision_sql
    assert revision_params == ("u01_us_liquid_core", "US liquid core", payload, _stable_config_hash(config))


def test_create_universe_config_if_missing_skips_same_hash_existing_row(monkeypatch) -> None:
    config = {"source": "postgres_gold", "root": {"kind": "group", "operator": "and", "clauses": []}}
    cursor = _FakeCursor(fetchone_results=[(2, "Existing description", config)])
    monkeypatch.setattr("core.universe_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = UniverseRepository("postgresql://user:pass@localhost/db")
    saved = repo.create_universe_config_if_missing(
        name="u01_us_liquid_core",
        description="Ignored preset description",
        config=config,
    )

    assert saved == {
        "name": "u01_us_liquid_core",
        "version": 2,
        "description": "Existing description",
        "config": config,
        "created": False,
    }
    assert len(cursor.execute_calls) == 1


def test_create_universe_config_if_missing_fails_on_same_name_different_config(monkeypatch) -> None:
    existing = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [{"kind": "condition", "field": "market.close", "operator": "gte", "value": 1}],
        },
    }
    replacement = {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [{"kind": "condition", "field": "market.close", "operator": "gte", "value": 5}],
        },
    }
    cursor = _FakeCursor(fetchone_results=[(1, "User-edited", json.dumps(existing))])
    monkeypatch.setattr("core.universe_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = UniverseRepository("postgresql://user:pass@localhost/db")
    with pytest.raises(ValueError, match="already exists with different config"):
        repo.create_universe_config_if_missing(
            name="u01_us_liquid_core",
            description="Preset description",
            config=replacement,
        )

    assert len(cursor.execute_calls) == 1


def test_get_universe_config_reads_detail(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            ("large-cap-quality", "Universe", 2, "2026-03-08T00:00:00Z", {"source": "postgres_gold"})
        ]
    )
    monkeypatch.setattr("core.universe_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = UniverseRepository("postgresql://user:pass@localhost/db")
    result = repo.get_universe_config("large-cap-quality")

    assert result == {
        "name": "large-cap-quality",
        "description": "Universe",
        "version": 2,
        "updated_at": "2026-03-08T00:00:00Z",
        "config": {"source": "postgres_gold"},
    }


def test_get_universe_config_references_reads_strategy_and_ranking_links(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchall_results=[
            [("mom-spy-res",), ("swing-quality",)],
            [("quality-rank",)],
        ]
    )
    monkeypatch.setattr("core.universe_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = UniverseRepository("postgresql://user:pass@localhost/db")
    result = repo.get_universe_config_references("large-cap-quality")

    assert result == {
        "strategies": ["mom-spy-res", "swing-quality"],
        "rankingSchemas": ["quality-rank"],
    }
