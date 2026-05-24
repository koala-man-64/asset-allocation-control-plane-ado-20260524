from __future__ import annotations

import json

from core.strategy_repository import StrategyRepository, normalize_strategy_config_document


class _FakeCursor:
    def __init__(self, *, fetchone_result=None, fetchone_results=None, fetchall_result=None) -> None:
        self.fetchone_result = fetchone_result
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
        return self.fetchone_result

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


def _inline_universe() -> dict[str, object]:
    return {
        "source": "postgres_gold",
        "root": {
            "kind": "group",
            "operator": "and",
            "clauses": [
                {
                    "kind": "condition",
                    "table": "market_data",
                    "column": "close",
                    "operator": "gt",
                    "value": 1,
                }
            ],
        },
    }


def _spy_benchmark_strategy_config() -> dict[str, object]:
    return {
        "componentRefs": {
            "universe": {"name": "u00_spy_benchmark", "version": 1},
            "ranking": {"name": "benchmark_spy_identity_rank", "version": 1},
        },
        "universeConfigName": "u00_spy_benchmark",
        "universeConfigVersion": 1,
        "rankingSchemaName": "benchmark_spy_identity_rank",
        "rankingSchemaVersion": 1,
        "rebalance": "monthly",
        "longOnly": True,
        "topN": 1,
        "lookbackWindow": 1,
        "holdingPeriod": 252,
        "costModel": "default",
        "intrabarConflictPolicy": "stop_first",
        "exits": [],
    }


def test_get_strategy_config_reads_from_core_schema(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_result=(
            {
                "universe": {
                    "source": "postgres_gold",
                    "root": {
                        "kind": "group",
                        "operator": "and",
                        "clauses": [
                            {
                                "kind": "condition",
                                "table": "market_data",
                                "column": "close",
                                "operator": "gt",
                                "value": 10,
                            }
                        ],
                    },
                }
            },
        )
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")

    assert repo.get_strategy_config("momentum") == {
        "universe": {
            "source": "postgres_gold",
            "root": {
                "kind": "group",
                "operator": "and",
                "clauses": [
                    {
                        "kind": "condition",
                        "table": "market_data",
                        "column": "close",
                        "operator": "gt",
                        "value": 10,
                    }
                ],
            },
        }
    }
    sql, params = cursor.execute_calls[0]
    assert "FROM core.strategies" in sql
    assert params == ("momentum",)


def test_save_strategy_writes_to_core_schema(monkeypatch) -> None:
    cursor = _FakeCursor()

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={"rebalance": "monthly"},
        strategy_type="configured",
        description="Monthly momentum",
    )

    sql, params = cursor.execute_calls[0]
    assert "INSERT INTO core.strategies" in sql
    assert params == (
        "momentum",
        json.dumps({"rebalance": "monthly"}),
        "configured",
        "Monthly momentum",
        "momentum",
    )


