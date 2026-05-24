from __future__ import annotations

import json
import logging
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from typing import Any, Iterable

import numpy as np
import pandas as pd
from asset_allocation_runtime_common import BACKTEST_RESULTS_SCHEMA_VERSION, persist_backtest_results

from core.backtest_repository import BacktestRepository
from asset_allocation_runtime_common.foundation.postgres import connect
from asset_allocation_runtime_common.domain.regime import evaluate_regime_gate
from core.ranking_engine import service as ranking_service
from core.ranking_engine.compat import normalize_ranking_schema_config_payload
from core.ranking_engine.contracts import RankingSchemaConfig
from asset_allocation_runtime_common.domain.regime import DEFAULT_REGIME_MODEL_NAME
from core.regime_repository import RegimeRepository
from core.ranking_repository import RankingRepository
from core.strategy_engine import StrategyConfig, UniverseDefinition
from core.strategy_engine.exit_rules import ExitRuleEvaluator
from core.strategy_engine.position_state import PositionState, PriceBar
from core.strategy_engine import universe as universe_service
from core.strategy_repository import StrategyRepository, normalize_strategy_config_document
from core.universe_repository import UniverseRepository

logger = logging.getLogger(__name__)

_PRICE_TABLE = "market_data"
_PRICE_COLUMNS = {"open", "high", "low", "close", "volume"}
_REALIZED_VOLATILITY_COLUMNS = {
    "realized_vol_20d": "vol_20d",
    "realized_vol_60d": "vol_60d",
}
_STRATEGY_VOLATILITY_WINDOWS = {
    "realized_vol_20d": 20,
    "realized_vol_60d": 60,
}


@dataclass(frozen=True)
class ResolvedBacktestDefinition:
    strategy_name: str | None
    strategy_version: int | None
    strategy_config: StrategyConfig
    strategy_config_raw: dict[str, Any]
    strategy_universe: UniverseDefinition
    ranking_schema_name: str
    ranking_schema_version: int | None
    ranking_schema: RankingSchemaConfig
    ranking_universe_name: str | None
    ranking_universe_version: int | None
    ranking_universe: UniverseDefinition
    regime_model_name: str | None = None
    regime_model_version: int | None = None
    regime_model_config: dict[str, Any] | None = None


@dataclass
class PolicyRuntimeState:
    last_rebalance_signal_index: int | None = None
    last_rebalance_signal_ts: datetime | None = None
    manual_rebalance_skip_emitted: bool = False
    position_cooldown_until: dict[str, int] = field(default_factory=dict)
    position_approval_required: set[str] = field(default_factory=set)
    position_approval_emitted: set[str] = field(default_factory=set)
    strategy_nav_baseline: float | None = None
    strategy_nav_peak: float | None = None
    strategy_cooldown_until_index: int | None = None
    strategy_approval_required: bool = False
    strategy_approval_emitted: bool = False
    strategy_exposure_multiplier: float = 1.0
    strategy_freeze_buys: bool = False
    strategy_volatility_warmup_emitted: set[str] = field(default_factory=set)
    strategy_vix_spike_streak: int = 0


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _session_bounds(ts: datetime) -> tuple[datetime, datetime]:
    start = datetime.combine(ts.date(), time.min, tzinfo=timezone.utc)
    end = datetime.combine(ts.date(), time.max, tzinfo=timezone.utc)
    return start, end


def _normalize_timestamp_value(value: Any, *, kind: str) -> datetime:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    parsed = pd.to_datetime(value, utc=True, errors="coerce")
    if pd.isna(parsed):
        raise ValueError(f"Unable to normalize timestamp value: {value!r}")
    if kind == "slower":
        parsed = parsed.normalize()
    return parsed.to_pydatetime()


def _bounds_for_spec(spec: universe_service.UniverseTableSpec, start_ts: datetime, end_ts: datetime) -> tuple[Any, Any]:
    if spec.as_of_kind == "intraday":
        return start_ts, end_ts
    return start_ts.date(), end_ts.date()


def _load_run_schedule(
    dsn: str,
    *,
    table_name: str,
    table_spec: universe_service.UniverseTableSpec,
    start_ts: datetime,
    end_ts: datetime,
    bar_size: str | None,
) -> list[datetime]:
    start_bound, end_bound = _bounds_for_spec(table_spec, start_ts, end_ts)
    sql = f"""
        SELECT DISTINCT {universe_service._quote_identifier(table_spec.as_of_column)} AS as_of_value
        FROM "gold".{universe_service._quote_identifier(table_name)}
        WHERE {universe_service._quote_identifier(table_spec.as_of_column)} >= %s
          AND {universe_service._quote_identifier(table_spec.as_of_column)} <= %s
    """
    params: list[Any] = [start_bound, end_bound]
    if bar_size and "bar_size" in table_spec.columns:
        sql += f" AND {universe_service._quote_identifier('bar_size')} = %s"
        params.append(bar_size)
    sql += " ORDER BY as_of_value"

    with connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    return [_normalize_timestamp_value(row[0], kind=table_spec.as_of_kind) for row in rows if row and row[0] is not None]


def _load_exact_coverage(
    dsn: str,
    *,
    table_name: str,
    table_spec: universe_service.UniverseTableSpec,
    start_ts: datetime,
    end_ts: datetime,
    bar_size: str | None,
) -> set[datetime]:
    return set(
        _load_run_schedule(
            dsn,
            table_name=table_name,
            table_spec=table_spec,
            start_ts=start_ts,
            end_ts=end_ts,
            bar_size=bar_size,
        )
    )


def _value_series(
    raw: pd.Series,
    *,
    column_spec: universe_service.UniverseColumnSpec,
) -> pd.Series:
    if column_spec.value_kind == "number":
        return pd.to_numeric(raw, errors="coerce")
    if column_spec.value_kind == "boolean":
        return raw.astype("boolean")
    if column_spec.value_kind in {"date", "datetime"}:
        return pd.to_datetime(raw, utc=True, errors="coerce")
    return raw.astype("string")


def _prepare_loaded_frame(
    frame: pd.DataFrame,
    *,
    table_name: str,
    table_spec: universe_service.UniverseTableSpec,
    selected_columns: Iterable[str],
    raw_aliases: dict[str, str] | None = None,
    resolved_value_kinds: dict[str, str] | None = None,
) -> pd.DataFrame:
    normalized_columns = list(selected_columns)
    if frame.empty:
        return pd.DataFrame(columns=["as_of", "symbol", *[f"{table_name}__{name}" for name in normalized_columns]])
    out = frame.copy()
    out["symbol"] = out["symbol"].astype("string").str.strip().str.upper()
    out["as_of"] = pd.to_datetime(out["as_of"], utc=True, errors="coerce")
    for column_name in normalized_columns:
        source_column = raw_aliases.get(column_name, column_name) if raw_aliases else column_name
        value_kind = resolved_value_kinds.get(column_name) if resolved_value_kinds else None
        if value_kind is not None:
            out[f"{table_name}__{column_name}"] = ranking_service._coerce_loaded_series(out[source_column], value_kind)
        else:
            out[f"{table_name}__{column_name}"] = _value_series(
                out[source_column],
                column_spec=table_spec.columns[column_name],
            )
    return out[["as_of", "symbol", *[f"{table_name}__{name}" for name in normalized_columns]]]


def _load_intraday_session_frames(
    dsn: str,
    *,
    table_specs: dict[str, universe_service.UniverseTableSpec],
    required_columns: dict[str, set[str]],
    session_start: datetime,
    session_end: datetime,
    bar_size: str | None,
) -> dict[str, pd.DataFrame]:
    frames: dict[str, pd.DataFrame] = {}
    with connect(dsn) as conn:
        for table_name, columns in required_columns.items():
            spec = table_specs[table_name]
            if spec.as_of_kind != "intraday":
                continue
            selected_columns = sorted(columns)
            resolved_column_specs = {
                column: ranking_service._resolve_loaded_column_sql_and_kind(table_name, spec, column)
                for column in selected_columns
            }
            raw_aliases = {column: f"__backtest_value_{index}" for index, column in enumerate(selected_columns)}
            select_parts = [
                f"{universe_service._quote_identifier(spec.as_of_column)} AS as_of",
                f'{universe_service._quote_identifier("symbol")} AS symbol',
            ]
            select_parts.extend(
                f"{select_sql} AS {universe_service._quote_identifier(raw_aliases[column])}"
                for column, (select_sql, _value_kind) in resolved_column_specs.items()
            )
            sql = f"""
                SELECT {", ".join(select_parts)}
                FROM {universe_service._quote_identifier(spec.schema)}.{universe_service._quote_identifier(table_name)}
                WHERE {universe_service._quote_identifier(spec.as_of_column)} >= %s
                  AND {universe_service._quote_identifier(spec.as_of_column)} <= %s
            """
            params: list[Any] = [session_start, session_end]
            if bar_size and "bar_size" in spec.columns:
                sql += f" AND {universe_service._quote_identifier('bar_size')} = %s"
                params.append(bar_size)
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
                columns_in_result = [desc.name for desc in cur.description]
            frame = pd.DataFrame(rows, columns=columns_in_result)
            frames[table_name] = _prepare_loaded_frame(
                frame,
                table_name=table_name,
                table_spec=spec,
                selected_columns=selected_columns,
                raw_aliases=raw_aliases,
                resolved_value_kinds={
                    column: value_kind for column, (_select_sql, value_kind) in resolved_column_specs.items()
                },
            )
    return frames


def _load_slow_frames(
    dsn: str,
    *,
    table_specs: dict[str, universe_service.UniverseTableSpec],
    required_columns: dict[str, set[str]],
    as_of_ts: datetime,
    bar_size: str | None,
) -> dict[str, pd.DataFrame]:
    frames: dict[str, pd.DataFrame] = {}
    with connect(dsn) as conn:
        for table_name, columns in required_columns.items():
            spec = table_specs[table_name]
            if spec.as_of_kind == "intraday":
                continue
            selected_columns = sorted(columns)
            resolved_column_specs = {
                column: ranking_service._resolve_loaded_column_sql_and_kind(table_name, spec, column)
                for column in selected_columns
            }
            raw_aliases = {column: f"__backtest_value_{index}" for index, column in enumerate(selected_columns)}
            select_parts = [
                f"{universe_service._quote_identifier(spec.as_of_column)} AS as_of",
                f'{universe_service._quote_identifier("symbol")} AS symbol',
            ]
            select_parts.extend(
                f"{select_sql} AS {universe_service._quote_identifier(raw_aliases[column])}"
                for column, (select_sql, _value_kind) in resolved_column_specs.items()
            )
            sql = f"""
                SELECT DISTINCT ON ({universe_service._quote_identifier('symbol')})
                    {", ".join(select_parts)}
                FROM {universe_service._quote_identifier(spec.schema)}.{universe_service._quote_identifier(table_name)}
                WHERE {universe_service._quote_identifier(spec.as_of_column)} <= %s
            """
            as_of_column_spec = spec.columns.get(spec.as_of_column)
            as_of_bound = as_of_ts if as_of_column_spec and as_of_column_spec.value_kind == "datetime" else as_of_ts.date()
            params: list[Any] = [as_of_bound]
            if bar_size and "bar_size" in spec.columns:
                sql += f" AND {universe_service._quote_identifier('bar_size')} = %s"
                params.append(bar_size)
            sql += f"""
                ORDER BY
                    {universe_service._quote_identifier('symbol')},
                    {universe_service._quote_identifier(spec.as_of_column)} DESC NULLS LAST
            """
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
                columns_in_result = [desc.name for desc in cur.description]
            frame = pd.DataFrame(rows, columns=columns_in_result)
            frames[table_name] = _prepare_loaded_frame(
                frame,
                table_name=table_name,
                table_spec=spec,
                selected_columns=selected_columns,
                raw_aliases=raw_aliases,
                resolved_value_kinds={
                    column: value_kind for column, (_select_sql, value_kind) in resolved_column_specs.items()
                },
            )
    return frames


