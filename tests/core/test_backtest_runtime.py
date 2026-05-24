from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from core.backtest_runtime import (
    PolicyRuntimeState,
    ResolvedBacktestDefinition,
    _apply_strategy_risk_policy,
    _gate_decision,
    _load_slow_frames,
    _regime_activation_multiplier,
    _regime_context_for_session,
    _schedule_rebalance_targets,
    _score_snapshot,
    _strategy_regime_playbook_decision,
    validate_backtest_submission,
)
from core.ranking_engine.contracts import RankingSchemaConfig
from core.strategy_engine.contracts import StrategyConfig, UniverseDefinition
from core.strategy_engine import universe as universe_service
from core.strategy_engine.position_state import PositionState


class _CursorDescription:
    def __init__(self, name: str) -> None:
        self.name = name


class _FrameCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query = ""
        self.params: list[object] | None = None
        self.description = [
            _CursorDescription("as_of"),
            _CursorDescription("symbol"),
            _CursorDescription("__backtest_value_0"),
        ]

    def __enter__(self) -> "_FrameCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, query: str, params: list[object]) -> None:
        self.query = query
        self.params = params

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _FrameConnection:
    def __init__(self, cursor: _FrameCursor) -> None:
        self.cursor_instance = cursor

    def __enter__(self) -> "_FrameConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def cursor(self) -> _FrameCursor:
        return self.cursor_instance


def _sample_universe() -> UniverseDefinition:
    return UniverseDefinition.model_validate(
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
                        "value": 1,
                    }
                ],
            },
        }
    )