def test_get_strategy_reads_metadata_and_config(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_result=(
            "momentum",
            "configured",
            "Monthly momentum",
            "momentum",
            "2026-03-07T00:00:00Z",
            {"rebalance": "monthly"},
        )
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")

    assert repo.get_strategy("momentum") == {
        "name": "momentum",
        "type": "configured",
        "description": "Monthly momentum",
        "output_table_name": "momentum",
        "updated_at": "2026-03-07T00:00:00Z",
        "config": {"rebalance": "monthly"},
    }
    sql, params = cursor.execute_calls[0]
    assert "SELECT name, type, description, output_table_name, updated_at, config" in sql
    assert params == ("momentum",)


def test_list_strategies_reads_from_core_schema(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchall_result=[
            ("momentum", "configured", "Monthly momentum", "momentum", "2026-03-07T00:00:00Z"),
        ]
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")

    assert repo.list_strategies() == [
        {
            "name": "momentum",
            "type": "configured",
            "description": "Monthly momentum",
            "output_table_name": "momentum",
            "updated_at": "2026-03-07T00:00:00Z",
        }
    ]
    sql, params = cursor.execute_calls[0]
    assert "FROM core.strategies" in sql
    assert params is None


def test_delete_strategy_deletes_from_core_schema(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_result=("momentum",))

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")

    assert repo.delete_strategy("momentum") is True
    sql, params = cursor.execute_calls[0]
    assert "DELETE FROM core.strategies" in sql
    assert "RETURNING name" in sql
    assert params == ("momentum",)


def test_normalize_strategy_config_document_removes_disabled_structures() -> None:
    normalized = normalize_strategy_config_document(
        {
            "rebalance": "monthly",
            "regimePolicy": {
                "enabled": False,
                "modelName": "legacy-regime",
            },
            "exits": [
                {"enabled": False, "kind": "stop_loss"},
                {"enabled": True, "kind": "take_profit", "threshold": 0.1},
            ],
        }
    )

    assert "regimePolicy" not in normalized
    assert normalized["exits"] == [{"kind": "take_profit", "threshold": 0.1}]


def test_create_strategy_if_missing_skips_identical_existing_strategy(monkeypatch) -> None:
    config = _spy_benchmark_strategy_config()
    cursor = _FakeCursor(
        fetchone_results=[
            (
                "benchmark_spy_buy_hold",
                "configured",
                "Long-only SPY benchmark",
                json.dumps(config),
            ),
            (1,),
        ]
    )
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    result = repo.create_strategy_if_missing(
        name="benchmark_spy_buy_hold",
        config=config,
        strategy_type="configured",
        description="Long-only SPY benchmark",
    )

    assert result["created"] is False
    assert result["version"] == 1
    assert result["config"] == config
    assert not any("INSERT INTO core.strategies" in sql for sql, _params in cursor.execute_calls)
    assert not any("INSERT INTO core.strategy_revisions" in sql for sql, _params in cursor.execute_calls)


def test_create_strategy_if_missing_fails_on_same_name_config_drift(monkeypatch) -> None:
    config = _spy_benchmark_strategy_config()
    existing = dict(config)
    existing["holdingPeriod"] = 21
    cursor = _FakeCursor(
        fetchone_results=[
            (
                "benchmark_spy_buy_hold",
                "configured",
                "Long-only SPY benchmark",
                existing,
            ),
        ]
    )
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    try:
        repo.create_strategy_if_missing(
            name="benchmark_spy_buy_hold",
            config=config,
            strategy_type="configured",
            description="Long-only SPY benchmark",
        )
    except ValueError as exc:
        assert "already exists with different config" in str(exc)
    else:
        raise AssertionError("create_strategy_if_missing should reject same-name config drift")

    assert not any("INSERT INTO core.strategies" in sql for sql, _params in cursor.execute_calls)
    assert not any("INSERT INTO core.strategy_revisions" in sql for sql, _params in cursor.execute_calls)


def test_save_strategy_strips_legacy_enabled_fields(monkeypatch) -> None:
    cursor = _FakeCursor()

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={
            "rebalance": "monthly",
            "regimePolicy": {"enabled": True, "modelName": "steady"},
            "exits": [
                {"enabled": False, "kind": "stop_loss"},
                {"enabled": True, "kind": "take_profit", "threshold": 0.2},
            ],
        },
        strategy_type="configured",
        description="Monthly momentum",
    )

    _sql, params = cursor.execute_calls[0]
    assert params is not None
    persisted = json.loads(params[1])
    assert "regimePolicy" not in persisted
    assert persisted["regimeSource"] == {"modelName": "steady", "modelVersion": None}
    assert persisted["exits"] == [{"kind": "take_profit", "threshold": 0.2}]


def test_save_strategy_round_trips_structured_policy_fields(monkeypatch) -> None:
    cursor = _FakeCursor()

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={
            "rebalance": "weekly",
            "rebalancePolicy": {
                "frequency": "every_bar",
                "executionTiming": "next_bar_open",
                "driftThresholdPct": 2.0,
                "minTradeNotional": 100.0,
            },
            "strategyRiskPolicy": {
                "stopLoss": {
                    "thresholdPct": 8.0,
                    "action": "reduce_exposure",
                    "reductionPct": 50.0,
                },
                "strategyVolatilityTolerance": {
                    "metric": "realized_vol_20d",
                    "maxPct": 16.0,
                },
                "exposureLimits": {
                    "drawdownReducePct": 8.0,
                    "drawdownBlockPct": 12.0,
                },
                "reentry": {"cooldownBars": 3, "requireApproval": True},
            },
        },
        strategy_type="configured",
        description="Policy momentum",
    )

    _sql, params = cursor.execute_calls[0]
    assert params is not None
    persisted = json.loads(params[1])
    assert persisted["rebalancePolicy"]["frequency"] == "every_bar"
    assert persisted["rebalancePolicy"]["driftThresholdPct"] == 2.0
    assert persisted["strategyRiskPolicy"]["stopLoss"]["thresholdPct"] == 8.0
    assert persisted["strategyRiskPolicy"]["strategyVolatilityTolerance"]["metric"] == "realized_vol_20d"
    assert persisted["strategyRiskPolicy"]["reentry"]["requireApproval"] is True