def _snapshot_for_timestamp(
    ts: datetime,
    *,
    intraday_frames: dict[str, pd.DataFrame],
    slow_frames: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for frame in intraday_frames.values():
        if frame.empty:
            continue
        exact = frame[frame["as_of"] == pd.Timestamp(ts)]
        if exact.empty:
            continue
        frames.append(exact.drop(columns=["as_of"], errors="ignore"))
    for frame in slow_frames.values():
        if frame.empty:
            continue
        frames.append(frame.drop(columns=["as_of"], errors="ignore"))

    merged: pd.DataFrame | None = None
    for frame in frames:
        frame = frame.drop_duplicates(subset=["symbol"]).reset_index(drop=True)
        if merged is None:
            merged = frame.copy()
        else:
            merged = merged.merge(frame, on="symbol", how="outer")
    if merged is None:
        return pd.DataFrame(columns=["date", "symbol"])
    merged["date"] = pd.Timestamp(ts)
    merged = merged.drop_duplicates(subset=["symbol"]).reset_index(drop=True)
    return merged


def _resolve_strategy_universe(
    dsn: str,
    *,
    strategy_config: StrategyConfig,
) -> UniverseDefinition:
    if strategy_config.universe is not None:
        return strategy_config.universe
    universe_ref = strategy_config.componentRefs.universe if strategy_config.componentRefs else None
    if universe_ref is not None:
        record = UniverseRepository(dsn).get_universe_config_revision(universe_ref.name, universe_ref.version)
        if record:
            return UniverseDefinition.model_validate(record.get("config") or {})
    if strategy_config.universeConfigName:
        record = UniverseRepository(dsn).get_universe_config_revision(
            strategy_config.universeConfigName,
            strategy_config.universeConfigVersion,
        )
        if record:
            return UniverseDefinition.model_validate(record.get("config") or {})
    raise ValueError("Strategy config must reference componentRefs.universe, universeConfigName, or inline universe.")


def resolve_backtest_definition(
    dsn: str,
    *,
    strategy_name: str,
    strategy_version: int | None = None,
    regime_model_name: str | None = None,
    regime_model_version: int | None = None,
) -> ResolvedBacktestDefinition:
    strategy_repo = StrategyRepository(dsn)

    strategy_revision = strategy_repo.get_strategy_revision(strategy_name, strategy_version)
    if strategy_revision:
        strategy_config_raw = dict(strategy_revision.get("config") or {})
    else:
        strategy_record = strategy_repo.get_strategy(strategy_name)
        if not strategy_record:
            raise ValueError(f"Strategy '{strategy_name}' not found.")
        strategy_config_raw = dict(strategy_record.get("config") or {})

    return resolve_backtest_definition_from_config(
        dsn,
        strategy_name=strategy_name,
        strategy_version=(int(strategy_revision["version"]) if strategy_revision else None),
        strategy_config_raw=strategy_config_raw,
        ranking_schema_name=(strategy_revision or {}).get("ranking_schema_name"),
        ranking_schema_version=(
            int(strategy_revision["ranking_schema_version"])
            if strategy_revision and strategy_revision.get("ranking_schema_version") is not None
            else None
        ),
        universe_name=(strategy_revision or {}).get("universe_name"),
        universe_version=(
            int(strategy_revision["universe_version"])
            if strategy_revision and strategy_revision.get("universe_version") is not None
            else None
        ),
        regime_model_name=regime_model_name,
        regime_model_version=regime_model_version,
    )


def resolve_backtest_definition_from_config(
    dsn: str,
    *,
    strategy_config_raw: dict[str, Any],
    strategy_name: str | None = None,
    strategy_version: int | None = None,
    ranking_schema_name: str | None = None,
    ranking_schema_version: int | None = None,
    universe_name: str | None = None,
    universe_version: int | None = None,
    regime_model_name: str | None = None,
    regime_model_version: int | None = None,
) -> ResolvedBacktestDefinition:
    ranking_repo = RankingRepository(dsn)
    universe_repo = UniverseRepository(dsn)

    normalized_strategy_config = normalize_strategy_config_document(strategy_config_raw)
    strategy_config = StrategyConfig.model_validate(normalized_strategy_config)
    component_refs = strategy_config.componentRefs
    ranking_ref = component_refs.ranking if component_refs else None
    universe_ref = component_refs.universe if component_refs else None
    resolved_ranking_schema_name = str(
        ranking_schema_name
        or (ranking_ref.name if ranking_ref else None)
        or strategy_config.rankingSchemaName
        or ""
    ).strip()
    resolved_ranking_schema_version = (
        ranking_schema_version
        or (ranking_ref.version if ranking_ref else None)
        or strategy_config.rankingSchemaVersion
    )
    strategy_subject = f"Strategy '{strategy_name}'" if strategy_name else "Strategy config"
    if not resolved_ranking_schema_name:
        raise ValueError(f"{strategy_subject} does not reference a ranking schema.")

    ranking_record = ranking_repo.get_ranking_schema_revision(
        resolved_ranking_schema_name,
        resolved_ranking_schema_version,
    )
    if not ranking_record:
        raise ValueError(f"Ranking schema '{resolved_ranking_schema_name}' not found.")
    ranking_schema = RankingSchemaConfig.model_validate(
        normalize_ranking_schema_config_payload(ranking_record.get("config") or {})
    )

    resolved_universe_name = str(
        universe_name
        or (universe_ref.name if universe_ref else None)
        or strategy_config.universeConfigName
        or ""
    ).strip() or None
    resolved_universe_version = universe_version or (universe_ref.version if universe_ref else None)
    universe_record = (
        universe_repo.get_universe_config_revision(resolved_universe_name, resolved_universe_version)
        if resolved_universe_name
        else None
    )
    if resolved_universe_name and not universe_record:
        raise ValueError(f"Universe config '{resolved_universe_name}' not found.")

    try:
        strategy_universe = _resolve_strategy_universe(
            dsn,
            strategy_config=strategy_config,
        )
    except ValueError:
        if not universe_record:
            raise
        strategy_universe = UniverseDefinition.model_validate(universe_record.get("config") or {})

    ranking_universe = strategy_universe
    resolved_regime_name, resolved_regime_version, resolved_regime_config = _resolve_regime_revision(
        dsn,
        strategy_config=strategy_config,
        regime_model_name=regime_model_name,
        regime_model_version=regime_model_version,
    )
    return ResolvedBacktestDefinition(
        strategy_name=strategy_name,
        strategy_version=strategy_version,
        strategy_config=strategy_config,
        strategy_config_raw=normalized_strategy_config,
        strategy_universe=strategy_universe,
        ranking_schema_name=resolved_ranking_schema_name,
        ranking_schema_version=int(ranking_record["version"]),
        ranking_schema=ranking_schema,
        ranking_universe_name=resolved_universe_name,
        ranking_universe_version=(int(universe_record["version"]) if universe_record else None),
        ranking_universe=ranking_universe,
        regime_model_name=resolved_regime_name,
        regime_model_version=resolved_regime_version,
        regime_model_config=resolved_regime_config,
    )


def _required_columns(definition: ResolvedBacktestDefinition) -> dict[str, set[str]]:
    required = ranking_service._collect_ranking_execution_required_columns(
        definition.strategy_universe,
        definition.ranking_schema,
    )
    required.setdefault(_PRICE_TABLE, set()).update(_PRICE_COLUMNS)
    position_policy = definition.strategy_config.positionPolicy
    position_volatility_tolerance = (
        getattr(position_policy, "positionVolatilityTolerance", None)
        if position_policy is not None
        else None
    )
    if position_volatility_tolerance is not None:
        metric = str(position_volatility_tolerance.metric)
        realized_column = _REALIZED_VOLATILITY_COLUMNS.get(metric)
        if realized_column is not None:
            required[_PRICE_TABLE].add(realized_column)
        elif metric == "atr_14d_pct_of_close":
            required[_PRICE_TABLE].add("atr_14d")
    for rule in definition.strategy_config.exits:
        if rule.atrColumn:
            required[_PRICE_TABLE].add(str(rule.atrColumn))
    return required


def validate_backtest_submission(
    dsn: str,
    *,
    definition: ResolvedBacktestDefinition,
    start_ts: datetime,
    end_ts: datetime,
    bar_size: str | None,
) -> list[datetime]:
    table_specs = universe_service._load_gold_table_specs(dsn)
    required = _required_columns(definition)
    missing_tables = [name for name in required if name not in table_specs]
    if missing_tables:
        raise ValueError(f"Missing required gold tables: {sorted(missing_tables)}")
    missing_columns: dict[str, list[str]] = {}
    for table_name, columns in required.items():
        spec = table_specs[table_name]
        missing = sorted(column for column in columns if column not in spec.columns)
        if missing:
            missing_columns[table_name] = missing
    if missing_columns:
        formatted = ", ".join(
            f"gold.{table_name}.{column_name}"
            for table_name, columns in sorted(missing_columns.items())
            for column_name in columns
        )
        raise ValueError(f"Missing required gold columns: {formatted}")

    price_spec = table_specs[_PRICE_TABLE]
    intraday_tables = sorted(name for name, spec in table_specs.items() if name in required and spec.as_of_kind == "intraday")
    schedule_source_name = _PRICE_TABLE if price_spec.as_of_kind == "intraday" else (intraday_tables[0] if intraday_tables else _PRICE_TABLE)
    schedule_source = table_specs[schedule_source_name]
    schedule = _load_run_schedule(
        dsn,
        table_name=schedule_source_name,
        table_spec=schedule_source,
        start_ts=start_ts,
        end_ts=end_ts,
        bar_size=bar_size,
    )
    if len(schedule) < 2:
        raise ValueError("Backtest window must resolve to at least two bars.")
    if intraday_tables and price_spec.as_of_kind != "intraday":
        raise ValueError(
            "Execution price table 'market_data' is not intraday while intraday feature tables are required."
        )

    schedule_set = set(schedule)
    for table_name in intraday_tables:
        coverage = _load_exact_coverage(
            dsn,
            table_name=table_name,
            table_spec=table_specs[table_name],
            start_ts=start_ts,
            end_ts=end_ts,
            bar_size=bar_size,
        )
        missing = sorted(schedule_set.difference(coverage))
        if missing:
            sample = ", ".join(item.isoformat() for item in missing[:5])
            raise ValueError(
                f"Intraday feature coverage gap for gold.{table_name}; missing {len(missing)} rebalance bars, sample={sample}"
            )
    if definition.regime_model_name and definition.regime_model_version is not None:
        _validate_regime_history_coverage(
            dsn,
            model_name=definition.regime_model_name,
            model_version=definition.regime_model_version,
            schedule=schedule,
        )
    return schedule


def _score_snapshot(
    snapshot: pd.DataFrame,
    *,
    definition: ResolvedBacktestDefinition,
    rebalance_ts: datetime,
    target_weight_multiplier: float = 1.0,
) -> pd.DataFrame:
    if snapshot.empty:
        return pd.DataFrame(columns=["symbol", "score", "ordinal", "selected", "target_weight", "rebalance_ts"])
    filtered = snapshot[
        ranking_service._evaluate_universe_mask(snapshot, definition.strategy_universe.root)
    ].copy()
    if filtered.empty:
        return pd.DataFrame(columns=["symbol", "score", "ordinal", "selected", "target_weight", "rebalance_ts"])

    group_scores: list[tuple[str, float, pd.Series]] = []
    required_masks: list[pd.Series] = []
    for group in definition.ranking_schema.groups:
        group_series, group_required_masks = ranking_service._score_group(filtered, group)
        group_scores.append((group.name, group.weight, group_series))
        required_masks.extend(group_required_masks)

    if required_masks:
        keep_mask = pd.concat(required_masks, axis=1).all(axis=1)
        filtered = filtered[keep_mask].copy()
        group_scores = [(name, weight, series.loc[filtered.index]) for name, weight, series in group_scores]
        if filtered.empty:
            return pd.DataFrame(columns=["symbol", "score", "ordinal", "selected", "target_weight", "rebalance_ts"])

    weighted_total = pd.Series(0.0, index=filtered.index)
    total_weight = 0.0
    for _name, weight, series in group_scores:
        weighted_total = weighted_total.add(series * weight, fill_value=0.0)
        total_weight += weight
    if total_weight <= 0:
        raise ValueError("Ranking schema produced zero total group weight.")
    filtered["score"] = weighted_total / total_weight
    filtered["score"] = ranking_service._apply_transforms(
        filtered["score"],
        filtered["date"],
        definition.ranking_schema.overallTransforms,
    )
    filtered = filtered.dropna(subset=["score"]).copy()
    if filtered.empty:
        return pd.DataFrame(columns=["symbol", "score", "ordinal", "selected", "target_weight", "rebalance_ts"])

    filtered = filtered.sort_values(["score", "symbol"], ascending=[False, True]).reset_index(drop=True)
    filtered["ordinal"] = np.arange(1, len(filtered) + 1)
    top_n = min(definition.strategy_config.topN, len(filtered))
    filtered["selected"] = filtered["ordinal"] <= top_n
    target_weight = float(target_weight_multiplier) / top_n if top_n > 0 else 0.0
    filtered["target_weight"] = np.where(filtered["selected"], target_weight, 0.0)
    filtered["rebalance_ts"] = pd.Timestamp(rebalance_ts)
    return filtered[["rebalance_ts", "symbol", "score", "ordinal", "selected", "target_weight"]]


def _market_row(snapshot: pd.DataFrame, symbol: str) -> pd.Series | None:
    matches = snapshot[snapshot["symbol"] == symbol]
    if matches.empty:
        return None
    return matches.iloc[0]


def _price_bar(ts: datetime, row: pd.Series) -> PriceBar:
    features = {
        column.removeprefix(f"{_PRICE_TABLE}__"): row[column]
        for column in row.index
        if str(column).startswith(f"{_PRICE_TABLE}__")
    }
    return PriceBar(
        date=ts,
        open=_maybe_float(features.get("open")),
        high=_maybe_float(features.get("high")),
        low=_maybe_float(features.get("low")),
        close=_maybe_float(features.get("close")),
        features=features,
    )


def _maybe_float(value: Any) -> float | None:
    if isinstance(value, (dict, list, tuple, set)):
        return None
    if value is None or pd.isna(value):
        return None
    if isinstance(value, bool):
        return float(int(value))
    try:
        return float(value)
    except Exception:
        return None


def _snapshot_series(snapshot: pd.DataFrame | None, *column_names: str) -> pd.Series | None:
    if snapshot is None or snapshot.empty:
        return None
    for column_name in column_names:
        for candidate in (column_name, f"{_PRICE_TABLE}__{column_name}"):
            if candidate in snapshot.columns:
                return snapshot[candidate]
    return None


def _snapshot_number(
    snapshot: pd.DataFrame | None,
    column_names: tuple[str, ...],
    *,
    reducer: str,
) -> float | None:
    series = _snapshot_series(snapshot, *column_names)
    if series is None:
        return None
    numeric = pd.to_numeric(series, errors="coerce").dropna()
    if numeric.empty:
        return None
    if reducer == "min":
        return float(numeric.min())
    return float(numeric.max())


def _snapshot_text_values(snapshot: pd.DataFrame | None, *column_names: str) -> set[str] | None:
    series = _snapshot_series(snapshot, *column_names)
    if series is None:
        return None
    values = {str(value).strip().lower() for value in series.dropna().tolist() if str(value).strip()}
    return values


def _coerce_bool(value: Any) -> bool | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y"}:
        return True
    if text in {"0", "false", "no", "n"}:
        return False
    return None


def _snapshot_bool_values(snapshot: pd.DataFrame | None, *column_names: str) -> list[bool] | None:
    series = _snapshot_series(snapshot, *column_names)
    if series is None:
        return None
    values = [_coerce_bool(value) for value in series.dropna().tolist()]
    return [value for value in values if value is not None]


def _camel_case(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _mapping_value(mapping: dict[str, Any] | None, *keys: str) -> Any:
    if not mapping:
        return None
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _context_number(
    regime_row: dict[str, Any] | None,
    snapshot: pd.DataFrame | None,
    *keys: str,
) -> float | None:
    value = _mapping_value(regime_row, *keys)
    observed = _maybe_float(value)
    if observed is not None:
        return observed
    return _snapshot_number(snapshot, keys, reducer="max")


def _active_regime_codes_from_row(regime_row: dict[str, Any] | None) -> set[str]:
    values = _mapping_value(regime_row, "active_regimes", "activeRegimes") or []
    return {_regime_code(value) for value in values if _regime_code(value)}


def _context_bool(
    regime_row: dict[str, Any] | None,
    snapshot: pd.DataFrame | None,
    field_name: str,
) -> bool | None:
    active_regimes = _active_regime_codes_from_row(regime_row)
    if field_name in active_regimes:
        return True
    keys = (field_name, _camel_case(field_name))
    value = _mapping_value(regime_row, *keys)
    observed = _coerce_bool(value)
    if observed is not None:
        return observed
    values = _snapshot_bool_values(snapshot, *keys)
    if values:
        return any(values)
    text_values = _snapshot_text_values(snapshot, *keys)
    if text_values:
        if {"true", "yes", "1"}.intersection(text_values):
            return True
        if {"false", "no", "0"}.intersection(text_values):
            return False
    return None


def _context_text_values(
    regime_row: dict[str, Any] | None,
    snapshot: pd.DataFrame | None,
    field_name: str,
) -> set[str]:
    keys = (field_name, _camel_case(field_name))
    value = _mapping_value(regime_row, *keys)
    values: set[str] = set()
    if isinstance(value, list):
        values.update(str(item).strip().lower() for item in value if str(item).strip())
    elif value is not None:
        values.add(str(value).strip().lower())
    snapshot_values = _snapshot_text_values(snapshot, *keys)
    if snapshot_values:
        values.update(snapshot_values)
    return values


def _record_policy_event(
    policy_event_rows: list[dict[str, Any]],
    *,
    ts: datetime,
    scope: str,
    policy_type: str,
    decision: str,
    reason_code: str,
    symbol: str | None = None,
    position_id: str | None = None,
    policy_id: str | None = None,
    observed_value: float | None = None,
    threshold_value: float | None = None,
    action: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    policy_event_rows.append(
        {
            "event_seq": len(policy_event_rows) + 1,
            "bar_ts": ts.isoformat(),
            "scope": scope,
            "policy_type": policy_type,
            "decision": decision,
            "reason_code": reason_code,
            "symbol": symbol,
            "position_id": position_id,
            "policy_id": policy_id,
            "observed_value": observed_value,
            "threshold_value": threshold_value,
            "action": action,
            "details": details or {},
        }
    )


def _rebalance_policy_allows_signal(
    policy: Any,
    *,
    current_ts: datetime,
    bar_index: int,
    state: PolicyRuntimeState,
    policy_event_rows: list[dict[str, Any]],
) -> bool:
    if policy is None:
        return True

    frequency = str(policy.frequency)
    if frequency == "manual":
        if not state.manual_rebalance_skip_emitted:
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="strategy",
                policy_type="rebalance",
                decision="skipped",
                reason_code="manual_mode",
                action="none",
            )
            state.manual_rebalance_skip_emitted = True
        return False

    last_index = state.last_rebalance_signal_index
    last_ts = state.last_rebalance_signal_ts
    if last_index is None or last_ts is None:
        return True
    if frequency == "every_bar":
        return True
    if frequency == "daily":
        return current_ts.date() != last_ts.date()
    if frequency == "weekly":
        return current_ts.isocalendar()[:2] != last_ts.isocalendar()[:2]
    if frequency == "monthly":
        return (current_ts.year, current_ts.month) != (last_ts.year, last_ts.month)
    if frequency == "quarterly":
        current_quarter = (current_ts.month - 1) // 3
        last_quarter = (last_ts.month - 1) // 3
        return (current_ts.year, current_quarter) != (last_ts.year, last_quarter)
    if frequency == "every_n_bars":
        return bar_index - last_index >= int(policy.intervalBars or 1)
    return False


def _position_price(
    snapshot: pd.DataFrame,
    symbol: str,
    position: PositionState,
    previous_close_by_symbol: dict[str, float],
    *,
    prefer_open: bool = False,
) -> float:
    row = _market_row(snapshot, symbol)
    if row is None:
        return float(previous_close_by_symbol.get(symbol, position.entry_price))
    primary_column = "open" if prefer_open else "close"
    fallback_column = "close" if prefer_open else "open"
    price = _maybe_float(row.get(f"{_PRICE_TABLE}__{primary_column}")) or _maybe_float(
        row.get(f"{_PRICE_TABLE}__{fallback_column}")
    )
    if price is None or price <= 0:
        price = previous_close_by_symbol.get(symbol, position.entry_price)
    return float(price)


def _current_position_weights(
    positions: dict[str, PositionState],
    *,
    snapshot: pd.DataFrame,
    previous_close_by_symbol: dict[str, float],
    equity: float,
) -> dict[str, float]:
    if equity <= 0:
        return {}
    return {
        symbol: float(position.quantity * _position_price(snapshot, symbol, position, previous_close_by_symbol) / equity)
        for symbol, position in positions.items()
    }


def _position_volatility_observation(
    row: pd.Series,
    *,
    metric: str,
) -> tuple[float | None, str | None]:
    column_name = _REALIZED_VOLATILITY_COLUMNS.get(metric)
    if column_name is not None:
        observed = _maybe_float(row.get(f"{_PRICE_TABLE}__{column_name}"))
        if observed is None:
            return None, column_name
        return float(observed) * 100.0, None
    if metric == "atr_14d_pct_of_close":
        atr = _maybe_float(row.get(f"{_PRICE_TABLE}__atr_14d"))
        close = _maybe_float(row.get(f"{_PRICE_TABLE}__close"))
        if atr is None:
            return None, "atr_14d"
        if close is None or close <= 0:
            return None, "close"
        return float(atr / close) * 100.0, None
    return None, metric


def _apply_position_volatility_targets(
    target_weights: dict[str, float],
    *,
    position_policy: Any,
    positions: dict[str, PositionState],
    current_weights: dict[str, float],
    snapshot: pd.DataFrame,
    current_ts: datetime,
    policy_event_rows: list[dict[str, Any]],
) -> dict[str, float]:
    tolerance = getattr(position_policy, "positionVolatilityTolerance", None)
    if tolerance is None:
        return target_weights

    filtered: dict[str, float] = {}
    threshold_pct = float(tolerance.maxPct)
    metric = str(tolerance.metric)
    for symbol, target_weight in target_weights.items():
        current_weight = float(current_weights.get(symbol, 0.0))
        row = _market_row(snapshot, symbol)
        observed_pct: float | None = None
        missing_field: str | None = None
        if row is None:
            missing_field = "market_data"
        else:
            observed_pct, missing_field = _position_volatility_observation(row, metric=metric)

        if missing_field is not None:
            action = "reduce_only" if current_weight > 0 else "block_new_orders"
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="position",
                policy_type="strategy_risk",
                decision="blocked",
                reason_code="position_volatility_metric_missing",
                symbol=symbol,
                observed_value=observed_pct,
                threshold_value=threshold_pct,
                action=action,
                details={"metric": metric, "missingField": missing_field},
            )
            if current_weight > 0:
                filtered[symbol] = min(target_weight, current_weight)
            continue

        assert observed_pct is not None
        if observed_pct >= threshold_pct:
            capped_weight = min(target_weight, current_weight)
            decision = "blocked" if target_weight > current_weight + 1e-9 else "applied"
            action = "reduce_only" if current_weight > 0 else "block_new_orders"
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="position",
                policy_type="strategy_risk",
                decision=decision,
                reason_code="position_volatility_tolerance",
                symbol=symbol,
                observed_value=float(observed_pct),
                threshold_value=threshold_pct,
                action=action,
                details={"metric": metric},
            )
            if current_weight > 0:
                filtered[symbol] = capped_weight
            continue

        filtered[symbol] = target_weight
    return filtered


