from __future__ import annotations

import json

import pytest

from core.config_library_repository import ConfigLibraryRepository, stable_config_hash


class _FakeCursor:
    def __init__(self, *, fetchone_results=None) -> None:
        self.fetchone_results = list(fetchone_results or [])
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


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor


def _rebalance_config() -> dict[str, object]:
    return {
        "cadence": "monthly",
        "dayRule": "last_trading_day",
        "anchor": "close",
        "tradeDelayBars": 1,
        "driftThresholdBps": 100,
        "maxTurnoverPerRebalance": 0.25,
    }


def test_create_config_if_missing_inserts_current_row_and_revision(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[None])
    monkeypatch.setattr("core.config_library_repository.connect", lambda _dsn: _FakeConnection(cursor))

    config = _rebalance_config()
    repo = ConfigLibraryRepository("postgresql://user:pass@localhost/db")
    saved = repo.create_config_if_missing(
        "rebalancePolicy",
        name="rp01_monthly_core_close",
        description="Core rebalance",
        config=config,
    )

    assert saved == {
        "name": "rp01_monthly_core_close",
        "description": "Core rebalance",
        "version": 1,
        "archived": False,
        "status": "active",
        "intendedUse": "research",
        "thesis": "",
        "whatToMonitor": [],
        "config": config,
        "created": True,
    }
    assert len(cursor.execute_calls) == 3
    current_sql, current_params = cursor.execute_calls[1]
    revision_sql, revision_params = cursor.execute_calls[2]
    payload = json.dumps(config)
    assert "INSERT INTO core.rebalance_policy_configs" in current_sql
    assert current_params == (
        "rp01_monthly_core_close",
        "Core rebalance",
        payload,
        "active",
        "research",
        "",
        "[]",
    )
    assert "INSERT INTO core.rebalance_policy_config_revisions" in revision_sql
    assert revision_params == (
        "rp01_monthly_core_close",
        "Core rebalance",
        payload,
        "active",
        "research",
        "",
        "[]",
        stable_config_hash(config),
    )


def test_create_config_if_missing_skips_same_hash_existing_row(monkeypatch) -> None:
    config = _rebalance_config()
    cursor = _FakeCursor(
        fetchone_results=[
            (3, "Existing description", config, "active", "validation", "Existing thesis", ["turnover"]),
        ]
    )
    monkeypatch.setattr("core.config_library_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = ConfigLibraryRepository("postgresql://user:pass@localhost/db")
    saved = repo.create_config_if_missing(
        "rebalancePolicy",
        name="rp01_monthly_core_close",
        description="Ignored preset description",
        config=config,
    )

    assert saved == {
        "name": "rp01_monthly_core_close",
        "description": "Existing description",
        "version": 3,
        "archived": False,
        "status": "active",
        "intendedUse": "validation",
        "thesis": "Existing thesis",
        "whatToMonitor": ["turnover"],
        "config": config,
        "created": False,
    }
    assert len(cursor.execute_calls) == 1


def test_create_config_if_missing_fails_on_same_name_different_config(monkeypatch) -> None:
    existing = _rebalance_config()
    replacement = {**existing, "driftThresholdBps": 200}
    cursor = _FakeCursor(
        fetchone_results=[
            (1, "User edited", json.dumps(existing), "active", "research", "", []),
        ]
    )
    monkeypatch.setattr("core.config_library_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = ConfigLibraryRepository("postgresql://user:pass@localhost/db")
    with pytest.raises(ValueError, match="already exists with different config"):
        repo.create_config_if_missing(
            "rebalancePolicy",
            name="rp01_monthly_core_close",
            description="Preset description",
            config=replacement,
        )

    assert len(cursor.execute_calls) == 1