def test_save_strategy_resolves_pinned_configuration_libraries(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            ("quality-ranking", 7, "Ranking", {"groups": []}),
            ("large-cap-quality", 5, "Universe", {"source": "postgres_gold"}),
            ("observe-default", 2, "Regime policy", {"modelName": "default-regime", "modelVersion": 3, "mode": "observe_only"}),
            (
                "balanced-risk",
                4,
                "Risk policy",
                {
                    "policy": {
                        "scope": "strategy",
                        "stopLoss": {"thresholdPct": 8, "action": "reduce_exposure", "reductionPct": 50},
                        "strategyVolatilityTolerance": {
                            "metric": "realized_vol_60d",
                            "maxPct": 14,
                        },
                        "exposureLimits": {
                            "drawdownReducePct": 8,
                            "drawdownBlockPct": 12,
                        },
                    }
                },
            ),
            (
                "standard-exits",
                6,
                "Exit rules",
                {
                    "intrabarConflictPolicy": "priority_order",
                    "exits": [{"id": "stop-8", "type": "stop_loss_fixed", "value": 0.08}],
                },
            ),
            (2,),
        ]
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={
            "universeConfigName": "large-cap-quality",
            "rankingSchemaName": "quality-ranking",
            "regimePolicyConfigName": "observe-default",
            "riskPolicyName": "balanced-risk",
            "exitRuleSetName": "standard-exits",
        },
        strategy_type="configured",
        description="Pinned momentum",
    )

    insert_sql, insert_params = cursor.execute_calls[5]
    assert "INSERT INTO core.strategies" in insert_sql
    assert insert_params is not None
    persisted = json.loads(insert_params[1])
    assert persisted["rankingSchemaVersion"] == 7
    assert persisted["universeConfigName"] == "large-cap-quality"
    assert persisted["universeConfigVersion"] == 5
    assert persisted["regimeSource"] == {"modelName": "default-regime", "modelVersion": 3}
    assert "regimePolicyConfigVersion" not in persisted
    assert "regimePolicy" not in persisted
    assert persisted["riskPolicyVersion"] == 4
    assert persisted["strategyRiskPolicy"]["stopLoss"]["thresholdPct"] == 8
    assert persisted["strategyRiskPolicy"]["strategyVolatilityTolerance"]["metric"] == "realized_vol_60d"
    assert persisted["exitRuleSetVersion"] == 6
    assert persisted["intrabarConflictPolicy"] == "priority_order"
    assert persisted["exits"][0]["id"] == "stop-8"