def _apply_position_regime_targets(
    target_weights: dict[str, float],
    *,
    current_weights: dict[str, float],
    current_ts: datetime,
    policy_event_rows: list[dict[str, Any]],
) -> dict[str, float]:
    filtered: dict[str, float] = {}
    for symbol, target_weight in target_weights.items():
        current_weight = float(current_weights.get(symbol, 0.0))
        if current_weight <= 1e-9:
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="position",
                policy_type="position_regime",
                decision="blocked",
                reason_code="position_policy_regime_gate",
                symbol=symbol,
                observed_value=float(target_weight),
                threshold_value=0.0,
                action="block_new_orders",
            )
            continue
        if target_weight > current_weight + 1e-9:
            filtered[symbol] = current_weight
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="position",
                policy_type="position_regime",
                decision="blocked",
                reason_code="position_policy_regime_gate",
                symbol=symbol,
                observed_value=float(target_weight),
                threshold_value=current_weight,
                action="reduce_only",
            )
            continue
        filtered[symbol] = target_weight
    return filtered


def _apply_strategy_reduce_only_targets(
    target_weights: dict[str, float],
    *,
    current_weights: dict[str, float],
    current_ts: datetime,
    policy_event_rows: list[dict[str, Any]],
    reason_code: str,
) -> dict[str, float]:
    filtered: dict[str, float] = {}
    for symbol, target_weight in target_weights.items():
        current_weight = float(current_weights.get(symbol, 0.0))
        if current_weight <= 1e-9:
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="strategy",
                policy_type="strategy_risk",
                decision="blocked",
                reason_code=reason_code,
                symbol=symbol,
                observed_value=float(target_weight),
                threshold_value=0.0,
                action="block_new_orders",
            )
            continue
        if target_weight > current_weight + 1e-9:
            filtered[symbol] = current_weight
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="strategy",
                policy_type="strategy_risk",
                decision="blocked",
                reason_code=reason_code,
                symbol=symbol,
                observed_value=float(target_weight),
                threshold_value=current_weight,
                action="reduce_only",
            )
            continue
        filtered[symbol] = target_weight
    return filtered


def _strategy_risk_active(state: PolicyRuntimeState, *, bar_index: int) -> bool:
    if state.strategy_approval_required:
        return True
    return state.strategy_cooldown_until_index is not None and bar_index <= state.strategy_cooldown_until_index


def _active_strategy_exposure_multiplier(
    state: PolicyRuntimeState,
    *,
    policy: Any,
    bar_index: int,
    current_ts: datetime,
    policy_event_rows: list[dict[str, Any]],
) -> float:
    if policy is None or not bool(policy.enabled):
        return 1.0
    if state.strategy_approval_required:
        if (
            state.strategy_cooldown_until_index is not None
            and bar_index > state.strategy_cooldown_until_index
            and not state.strategy_approval_emitted
        ):
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="strategy",
                policy_type="reentry",
                decision="blocked",
                reason_code="approval_required",
                action="hold_reduced_exposure",
            )
            state.strategy_approval_emitted = True
        return float(state.strategy_exposure_multiplier)
    if state.strategy_cooldown_until_index is not None and bar_index > state.strategy_cooldown_until_index:
        state.strategy_cooldown_until_index = None
        state.strategy_exposure_multiplier = 1.0
        state.strategy_freeze_buys = False
    return float(state.strategy_exposure_multiplier)


