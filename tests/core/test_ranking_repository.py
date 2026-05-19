from __future__ import annotations

import json

from core.ranking_repository import RankingRepository, _stable_config_hash


class _FakeCursor:
    def __init__(self, *, fetchone_results=None, fetchall_result=None) -> None:
        self.fetchone_results = list(fetchone_results or [])
        self.fetchall_result = fetchall_result or []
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
        return self.fetchall_result


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor


def test_save_ranking_schema_increments_version(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[(2,)])
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")
    saved = repo.save_ranking_schema(
        name="quality-momentum",
        description="Composite schema",
        status="draft",
        intended_use="validation",
        thesis="Favor liquid compounders with stable momentum breadth.",
        what_to_monitor=["factor breadth", "turnover drift"],
        config={"groups": [], "regimeGate": {"blockedRegimes": ["high_volatility"]}},
    )

    assert saved["version"] == 3
    assert saved["status"] == "draft"
    assert saved["intendedUse"] == "validation"
    assert saved["thesis"] == "Favor liquid compounders with stable momentum breadth."
    assert saved["whatToMonitor"] == ["factor breadth", "turnover drift"]
    upsert_sql, upsert_params = cursor.execute_calls[1]
    assert "INSERT INTO core.ranking_schemas" in upsert_sql
    assert upsert_params == (
        "quality-momentum",
        "Composite schema",
        3,
        json.dumps({"groups": [], "regimeGate": {"blockedRegimes": ["high_volatility"]}}),
        "draft",
        "validation",
        "Favor liquid compounders with stable momentum breadth.",
        json.dumps(["factor breadth", "turnover drift"]),
    )


def test_get_ranking_schema_reads_detail(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            (
                "quality-momentum",
                "Composite schema",
                4,
                False,
                2,
                "active",
                "validation",
                "Watch breadth deterioration.",
                json.dumps(["breadth"]),
                "2026-03-08T00:00:00Z",
                json.dumps({"groups": [], "regimeGate": {"blockedRegimes": ["high_volatility"]}}),
            )
        ]
    )
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")
    result = repo.get_ranking_schema("quality-momentum")

    assert result == {
        "name": "quality-momentum",
        "description": "Composite schema",
        "version": 4,
        "archived": False,
        "usageCount": 2,
        "status": "active",
        "intendedUse": "validation",
        "thesis": "Watch breadth deterioration.",
        "whatToMonitor": ["breadth"],
        "updatedAt": "2026-03-08T00:00:00Z",
        "config": {"groups": [], "regimeGate": {"blockedRegimes": ["high_volatility"]}},
    }


def test_create_ranking_schema_if_missing_inserts_current_row_and_revision(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[None])
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")
    saved = repo.create_ranking_schema_if_missing(
        name="quality-momentum",
        description="System preset",
        status="active",
        intended_use="research",
        thesis="Baseline preset for operator workflows.",
        what_to_monitor=["coverage"],
        config={"groups": [], "overallTransforms": []},
    )

    assert saved == {
        "name": "quality-momentum",
        "version": 1,
        "description": "System preset",
        "archived": False,
        "status": "active",
        "intendedUse": "research",
        "thesis": "Baseline preset for operator workflows.",
        "whatToMonitor": ["coverage"],
        "config": {"groups": [], "overallTransforms": []},
        "created": True,
    }
    current_sql, current_params = cursor.execute_calls[1]
    revision_sql, revision_params = cursor.execute_calls[2]
    assert "INSERT INTO core.ranking_schemas" in current_sql
    assert current_params == (
        "quality-momentum",
        "System preset",
        json.dumps({"groups": [], "overallTransforms": []}),
        "active",
        "research",
        "Baseline preset for operator workflows.",
        json.dumps(["coverage"]),
    )
    assert "INSERT INTO core.ranking_schema_revisions" in revision_sql
    assert revision_params == (
        "quality-momentum",
        1,
        "System preset",
        json.dumps({"groups": [], "overallTransforms": []}),
        "active",
        "research",
        "Baseline preset for operator workflows.",
        json.dumps(["coverage"]),
        _stable_config_hash({"groups": [], "overallTransforms": []}),
    )


def test_create_ranking_schema_if_missing_skips_same_hash_existing_row(monkeypatch) -> None:
    existing_config = {"groups": [], "overallTransforms": []}
    cursor = _FakeCursor(
        fetchone_results=[
            (
                4,
                "Existing preset",
                json.dumps(existing_config),
                "active",
                "validation",
                "Existing thesis",
                json.dumps(["breadth"]),
            )
        ]
    )
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")
    saved = repo.create_ranking_schema_if_missing(
        name="quality-momentum",
        description="Ignored description",
        config=existing_config,
    )

    assert saved == {
        "name": "quality-momentum",
        "version": 4,
        "description": "Existing preset",
        "archived": False,
        "status": "active",
        "intendedUse": "validation",
        "thesis": "Existing thesis",
        "whatToMonitor": ["breadth"],
        "config": existing_config,
        "created": False,
    }
    assert len(cursor.execute_calls) == 2
    revision_sql, revision_params = cursor.execute_calls[1]
    assert "INSERT INTO core.ranking_schema_revisions" in revision_sql
    assert "ON CONFLICT (schema_name, version)" in revision_sql
    assert revision_params == (
        "quality-momentum",
        4,
        "Existing preset",
        json.dumps(existing_config),
        "active",
        "validation",
        "Existing thesis",
        json.dumps(["breadth"]),
        _stable_config_hash(existing_config),
    )


def test_create_ranking_schema_if_missing_fails_on_same_name_different_config(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[(1, "Existing preset", {"groups": [{"name": "old"}]}, "active", "research", "", [])]
    )
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")

    try:
        repo.create_ranking_schema_if_missing(
            name="quality-momentum",
            description="System preset",
            config={"groups": [], "overallTransforms": []},
        )
    except ValueError as exc:
        assert "already exists with different config" in str(exc)
    else:
        raise AssertionError("Expected conflicting ranking schema preset to fail.")


def test_archive_ranking_schema_returns_true_when_row_marked(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[("quality-momentum",)])
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")

    assert repo.archive_ranking_schema("quality-momentum") is True
    sql, params = cursor.execute_calls[0]
    assert "UPDATE core.ranking_schemas" in sql
    assert "SET archived = TRUE" in sql
    assert params == ("quality-momentum",)


def test_list_ranking_schema_revisions_normalizes_metadata(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchall_result=[
            (
                "quality-momentum",
                4,
                "Existing preset",
                json.dumps({"groups": [], "regimeGate": {"blockedRegimes": ["high_volatility"]}}),
                "active",
                "validation",
                "Existing thesis",
                json.dumps(["breadth"]),
                "11861ee8a53a810f79fd34558ee8004e",
                "2026-03-08T00:00:00Z",
                "2026-03-08T00:00:00Z",
            )
        ]
    )
    monkeypatch.setattr("core.ranking_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = RankingRepository("postgresql://user:pass@localhost/db")
    result = repo.list_ranking_schema_revisions("quality-momentum")

    assert result == [
        {
            "name": "quality-momentum",
            "version": 4,
            "description": "Existing preset",
            "config": {"groups": [], "regimeGate": {"blockedRegimes": ["high_volatility"]}},
            "status": "active",
            "intendedUse": "validation",
            "thesis": "Existing thesis",
            "whatToMonitor": ["breadth"],
            "configHash": "11861ee8a53a810f79fd34558ee8004e",
            "publishedAt": "2026-03-08T00:00:00Z",
            "createdAt": "2026-03-08T00:00:00Z",
        }
    ]