def test_save_strategy_resolves_component_refs_and_dual_writes_legacy_fields(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            ("quality-ranking", 7, "Ranking", {"groups": []}),
            ("large-cap-quality", 5, "Universe", {"source": "postgres_gold"}),
            ("observe-default", 2, "Regime policy", {"modelName": "default-regime", "modelVersion": 3, "mode": "observe_only"}),
            (
                "monthly-last",
                1,
                "Rebalance",
                {"cadence": "monthly", "dayRule": "last_trading_day", "anchor": "close", "tradeDelayBars": 1},
            ),
            (
                "balanced-risk",
                4,
                "Risk policy",
                {
                    "policy": {
                        "scope": "strategy",
                        "stopLoss": {"thresholdPct": 8, "action": "reduce_exposure", "reductionPct": 50},
                        "strategyVolatilityTolerance": {
                            "metric": "realized_vol_20d",
                            "maxPct": 16,
                        },
                    }
                },
            ),
            (
                "rank-decay",
                6,
                "Exit rules",
                {
                    "intrabarConflictPolicy": "priority_order",
                    "exits": [{"id": "rank-decay", "type": "rank_decay", "rankThreshold": 30}],
                },
            ),
            (2,),
        ]
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={
            "componentRefs": {
                "universe": {"name": "large-cap-quality", "version": 5},
                "ranking": {"name": "quality-ranking", "version": 7},
                "regimePolicy": {"name": "observe-default", "version": 2},
                "rebalance": {"name": "monthly-last", "version": 1},
                "riskPolicy": {"name": "balanced-risk", "version": 4},
                "exitPolicy": {"name": "rank-decay", "version": 6},
            },
            "rebalance": "monthly",
        },
        strategy_type="configured",
        description="Pinned momentum",
    )

    insert_sql, insert_params = cursor.execute_calls[6]
    assert "INSERT INTO core.strategies" in insert_sql
    assert insert_params is not None
    persisted = json.loads(insert_params[1])
    assert persisted["componentRefs"]["rebalance"] == {"name": "monthly-last", "version": 1}
    assert persisted["universeConfigName"] == "large-cap-quality"
    assert persisted["rankingSchemaName"] == "quality-ranking"
    assert "regimePolicy" not in persisted["componentRefs"]
    assert persisted["regimeSource"] == {"modelName": "default-regime", "modelVersion": 3}
    assert "regimePolicyConfigName" not in persisted
    assert persisted["riskPolicyName"] == "balanced-risk"
    assert persisted["strategyRiskPolicy"]["strategyVolatilityTolerance"]["maxPct"] == 16
    assert persisted["exitRuleSetName"] == "rank-decay"
    assert persisted["rebalancePolicy"]["cadence"] == "monthly"
    assert persisted["exits"][0]["type"] == "rank_decay"


def test_save_strategy_pins_risk_profile_revision(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            ("quality-ranking", 4, "Ranking", {"groups": []}),
            ("large-cap-quality", 9, "Universe", {"source": "postgres_gold"}),
            (3,),
            (6,),
        ]
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={
            "universeConfigName": "large-cap-quality",
            "rankingSchemaName": "quality-ranking",
            "riskProfileName": "balanced",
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
        strategy_type="configured",
        description="Monthly momentum",
    )

    revision_sql, revision_params = cursor.execute_calls[-1]
    assert "INSERT INTO core.strategy_revisions" in revision_sql
    assert revision_params is not None
    assert revision_params[4] == "quality-ranking"
    assert revision_params[5] == 4
    assert revision_params[6] == "large-cap-quality"
    assert revision_params[7] == 9
    assert revision_params[8] == "balanced"
    assert revision_params[9] == 3