def _filter_targets_for_position_reentry(
    target_weights: dict[str, float],
    *,
    state: PolicyRuntimeState,
    policy: Any,
    current_ts: datetime,
    bar_index: int,
    policy_event_rows: list[dict[str, Any]],
) -> dict[str, float]:
    if policy is None or not bool(policy.enabled):
        return target_weights

    filtered: dict[str, float] = {}
    for symbol, target_weight in target_weights.items():
        approval_required = symbol in state.position_approval_required
        cooldown_until = state.position_cooldown_until.get(symbol)
        cooldown_active = cooldown_until is not None and bar_index <= cooldown_until
        if approval_required and not cooldown_active:
            if symbol not in state.position_approval_emitted:
                _record_policy_event(
                    policy_event_rows,
                    ts=current_ts,
                    scope="position",
                    policy_type="reentry",
                    decision="blocked",
                    reason_code="approval_required",
                    symbol=symbol,
                    action="block_reentry",
                )
                state.position_approval_emitted.add(symbol)
            continue
        if cooldown_active:
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="position",
                policy_type="reentry",
                decision="blocked",
                reason_code="cooldown",
                symbol=symbol,
                observed_value=float(max(0, int(cooldown_until) - bar_index)),
                action="block_reentry",
            )
            continue
        if cooldown_until is not None and bar_index > cooldown_until:
            state.position_cooldown_until.pop(symbol, None)
            state.position_approval_emitted.discard(symbol)
        filtered[symbol] = target_weight
    return filtered


def _schedule_rebalance_targets(
    ranking_records: list[dict[str, Any]],
    *,
    policy: Any,
    risk_policy: Any,
    position_policy: Any | None = None,
    position_policy_active: bool = True,
    state: PolicyRuntimeState,
    positions: dict[str, PositionState],
    snapshot: pd.DataFrame,
    previous_close_by_symbol: dict[str, float],
    close_equity: float,
    current_ts: datetime,
    bar_index: int,
    policy_event_rows: list[dict[str, Any]],
) -> dict[str, float] | None:
    if not _rebalance_policy_allows_signal(
        policy,
        current_ts=current_ts,
        bar_index=bar_index,
        state=state,
        policy_event_rows=policy_event_rows,
    ):
        return None

    state.last_rebalance_signal_index = bar_index
    state.last_rebalance_signal_ts = current_ts

    target_weights = {
        str(row["symbol"]): float(row["target_weight"])
        for row in ranking_records
        if bool(row.get("selected"))
    }
    current_weights = _current_position_weights(
        positions,
        snapshot=snapshot,
        previous_close_by_symbol=previous_close_by_symbol,
        equity=close_equity,
    )

    if policy is not None:
        cash_buffer_multiplier = max(0.0, 1.0 - float(policy.cashBufferPct or 0.0) / 100.0)
        target_weights = {symbol: weight * cash_buffer_multiplier for symbol, weight in target_weights.items()}

    target_weights = _filter_targets_for_position_reentry(
        target_weights,
        state=state,
        policy=risk_policy,
        current_ts=current_ts,
        bar_index=bar_index,
        policy_event_rows=policy_event_rows,
    )
    if position_policy is not None and not position_policy_active:
        target_weights = _apply_position_regime_targets(
            target_weights,
            current_weights=current_weights,
            current_ts=current_ts,
            policy_event_rows=policy_event_rows,
        )
    if position_policy is not None:
        target_weights = _apply_position_volatility_targets(
            target_weights,
            position_policy=position_policy,
            positions=positions,
            current_weights=current_weights,
            snapshot=snapshot,
            current_ts=current_ts,
            policy_event_rows=policy_event_rows,
        )

    if risk_policy is not None and bool(risk_policy.enabled):
        trading_permissions = getattr(risk_policy, "tradingPermissions", None)
        if trading_permissions is not None and bool(getattr(trading_permissions, "reduceOnly", False)):
            target_weights = _apply_strategy_reduce_only_targets(
                target_weights,
                current_weights=current_weights,
                current_ts=current_ts,
                policy_event_rows=policy_event_rows,
                reason_code="reduce_only",
            )
        if state.strategy_freeze_buys:
            target_weights = _apply_strategy_reduce_only_targets(
                target_weights,
                current_weights=current_weights,
                current_ts=current_ts,
                policy_event_rows=policy_event_rows,
                reason_code="strategy_freeze_buys",
            )

    all_weight_symbols = set(current_weights) | set(target_weights)
    max_drift_pct = max(
        (abs(target_weights.get(symbol, 0.0) - current_weights.get(symbol, 0.0)) * 100.0 for symbol in all_weight_symbols),
        default=0.0,
    )
    if policy is not None and policy.driftThresholdPct is not None and max_drift_pct < float(policy.driftThresholdPct):
        _record_policy_event(
            policy_event_rows,
            ts=current_ts,
            scope="strategy",
            policy_type="rebalance",
            decision="skipped",
            reason_code="drift_below_threshold",
            observed_value=float(max_drift_pct),
            threshold_value=float(policy.driftThresholdPct),
            action="none",
        )
        return None

    turnover_pct = sum(
        abs(target_weights.get(symbol, 0.0) - current_weights.get(symbol, 0.0)) for symbol in all_weight_symbols
    ) * 100.0
    if policy is not None and policy.maxTurnoverPct is not None and turnover_pct > float(policy.maxTurnoverPct):
        cap_pct = float(policy.maxTurnoverPct)
        if not bool(policy.allowPartialRebalance):
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope="strategy",
                policy_type="rebalance",
                decision="skipped",
                reason_code="turnover_cap",
                observed_value=float(turnover_pct),
                threshold_value=cap_pct,
                action="none",
            )
            return None
        scale = cap_pct / turnover_pct if turnover_pct > 0 else 1.0
        target_weights = {
            symbol: current_weights.get(symbol, 0.0)
            + (target_weights.get(symbol, 0.0) - current_weights.get(symbol, 0.0)) * scale
            for symbol in all_weight_symbols
        }
        _record_policy_event(
            policy_event_rows,
            ts=current_ts,
            scope="strategy",
            policy_type="rebalance",
            decision="applied",
            reason_code="turnover_cap",
            observed_value=float(turnover_pct),
            threshold_value=cap_pct,
            action="partial_rebalance",
            details={"scale": float(scale)},
        )
    elif policy is not None:
        _record_policy_event(
            policy_event_rows,
            ts=current_ts,
            scope="strategy",
            policy_type="rebalance",
            decision="applied",
            reason_code="scheduled",
            observed_value=float(max_drift_pct),
            action="rebalance",
            details={"frequency": str(policy.frequency)},
        )

    return target_weights


def _activate_strategy_control(
    state: PolicyRuntimeState,
    policy: Any,
    *,
    bar_index: int,
    cooldown_bars: int,
    require_approval: bool,
) -> None:
    if cooldown_bars > 0:
        cooldown_until = bar_index + cooldown_bars
        if state.strategy_cooldown_until_index is None:
            state.strategy_cooldown_until_index = cooldown_until
        else:
            state.strategy_cooldown_until_index = max(state.strategy_cooldown_until_index, cooldown_until)
    if require_approval or bool(getattr(getattr(policy, "reentry", None), "requireApproval", False)):
        state.strategy_approval_required = True
        state.strategy_approval_emitted = False


def _apply_strategy_vix_spike_halt(
    policy: Any,
    *,
    state: PolicyRuntimeState,
    regime_row: dict[str, Any] | None,
    snapshot: pd.DataFrame | None,
    current_ts: datetime,
    bar_index: int,
    policy_event_rows: list[dict[str, Any]],
) -> bool:
    halt = getattr(policy, "vixSpikeHalt", None)
    if halt is None:
        return False
    observed_vix = _context_number(
        regime_row,
        snapshot,
        "vix_spot_close",
        "vixSpotClose",
        "vix_spot",
        "vixSpot",
        "vix",
    )
    if observed_vix is None:
        return False
    threshold = float(halt.threshold)
    if observed_vix < threshold:
        state.strategy_vix_spike_streak = 0
        return False

    observed_streak = _context_number(
        regime_row,
        snapshot,
        "vix_gt_32_streak",
        "vixGt32Streak",
        "vix_spike_streak",
        "vixSpikeStreak",
    )
    if observed_streak is None:
        state.strategy_vix_spike_streak += 1
    else:
        state.strategy_vix_spike_streak = int(observed_streak)
    if state.strategy_vix_spike_streak < int(halt.streakBars):
        return False

    state.strategy_freeze_buys = True
    _activate_strategy_control(
        state,
        policy,
        bar_index=bar_index,
        cooldown_bars=int(halt.cooldownBars),
        require_approval=False,
    )
    _record_policy_event(
        policy_event_rows,
        ts=current_ts,
        scope=str(policy.scope),
        policy_type="strategy_risk",
        decision="blocked",
        reason_code="vix_spike_halt",
        observed_value=float(observed_vix),
        threshold_value=threshold,
        action="freeze_buys",
        details={
            "streakBars": int(state.strategy_vix_spike_streak),
            "requiredStreakBars": int(halt.streakBars),
            "cooldownBars": int(halt.cooldownBars),
        },
    )
    return True


def _apply_strategy_data_quality_gates(
    policy: Any,
    *,
    state: PolicyRuntimeState,
    snapshot: pd.DataFrame | None,
    current_ts: datetime,
    bar_index: int,
    policy_event_rows: list[dict[str, Any]],
) -> bool:
    gates = getattr(policy, "dataQualityGates", None)
    if gates is None:
        return False

    violations: list[dict[str, Any]] = []
    quote_age = _snapshot_number(
        snapshot,
        ("quote_age_seconds", "quoteAgeSeconds", "quote_age", "quoteAge"),
        reducer="max",
    )
    if gates.maxQuoteAgeSeconds is not None and quote_age is not None:
        threshold = float(gates.maxQuoteAgeSeconds)
        if quote_age > threshold:
            violations.append({"field": "quoteAgeSeconds", "observed": quote_age, "threshold": threshold})

    security_master_age = _snapshot_number(
        snapshot,
        ("security_master_age_seconds", "securityMasterAgeSeconds"),
        reducer="max",
    )
    if gates.maxSecurityMasterAgeSeconds is not None and security_master_age is not None:
        threshold = float(gates.maxSecurityMasterAgeSeconds)
        if security_master_age > threshold:
            violations.append({"field": "securityMasterAgeSeconds", "observed": security_master_age, "threshold": threshold})

    vendor_quorum = _snapshot_number(snapshot, ("vendor_quorum", "vendorQuorum"), reducer="min")
    if gates.minVendorQuorum is not None and vendor_quorum is not None:
        threshold = float(gates.minVendorQuorum)
        if vendor_quorum < threshold:
            violations.append({"field": "vendorQuorum", "observed": vendor_quorum, "threshold": threshold})

    coverage = _snapshot_number(snapshot, ("coverage_pct", "coveragePct"), reducer="min")
    if gates.minCoveragePct is not None and coverage is not None:
        threshold = float(gates.minCoveragePct)
        if coverage < threshold:
            violations.append({"field": "coveragePct", "observed": coverage, "threshold": threshold})

    identity_values = _snapshot_bool_values(snapshot, "symbol_identity_locked", "symbolIdentityLocked")
    if bool(gates.requireSymbolIdentityLock) and identity_values is not None and not all(identity_values):
        violations.append({"field": "symbolIdentityLocked", "observed": False, "threshold": True})

    statuses = _snapshot_text_values(snapshot, "adjustment_status", "adjustmentStatus")
    required_statuses = {str(value).strip().lower() for value in gates.requiredAdjustmentStatuses if str(value).strip()}
    if statuses is not None and required_statuses:
        invalid_statuses = sorted(status for status in statuses if status not in required_statuses)
        if invalid_statuses:
            violations.append(
                {
                    "field": "adjustmentStatus",
                    "observed": invalid_statuses,
                    "threshold": sorted(required_statuses),
                }
            )

    corporate_action_unresolved = _snapshot_bool_values(
        snapshot,
        "corporate_action_unresolved",
        "corporateActionUnresolved",
    )
    if gates.corporateActionPolicy == "freeze" and corporate_action_unresolved and any(corporate_action_unresolved):
        violations.append({"field": "corporateActionUnresolved", "observed": True, "threshold": False})

    if not violations:
        return False

    state.strategy_freeze_buys = True
    _activate_strategy_control(
        state,
        policy,
        bar_index=bar_index,
        cooldown_bars=int(getattr(policy.reentry, "cooldownBars", 0) or 0),
        require_approval=bool(getattr(policy.reentry, "requireApproval", False)),
    )
    first_violation = violations[0]
    _record_policy_event(
        policy_event_rows,
        ts=current_ts,
        scope=str(policy.scope),
        policy_type="strategy_risk",
        decision="blocked",
        reason_code="data_quality_gate",
        observed_value=_maybe_float(first_violation.get("observed")),
        threshold_value=_maybe_float(first_violation.get("threshold")),
        action="freeze_buys",
        details={"violations": violations},
    )
    return True


