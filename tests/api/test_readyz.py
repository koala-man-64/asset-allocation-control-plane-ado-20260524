from __future__ import annotations

from fastapi.testclient import TestClient

from api.service import app as app_module
from api.service.app import create_app


class _FakeCursor:
    def __init__(self, missing_tables: list[str]) -> None:
        self._missing_tables = missing_tables

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def execute(self, sql: str, params: tuple[str, ...]) -> None:
        assert "to_regclass(object_name) IS NULL" in sql
        assert params == app_module._REQUIRED_POSTGRES_READY_TABLES

    def fetchall(self) -> list[tuple[str]]:
        return [(table,) for table in self._missing_tables]


class _FakeConnection:
    def __init__(self, missing_tables: list[str]) -> None:
        self._missing_tables = missing_tables

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._missing_tables)


def test_readyz_reports_missing_required_postgres_schema(monkeypatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://user:pass@example.test:5432/db")
    monkeypatch.setattr(
        app_module,
        "connect",
        lambda dsn: _FakeConnection(["core.broker_account_configurations"]),
    )

    response = TestClient(create_app()).get("/readyz")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "detail": "Required Postgres schema objects are missing.",
        "missingTables": ["core.broker_account_configurations"],
    }


def test_readyz_requires_kalshi_snapshot_schema() -> None:
    assert "core.kalshi_account_snapshots" in app_module._REQUIRED_POSTGRES_READY_TABLES


def test_readyz_is_ready_when_required_postgres_schema_exists(monkeypatch) -> None:
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://user:pass@example.test:5432/db")
    monkeypatch.setattr(app_module, "connect", lambda dsn: _FakeConnection([]))

    response = TestClient(create_app()).get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
