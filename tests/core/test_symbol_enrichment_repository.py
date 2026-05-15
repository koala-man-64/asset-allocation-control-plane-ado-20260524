from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from core import symbol_enrichment_repository as repo


class _FakeCursor:
    def __init__(
        self,
        *,
        fetchone_results: list[Any],
        fetchall_results: list[list[Any]] | None = None,
        forbid_mutations: bool = True,
    ) -> None:
        self.fetchone_results = fetchone_results
        self.fetchall_results = fetchall_results or []
        self.forbid_mutations = forbid_mutations
        self.queries: list[str] = []
        self.params: list[Any] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, query: str, params: Any = None) -> None:
        normalized = " ".join(query.upper().split())
        mutation_tokens = (" UPDATE ", " INSERT ", " DELETE ", " MERGE ", " ALTER ", " DROP ", " CREATE ")
        if self.forbid_mutations:
            assert not any(token in f" {normalized} " for token in mutation_tokens)
        self.queries.append(query)
        self.params.append(params)

    def fetchone(self) -> Any:
        return self.fetchone_results.pop(0)

    def fetchall(self) -> list[Any]:
        return self.fetchall_results.pop(0)


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self.cursor_instance = cursor

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self.cursor_instance


def test_list_symbol_cleanup_work_is_read_only_and_maps_review_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 5, 14, tzinfo=timezone.utc)
    cursor = _FakeCursor(
        fetchone_results=[
            (
                "run-1",
                "failed",
                "fill_missing",
                0,
                0,
                1,
                1,
                1,
                1,
                1,
                0,
                now,
                now,
            ),
            (2,),
        ],
        fetchall_results=[
            [
                (
                    "work-failed",
                    "run-1",
                    "MSFT",
                    "failed",
                    ["sector_norm"],
                    2,
                    "symbol-cleanup-worker",
                    now,
                    now,
                    "Provider returned no sector evidence.",
                    0,
                    1,
                    0,
                    0,
                    None,
                    now,
                    now,
                ),
                (
                    "work-completed",
                    "run-1",
                    "AAPL",
                    "completed",
                    ["sector_norm", "issuer_summary_short"],
                    1,
                    "symbol-cleanup-worker",
                    now,
                    now,
                    None,
                    1,
                    0,
                    1,
                    0,
                    {
                        "symbol": "AAPL",
                        "profile": {
                            "sector_norm": "Technology",
                            "issuer_summary_short": "Global consumer electronics platform.",
                        },
                        "model": "gpt-5.4-mini",
                        "confidence": 0.91,
                        "warnings": ["issuer summary truncated"],
                    },
                    now,
                    now,
                ),
            ],
        ],
    )

    monkeypatch.setattr(repo, "connect", lambda dsn: _FakeConnection(cursor))

    result = repo.list_symbol_cleanup_work(
        "postgresql://example",
        "run-1",
        status="failed",
        limit=25,
        offset=10,
    )

    assert result.run.runId == "run-1"
    assert result.run.status == "failed"
    assert result.totalCount == 2
    assert result.limit == 25
    assert result.offset == 10
    assert result.items[0].lastError == "Provider returned no sector evidence."
    assert result.items[1].result is not None
    assert result.items[1].result.warnings == ["issuer summary truncated"]
    assert cursor.params[1] == ("run-1", "failed")
    assert cursor.params[2] == ("run-1", "failed", 25, 10)


def test_fail_symbol_cleanup_work_sets_rejected_count_for_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 5, 14, tzinfo=timezone.utc)
    cursor = _FakeCursor(
        fetchone_results=[
            ("run-1", "claimed"),
            (
                "run-1",
                "failed",
                "fill_missing",
                0,
                0,
                0,
                1,
                0,
                1,
                0,
                0,
                now,
                now,
            ),
        ],
        forbid_mutations=False,
    )

    monkeypatch.setattr(repo, "connect", lambda dsn: _FakeConnection(cursor))

    result = repo.fail_symbol_cleanup_work(
        "postgresql://example",
        work_id="work-1",
        error="Provider returned no sector evidence.",
    )

    assert result.runId == "run-1"
    assert result.failedCount == 1
    assert result.rejectedUpdateCount == 1
    work_update_sql = " ".join(cursor.queries[1].split())
    assert "rejected_update_count = 1" in work_update_sql