def _risk_overlay_rules(overlays: Any) -> Iterable[tuple[str, Any]]:
    for overlay_type in ("regime", "event", "liquidityStress", "correlationShock", "dataQuality"):
        for rule in getattr(overlays, overlay_type, []) or []:
            yield overlay_type, rule


def _risk_overlay_trigger_matches(
    trigger: str,
    *,
    regime_row: dict[str, Any] | None,
    snapshot: pd.DataFrame | None,
) -> bool:
    if "=" not in trigger:
        return False
    field_name, expected = (part.strip().lower() for part in trigger.split("=", 1))
    if field_name == "regime":
        return expected in _active_regime_codes_from_row(regime_row)
    if expected in {"true", "false"}:
        observed = _context_bool(regime_row, snapshot, field_name)
        return observed is (expected == "true")
    return expected in _context_text_values(regime_row, snapshot, field_name)


def _apply_strategy_risk_overlays(
    policy: Any,
    *,
    state: PolicyRuntimeState,
    regime_row: dict[str, Any] | None,
    snapshot: pd.DataFrame | None,
    current_ts: datetime,
    bar_index: int,
    policy_event_rows: list[dict[str, Any]],
) -> bool:
    overlays = getattr(policy, "overlays", None)
    if overlays is None:
        return False

    record_events = bool(getattr(getattr(policy, "audit", None), "recordTriggeredOverlays", True))
    blocked = False
    for overlay_type, rule in _risk_overlay_rules(overlays):
        if not bool(getattr(rule, "enabled", True)):
            continue
        trigger = str(rule.trigger)
        if not _risk_overlay_trigger_matches(trigger, regime_row=regime_row, snapshot=snapshot):
            continue

        action = str(rule.action)
        if action == "reduce_exposure":
            reduction = float(getattr(rule, "exposureReductionPct", None) or 0.0) / 100.0
            state.strategy_exposure_multiplier = max(0.0, state.strategy_exposure_multiplier * (1.0 - reduction))
            blocked = True
        elif action == "liquidate":
            state.strategy_exposure_multiplier = 0.0
            state.strategy_freeze_buys = True
            blocked = True
        elif action in {"freeze_buys", "block_new_orders", "reduce_only"}:
            state.strategy_freeze_buys = True
            blocked = True

        if action != "warn":
            _activate_strategy_control(
                state,
                policy,
                bar_index=bar_index,
                cooldown_bars=int(getattr(rule, "cooldownBars", 0) or 0),
                require_approval=bool(getattr(rule, "requireApproval", False)),
            )
        if record_events:
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope=str(policy.scope),
                policy_type="risk_overlay",
                decision="observed" if action == "warn" else "applied",
                reason_code="risk_overlay_triggered",
                policy_id=str(rule.id),
                observed_value=None,
                action=action,
                details={"overlayType": overlay_type, "trigger": trigger},
            )
    return blocked


def _apply_strategy_risk_policy(
    policy: Any,
    *,
    state: PolicyRuntimeState,
    close_equity: float,
    current_ts: datetime,
    bar_index: int,
    policy_event_rows: list[dict[str, Any]],
    timeseries_rows: list[dict[str, Any]] | None = None,
    snapshot: pd.DataFrame | None = None,
    regime_row: dict[str, Any] | None = None,
) -> None:
    if policy is None or not bool(policy.enabled) or close_equity <= 0:
        return
    if state.strategy_nav_baseline is None:
        state.strategy_nav_baseline = close_equity
    if state.strategy_nav_peak is None:
        state.strategy_nav_peak = close_equity
    state.strategy_nav_peak = max(float(state.strategy_nav_peak), close_equity)

    if _strategy_risk_active(state, bar_index=bar_index):
        return

    drawdown_pct: float | None = None
    if state.strategy_nav_peak > 0:
        drawdown_pct = (float(state.strategy_nav_peak) - close_equity) / float(state.strategy_nav_peak) * 100.0

    stop_loss = policy.stopLoss
    stop_loss_triggered = False
    if stop_loss is not None and bool(stop_loss.enabled) and drawdown_pct is not None:
        if drawdown_pct >= float(stop_loss.thresholdPct):
            if stop_loss.action == "liquidate":
                state.strategy_exposure_multiplier = 0.0
            elif stop_loss.action == "freeze_buys":
                state.strategy_freeze_buys = True
            else:
                reduction = float(stop_loss.reductionPct or 0.0) / 100.0
                state.strategy_exposure_multiplier = max(0.0, state.strategy_exposure_multiplier * (1.0 - reduction))
            state.strategy_cooldown_until_index = bar_index + int(policy.reentry.cooldownBars or 0)
            state.strategy_approval_required = bool(policy.reentry.requireApproval)
            state.strategy_approval_emitted = False
            state.strategy_nav_baseline = close_equity
            state.strategy_nav_peak = close_equity
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope=str(policy.scope),
                policy_type="strategy_risk",
                decision="applied",
                reason_code="nav_drawdown_stop_loss",
                policy_id=str(stop_loss.id),
                observed_value=float(drawdown_pct),
                threshold_value=float(stop_loss.thresholdPct),
                action=str(stop_loss.action),
                details={"cooldownBars": int(policy.reentry.cooldownBars or 0)},
            )
            stop_loss_triggered = True

    exposure_limits = policy.exposureLimits
    if (
        exposure_limits is not None
        and exposure_limits.drawdownBlockPct is not None
        and drawdown_pct is not None
        and drawdown_pct >= float(exposure_limits.drawdownBlockPct)
    ):
        state.strategy_freeze_buys = True
        state.strategy_cooldown_until_index = bar_index + int(policy.reentry.cooldownBars or 0)
        state.strategy_approval_required = bool(policy.reentry.requireApproval)
        state.strategy_approval_emitted = False
        state.strategy_nav_baseline = close_equity
        state.strategy_nav_peak = close_equity
        _record_policy_event(
            policy_event_rows,
            ts=current_ts,
            scope=str(policy.scope),
            policy_type="strategy_risk",
            decision="applied",
            reason_code="nav_drawdown_block",
            observed_value=float(drawdown_pct),
            threshold_value=float(exposure_limits.drawdownBlockPct),
            action="freeze_buys",
            details={"cooldownBars": int(policy.reentry.cooldownBars or 0)},
        )
        return
    if stop_loss_triggered:
        return

    pretrade_control_active = _apply_strategy_vix_spike_halt(
        policy,
        state=state,
        regime_row=regime_row,
        snapshot=snapshot,
        current_ts=current_ts,
        bar_index=bar_index,
        policy_event_rows=policy_event_rows,
    )
    pretrade_control_active = (
        _apply_strategy_data_quality_gates(
            policy,
            state=state,
            snapshot=snapshot,
            current_ts=current_ts,
            bar_index=bar_index,
            policy_event_rows=policy_event_rows,
        )
        or pretrade_control_active
    )
    pretrade_control_active = (
        _apply_strategy_risk_overlays(
            policy,
            state=state,
            regime_row=regime_row,
            snapshot=snapshot,
            current_ts=current_ts,
            bar_index=bar_index,
            policy_event_rows=policy_event_rows,
        )
        or pretrade_control_active
    )
    if pretrade_control_active:
        return

    strategy_volatility = policy.strategyVolatilityTolerance
    if strategy_volatility is not None:
        metric = str(strategy_volatility.metric)
        window_bars = _STRATEGY_VOLATILITY_WINDOWS.get(metric)
        if window_bars is not None:
            history = timeseries_rows or []
            warmup_key = f"{metric}:{window_bars}"
            if len(history) < window_bars:
                if warmup_key not in state.strategy_volatility_warmup_emitted:
                    _record_policy_event(
                        policy_event_rows,
                        ts=current_ts,
                        scope=str(policy.scope),
                        policy_type="strategy_risk",
                        decision="skipped",
                        reason_code="strategy_volatility_warmup",
                        threshold_value=float(strategy_volatility.maxPct),
                        action="none",
                        details={
                            "metric": metric,
                            "requiredBars": int(window_bars),
                            "availableBars": int(len(history)),
                        },
                    )
                    state.strategy_volatility_warmup_emitted.add(warmup_key)
            else:
                window_history = history[-window_bars:]
                returns = np.asarray(
                    [float(row.get("daily_return") or 0.0) for row in window_history],
                    dtype=float,
                )
                observed_volatility_pct = float(returns.std(ddof=0) * math.sqrt(252.0) * 100.0)
                if observed_volatility_pct >= float(strategy_volatility.maxPct):
                    state.strategy_freeze_buys = True
                    state.strategy_cooldown_until_index = bar_index + int(policy.reentry.cooldownBars or 0)
                    state.strategy_approval_required = bool(policy.reentry.requireApproval)
                    state.strategy_approval_emitted = False
                    _record_policy_event(
                        policy_event_rows,
                        ts=current_ts,
                        scope=str(policy.scope),
                        policy_type="strategy_risk",
                        decision="applied",
                        reason_code="strategy_volatility_tolerance",
                        observed_value=observed_volatility_pct,
                        threshold_value=float(strategy_volatility.maxPct),
                        action="freeze_buys",
                        details={"metric": metric, "windowBars": int(window_bars)},
                    )
                    return

    take_profit = policy.takeProfit
    if take_profit is not None and bool(take_profit.enabled) and state.strategy_nav_baseline > 0:
        gain_pct = (close_equity / float(state.strategy_nav_baseline) - 1.0) * 100.0
        if gain_pct >= float(take_profit.thresholdPct):
            if take_profit.action == "reduce_exposure":
                reduction = float(take_profit.reductionPct or 0.0) / 100.0
                state.strategy_exposure_multiplier = max(0.0, state.strategy_exposure_multiplier * (1.0 - reduction))
                state.strategy_cooldown_until_index = bar_index + int(policy.reentry.cooldownBars or 0)
                state.strategy_approval_required = bool(policy.reentry.requireApproval)
                state.strategy_approval_emitted = False
            else:
                state.strategy_exposure_multiplier = 1.0
                state.strategy_freeze_buys = False
                state.strategy_cooldown_until_index = None
                state.strategy_approval_required = False
            state.strategy_nav_baseline = close_equity
            state.strategy_nav_peak = close_equity
            _record_policy_event(
                policy_event_rows,
                ts=current_ts,
                scope=str(policy.scope),
                policy_type="strategy_risk",
                decision="applied",
                reason_code="nav_gain_take_profit",
                policy_id=str(take_profit.id),
                observed_value=float(gain_pct),
                threshold_value=float(take_profit.thresholdPct),
                action=str(take_profit.action),
                details={"cooldownBars": int(policy.reentry.cooldownBars or 0)},
            )


def _costs_from_raw_config(raw: dict[str, Any]) -> tuple[float, float]:
    costs = raw.get("costs") if isinstance(raw, dict) else None
    if not isinstance(costs, dict):
        return 0.0, 0.0
    commission_bps = float(costs.get("commissionBps") or costs.get("commission_bps") or 0.0)
    slippage_bps = float(costs.get("slippageBps") or costs.get("slippage_bps") or 0.0)
    return commission_bps, slippage_bps


def _resolve_regime_revision(
    dsn: str,
    *,
    strategy_config: StrategyConfig,
    regime_model_name: str | None = None,
    regime_model_version: int | None = None,
) -> tuple[str | None, int | None, dict[str, Any] | None]:
    source = strategy_config.regimeSource
    legacy_policy = strategy_config.regimePolicy
    if source is None and legacy_policy is None:
        return None, None, None

    resolved_name = str(
        regime_model_name
        or getattr(source, "modelName", None)
        or getattr(legacy_policy, "modelName", None)
        or DEFAULT_REGIME_MODEL_NAME
    ).strip()
    if not resolved_name:
        resolved_name = DEFAULT_REGIME_MODEL_NAME

    repo = RegimeRepository(dsn)
    resolved_version = (
        regime_model_version
        if regime_model_version is not None
        else getattr(source, "modelVersion", None)
        if source is not None
        else getattr(legacy_policy, "modelVersion", None)
    )
    revision = (
        repo.get_regime_model_revision(resolved_name, version=resolved_version)
        if resolved_version is not None
        else repo.get_active_regime_model_revision(resolved_name)
    )
    if not revision:
        if resolved_version is not None:
            raise ValueError(f"Regime model '{resolved_name}' version '{resolved_version}' not found.")
        raise ValueError(f"Regime model '{resolved_name}' does not have an active revision.")
    return resolved_name, int(revision["version"]), dict(revision.get("config") or {})