def test_save_strategy_persists_weighted_regime_playbook_refs(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            ("risk-on-core", 2, "Risk-on sleeve", {"universe": _inline_universe()}),
            (3,),
        ]
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="orchestrator",
        config={
            "universe": _inline_universe(),
            "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
            "regimeGates": {
                "risk-on": {
                    "when": {"requiredRegimes": ["trending_up"]},
                    "allocations": [
                        {"strategyRef": {"name": "risk-on-core", "version": 2}, "weight": 3.0}
                    ],
                }
            },
        },
        strategy_type="configured",
        description="Regime playbook",
    )

    assert "FROM core.strategy_revisions" in cursor.execute_calls[0][0]
    insert_sql, insert_params = cursor.execute_calls[1]
    assert "INSERT INTO core.strategies" in insert_sql
    assert insert_params is not None
    persisted = json.loads(insert_params[1])
    assert persisted["regimeGates"]["risk-on"]["allocations"][0]["strategyRef"] == {
        "name": "risk-on-core",
        "version": 2,
    }


def test_save_strategy_records_generated_provenance_for_saved_revision(monkeypatch) -> None:
    cursor = _FakeCursor(fetchone_results=[(5,)])
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    result = repo.save_strategy(
        name="generated-quality-momentum",
        config={"universe": _inline_universe()},
        strategy_type="configured",
        description="Generated draft",
        generated_provenance={
            "generationRequestId": "genreq-123",
            "promptFingerprint": "sha256:prompt-abcdef1234567890",
            "promptSummary": "Redacted summary of the requested strategy.",
            "sourceContext": ["strategy workspace draft"],
            "model": "strategy-draft-v1",
            "generatedAt": "2026-05-24T12:00:00Z",
            "outputFingerprint": "sha256:output-abcdef1234567890",
            "assumptions": ["monthly rebalance"],
            "warnings": ["Review liquidity filters before backtest."],
            "unresolvedRequirements": ["Confirm benchmark."],
        },
        actor="operator@example.com",
    )

    provenance_sql, provenance_params = cursor.execute_calls[-1]
    assert "INSERT INTO core.generated_strategy_provenance" in provenance_sql
    assert provenance_params is not None
    assert result["version"] == 5
    assert result["provenance_id"] == provenance_params[0]
    assert provenance_params[1] == "generated-quality-momentum"
    assert provenance_params[2] == 5
    assert provenance_params[3] == "genreq-123"
    assert provenance_params[4] == "sha256:prompt-abcdef1234567890"
    assert provenance_params[5] == "Redacted summary of the requested strategy."
    assert json.loads(provenance_params[6]) == ["strategy workspace draft"]
    assert provenance_params[7] == "strategy-draft-v1"
    assert provenance_params[9] == "sha256:output-abcdef1234567890"
    assert provenance_params[13] == "operator@example.com"


def test_save_strategy_rejects_regime_playbook_without_regime_source(monkeypatch) -> None:
    cursor = _FakeCursor()
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    try:
        repo.save_strategy(
            name="orchestrator",
            config={
                "universe": _inline_universe(),
                "regimeGates": {
                    "risk-on": {
                        "when": {"requiredRegimes": ["trending_up"]},
                        "allocations": [
                            {"strategyRef": {"name": "risk-on-core", "version": 2}, "weight": 1.0}
                        ],
                    }
                },
            },
        )
    except ValueError as exc:
        assert "regimeSource is required" in str(exc)
    else:
        raise AssertionError("save_strategy should reject regimeGates without regimeSource")

    assert not any("INSERT INTO core.strategies" in sql for sql, _params in cursor.execute_calls)


def test_save_strategy_rejects_position_regime_gate_without_regime_source(monkeypatch) -> None:
    cursor = _FakeCursor()
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    try:
        repo.save_strategy(
            name="momentum",
            config={
                "universe": _inline_universe(),
                "positionPolicy": {
                    "regimeGate": {"blockedRegimes": ["high_volatility"]},
                    "maxOpenPositions": 20,
                },
            },
        )
    except ValueError as exc:
        assert "position configuration uses regimeGate" in str(exc)
    else:
        raise AssertionError("save_strategy should reject positionPolicy.regimeGate without regimeSource")

    assert not any("INSERT INTO core.strategies" in sql for sql, _params in cursor.execute_calls)