def _sample_definition() -> ResolvedBacktestDefinition:
    universe = _sample_universe()
    return ResolvedBacktestDefinition(
        strategy_name="mom-spy-res",
        strategy_version=3,
        strategy_config=StrategyConfig.model_validate(
            {
                "universeConfigName": "large-cap-quality",
                "rebalance": "weekly",
                "longOnly": True,
                "topN": 2,
                "lookbackWindow": 20,
                "holdingPeriod": 5,
                "costModel": "default",
                "rankingSchemaName": "quality",
                "intrabarConflictPolicy": "stop_first",
                "exits": [],
            }
        ),
        strategy_config_raw={
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 2,
            "lookbackWindow": 20,
            "holdingPeriod": 5,
            "costModel": "default",
            "rankingSchemaName": "quality",
            "intrabarConflictPolicy": "stop_first",
            "exits": [],
        },
        strategy_universe=universe,
        ranking_schema_name="quality",
        ranking_schema_version=7,
        ranking_schema=RankingSchemaConfig.model_validate(
            {
                "groups": [
                    {
                        "name": "quality",
                        "weight": 1,
                        "factors": [
                            {
                                "name": "f1",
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
        ranking_universe_name="large-cap-quality",
        ranking_universe_version=5,
        ranking_universe=universe,
    )


def test_load_slow_frames_queries_core_schema_and_aliases_security_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = _FrameCursor(rows=[(pd.Timestamp("2026-01-01T00:00:00Z"), "spy", "SPY")])
    monkeypatch.setattr("core.backtest_runtime.connect", lambda _dsn: _FrameConnection(cursor))
    table_specs = {
        "symbols": universe_service.UniverseTableSpec(
            schema="core",
            name="symbols",
            as_of_column="updated_at",
            as_of_kind="slower",
            columns={
                "updated_at": universe_service.UniverseColumnSpec(
                    "updated_at",
                    "timestamp with time zone",
                    "datetime",
                    universe_service._NUMBER_OPERATORS,
                ),
                "symbol": universe_service.UniverseColumnSpec(
                    "symbol",
                    "text",
                    "string",
                    universe_service._STRING_OPERATORS,
                ),
            },
        )
    }

    frames = _load_slow_frames(
        "postgresql://test",
        table_specs=table_specs,
        required_columns={"symbols": {"symbol"}},
        as_of_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        bar_size=None,
    )

    assert 'FROM "core"."symbols"' in cursor.query
    assert 'AS "__backtest_value_0"' in cursor.query
    assert cursor.params == [datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc)]
    assert frames["symbols"]["symbol"].tolist() == ["SPY"]
    assert frames["symbols"]["symbols__symbol"].tolist() == ["SPY"]


def test_score_snapshot_breaks_ties_by_symbol() -> None:
    ranked = _score_snapshot(
        pd.DataFrame(
            {
                "date": [pd.Timestamp("2026-03-03T14:30:00Z")] * 3,
                "symbol": ["MSFT", "AAPL", "NVDA"],
                "market_data__close": [10.0, 10.0, 10.0],
                "market_data__return_20d": [0.5, 0.5, 0.2],
            }
        ),
        definition=_sample_definition(),
        rebalance_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
    )

    assert ranked["symbol"].tolist()[:2] == ["AAPL", "MSFT"]
    assert ranked["ordinal"].tolist()[:2] == [1, 2]


def _policy_config(**overrides) -> StrategyConfig:
    payload = {
        "universeConfigName": "large-cap-quality",
        "rebalance": "weekly",
        "longOnly": True,
        "topN": 2,
        "lookbackWindow": 20,
        "holdingPeriod": 5,
        "costModel": "default",
        "rankingSchemaName": "quality",
        "intrabarConflictPolicy": "stop_first",
        "exits": [],
    }
    payload.update(overrides)
    return StrategyConfig.model_validate(payload)


def test_structured_rebalance_policy_honors_every_n_bars_and_manual_skip() -> None:
    records = [
        {"symbol": "MSFT", "selected": True, "target_weight": 1.0},
    ]
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")],
            "symbol": ["MSFT"],
            "market_data__close": [100.0],
            "market_data__open": [100.0],
        }
    )
    events: list[dict[str, object]] = []
    state = PolicyRuntimeState()
    policy = _policy_config(rebalancePolicy={"frequency": "every_n_bars", "intervalBars": 2}).rebalancePolicy

    first_targets = _schedule_rebalance_targets(
        records,
        policy=policy,
        risk_policy=None,
        state=state,
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )
    skipped_targets = _schedule_rebalance_targets(
        records,
        policy=policy,
        risk_policy=None,
        state=state,
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        bar_index=1,
        policy_event_rows=events,
    )
    second_targets = _schedule_rebalance_targets(
        records,
        policy=policy,
        risk_policy=None,
        state=state,
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 40, tzinfo=timezone.utc),
        bar_index=2,
        policy_event_rows=events,
    )

    assert first_targets == {"MSFT": 1.0}
    assert skipped_targets is None
    assert second_targets == {"MSFT": 1.0}

    manual_events: list[dict[str, object]] = []
    manual_policy = _policy_config(rebalancePolicy={"frequency": "manual"}).rebalancePolicy
    assert (
        _schedule_rebalance_targets(
            records,
            policy=manual_policy,
            risk_policy=None,
            state=PolicyRuntimeState(),
            positions={},
            snapshot=snapshot,
            previous_close_by_symbol={},
            close_equity=100000.0,
            current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            bar_index=0,
            policy_event_rows=manual_events,
        )
        is None
    )
    assert manual_events[0]["reason_code"] == "manual_mode"


def test_rebalance_policy_applies_drift_turnover_and_reentry_constraints() -> None:
    policy = _policy_config(
        rebalancePolicy={
            "frequency": "every_bar",
            "maxTurnoverPct": 10.0,
            "allowPartialRebalance": True,
        },
        strategyRiskPolicy={
            "stopLoss": {"thresholdPct": 8.0, "action": "reduce_exposure", "reductionPct": 50.0},
            "reentry": {"cooldownBars": 1},
        },
    )
    state = PolicyRuntimeState(position_cooldown_until={"MSFT": 0})
    events: list[dict[str, object]] = []
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")],
            "symbol": ["MSFT"],
            "market_data__close": [100.0],
            "market_data__open": [100.0],
        }
    )

    targets = _schedule_rebalance_targets(
        [{"symbol": "MSFT", "selected": True, "target_weight": 1.0}],
        policy=policy.rebalancePolicy,
        risk_policy=policy.strategyRiskPolicy,
        state=state,
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {}
    assert any(event["reason_code"] == "cooldown" for event in events)

    state = PolicyRuntimeState()
    events = []
    targets = _schedule_rebalance_targets(
        [{"symbol": "MSFT", "selected": True, "target_weight": 1.0}],
        policy=policy.rebalancePolicy,
        risk_policy=policy.strategyRiskPolicy,
        state=state,
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {"MSFT": 0.1}
    assert any(event["reason_code"] == "turnover_cap" and event["action"] == "partial_rebalance" for event in events)

    drift_policy = _policy_config(
        rebalancePolicy={
            "frequency": "every_bar",
            "driftThresholdPct": 1.0,
        }
    ).rebalancePolicy
    events = []
    targets = _schedule_rebalance_targets(
        [{"symbol": "MSFT", "selected": True, "target_weight": 0.005}],
        policy=drift_policy,
        risk_policy=None,
        state=PolicyRuntimeState(),
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 40, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets is None
    assert events[0]["reason_code"] == "drift_below_threshold"


def test_rebalance_policy_caps_targets_for_position_volatility_tolerance() -> None:
    policy = _policy_config(
        rebalancePolicy={"frequency": "every_bar"},
        positionPolicy={
            "positionVolatilityTolerance": {
                "metric": "realized_vol_20d",
                "maxPct": 18.0,
            }
        },
    )
    events: list[dict[str, object]] = []
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z"), pd.Timestamp("2026-03-03T14:30:00Z")],
            "symbol": ["MSFT", "AAPL"],
            "market_data__close": [100.0, 100.0],
            "market_data__open": [100.0, 100.0],
            "market_data__vol_20d": [0.25, 0.15],
        }
    )
    positions = {
        "MSFT": PositionState(
            symbol="MSFT",
            entry_date=datetime(2026, 3, 2, 14, 30, tzinfo=timezone.utc),
            entry_price=100.0,
            quantity=200.0,
        )
    }

    targets = _schedule_rebalance_targets(
        [
            {"symbol": "MSFT", "selected": True, "target_weight": 0.5},
            {"symbol": "AAPL", "selected": True, "target_weight": 0.5},
        ],
        policy=policy.rebalancePolicy,
        risk_policy=None,
        position_policy=policy.positionPolicy,
        state=PolicyRuntimeState(),
        positions=positions,
        snapshot=snapshot,
        previous_close_by_symbol={"MSFT": 100.0},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {"MSFT": 0.2, "AAPL": 0.5}
    assert any(
        event["reason_code"] == "position_volatility_tolerance"
        and event["symbol"] == "MSFT"
        and event["action"] == "reduce_only"
        for event in events
    )


def test_position_regime_gate_blocks_new_positions_and_size_increases() -> None:
    policy = _policy_config(
        rebalancePolicy={"frequency": "every_bar"},
        regimeSource={"modelName": "default-regime", "modelVersion": 1},
        positionPolicy={
            "regimeGate": {"blockedRegimes": ["high_volatility"]},
        },
    )
    events: list[dict[str, object]] = []
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")] * 3,
            "symbol": ["MSFT", "AAPL", "NVDA"],
            "market_data__close": [100.0, 100.0, 100.0],
            "market_data__open": [100.0, 100.0, 100.0],
        }
    )
    positions = {
        "MSFT": PositionState(
            symbol="MSFT",
            entry_date=datetime(2026, 3, 2, 14, 30, tzinfo=timezone.utc),
            entry_price=100.0,
            quantity=200.0,
        ),
        "NVDA": PositionState(
            symbol="NVDA",
            entry_date=datetime(2026, 3, 2, 14, 30, tzinfo=timezone.utc),
            entry_price=100.0,
            quantity=400.0,
        ),
    }

    targets = _schedule_rebalance_targets(
        [
            {"symbol": "MSFT", "selected": True, "target_weight": 0.5},
            {"symbol": "AAPL", "selected": True, "target_weight": 0.3},
            {"symbol": "NVDA", "selected": True, "target_weight": 0.1},
        ],
        policy=policy.rebalancePolicy,
        risk_policy=None,
        position_policy=policy.positionPolicy,
        position_policy_active=False,
        state=PolicyRuntimeState(),
        positions=positions,
        snapshot=snapshot,
        previous_close_by_symbol={"MSFT": 100.0, "NVDA": 100.0},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {"MSFT": 0.2, "NVDA": 0.1}
    assert any(
        event["reason_code"] == "position_policy_regime_gate"
        and event["symbol"] == "AAPL"
        and event["action"] == "block_new_orders"
        for event in events
    )
    assert any(
        event["reason_code"] == "position_policy_regime_gate"
        and event["symbol"] == "MSFT"
        and event["action"] == "reduce_only"
        for event in events
    )


def test_rebalance_policy_blocks_new_entries_for_atr_volatility_tolerance() -> None:
    policy = _policy_config(
        rebalancePolicy={"frequency": "every_bar"},
        positionPolicy={
            "positionVolatilityTolerance": {
                "metric": "atr_14d_pct_of_close",
                "maxPct": 10.0,
            }
        },
    )
    events: list[dict[str, object]] = []
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")],
            "symbol": ["MSFT"],
            "market_data__close": [100.0],
            "market_data__open": [100.0],
            "market_data__atr_14d": [12.0],
        }
    )

    targets = _schedule_rebalance_targets(
        [{"symbol": "MSFT", "selected": True, "target_weight": 1.0}],
        policy=policy.rebalancePolicy,
        risk_policy=None,
        position_policy=policy.positionPolicy,
        state=PolicyRuntimeState(),
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {}
    assert events[0]["reason_code"] == "position_volatility_tolerance"
    assert events[0]["action"] == "block_new_orders"


def test_rebalance_policy_emits_event_when_position_volatility_metric_is_missing() -> None:
    policy = _policy_config(
        rebalancePolicy={"frequency": "every_bar"},
        positionPolicy={
            "positionVolatilityTolerance": {
                "metric": "realized_vol_60d",
                "maxPct": 18.0,
            }
        },
    )
    events: list[dict[str, object]] = []
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")],
            "symbol": ["MSFT"],
            "market_data__close": [100.0],
            "market_data__open": [100.0],
        }
    )

    targets = _schedule_rebalance_targets(
        [{"symbol": "MSFT", "selected": True, "target_weight": 1.0}],
        policy=policy.rebalancePolicy,
        risk_policy=None,
        position_policy=policy.positionPolicy,
        state=PolicyRuntimeState(),
        positions={},
        snapshot=snapshot,
        previous_close_by_symbol={},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 40, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {}
    assert events[0]["reason_code"] == "position_volatility_metric_missing"


def test_strategy_risk_policy_applies_nav_stop_and_take_profit_baseline_reset() -> None:
    stop_policy = _policy_config(
        strategyRiskPolicy={
            "stopLoss": {"thresholdPct": 5.0, "action": "reduce_exposure", "reductionPct": 50.0},
            "reentry": {"cooldownBars": 2},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []

    _apply_strategy_risk_policy(
        stop_policy,
        state=state,
        close_equity=94000.0,
        current_ts=datetime(2026, 3, 3, 15, 0, tzinfo=timezone.utc),
        bar_index=4,
        policy_event_rows=events,
    )

    assert state.strategy_exposure_multiplier == 0.5
    assert state.strategy_cooldown_until_index == 6
    assert state.strategy_nav_baseline == 94000.0
    assert events[0]["reason_code"] == "nav_drawdown_stop_loss"
    assert events[0]["action"] == "reduce_exposure"

    take_profit_policy = _policy_config(
        strategyRiskPolicy={
            "takeProfit": {"thresholdPct": 10.0, "action": "rebalance_to_target"},
            "reentry": {"cooldownBars": 0},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events = []

    _apply_strategy_risk_policy(
        take_profit_policy,
        state=state,
        close_equity=111000.0,
        current_ts=datetime(2026, 3, 3, 15, 5, tzinfo=timezone.utc),
        bar_index=5,
        policy_event_rows=events,
    )

    assert state.strategy_nav_baseline == 111000.0
    assert state.strategy_nav_peak == 111000.0
    assert events[0]["reason_code"] == "nav_gain_take_profit"


def test_strategy_risk_policy_freezes_buys_on_strategy_volatility_tolerance() -> None:
    policy = _policy_config(
        strategyRiskPolicy={
            "strategyVolatilityTolerance": {
                "metric": "realized_vol_20d",
                "maxPct": 20.0,
            },
            "reentry": {"cooldownBars": 2},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []
    timeseries_rows = [
        {"daily_return": 0.03 if index % 2 == 0 else -0.03}
        for index in range(20)
    ]

    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 15, 10, tzinfo=timezone.utc),
        bar_index=5,
        policy_event_rows=events,
        timeseries_rows=timeseries_rows,
    )

    assert state.strategy_freeze_buys is True
    assert state.strategy_cooldown_until_index == 7
    assert events[0]["reason_code"] == "strategy_volatility_tolerance"


def test_strategy_risk_policy_emits_warmup_event_for_strategy_volatility_tolerance() -> None:
    policy = _policy_config(
        strategyRiskPolicy={
            "strategyVolatilityTolerance": {
                "metric": "realized_vol_20d",
                "maxPct": 20.0,
            }
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []

    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=100500.0,
        current_ts=datetime(2026, 3, 3, 15, 15, tzinfo=timezone.utc),
        bar_index=5,
        policy_event_rows=events,
        timeseries_rows=[{"daily_return": 0.01}] * 10,
    )

    assert state.strategy_freeze_buys is False
    assert events[0]["reason_code"] == "strategy_volatility_warmup"


def test_strategy_risk_policy_applies_drawdown_block_without_losing_soft_stop_response() -> None:
    policy = _policy_config(
        strategyRiskPolicy={
            "stopLoss": {"thresholdPct": 8.0, "action": "reduce_exposure", "reductionPct": 50.0},
            "exposureLimits": {"drawdownReducePct": 8.0, "drawdownBlockPct": 10.0},
            "reentry": {"cooldownBars": 2},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []

    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=89000.0,
        current_ts=datetime(2026, 3, 3, 15, 20, tzinfo=timezone.utc),
        bar_index=5,
        policy_event_rows=events,
        timeseries_rows=[],
    )

    assert state.strategy_exposure_multiplier == 0.5
    assert state.strategy_freeze_buys is True
    assert [event["reason_code"] for event in events] == [
        "nav_drawdown_stop_loss",
        "nav_drawdown_block",
    ]


def test_strategy_risk_regime_gate_blocks_policy_runtime_when_regime_matches() -> None:
    blocked = _gate_decision(
        {"blockedRegimes": ["high_volatility"]},
        {"active_regimes": ["high_volatility"], "halt_flag": False},
        model_name="default-regime",
        model_version=1,
    )
    allowed = _gate_decision(
        {"blockedRegimes": ["high_volatility"]},
        {"active_regimes": ["trending_up"], "halt_flag": False},
        model_name="default-regime",
        model_version=1,
    )

    assert blocked["state"] == "inactive"
    assert blocked["reasonCode"] == "blocked_regime"
    assert allowed["state"] == "active"


def test_strategy_risk_reduce_only_blocks_new_buys_and_size_increases() -> None:
    policy = _policy_config(
        rebalancePolicy={"frequency": "every_bar"},
        strategyRiskPolicy={
            "tradingPermissions": {
                "allowedSides": ["long"],
                "allowedAssetClasses": ["equity"],
                "reduceOnly": True,
            }
        },
    )
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")] * 2,
            "symbol": ["MSFT", "AAPL"],
            "market_data__close": [100.0, 100.0],
            "market_data__open": [100.0, 100.0],
        }
    )
    positions = {
        "MSFT": PositionState(
            symbol="MSFT",
            entry_date=datetime(2026, 3, 2, 14, 30, tzinfo=timezone.utc),
            entry_price=100.0,
            quantity=200.0,
        )
    }
    events: list[dict[str, object]] = []

    targets = _schedule_rebalance_targets(
        [
            {"symbol": "MSFT", "selected": True, "target_weight": 0.5},
            {"symbol": "AAPL", "selected": True, "target_weight": 0.3},
        ],
        policy=policy.rebalancePolicy,
        risk_policy=policy.strategyRiskPolicy,
        state=PolicyRuntimeState(),
        positions=positions,
        snapshot=snapshot,
        previous_close_by_symbol={"MSFT": 100.0},
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        bar_index=0,
        policy_event_rows=events,
    )

    assert targets == {"MSFT": 0.2}
    assert any(
        event["reason_code"] == "reduce_only"
        and event["symbol"] == "MSFT"
        and event["action"] == "reduce_only"
        for event in events
    )
    assert any(
        event["reason_code"] == "reduce_only"
        and event["symbol"] == "AAPL"
        and event["action"] == "block_new_orders"
        for event in events
    )


def test_strategy_risk_policy_freezes_buys_on_data_quality_gate() -> None:
    policy = _policy_config(
        strategyRiskPolicy={
            "dataQualityGates": {"maxQuoteAgeSeconds": 300},
            "reentry": {"cooldownBars": 2},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []
    snapshot = pd.DataFrame(
        {
            "date": [pd.Timestamp("2026-03-03T14:30:00Z")],
            "symbol": ["MSFT"],
            "market_data__quote_age_seconds": [301],
        }
    )

    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 15, 25, tzinfo=timezone.utc),
        bar_index=5,
        policy_event_rows=events,
        snapshot=snapshot,
    )

    assert state.strategy_freeze_buys is True
    assert state.strategy_cooldown_until_index == 7
    assert events[0]["reason_code"] == "data_quality_gate"
    assert events[0]["action"] == "freeze_buys"
    assert events[0]["details"]["violations"][0]["field"] == "quoteAgeSeconds"


def test_strategy_risk_policy_applies_vix_spike_halt_cooldown() -> None:
    policy = _policy_config(
        strategyRiskPolicy={
            "vixSpikeHalt": {"threshold": 32, "streakBars": 2, "cooldownBars": 3},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []

    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 15, 30, tzinfo=timezone.utc),
        bar_index=6,
        policy_event_rows=events,
        regime_row={"vix_spot_close": 33.0},
    )
    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 15, 35, tzinfo=timezone.utc),
        bar_index=7,
        policy_event_rows=events,
        regime_row={"vix_spot_close": 34.0},
    )

    assert state.strategy_freeze_buys is True
    assert state.strategy_cooldown_until_index == 10
    assert events[0]["reason_code"] == "vix_spike_halt"
    assert events[0]["details"]["streakBars"] == 2


def test_strategy_risk_policy_records_triggered_overlay_actions() -> None:
    policy = _policy_config(
        strategyRiskPolicy={
            "overlays": {
                "regime": [
                    {
                        "id": "high-vol-cut",
                        "trigger": "regime=high_volatility",
                        "action": "reduce_exposure",
                        "exposureReductionPct": 40.0,
                        "cooldownBars": 1,
                    }
                ]
            },
            "audit": {"recordTriggeredOverlays": True},
        }
    ).strategyRiskPolicy
    state = PolicyRuntimeState(strategy_nav_baseline=100000.0, strategy_nav_peak=100000.0)
    events: list[dict[str, object]] = []

    _apply_strategy_risk_policy(
        policy,
        state=state,
        close_equity=100000.0,
        current_ts=datetime(2026, 3, 3, 15, 40, tzinfo=timezone.utc),
        bar_index=8,
        policy_event_rows=events,
        regime_row={"active_regimes": ["high_volatility"], "halt_flag": False},
    )

    assert state.strategy_exposure_multiplier == pytest.approx(0.6)
    assert events[0]["policy_type"] == "risk_overlay"
    assert events[0]["policy_id"] == "high-vol-cut"
    assert events[0]["action"] == "reduce_exposure"
    assert events[0]["details"] == {"overlayType": "regime", "trigger": "regime=high_volatility"}


def test_validate_backtest_submission_rejects_intraday_coverage_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    specs = {
        "market_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="market_data",
            as_of_column="as_of_ts",
            as_of_kind="intraday",
            columns={
                "open": universe_service.UniverseColumnSpec("open", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "high": universe_service.UniverseColumnSpec("high", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "low": universe_service.UniverseColumnSpec("low", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "close": universe_service.UniverseColumnSpec("close", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "volume": universe_service.UniverseColumnSpec("volume", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "return_20d": universe_service.UniverseColumnSpec("return_20d", "double precision", "number", universe_service._NUMBER_OPERATORS),
            },
        )
    }
    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    monkeypatch.setattr(
        "core.backtest_runtime._load_run_schedule",
        lambda *args, **kwargs: [
            datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        ],
    )
    monkeypatch.setattr(
        "core.backtest_runtime._load_exact_coverage",
        lambda *args, **kwargs: {datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc)},
    )

    with pytest.raises(ValueError) as exc:
        validate_backtest_submission(
            "postgresql://test:test@localhost:5432/asset_allocation",
            definition=_sample_definition(),
            start_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            end_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
            bar_size="5m",
        )

    assert "Intraday feature coverage gap" in str(exc.value)


def test_validate_backtest_submission_requires_position_volatility_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    definition = ResolvedBacktestDefinition(
        **(
            _sample_definition().__dict__
            | {
                "strategy_config": _policy_config(
                    positionPolicy={
                        "positionVolatilityTolerance": {
                            "metric": "realized_vol_20d",
                            "maxPct": 18.0,
                        }
                    }
                )
            }
        )
    )
    specs = {
        "market_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="market_data",
            as_of_column="as_of_ts",
            as_of_kind="intraday",
            columns={
                "open": universe_service.UniverseColumnSpec("open", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "high": universe_service.UniverseColumnSpec("high", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "low": universe_service.UniverseColumnSpec("low", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "close": universe_service.UniverseColumnSpec("close", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "volume": universe_service.UniverseColumnSpec("volume", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "return_20d": universe_service.UniverseColumnSpec("return_20d", "double precision", "number", universe_service._NUMBER_OPERATORS),
            },
        )
    }
    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)

    with pytest.raises(ValueError) as exc:
        validate_backtest_submission(
            "postgresql://test:test@localhost:5432/asset_allocation",
            definition=definition,
            start_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            end_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
            bar_size="5m",
        )

    assert "gold.market_data.vol_20d" in str(exc.value)


def test_validate_backtest_submission_rejects_regime_coverage_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    definition = ResolvedBacktestDefinition(
        **(_sample_definition().__dict__ | {"regime_model_name": "default-regime", "regime_model_version": 1})
    )
    specs = {
        "market_data": universe_service.UniverseTableSpec(
            schema="gold",
            name="market_data",
            as_of_column="as_of_ts",
            as_of_kind="intraday",
            columns={
                "open": universe_service.UniverseColumnSpec("open", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "high": universe_service.UniverseColumnSpec("high", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "low": universe_service.UniverseColumnSpec("low", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "close": universe_service.UniverseColumnSpec("close", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "volume": universe_service.UniverseColumnSpec("volume", "double precision", "number", universe_service._NUMBER_OPERATORS),
                "return_20d": universe_service.UniverseColumnSpec("return_20d", "double precision", "number", universe_service._NUMBER_OPERATORS),
            },
        )
    }
    monkeypatch.setattr(universe_service, "_load_gold_table_specs", lambda _dsn: specs)
    monkeypatch.setattr(
        "core.backtest_runtime._load_run_schedule",
        lambda *args, **kwargs: [
            datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        ],
    )
    monkeypatch.setattr(
        "core.backtest_runtime._load_exact_coverage",
        lambda *args, **kwargs: {
            datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        },
    )
    monkeypatch.setattr(
        "core.backtest_runtime._validate_regime_history_coverage",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("Regime history coverage gap")),
    )

    with pytest.raises(ValueError) as exc:
        validate_backtest_submission(
            "postgresql://test:test@localhost:5432/asset_allocation",
            definition=definition,
            start_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            end_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
            bar_size="5m",
        )

    assert "Regime history coverage gap" in str(exc.value)


def test_regime_context_attaches_multilabel_metadata_without_blocking() -> None:
    policy = StrategyConfig.model_validate(
        {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 2,
            "lookbackWindow": 20,
            "holdingPeriod": 5,
            "costModel": "default",
            "rankingSchemaName": "quality",
            "intrabarConflictPolicy": "stop_first",
            "regimePolicy": {
                "modelName": "default-regime",
                "mode": "observe_only",
            },
            "exits": [],
        }
    ).regimePolicy

    context = _regime_context_for_session(
        policy,
        {
            "active_regimes": ["trending_down", "high_volatility"],
            "signals": [
                {
                    "regime_code": "trending_down",
                    "display_name": "Trending (Down)",
                    "signal_state": "active",
                    "score": 0.92,
                    "activation_threshold": 0.6,
                    "is_active": True,
                    "matched_rule_id": "trending_down",
                    "evidence": {},
                }
            ],
            "halt_flag": False,
            "halt_reason": None,
        },
    )
    assert context["primary_regime_code"] == "trending_down"
    assert context["active_regimes"] == ["trending_down", "high_volatility"]
    assert context["signals"][0]["regime_code"] == "trending_down"
    assert context["halt_flag"] is False


def test_regime_activation_gate_multiplier_zeroes_blocked_backtest_targets() -> None:
    policy = StrategyConfig.model_validate(
        {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 2,
            "lookbackWindow": 20,
            "holdingPeriod": 5,
            "costModel": "default",
            "rankingSchemaName": "quality",
            "intrabarConflictPolicy": "stop_first",
            "regimePolicy": {
                "modelName": "default-regime",
                "modelVersion": 1,
                "mode": "activation_gate",
                "activation": {
                    "allowedRegimes": ["trending_up"],
                    "blockedRegimes": ["liquidity_stress"],
                    "honorModelHalt": True,
                    "blockWhenUnclassified": True,
                    "inactiveAction": "target_zero",
                },
            },
            "exits": [],
        }
    ).regimePolicy
    policy_events: list[dict[str, object]] = []

    active_multiplier = _regime_activation_multiplier(
        policy,
        {"active_regimes": ["trending_up"], "halt_flag": False},
        current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
        policy_event_rows=policy_events,
    )
    blocked_multiplier = _regime_activation_multiplier(
        policy,
        {"active_regimes": ["liquidity_stress"], "halt_flag": False},
        current_ts=datetime(2026, 3, 3, 14, 35, tzinfo=timezone.utc),
        policy_event_rows=policy_events,
    )

    assert active_multiplier == pytest.approx(1.0)
    assert blocked_multiplier == pytest.approx(0.0)
    assert policy_events[0]["reason_code"] == "allowed_regime"
    assert policy_events[1]["reason_code"] == "blocked_regime"
    assert policy_events[1]["action"] == "target_zero"


def test_regime_activation_gate_blocks_missing_backtest_snapshot() -> None:
    policy = StrategyConfig.model_validate(
        {
            "universeConfigName": "large-cap-quality",
            "rebalance": "weekly",
            "longOnly": True,
            "topN": 2,
            "lookbackWindow": 20,
            "holdingPeriod": 5,
            "costModel": "default",
            "rankingSchemaName": "quality",
            "intrabarConflictPolicy": "stop_first",
            "regimePolicy": {
                "modelName": "default-regime",
                "modelVersion": 1,
                "mode": "activation_gate",
                "activation": {
                    "allowedRegimes": ["trending_up"],
                    "blockedRegimes": [],
                    "honorModelHalt": True,
                    "blockWhenUnclassified": True,
                    "inactiveAction": "target_zero",
                },
            },
            "exits": [],
        }
    ).regimePolicy
    policy_events: list[dict[str, object]] = []

    with pytest.raises(ValueError, match="gold-regime output is missing or incomplete"):
        _regime_activation_multiplier(
            policy,
            None,
            current_ts=datetime(2026, 3, 3, 14, 30, tzinfo=timezone.utc),
            policy_event_rows=policy_events,
        )

    assert policy_events[0]["decision"] == "blocked"
    assert policy_events[0]["reason_code"] == "missing_regime_snapshot"


def test_strategy_regime_playbook_normalizes_duplicate_allocations() -> None:
    strategy_config = StrategyConfig.model_validate(
        {
            "universe": _sample_universe().model_dump(exclude_none=True),
            "rankingSchemaName": "quality",
            "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
            "regimeGates": {
                "risk-on": {
                    "when": {"requiredRegimes": ["trending_up"]},
                    "allocations": [
                        {"strategyRef": {"name": "core-momentum", "version": 1}, "weight": 2.0},
                        {"strategyRef": {"name": "breakout-runner", "version": 3}, "weight": 1.0},
                    ],
                },
                "trend-confirmed": {
                    "when": {"requiredRegimes": ["trending_up"], "blockedRegimes": ["liquidity_stress"]},
                    "allocations": [
                        {"strategyRef": {"name": "core-momentum", "version": 1}, "weight": 1.0}
                    ],
                },
            },
        }
    )

    decision = _strategy_regime_playbook_decision(
        strategy_config,
        {"active_regimes": ["trending_up"], "halt_flag": False},
        model_name="default-regime",
        model_version=1,
    )

    assert decision["state"] == "active"
    assert decision["allocations"] == [
        {
            "strategyName": "breakout-runner",
            "strategyVersion": 3,
            "rawWeight": 1.0,
            "normalizedWeight": pytest.approx(0.25),
            "normalizedWeightPct": pytest.approx(25.0),
        },
        {
            "strategyName": "core-momentum",
            "strategyVersion": 1,
            "rawWeight": 3.0,
            "normalizedWeight": pytest.approx(0.75),
            "normalizedWeightPct": pytest.approx(75.0),
        },
    ]


def test_strategy_regime_playbook_targets_zero_when_no_gate_is_active() -> None:
    strategy_config = StrategyConfig.model_validate(
        {
            "universe": _sample_universe().model_dump(exclude_none=True),
            "rankingSchemaName": "quality",
            "regimeSource": {"modelName": "default-regime", "modelVersion": 1},
            "regimeGates": {
                "risk-on": {
                    "when": {"requiredRegimes": ["trending_up"]},
                    "allocations": [
                        {"strategyRef": {"name": "core-momentum", "version": 1}, "weight": 1.0}
                    ],
                },
            },
        }
    )

    decision = _strategy_regime_playbook_decision(
        strategy_config,
        {"active_regimes": ["high_volatility"], "halt_flag": False},
        model_name="default-regime",
        model_version=1,
    )

    assert decision["state"] == "inactive"
    assert decision["reasonCode"] == "no_active_strategy_regime_gate"
    assert decision["targetWeightMultiplier"] == 0.0
    assert decision["allocations"] == []
    assert decision["gates"][0]["reasonCode"] == "missing_required_regime"