def _load_regime_history_frame(
    dsn: str,
    *,
    model_name: str,
    model_version: int,
    max_effective_from_date: date,
) -> pd.DataFrame:
    sql = """
        SELECT
            as_of_date,
            effective_from_date,
            model_name,
            model_version,
            regime_code,
            display_name,
            signal_state,
            score,
            activation_threshold,
            is_active,
            matched_rule_id,
            halt_flag,
            halt_reason,
            evidence_json,
            computed_at
        FROM gold.regime_history
        WHERE model_name = %s
          AND model_version = %s
          AND effective_from_date <= %s
        ORDER BY effective_from_date ASC, as_of_date ASC, regime_code ASC
    """
    with connect(dsn) as conn:
        frame = pd.read_sql_query(
            sql,
            conn,
            params=(model_name, int(model_version), max_effective_from_date),
        )
    if frame.empty:
        return frame
    frame["as_of_date"] = pd.to_datetime(frame["as_of_date"], errors="coerce").dt.date
    frame["effective_from_date"] = pd.to_datetime(frame["effective_from_date"], errors="coerce").dt.date
    frame = frame.dropna(subset=["as_of_date", "effective_from_date"]).reset_index(drop=True)
    return frame


def _snapshot_records_from_regime_history(regime_history: pd.DataFrame) -> pd.DataFrame:
    if regime_history.empty:
        return pd.DataFrame(
            columns=[
                "as_of_date",
                "effective_from_date",
                "model_name",
                "model_version",
                "signals",
                "active_regimes",
                "halt_flag",
                "halt_reason",
                "computed_at",
            ]
        )

    snapshot_rows: list[dict[str, Any]] = []
    group_columns = ["as_of_date", "effective_from_date", "model_name", "model_version"]
    for group_key, group in regime_history.groupby(group_columns, sort=True, dropna=False):
        ordered_group = group.sort_values("regime_code").reset_index(drop=True)
        signals: list[dict[str, Any]] = []
        active_regimes: list[str] = []
        for row in ordered_group.to_dict("records"):
            evidence = row.get("evidence_json")
            if isinstance(evidence, str):
                try:
                    evidence = json.loads(evidence)
                except json.JSONDecodeError:
                    evidence = {"raw": evidence}
            signal = {
                "regime_code": row.get("regime_code"),
                "display_name": row.get("display_name"),
                "signal_state": row.get("signal_state"),
                "score": row.get("score"),
                "activation_threshold": row.get("activation_threshold"),
                "is_active": bool(row.get("is_active")),
                "matched_rule_id": row.get("matched_rule_id"),
                "evidence": evidence or {},
            }
            signals.append(signal)
            if bool(row.get("is_active")):
                active_regimes.append(str(row.get("regime_code")))
        first = ordered_group.iloc[0].to_dict()
        as_of_date, effective_from_date, model_name, model_version = group_key
        snapshot_rows.append(
            {
                "as_of_date": as_of_date,
                "effective_from_date": effective_from_date,
                "model_name": model_name,
                "model_version": model_version,
                "signals": signals,
                "active_regimes": active_regimes,
                "halt_flag": bool(first.get("halt_flag")),
                "halt_reason": first.get("halt_reason"),
                "computed_at": first.get("computed_at"),
            }
        )
    return pd.DataFrame(snapshot_rows)


def _materialize_regime_schedule(
    regime_history: pd.DataFrame,
    *,
    session_dates: list[date],
) -> pd.DataFrame:
    schedule_frame = pd.DataFrame({"session_date": sorted(set(session_dates))})
    if schedule_frame.empty:
        return schedule_frame
    schedule_frame["session_date"] = pd.to_datetime(schedule_frame["session_date"], errors="coerce")
    if regime_history.empty:
        schedule_frame["effective_from_date"] = pd.NaT
        return schedule_frame

    history = _snapshot_records_from_regime_history(regime_history)
    history["effective_from_date"] = pd.to_datetime(history["effective_from_date"], errors="coerce")
    history = history.dropna(subset=["effective_from_date"]).sort_values(["effective_from_date", "as_of_date"])
    schedule_frame = schedule_frame.dropna(subset=["session_date"]).sort_values("session_date")
    merged = pd.merge_asof(
        schedule_frame,
        history,
        left_on="session_date",
        right_on="effective_from_date",
        direction="backward",
    )
    merged["session_date"] = pd.to_datetime(merged["session_date"], errors="coerce").dt.date
    return merged


def _validate_regime_history_coverage(
    dsn: str,
    *,
    model_name: str,
    model_version: int,
    schedule: list[datetime],
) -> None:
    session_dates = sorted({ts.date() for ts in schedule})
    if not session_dates:
        return
    history = _load_regime_history_frame(
        dsn,
        model_name=model_name,
        model_version=model_version,
        max_effective_from_date=max(session_dates),
    )
    merged = _materialize_regime_schedule(history, session_dates=session_dates)
    if merged.empty:
        raise ValueError(
            f"Regime history coverage gap for {model_name}@v{model_version}; no rows found for requested backtest window."
        )
    missing = merged[merged["effective_from_date"].isna()]
    if not missing.empty:
        sample = ", ".join(str(value) for value in missing["session_date"].astype(str).tolist()[:5])
        raise ValueError(
            f"Regime history coverage gap for {model_name}@v{model_version}; missing {len(missing)} session dates, sample={sample}"
        )


def _load_regime_schedule_map(
    dsn: str,
    *,
    definition: ResolvedBacktestDefinition,
    schedule: list[datetime],
) -> dict[date, dict[str, Any]]:
    if not definition.regime_model_name or definition.regime_model_version is None:
        return {}
    session_dates = sorted({ts.date() for ts in schedule})
    if not session_dates:
        return {}
    history = _load_regime_history_frame(
        dsn,
        model_name=definition.regime_model_name,
        model_version=definition.regime_model_version,
        max_effective_from_date=max(session_dates),
    )
    merged = _materialize_regime_schedule(history, session_dates=session_dates)
    regime_map: dict[date, dict[str, Any]] = {}
    for row in merged.to_dict("records"):
        session_date = row.get("session_date")
        if isinstance(session_date, date):
            regime_map[session_date] = row
    return regime_map


def _regime_context_for_session(
    regime_source: Any,
    regime_row: dict[str, Any] | None,
) -> dict[str, Any]:
    if regime_source is None or not regime_row:
        return {
            "primary_regime_code": None,
            "halt_flag": False,
            "halt_reason": None,
            "as_of_date": None,
            "effective_from_date": None,
            "active_regimes": [],
            "signals": [],
        }
    active_regimes = [str(value) for value in (regime_row.get("active_regimes") or []) if str(value or "").strip()]
    primary_regime = active_regimes[0] if active_regimes else None
    signals = list(regime_row.get("signals") or [])
    halt_flag = bool(regime_row.get("halt_flag"))
    halt_reason = regime_row.get("halt_reason")

    return {
        "primary_regime_code": primary_regime,
        "halt_flag": halt_flag,
        "halt_reason": halt_reason,
        "as_of_date": regime_row.get("as_of_date"),
        "effective_from_date": regime_row.get("effective_from_date"),
        "active_regimes": active_regimes,
        "signals": signals,
    }


def _decision_payload(decision: Any) -> dict[str, Any]:
    dump = getattr(decision, "model_dump", None)
    if callable(dump):
        return dict(dump(mode="json"))
    if isinstance(decision, dict):
        return dict(decision)
    return {}


def _regime_activation_multiplier(
    policy: Any,
    regime_row: dict[str, Any] | None,
    *,
    current_ts: datetime,
    policy_event_rows: list[dict[str, Any]],
) -> float:
    if policy is None or str(getattr(policy, "mode", "")).strip() != "activation_gate":
        return 1.0

    activation = getattr(policy, "activation", None)
    if activation is None:
        return 1.0

    inactive_action = str(getattr(activation, "inactiveAction", "target_zero") or "target_zero")
    if not regime_row:
        _record_policy_event(
            policy_event_rows,
            ts=current_ts,
            scope="strategy",
            policy_type="regime",
            decision="blocked",
            reason_code="missing_regime_snapshot",
            action=inactive_action,
        )
        raise ValueError("gold-regime output is missing or incomplete for activation-gated strategy backtests.")

    active_regimes = {
        str(value)
        for value in (
            regime_row.get("active_regimes")
            or regime_row.get("activeRegimes")
            or []
        )
        if str(value or "").strip()
    }
    halt_flag = bool(regime_row.get("halt_flag") or regime_row.get("haltFlag"))
    allowed_regimes = {str(value) for value in getattr(activation, "allowedRegimes", []) or []}
    blocked_regimes = {str(value) for value in getattr(activation, "blockedRegimes", []) or []}

    reason_code = "allowed_regime"
    decision = "allowed"
    multiplier = 1.0
    action = "none"
    if bool(getattr(activation, "honorModelHalt", False)) and halt_flag:
        reason_code = "model_halt"
    elif not active_regimes:
        reason_code = "missing_active_regimes"
    elif bool(getattr(activation, "blockWhenUnclassified", False)) and "unclassified" in active_regimes:
        reason_code = "unclassified"
    elif blocked_regimes.intersection(active_regimes):
        reason_code = "blocked_regime"
    elif allowed_regimes and not allowed_regimes.intersection(active_regimes):
        reason_code = "not_allowed_regime"
    if reason_code != "allowed_regime":
        decision = "blocked"
        multiplier = 0.0
        action = inactive_action

    _record_policy_event(
        policy_event_rows,
        ts=current_ts,
        scope="strategy",
        policy_type="regime",
        decision=decision,
        reason_code=reason_code,
        action=action,
    )
    return multiplier

def _gate_decision(
    gate: Any,
    regime_row: dict[str, Any] | None,
    *,
    model_name: str | None,
    model_version: int | None,
) -> dict[str, Any]:
    return _decision_payload(
        evaluate_regime_gate(
            gate,
            regime_row,
            model_name=model_name,
            model_version=model_version,
        )
    )


def _gate_is_active(decision: dict[str, Any]) -> bool:
    return str(decision.get("state") or "").strip() == "active"


def _regime_code(value: Any) -> str:
    raw = getattr(value, "value", value)
    return str(raw or "").strip()


def _regime_strategy_predicate_decision(
    predicate: Any,
    regime_row: dict[str, Any] | None,
    *,
    gate_name: str,
    model_name: str | None,
    model_version: int | None,
) -> dict[str, Any]:
    active_regimes = {
        _regime_code(value)
        for value in (
            (regime_row or {}).get("active_regimes")
            or (regime_row or {}).get("activeRegimes")
            or []
        )
        if _regime_code(value)
    }
    required_regimes = {
        _regime_code(value)
        for value in getattr(predicate, "requiredRegimes", []) or []
        if _regime_code(value)
    }
    blocked_regimes = {
        _regime_code(value)
        for value in getattr(predicate, "blockedRegimes", []) or []
        if _regime_code(value)
    }
    reason_code = "matched_predicate"
    state = "active"
    if not regime_row:
        reason_code = "missing_regime_snapshot"
    elif bool(getattr(predicate, "honorModelHalt", True)) and bool(regime_row.get("halt_flag") or regime_row.get("haltFlag")):
        reason_code = "model_halt"
    elif bool(getattr(predicate, "blockWhenUnclassified", True)) and (
        not active_regimes or "unclassified" in active_regimes
    ):
        reason_code = "unclassified" if "unclassified" in active_regimes else "missing_active_regimes"
    elif blocked_regimes.intersection(active_regimes):
        reason_code = "blocked_regime"
    elif required_regimes and bool(getattr(predicate, "requireAllRequired", False)):
        if not required_regimes.issubset(active_regimes):
            reason_code = "missing_required_regime"
    elif required_regimes and not required_regimes.intersection(active_regimes):
        reason_code = "missing_required_regime"

    if reason_code != "matched_predicate":
        state = "inactive"

    return {
        "gateName": gate_name,
        "state": state,
        "reasonCode": reason_code,
        "modelName": model_name,
        "modelVersion": model_version,
        "activeRegimes": sorted(active_regimes),
        "requiredRegimes": sorted(required_regimes),
        "blockedRegimes": sorted(blocked_regimes),
        "haltFlag": bool((regime_row or {}).get("halt_flag") or (regime_row or {}).get("haltFlag")),
    }


def _strategy_regime_playbook_decision(
    strategy_config: StrategyConfig,
    regime_row: dict[str, Any] | None,
    *,
    model_name: str | None,
    model_version: int | None,
) -> dict[str, Any]:
    gate_plans = getattr(strategy_config, "regimeGates", None) or {}
    if not gate_plans:
        return {
            "state": "active",
            "reasonCode": "no_strategy_regime_gates",
            "targetWeightMultiplier": 1.0,
            "allocations": [],
            "gates": [],
        }

    raw_weights: dict[tuple[str, int], float] = {}
    gate_decisions: list[dict[str, Any]] = []
    for gate_name, gate_plan in sorted(gate_plans.items(), key=lambda item: str(item[0])):
        decision = _regime_strategy_predicate_decision(
            getattr(gate_plan, "when", None),
            regime_row,
            gate_name=str(gate_name),
            model_name=model_name,
            model_version=model_version,
        )
        gate_decisions.append(decision)
        if not _gate_is_active(decision):
            continue
        for allocation in getattr(gate_plan, "allocations", []) or []:
            strategy_ref = getattr(allocation, "strategyRef", None)
            ref_name = str(getattr(strategy_ref, "name", "") or "").strip()
            ref_version = int(getattr(strategy_ref, "version", 0) or 0)
            if not ref_name or ref_version <= 0:
                continue
            key = (ref_name, ref_version)
            raw_weights[key] = raw_weights.get(key, 0.0) + float(getattr(allocation, "weight", 0.0) or 0.0)

    total_weight = sum(weight for weight in raw_weights.values() if weight > 0)
    if total_weight <= 0:
        return {
            "state": "inactive",
            "reasonCode": "no_active_strategy_regime_gate",
            "targetWeightMultiplier": 0.0,
            "allocations": [],
            "gates": gate_decisions,
        }

    allocations = [
        {
            "strategyName": strategy_name,
            "strategyVersion": strategy_version,
            "rawWeight": float(raw_weight),
            "normalizedWeight": float(raw_weight / total_weight),
            "normalizedWeightPct": float(raw_weight / total_weight * 100.0),
        }
        for (strategy_name, strategy_version), raw_weight in sorted(raw_weights.items())
        if raw_weight > 0
    ]
    return {
        "state": "active",
        "reasonCode": "active_strategy_regime_gate",
        "targetWeightMultiplier": 1.0,
        "allocations": allocations,
        "gates": gate_decisions,
    }


