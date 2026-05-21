from __future__ import annotations

import json

from core.strategy_risk_profile_repository import StrategyRiskProfileRepository


class _FakeCursor:
    def __init__(self, *, fetchone_results=None, fetchall_results=None) -> None:
        self.fetchone_results = list(fetchone_results or [])
        self.fetchall_results = list(fetchall_results or [])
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


def test_save_strategy_risk_profile_increments_version(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[(2, False)])
    monkeypatch.setattr("core.strategy_risk_profile_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = StrategyRiskProfileRepository("postgresql://user:pass@localhost/db")
    saved = repo.save_strategy_risk_profile(
        name="quality-growth",
        description="Custom clone",
        config={
            "presetClass": "balanced",
            "positionPolicy": {
                "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                "maxOpenPositions": 20,
                "positionVolatilityTolerance": {
                    "metric": "realized_vol_20d",
                    "maxPct": 18,
                },
            },
        },
    )

    assert saved["version"] == 3
    upsert_sql, upsert_params = cursor.execute_calls[1]
    assert "INSERT INTO core.strategy_risk_profiles" in upsert_sql
    assert upsert_params == (
        "quality-growth",
        "Custom clone",
        "balanced",
        3,
        json.dumps(
            {
                "presetClass": "balanced",
                "positionPolicy": {
                    "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                    "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                    "maxOpenPositions": 20,
                    "positionVolatilityTolerance": {
                        "metric": "realized_vol_20d",
                        "maxPct": 18,
                    },
                },
            }
        ),
    )


def test_save_strategy_risk_profile_rejects_system_profile_edits(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[(1, True)])
    monkeypatch.setattr("core.strategy_risk_profile_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = StrategyRiskProfileRepository("postgresql://user:pass@localhost/db")

    try:
        repo.save_strategy_risk_profile(
            name="balanced",
            description="Should fail",
            config={
                "presetClass": "balanced",
                "positionPolicy": {
                    "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                    "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                    "maxOpenPositions": 20,
                },
            },
        )
    except ValueError as exc:
        assert "immutable" in str(exc)
    else:
        raise AssertionError("Expected system strategy risk profile save to be rejected.")


def test_get_strategy_risk_profile_reads_detail(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            (
                "balanced",
                "System preset",
                "balanced",
                1,
                True,
                "2026-04-26T00:00:00Z",
                {
                    "presetClass": "balanced",
                    "positionPolicy": {
                        "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                        "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                        "maxOpenPositions": 20,
                        "positionVolatilityTolerance": {
                            "metric": "realized_vol_20d",
                            "maxPct": 18,
                        },
                    },
                },
                6,
            )
        ]
    )
    monkeypatch.setattr("core.strategy_risk_profile_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = StrategyRiskProfileRepository("postgresql://user:pass@localhost/db")
    result = repo.get_strategy_risk_profile("balanced")

    assert result == {
        "name": "balanced",
        "description": "System preset",
        "presetClass": "balanced",
        "version": 1,
        "isSystem": True,
        "updatedAt": "2026-04-26T00:00:00Z",
        "config": {
            "presetClass": "balanced",
            "positionPolicy": {
                "targetPositionSize": {"mode": "pct_of_allocatable_capital", "value": 5},
                "maxPositionSize": {"mode": "pct_of_allocatable_capital", "value": 8},
                "maxOpenPositions": 20,
                "positionVolatilityTolerance": {
                    "metric": "realized_vol_20d",
                    "maxPct": 18,
                },
            },
        },
        "usageCount": 6,
    }


def test_list_strategy_risk_profiles_derives_position_policy_regime_gate(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchall_results=[
            [
                (
                    "balanced",
                    "System preset",
                    "balanced",
                    1,
                    True,
                    "2026-04-26T00:00:00Z",
                    {
                        "presetClass": "balanced",
                        "positionPolicy": {
                            "regimeGate": {"blockedRegimes": ["high_volatility"]},
                            "maxOpenPositions": 20,
                        },
                    },
                    6,
                )
            ]
        ]
    )
    monkeypatch.setattr("core.strategy_risk_profile_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = StrategyRiskProfileRepository("postgresql://user:pass@localhost/db")
    result = repo.list_strategy_risk_profiles()

    assert result == [
        {
            "name": "balanced",
            "description": "System preset",
            "presetClass": "balanced",
            "version": 1,
            "isSystem": True,
            "updatedAt": "2026-04-26T00:00:00Z",
            "usageCount": 6,
            "regimeGate": {"blockedRegimes": ["high_volatility"]},
        }
    ]


def test_get_strategy_risk_profile_references_reads_strategy_links(monkeypatch) -> None:
    cursor = _FakeCursor(fetchall_results=[[("mom-spy-res",), ("swing-quality",)]])
    monkeypatch.setattr("core.strategy_risk_profile_repository.connect", lambda _dsn: _FakeConnection(cursor))

    repo = StrategyRiskProfileRepository("postgresql://user:pass@localhost/db")
    result = repo.get_strategy_risk_profile_references("balanced")

    assert result == {"strategies": ["mom-spy-res", "swing-quality"]}