def test_save_strategy_persists_position_regime_gate_with_regime_source(monkeypatch) -> None:
    cursor = _FakeCursor()
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    repo.save_strategy(
        name="momentum",
        config={
            "universe": _inline_universe(),
            "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
            "positionPolicy": {
                "regimeGate": {"blockedRegimes": ["high_volatility"]},
                "maxOpenPositions": 20,
            },
        },
    )

    insert_sql, insert_params = next(
        (sql, params) for sql, params in cursor.execute_calls if "INSERT INTO core.strategies" in sql
    )
    assert insert_params is not None
    persisted = json.loads(insert_params[1])
    assert persisted["positionPolicy"]["regimeGate"] == {"blockedRegimes": ["high_volatility"]}


def test_save_strategy_rejects_self_referencing_regime_playbook(monkeypatch) -> None:
    cursor = _FakeCursor()
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    try:
        repo.save_strategy(
            name="orchestrator",
            config={
                "universe": _inline_universe(),
                "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
                "regimeGates": {
                    "risk-on": {
                        "when": {"requiredRegimes": ["trending_up"]},
                        "allocations": [
                            {"strategyRef": {"name": "orchestrator", "version": 1}, "weight": 1.0}
                        ],
                    }
                },
            },
        )
    except ValueError as exc:
        assert "cannot reference strategy 'orchestrator' itself" in str(exc)
    else:
        raise AssertionError("save_strategy should reject self-referencing regimeGates")


def test_save_strategy_rejects_nested_regime_playbook_reference(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_results=[
            (
                "risk-on-core",
                2,
                "Nested sleeve",
                {
                    "universe": _inline_universe(),
                    "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
                    "regimeGates": {
                        "nested": {
                            "when": {"requiredRegimes": ["low_volatility"]},
                            "allocations": [
                                {"strategyRef": {"name": "low-vol-core", "version": 1}, "weight": 1.0}
                            ],
                        }
                    },
                },
            ),
        ]
    )
    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    try:
        repo.save_strategy(
            name="orchestrator",
            config={
                "universe": _inline_universe(),
                "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
                "regimeGates": {
                    "risk-on": {
                        "when": {"requiredRegimes": ["trending_up"]},
                        "allocations": [
                            {"strategyRef": {"name": "risk-on-core", "version": 2}, "weight": 1.0}
                        ],
                    }
                },
            },
        )
    except ValueError as exc:
        assert "nested regime playbooks are not supported" in str(exc)
    else:
        raise AssertionError("save_strategy should reject nested playbook references")


def test_get_strategy_revision_reads_risk_profile_pins(monkeypatch) -> None:
    cursor = _FakeCursor(
        fetchone_result=(
            "momentum",
            7,
            "Monthly momentum",
            {
                "rebalance": "monthly",
                "riskProfileName": "balanced",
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
            "quality-ranking",
            4,
            "large-cap-quality",
            9,
            "balanced",
            3,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            "published",
            "hash-1",
            "2026-04-26T00:00:00Z",
            "2026-04-26T00:00:00Z",
        )
    )

    monkeypatch.setattr(
        "core.strategy_repository.connect",
        lambda _dsn: _FakeConnection(cursor),
    )

    repo = StrategyRepository("postgresql://user:pass@localhost/db")
    result = repo.get_strategy_revision("momentum")

    assert result is not None
    assert result["risk_profile_name"] == "balanced"
    assert result["risk_profile_version"] == 3
    assert result["config"]["riskProfileName"] == "balanced"
    assert result["config"]["positionPolicy"]["positionVolatilityTolerance"]["maxPct"] == 18