def _playbook_should_target_zero(decision: dict[str, Any]) -> bool:
    return bool(decision.get("gates")) and not _gate_is_active(decision)


def _execute_trade(
    *,
    trades: list[dict[str, Any]],
    ts: datetime,
    symbol: str,
    quantity_delta: float,
    price: float,
    cash: float,
    commission_bps: float,
    slippage_bps: float,
) -> tuple[float, float, float]:
    if math.isclose(quantity_delta, 0.0, abs_tol=1e-12):
        return cash, 0.0, 0.0
    notional = float(quantity_delta * price)
    abs_notional = abs(notional)
    commission = abs_notional * commission_bps / 10000.0
    slippage = abs_notional * slippage_bps / 10000.0
    cash_after = cash - notional - commission - slippage
    trades.append(
        {
            "execution_date": ts.isoformat(),
            "symbol": symbol,
            "quantity": float(quantity_delta),
            "price": float(price),
            "notional": float(notional),
            "commission": float(commission),
            "slippage_cost": float(slippage),
            "cash_after": float(cash_after),
        }
    )
    return cash_after, commission, slippage


def _compute_summary(timeseries: pd.DataFrame, trades: pd.DataFrame, *, run_id: str, run_name: str | None) -> dict[str, Any]:
    if timeseries.empty:
        return {
            "run_id": run_id,
            "run_name": run_name,
            "total_return": 0.0,
            "annualized_return": 0.0,
            "annualized_volatility": 0.0,
            "sharpe_ratio": 0.0,
            "max_drawdown": 0.0,
            "trades": int(len(trades)),
            "initial_cash": 0.0,
            "final_equity": 0.0,
        }
    initial_cash = float(timeseries["portfolio_value"].iloc[0])
    final_equity = float(timeseries["portfolio_value"].iloc[-1])
    total_return = (final_equity / initial_cash - 1.0) if initial_cash else 0.0
    returns = pd.to_numeric(timeseries["daily_return"], errors="coerce").fillna(0.0)
    periods = max(len(returns), 1)
    annualization = 252.0
    annualized_return = (1.0 + total_return) ** (annualization / periods) - 1.0 if periods > 0 else 0.0
    annualized_volatility = float(returns.std(ddof=0) * math.sqrt(annualization)) if len(returns) > 1 else 0.0
    sharpe_ratio = annualized_return / annualized_volatility if annualized_volatility > 0 else 0.0
    max_drawdown = float(pd.to_numeric(timeseries["drawdown"], errors="coerce").min() or 0.0)
    return {
        "run_id": run_id,
        "run_name": run_name,
        "start_date": str(timeseries["date"].iloc[0]),
        "end_date": str(timeseries["date"].iloc[-1]),
        "total_return": float(total_return),
        "annualized_return": float(annualized_return),
        "annualized_volatility": float(annualized_volatility),
        "sharpe_ratio": float(sharpe_ratio),
        "max_drawdown": float(max_drawdown),
        "trades": int(len(trades)),
        "initial_cash": float(initial_cash),
        "final_equity": float(final_equity),
    }


def _compute_rolling_metrics(timeseries: pd.DataFrame, *, window_bars: int = 63) -> pd.DataFrame:
    if timeseries.empty:
        return pd.DataFrame(
            columns=[
                "date",
                "window_days",
                "rolling_return",
                "rolling_volatility",
                "rolling_sharpe",
                "rolling_max_drawdown",
                "turnover_sum",
                "commission_sum",
                "slippage_cost_sum",
                "n_trades_sum",
                "gross_exposure_avg",
                "net_exposure_avg",
            ]
        )
    frame = timeseries.copy()
    returns = pd.to_numeric(frame["daily_return"], errors="coerce").fillna(0.0)
    frame["rolling_return"] = (1.0 + returns).rolling(window_bars).apply(lambda values: float(np.prod(values) - 1.0), raw=True)
    frame["rolling_volatility"] = returns.rolling(window_bars).std(ddof=0) * math.sqrt(252.0)
    frame["rolling_sharpe"] = np.where(
        frame["rolling_volatility"].fillna(0.0) > 0,
        frame["rolling_return"] * (252.0 / max(window_bars, 1)) / frame["rolling_volatility"],
        0.0,
    )
    frame["rolling_max_drawdown"] = frame["drawdown"].rolling(window_bars).min()
    frame["turnover_sum"] = pd.to_numeric(frame["turnover"], errors="coerce").fillna(0.0).rolling(window_bars).sum()
    frame["commission_sum"] = pd.to_numeric(frame["commission"], errors="coerce").fillna(0.0).rolling(window_bars).sum()
    frame["slippage_cost_sum"] = pd.to_numeric(frame["slippage_cost"], errors="coerce").fillna(0.0).rolling(window_bars).sum()
    frame["n_trades_sum"] = pd.to_numeric(frame["trade_count"], errors="coerce").fillna(0.0).rolling(window_bars).sum()
    frame["gross_exposure_avg"] = pd.to_numeric(frame["gross_exposure"], errors="coerce").fillna(0.0).rolling(window_bars).mean()
    frame["net_exposure_avg"] = pd.to_numeric(frame["net_exposure"], errors="coerce").fillna(0.0).rolling(window_bars).mean()
    frame["window_days"] = window_bars
    return frame[
        [
            "date",
            "window_days",
            "rolling_return",
            "rolling_volatility",
            "rolling_sharpe",
            "rolling_max_drawdown",
            "turnover_sum",
            "commission_sum",
            "slippage_cost_sum",
            "n_trades_sum",
            "gross_exposure_avg",
            "net_exposure_avg",
        ]
    ].copy()


def _normalized_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _normalized_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_backtest_definition_for_run(
    dsn: str,
    *,
    run: dict[str, Any],
) -> ResolvedBacktestDefinition:
    effective_config = run.get("effective_config") if isinstance(run.get("effective_config"), dict) else {}
    input_mode = str(effective_config.get("inputMode") or "").strip().lower()
    if input_mode == "inline":
        strategy_payload = effective_config.get("strategy")
        if not isinstance(strategy_payload, dict) or not strategy_payload:
            raise ValueError(f"Run '{run.get('run_id')}' is missing inline strategy configuration.")
        pins = effective_config.get("pins") if isinstance(effective_config.get("pins"), dict) else {}
        return resolve_backtest_definition_from_config(
            dsn,
            strategy_config_raw=strategy_payload,
            ranking_schema_name=_normalized_text(pins.get("rankingSchemaName")),
            ranking_schema_version=_normalized_int(pins.get("rankingSchemaVersion")),
            universe_name=_normalized_text(pins.get("universeName")),
            universe_version=_normalized_int(pins.get("universeVersion")),
            regime_model_name=_normalized_text(pins.get("regimeModelName")),
            regime_model_version=_normalized_int(pins.get("regimeModelVersion")),
        )
    strategy_name = _normalized_text(run.get("strategy_name"))
    if not strategy_name:
        raise ValueError(f"Run '{run.get('run_id')}' does not have a saved strategy reference.")
    return resolve_backtest_definition(
        dsn,
        strategy_name=strategy_name,
        strategy_version=_normalized_int(run.get("strategy_version")),
        regime_model_name=_normalized_text(run.get("regime_model_name")),
        regime_model_version=_normalized_int(run.get("regime_model_version")),
    )


def execute_backtest_run(
    dsn: str,
    *,
    run_id: str,
    execution_name: str | None = None,
) -> dict[str, Any]:
    repo = BacktestRepository(dsn)
    run = repo.get_run(run_id)
    if not run:
        raise ValueError(f"Run '{run_id}' not found.")
    if run["status"] == "queued":
        repo.start_run(run_id, execution_name=execution_name)
        run = repo.get_run(run_id)
    if not run:
        raise ValueError(f"Run '{run_id}' not found after start.")

    start_ts = _ensure_utc(run["start_ts"])
    end_ts = _ensure_utc(run["end_ts"])
    definition = resolve_backtest_definition_for_run(dsn, run=run)
    schedule = validate_backtest_submission(
        dsn,
        definition=definition,
        start_ts=start_ts,
        end_ts=end_ts,
        bar_size=str(run.get("bar_size") or "").strip() or None,
    )

    table_specs = universe_service._load_gold_table_specs(dsn)
    required_columns = _required_columns(definition)
    grouped_schedule: dict[date, list[datetime]] = defaultdict(list)
    for ts in schedule:
        grouped_schedule[ts.date()].append(ts)
    regime_schedule_map = _load_regime_schedule_map(dsn, definition=definition, schedule=schedule)

    evaluator = ExitRuleEvaluator()
    commission_bps, slippage_bps = _costs_from_raw_config(definition.strategy_config_raw)
    cash = float(definition.strategy_config_raw.get("initialCash") or 100000.0)
    positions: dict[str, PositionState] = {}
    rebalance_policy = definition.strategy_config.rebalancePolicy
    strategy_risk_policy = definition.strategy_config.strategyRiskPolicy
    structured_policy_enabled = rebalance_policy is not None or strategy_risk_policy is not None
    policy_state = PolicyRuntimeState()
    pending_target_weights: dict[str, float] | None = {}
    selection_trace_rows: list[dict[str, Any]] = []
    regime_trace_rows: list[dict[str, Any]] = []
    policy_event_rows: list[dict[str, Any]] = []
    trade_rows: list[dict[str, Any]] = []
    timeseries_rows: list[dict[str, Any]] = []
    previous_equity = cash
    previous_close_by_symbol: dict[str, float] = {}
    first_signal_computed = False
    bar_index = -1

    for session_date, session_schedule in grouped_schedule.items():
        session_start, session_end = _session_bounds(session_schedule[0])
        intraday_frames = _load_intraday_session_frames(
            dsn,
            table_specs=table_specs,
            required_columns=required_columns,
            session_start=session_start,
            session_end=session_end,
            bar_size=str(run.get("bar_size") or "").strip() or None,
        )
        slow_frames = _load_slow_frames(
            dsn,
            table_specs=table_specs,
            required_columns=required_columns,
            as_of_ts=session_schedule[-1],
            bar_size=str(run.get("bar_size") or "").strip() or None,
        )
        for index, current_ts in enumerate(session_schedule):
            bar_index += 1
            snapshot = _snapshot_for_timestamp(current_ts, intraday_frames=intraday_frames, slow_frames=slow_frames)
            repo.update_heartbeat(run_id)
            regime_row = regime_schedule_map.get(session_date)
            regime_context = _regime_context_for_session(definition.strategy_config.regimeSource, regime_row)
            ranking_gate_decision = {
                "state": "active",
                "reasonCode": "ranking_schema_has_no_regime_gate",
                "targetWeightMultiplier": 1.0,
                "modelName": definition.regime_model_name,
                "modelVersion": definition.regime_model_version,
            }
            strategy_playbook_decision = _strategy_regime_playbook_decision(
                definition.strategy_config,
                regime_row,
                model_name=definition.regime_model_name,
                model_version=definition.regime_model_version,
            )
            strategy_playbook_active = _gate_is_active(strategy_playbook_decision)
            strategy_playbook_target_zero = _playbook_should_target_zero(strategy_playbook_decision)
            rebalance_gate_decision = _gate_decision(
                rebalance_policy.regimeGate if rebalance_policy is not None else None,
                regime_row,
                model_name=definition.regime_model_name,
                model_version=definition.regime_model_version,
            )
            risk_gate_decision = _gate_decision(
                definition.strategy_config.riskRegimeGate,
                regime_row,
                model_name=definition.regime_model_name,
                model_version=definition.regime_model_version,
            )
            exit_gate_decision = _gate_decision(
                definition.strategy_config.exitRegimeGate,
                regime_row,
                model_name=definition.regime_model_name,
                model_version=definition.regime_model_version,
            )
            position_policy = getattr(definition.strategy_config, "positionPolicy", None)
            position_gate_decision = _gate_decision(
                getattr(position_policy, "regimeGate", None),
                regime_row,
                model_name=definition.regime_model_name,
                model_version=definition.regime_model_version,
            )
            active_risk_policy = strategy_risk_policy if _gate_is_active(risk_gate_decision) else None
            regime_trace_rows.append(
                {
                    "date": current_ts.isoformat(),
                    "session_date": session_date.isoformat(),
                    "model_name": definition.regime_model_name,
                    "model_version": definition.regime_model_version,
                    "as_of_date": (
                        regime_context["as_of_date"].isoformat()
                        if isinstance(regime_context["as_of_date"], date)
                        else regime_context["as_of_date"]
                    ),
                    "effective_from_date": (
                        regime_context["effective_from_date"].isoformat()
                        if isinstance(regime_context["effective_from_date"], date)
                        else regime_context["effective_from_date"]
                    ),
                    "primary_regime_code": regime_context["primary_regime_code"],
                    "halt_flag": bool(regime_context["halt_flag"]),
                    "halt_reason": regime_context["halt_reason"],
                    "active_regimes": list(regime_context["active_regimes"]),
                    "signals": list(regime_context["signals"]),
                    "component_gates": {
                        "ranking": ranking_gate_decision,
                        "strategyRegimePlaybook": strategy_playbook_decision,
                        "rebalance": rebalance_gate_decision,
                        "risk": risk_gate_decision,
                        "exit": exit_gate_decision,
                        "position": position_gate_decision,
                    },
                }
            )
            if not first_signal_computed:
                if strategy_playbook_active:
                    target_multiplier = _active_strategy_exposure_multiplier(
                        policy_state,
                        policy=active_risk_policy,
                        bar_index=bar_index,
                        current_ts=current_ts,
                        policy_event_rows=policy_event_rows,
                    )
                    initial_ranking = _score_snapshot(
                        snapshot,
                        definition=definition,
                        rebalance_ts=current_ts,
                        target_weight_multiplier=target_multiplier,
                    )
                    initial_ranking_records = initial_ranking.to_dict("records")
                    selection_trace_rows.extend(initial_ranking_records)
                    if structured_policy_enabled:
                        pending_target_weights = _schedule_rebalance_targets(
                            initial_ranking_records,
                            policy=rebalance_policy,
                            risk_policy=active_risk_policy,
                            position_policy=position_policy,
                            position_policy_active=_gate_is_active(position_gate_decision),
                            state=policy_state,
                            positions=positions,
                            snapshot=snapshot,
                            previous_close_by_symbol=previous_close_by_symbol,
                            close_equity=cash,
                            current_ts=current_ts,
                            bar_index=bar_index,
                            policy_event_rows=policy_event_rows,
                        )
                    else:
                        pending_target_weights = {
                            str(row["symbol"]): float(row["target_weight"])
                            for row in initial_ranking_records
                            if bool(row["selected"])
                        }
                else:
                    pending_target_weights = {}
                first_signal_computed = True
                continue

            total_commission = 0.0
            total_slippage = 0.0
            trade_count = 0
            market_equity_open = cash

            for symbol, position in list(positions.items()):
                row = _market_row(snapshot, symbol)
                if row is None:
                    market_equity_open += position.quantity * previous_close_by_symbol.get(symbol, position.entry_price)
                    continue
                open_price = _maybe_float(row.get(f"{_PRICE_TABLE}__open")) or _maybe_float(row.get(f"{_PRICE_TABLE}__close")) or position.entry_price
                market_equity_open += position.quantity * open_price

            should_apply_pending_rebalance = (
                pending_target_weights is not None
                and (strategy_playbook_active or strategy_playbook_target_zero)
                and _gate_is_active(rebalance_gate_decision)
                if structured_policy_enabled
                else (strategy_playbook_active or strategy_playbook_target_zero) and _gate_is_active(rebalance_gate_decision)
            )
            target_qty_by_symbol: dict[str, float] = {}
            if should_apply_pending_rebalance and pending_target_weights:
                for symbol, target_weight in pending_target_weights.items():
                    row = _market_row(snapshot, symbol)
                    if row is None:
                        continue
                    open_price = _maybe_float(row.get(f"{_PRICE_TABLE}__open")) or _maybe_float(
                        row.get(f"{_PRICE_TABLE}__close")
                    )
                    if open_price is None or open_price <= 0:
                        continue
                    target_qty_by_symbol[symbol] = (market_equity_open * target_weight) / open_price

            all_symbols = sorted((set(positions.keys()) | set(target_qty_by_symbol.keys())) if should_apply_pending_rebalance else set())
            for symbol in all_symbols:
                row = _market_row(snapshot, symbol)
                if row is None:
                    continue
                open_price = _maybe_float(row.get(f"{_PRICE_TABLE}__open")) or _maybe_float(
                    row.get(f"{_PRICE_TABLE}__close")
                )
                if open_price is None or open_price <= 0:
                    continue
                current_qty = positions[symbol].quantity if symbol in positions else 0.0
                if (
                    structured_policy_enabled
                    and rebalance_policy is not None
                    and not bool(rebalance_policy.closeRemovedPositions)
                    and symbol not in target_qty_by_symbol
                ):
                    target_qty = current_qty
                else:
                    target_qty = target_qty_by_symbol.get(symbol, 0.0)
                delta_qty = target_qty - current_qty
                if math.isclose(delta_qty, 0.0, abs_tol=1e-9):
                    continue
                trade_notional = abs(delta_qty * open_price)
                if (
                    structured_policy_enabled
                    and rebalance_policy is not None
                    and trade_notional < float(rebalance_policy.minTradeNotional or 0.0)
                ):
                    _record_policy_event(
                        policy_event_rows,
                        ts=current_ts,
                        scope="symbol",
                        policy_type="rebalance",
                        decision="skipped",
                        reason_code="min_notional",
                        symbol=symbol,
                        observed_value=float(trade_notional),
                        threshold_value=float(rebalance_policy.minTradeNotional or 0.0),
                        action="skip_trade",
                    )
                    continue
                cash, commission, slippage = _execute_trade(
                    trades=trade_rows,
                    ts=current_ts,
                    symbol=symbol,
                    quantity_delta=delta_qty,
                    price=open_price,
                    cash=cash,
                    commission_bps=commission_bps,
                    slippage_bps=slippage_bps,
                )
                total_commission += commission
                total_slippage += slippage
                trade_count += 1
                if target_qty <= 1e-9:
                    positions.pop(symbol, None)
                    previous_close_by_symbol.pop(symbol, None)
                else:
                    positions[symbol] = PositionState(
                        symbol=symbol,
                        entry_date=current_ts,
                        entry_price=open_price,
                        quantity=float(target_qty),
                    )

            pending_target_weights = None if structured_policy_enabled else {}

            for symbol, position in list(positions.items()):
                row = _market_row(snapshot, symbol)
                if row is None:
                    continue
                bar = _price_bar(current_ts, row)
                if not _gate_is_active(exit_gate_decision):
                    previous_close_by_symbol[symbol] = bar.close or previous_close_by_symbol.get(symbol, position.entry_price)
                    continue
                evaluation = evaluator.evaluate_bar(definition.strategy_config, position, bar)
                positions[symbol] = evaluation.position_state
                if evaluation.decision is None:
                    previous_close_by_symbol[symbol] = bar.close or previous_close_by_symbol.get(symbol, position.entry_price)
                    continue
                cash, commission, slippage = _execute_trade(
                    trades=trade_rows,
                    ts=current_ts,
                    symbol=symbol,
                    quantity_delta=-position.quantity,
                    price=float(evaluation.decision.exit_price),
                    cash=cash,
                    commission_bps=commission_bps,
                    slippage_bps=slippage_bps,
                )
                total_commission += commission
                total_slippage += slippage
                trade_count += 1
                positions.pop(symbol, None)
                previous_close_by_symbol.pop(symbol, None)
                if active_risk_policy is not None and bool(active_risk_policy.enabled):
                    cooldown_bars = int(active_risk_policy.reentry.cooldownBars or 0)
                    if cooldown_bars > 0:
                        policy_state.position_cooldown_until[symbol] = bar_index + cooldown_bars
                    if bool(active_risk_policy.reentry.requireApproval):
                        policy_state.position_approval_required.add(symbol)
                    _record_policy_event(
                        policy_event_rows,
                        ts=current_ts,
                        scope="position",
                        policy_type="position_exit",
                        decision="applied",
                        reason_code=str(evaluation.decision.exit_reason),
                        symbol=symbol,
                        policy_id=str(evaluation.decision.rule_id),
                        action="exit_position",
                    )

            close_equity = cash
            gross_exposure = 0.0
            for symbol, position in positions.items():
                row = _market_row(snapshot, symbol)
                close_price = None
                if row is not None:
                    close_price = _maybe_float(row.get(f"{_PRICE_TABLE}__close")) or _maybe_float(row.get(f"{_PRICE_TABLE}__open"))
                if close_price is None:
                    close_price = previous_close_by_symbol.get(symbol, position.entry_price)
                previous_close_by_symbol[symbol] = float(close_price)
                position_value = float(position.quantity * close_price)
                close_equity += position_value
                gross_exposure += abs(position_value)

            period_return = (close_equity / previous_equity - 1.0) if previous_equity else 0.0
            running_peak = max([close_equity, *(row["portfolio_value"] for row in timeseries_rows)] if timeseries_rows else [close_equity])
            drawdown = (close_equity / running_peak - 1.0) if running_peak else 0.0
            timeseries_rows.append(
                {
                    "date": current_ts.isoformat(),
                    "portfolio_value": float(close_equity),
                    "drawdown": float(drawdown),
                    "daily_return": float(period_return),
                    "cumulative_return": float(close_equity / timeseries_rows[0]["portfolio_value"] - 1.0) if timeseries_rows else 0.0,
                    "cash": float(cash),
                    "gross_exposure": float(gross_exposure / close_equity) if close_equity else 0.0,
                    "net_exposure": float(gross_exposure / close_equity) if close_equity else 0.0,
                    "turnover": float(
                        sum(abs(trade["notional"]) for trade in trade_rows[-trade_count:]) / previous_equity
                    ) if previous_equity and trade_count else 0.0,
                    "commission": float(total_commission),
                    "slippage_cost": float(total_slippage),
                    "trade_count": int(trade_count),
                }
            )
            previous_equity = close_equity

            if active_risk_policy is not None:
                _apply_strategy_risk_policy(
                    active_risk_policy,
                    state=policy_state,
                    close_equity=close_equity,
                    current_ts=current_ts,
                    bar_index=bar_index,
                    policy_event_rows=policy_event_rows,
                    timeseries_rows=timeseries_rows,
                    snapshot=snapshot,
                    regime_row=regime_row,
                )

            if index < len(session_schedule) - 1:
                if strategy_playbook_active:
                    target_multiplier = _active_strategy_exposure_multiplier(
                        policy_state,
                        policy=active_risk_policy,
                        bar_index=bar_index,
                        current_ts=current_ts,
                        policy_event_rows=policy_event_rows,
                    )
                    ranking = _score_snapshot(
                        snapshot,
                        definition=definition,
                        rebalance_ts=current_ts,
                        target_weight_multiplier=target_multiplier,
                    )
                    ranking_records = ranking.to_dict("records")
                    selection_trace_rows.extend(ranking_records)
                    if structured_policy_enabled:
                        pending_target_weights = _schedule_rebalance_targets(
                            ranking_records,
                            policy=rebalance_policy,
                            risk_policy=active_risk_policy,
                            position_policy=position_policy,
                            position_policy_active=_gate_is_active(position_gate_decision),
                            state=policy_state,
                            positions=positions,
                            snapshot=snapshot,
                            previous_close_by_symbol=previous_close_by_symbol,
                            close_equity=close_equity,
                            current_ts=current_ts,
                            bar_index=bar_index,
                            policy_event_rows=policy_event_rows,
                        )
                    else:
                        pending_target_weights = {
                            str(row["symbol"]): float(row["target_weight"])
                            for row in ranking_records
                            if bool(row["selected"])
                        }
                else:
                    pending_target_weights = {}

    timeseries = pd.DataFrame(timeseries_rows)
    trades = pd.DataFrame(trade_rows)
    selection_trace = pd.DataFrame(selection_trace_rows)
    regime_trace = pd.DataFrame(regime_trace_rows)
    rolling_metrics = _compute_rolling_metrics(timeseries)
    summary = _compute_summary(
        timeseries,
        trades,
        run_id=run_id,
        run_name=run.get("run_name"),
    )

    persist_backtest_results(
        dsn,
        run_id=run_id,
        summary=summary,
        timeseries_rows=timeseries.to_dict("records"),
        rolling_metric_rows=rolling_metrics.to_dict("records"),
        trade_rows=trades.to_dict("records"),
        selection_trace_rows=selection_trace.to_dict("records"),
        regime_trace_rows=regime_trace.to_dict("records"),
        policy_event_rows=policy_event_rows,
        results_schema_version=BACKTEST_RESULTS_SCHEMA_VERSION,
    )
    repo.complete_run(run_id, summary=summary)
    return {"summary": summary}
