from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class PresetConfiguration:
    family: str
    name: str
    description: str
    config: dict[str, Any]
    status: str = "active"
    intended_use: str = "research"
    thesis: str = ""
    what_to_monitor: tuple[str, ...] = ()


def _condition(field: str, operator: str, *, value: Any = None, values: list[Any] | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {
        "kind": "condition",
        "field": field,
        "operator": operator,
    }
    if operator in {"is_null", "is_not_null"}:
        return node
    if values is not None:
        node["values"] = values
    else:
        node["value"] = value
    return node


def _group(operator: str, clauses: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "kind": "group",
        "operator": operator,
        "clauses": clauses,
    }


def _universe(clauses: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "source": "postgres_gold",
        "root": _group("and", clauses),
    }


def _rebalance_policy(
    *,
    cadence: str,
    day_rule: str,
    anchor: str,
    trade_delay_bars: int,
    drift_threshold_bps: int,
    max_turnover_per_rebalance: float,
    frequency: str | None = None,
) -> dict[str, Any]:
    policy = {
        "cadence": cadence,
        "dayRule": day_rule,
        "anchor": anchor,
        "tradeDelayBars": trade_delay_bars,
        "driftThresholdBps": drift_threshold_bps,
        "maxTurnoverPerRebalance": max_turnover_per_rebalance,
    }
    if frequency is not None:
        policy["frequency"] = frequency
    return policy


def _nav_circuit_breaker_policy(
    *,
    scope: str = "strategy",
    stop_loss_threshold_pct: float | None = None,
    stop_loss_action: str | None = None,
    stop_loss_reduction_pct: float | None = None,
    take_profit_threshold_pct: float | None = None,
    take_profit_action: str | None = None,
    take_profit_reduction_pct: float | None = None,
    cooldown_bars: int = 0,
    require_approval: bool = False,
) -> dict[str, Any]:
    if scope not in {"strategy", "sleeve"}:
        raise ValueError(f"Unsupported NAV circuit breaker scope: {scope}")
    if stop_loss_threshold_pct is None and take_profit_threshold_pct is None:
        raise ValueError("NAV circuit breaker policies require stop-loss or take-profit rules.")

    policy: dict[str, Any] = {
        "enabled": True,
        "scope": scope,
        "reentry": {
            "cooldownBars": cooldown_bars,
            "requireApproval": require_approval,
        },
        "vixSpikeHalt": {
            "threshold": 32,
            "streakBars": 2,
            "cooldownBars": 2,
        },
    }
    if stop_loss_threshold_pct is not None:
        stop_loss: dict[str, Any] = {
            "id": f"{scope}-nav-drawdown",
            "enabled": True,
            "basis": f"{scope}_nav_drawdown",
            "thresholdPct": stop_loss_threshold_pct,
            "action": stop_loss_action or "reduce_exposure",
        }
        if stop_loss_reduction_pct is not None:
            stop_loss["reductionPct"] = stop_loss_reduction_pct
        policy["stopLoss"] = stop_loss
    if take_profit_threshold_pct is not None:
        take_profit: dict[str, Any] = {
            "id": f"{scope}-nav-gain",
            "enabled": True,
            "basis": f"{scope}_nav_gain",
            "thresholdPct": take_profit_threshold_pct,
            "action": take_profit_action or "rebalance_to_target",
        }
        if take_profit_reduction_pct is not None:
            take_profit["reductionPct"] = take_profit_reduction_pct
        policy["takeProfit"] = take_profit
    return {"policy": policy}


def _complete_risk_policy(
    *,
    operating_mode: str,
    allowed_sides: list[str],
    max_gross: float,
    max_net: float,
    max_single_name: float,
    max_sector: float,
    stop_loss: float,
    reduction: float,
    max_drawdown_block: float,
    scope: str = "strategy",
    max_long: float | None = None,
    max_short: float | None = None,
    max_theme: float | None = None,
    max_correlated_cluster: float | None = None,
    max_factor_beta_abs: float | None = None,
    max_leverage: float | None = None,
    daily_loss_limit: float | None = None,
    weekly_loss_limit: float | None = None,
    allow_live_orders: bool = False,
    reduce_only: bool = False,
    allowed_asset_classes: list[str] | None = None,
    options_mode: str = "blocked",
    max_adv_participation: float = 10,
    min_liquidity_score: float = 50,
    max_exit_horizon_days: int = 5,
    max_bid_ask_spread_bps: float = 75,
    max_slippage_bps: float = 50,
    take_profit: float | None = None,
    take_profit_reduction: float | None = None,
    cooldown_bars: int = 5,
    require_approval: bool | None = None,
    event_gate: bool = False,
    stress_gate: bool = False,
    data_quality_quarantine: bool = False,
    regime_gate_blocked: list[str] | None = None,
    volatility_metric: str | None = None,
    volatility_max_pct: float | None = None,
    min_vendor_quorum: int = 1,
    min_coverage_pct: float = 95,
    required_adjustment_statuses: list[str] | None = None,
    quote_age_seconds: int = 900,
) -> dict[str, Any]:
    if scope not in {"strategy", "sleeve"}:
        raise ValueError(f"Unsupported risk policy scope: {scope}")
    if require_approval is None:
        require_approval = stop_loss <= 5

    overlays: dict[str, list[dict[str, Any]]] = {
        "regime": [
            {
                "id": f"{operating_mode}-high-vol-de-risk",
                "trigger": "regime=high_volatility",
                "action": "reduce_exposure",
                "exposureReductionPct": reduction,
                "cooldownBars": cooldown_bars,
                "requireApproval": True,
            }
        ],
        "event": [],
        "liquidityStress": [],
        "correlationShock": [
            {
                "id": f"{operating_mode}-correlation-shock",
                "trigger": "correlation_shock=true",
                "action": "reduce_exposure",
                "exposureReductionPct": min(75, reduction + 15),
                "cooldownBars": cooldown_bars,
                "requireApproval": True,
            }
        ],
        "dataQuality": [
            {
                "id": f"{operating_mode}-data-quality-freeze",
                "trigger": "data_quality=degraded",
                "action": "block_new_orders",
                "cooldownBars": cooldown_bars,
                "requireApproval": False,
            }
        ],
    }
    if event_gate:
        overlays["event"].append(
            {
                "id": f"{operating_mode}-event-blackout",
                "trigger": "earnings_or_macro_within_window=true",
                "action": "block_new_orders",
                "cooldownBars": cooldown_bars,
                "requireApproval": True,
            }
        )
    if stress_gate:
        overlays["liquidityStress"].append(
            {
                "id": f"{operating_mode}-liquidity-stress-reduce-only",
                "trigger": "liquidity_stress=true",
                "action": "reduce_only",
                "cooldownBars": cooldown_bars,
                "requireApproval": True,
            }
        )
    if data_quality_quarantine:
        overlays["dataQuality"].append(
            {
                "id": f"{operating_mode}-identity-or-corporate-action-quarantine",
                "trigger": "symbol_identity_or_corporate_action_unresolved=true",
                "action": "block_new_orders",
                "cooldownBars": cooldown_bars,
                "requireApproval": True,
            }
        )

    exposure_limits: dict[str, Any] = {
        "maxGrossExposurePct": max_gross,
        "maxNetExposurePct": max_net,
        "maxSingleNamePct": max_single_name,
        "maxSectorPct": max_sector,
        "maxCorrelatedClusterPct": max_correlated_cluster
        if max_correlated_cluster is not None
        else min(60, max_sector + 15),
        "maxLeverageMultiple": max_leverage if max_leverage is not None else round(max_gross / 100, 2),
        "dailyLossLimitPct": daily_loss_limit if daily_loss_limit is not None else max(1.0, round(stop_loss / 3, 2)),
        "weeklyLossLimitPct": weekly_loss_limit
        if weekly_loss_limit is not None
        else max(2.0, round(stop_loss / 1.5, 2)),
        "drawdownReducePct": stop_loss,
        "drawdownBlockPct": max_drawdown_block,
    }
    if max_long is not None:
        exposure_limits["maxLongExposurePct"] = max_long
    if max_short is not None:
        exposure_limits["maxShortExposurePct"] = max_short
    if max_theme is not None:
        exposure_limits["maxThemePct"] = max_theme
    if max_factor_beta_abs is not None:
        exposure_limits["maxFactorBetaAbs"] = max_factor_beta_abs

    policy: dict[str, Any] = {
        "enabled": True,
        "operatingMode": operating_mode,
        "scope": scope,
        "stopLoss": {
            "id": f"{scope}-nav-drawdown",
            "enabled": True,
            "basis": f"{scope}_nav_drawdown",
            "thresholdPct": stop_loss,
            "action": "reduce_exposure",
            "reductionPct": reduction,
        },
        "reentry": {"cooldownBars": cooldown_bars, "requireApproval": require_approval},
        "exposureLimits": exposure_limits,
        "tradingPermissions": {
            "allowedSides": allowed_sides,
            "allowedAssetClasses": allowed_asset_classes or ["equity"],
            "optionsMode": options_mode,
            "allowLiveOrders": allow_live_orders,
            "requireOrderConfirmation": True,
            "requireDifferentApprover": True,
            "requireBorrowLocate": "short" in allowed_sides,
            "reduceOnly": reduce_only,
        },
        "liquidityLimits": {
            "maxAdvParticipationPct": max_adv_participation,
            "minLiquidityScore": min_liquidity_score,
            "maxExitHorizonDays": max_exit_horizon_days,
            "maxBidAskSpreadBps": max_bid_ask_spread_bps,
            "maxSlippageBps": max_slippage_bps,
        },
        "overlays": overlays,
        "vixSpikeHalt": {
            "threshold": 32,
            "streakBars": 2,
            "cooldownBars": 2,
        },
        "dataQualityGates": {
            "maxQuoteAgeSeconds": quote_age_seconds,
            "maxSecurityMasterAgeSeconds": 86400,
            "minVendorQuorum": min_vendor_quorum,
            "requireSymbolIdentityLock": True,
            "corporateActionPolicy": "freeze",
            "requiredAdjustmentStatuses": required_adjustment_statuses or ["split_adjusted"],
            "minCoveragePct": min_coverage_pct,
        },
        "audit": {
            "auditRetentionDays": 2555,
            "requirePolicySnapshotHash": True,
            "recordTriggeredOverlays": True,
        },
    }
    if take_profit is not None:
        take_profit_policy: dict[str, Any] = {
            "id": f"{scope}-nav-gain",
            "enabled": True,
            "basis": f"{scope}_nav_gain",
            "thresholdPct": take_profit,
            "action": "rebalance_to_target",
        }
        if take_profit_reduction is not None:
            take_profit_policy["action"] = "reduce_exposure"
            take_profit_policy["reductionPct"] = take_profit_reduction
        policy["takeProfit"] = take_profit_policy
    if volatility_metric is not None and volatility_max_pct is not None:
        policy["strategyVolatilityTolerance"] = {
            "metric": volatility_metric,
            "maxPct": volatility_max_pct,
        }

    config = {"policy": policy}
    if regime_gate_blocked:
        config["regimeGate"] = {"blockedRegimes": regime_gate_blocked}
    return config


def _ranking_transform(transform_type: str, **params: Any) -> dict[str, Any]:
    return {"type": transform_type, "params": params}


def _winsorized_zscore() -> list[dict[str, Any]]:
    return [
        _ranking_transform("winsorize", lowerQuantile=0.01, upperQuantile=0.99),
        _ranking_transform("zscore"),
    ]


def _percentile_rank() -> list[dict[str, Any]]:
    return [_ranking_transform("percentile_rank")]


def _log_percentile_rank() -> list[dict[str, Any]]:
    return [_ranking_transform("log1p"), _ranking_transform("percentile_rank")]


def _log_inverse_percentile_rank() -> list[dict[str, Any]]:
    return [_ranking_transform("log1p"), _ranking_transform("percentile_rank"), _ranking_transform("negate")]


def _abs_minmax() -> list[dict[str, Any]]:
    return [_ranking_transform("abs"), _ranking_transform("minmax")]


def _abs_inverse_minmax() -> list[dict[str, Any]]:
    return [_ranking_transform("abs"), _ranking_transform("minmax"), _ranking_transform("negate")]


def _coalesce_zero_percentile() -> list[dict[str, Any]]:
    return [_ranking_transform("coalesce", value=0), _ranking_transform("percentile_rank")]


def _ranking_factor(
    name: str,
    table: str,
    column: str,
    *,
    weight: float = 1.0,
    direction: str = "desc",
    missing_policy: str = "exclude",
    transforms: list[dict[str, Any]] | None = None,
    missing_value_policy: str | None = None,
) -> dict[str, Any]:
    resolved_missing_policy = missing_value_policy or missing_policy
    return {
        "name": name,
        "table": table,
        "column": column,
        "weight": weight,
        "direction": direction,
        "missingValuePolicy": resolved_missing_policy,
        "transforms": list(transforms or []),
    }


def _ranking_group(
    name: str,
    weight: float,
    factors: list[dict[str, Any]],
    *,
    transforms: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "weight": weight,
        "factors": factors,
        "transforms": list(transforms or _percentile_rank()),
    }


def _ranking_schema(
    groups: list[dict[str, Any]],
    *,
    overall_transforms: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "groups": groups,
        "overallTransforms": list(overall_transforms or _percentile_rank()),
    }


def _qmom_breakout_ranking_groups() -> list[dict[str, Any]]:
    return [
        _ranking_group(
            "breakout_confirmation",
            0.3,
            [
                _ranking_factor(
                    "qmom_breakout_close_above_20d_high",
                    "market_data",
                    "qmom_breakout_close_above_20d_high",
                    weight=0.55,
                    transforms=_coalesce_zero_percentile(),
                    missing_policy="zero",
                ),
                _ranking_factor(
                    "qmom_breakout_distance_20d_pct",
                    "market_data",
                    "qmom_breakout_distance_20d_pct",
                    weight=0.45,
                    transforms=_winsorized_zscore(),
                ),
            ],
        ),
        _ranking_group(
            "tightness",
            0.25,
            [
                _ranking_factor(
                    "qmom_range_contraction_5d_20d",
                    "market_data",
                    "qmom_range_contraction_5d_20d",
                    weight=0.55,
                    direction="asc",
                    transforms=_winsorized_zscore(),
                ),
                _ranking_factor(
                    "compression_score",
                    "market_data",
                    "compression_score",
                    weight=0.45,
                    direction="asc",
                    transforms=_winsorized_zscore(),
                ),
            ],
        ),
        _ranking_group(
            "trend_leadership",
            0.25,
            [
                _ranking_factor(
                    "qmom_trend_filter",
                    "market_data",
                    "qmom_trend_filter",
                    weight=0.35,
                    transforms=_coalesce_zero_percentile(),
                    missing_policy="zero",
                ),
                _ranking_factor("return_20d", "market_data", "return_20d", weight=0.3, transforms=_winsorized_zscore()),
                _ranking_factor("return_60d", "market_data", "return_60d", weight=0.25, transforms=_winsorized_zscore()),
                _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.1, transforms=_winsorized_zscore()),
            ],
        ),
        _ranking_group(
            "volume_liquidity",
            0.2,
            [
                _ranking_factor(
                    "qmom_volume_ratio_1d_50d",
                    "market_data",
                    "qmom_volume_ratio_1d_50d",
                    weight=0.35,
                    transforms=_winsorized_zscore(),
                ),
                _ranking_factor(
                    "qmom_adr_pct_20d",
                    "market_data",
                    "qmom_adr_pct_20d",
                    weight=0.2,
                    transforms=_winsorized_zscore(),
                ),
                _ranking_factor(
                    "dollar_volume_20d",
                    "market_data",
                    "dollar_volume_20d",
                    weight=0.3,
                    transforms=_log_percentile_rank(),
                ),
                _ranking_factor(
                    "liquidity_stress_score",
                    "market_data",
                    "liquidity_stress_score",
                    weight=0.15,
                    direction="asc",
                    transforms=_winsorized_zscore(),
                ),
            ],
        ),
    ]


def _ranking_description(*, intent: str, thesis: str, use_only_for: str, monitor: str, caveat: str) -> str:
    return (
        "System preset for research/evaluation, not an approved alpha or trading recommendation. "
        f"Intent: {intent} Thesis: {thesis} Use only for: {use_only_for} "
        f"Monitor: {monitor} Caveat: {caveat}"
    )


def _live_current_clauses() -> list[dict[str, Any]]:
    return [
        _condition("security.is_active", "eq", value=True),
        _condition("security.delisted_at", "is_null"),
    ]


def _market_hygiene_clauses() -> list[dict[str, Any]]:
    return [
        _condition("market.trade_date", "is_not_null"),
        _condition("market.timestamp", "is_not_null"),
        _condition("security.sector", "is_not_null"),
    ]


def _basic_tradable_clauses(*, min_close: float = 5, min_dollar_volume: int = 10_000_000) -> list[dict[str, Any]]:
    return [
        _condition("market.close", "gte", value=min_close),
        _condition("market.dollar_volume_20d", "gte", value=min_dollar_volume),
    ]


QUIVER_ALT_DATA_OBSERVED_FIELDS = [
    "alternative.wall_street_bets_observed_date",
    "alternative.insider_trading_observed_date",
    "alternative.congressional_trading_observed_date",
    "alternative.government_contract_observed_date",
    "alternative.institutional_holding_observed_date",
    "alternative.patent_observed_date",
    "alternative.congress_holding_observed_date",
]
QUIVER_EVENT_OBSERVED_FIELDS = [
    "alternative.wall_street_bets_observed_date",
    "alternative.insider_trading_observed_date",
    "alternative.congressional_trading_observed_date",
    "alternative.government_contract_observed_date",
    "alternative.patent_observed_date",
]


def _any_observed_date_clause(fields: list[str]) -> dict[str, Any]:
    return _group("or", [_condition(field, "is_not_null") for field in fields])


def _exit_rule_set(*, intrabar_conflict_policy: str, exits: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "intrabarConflictPolicy": intrabar_conflict_policy,
        "exits": exits,
    }


def _rank_decay_exit_rule(rule_id: str, *, rank_threshold: int, priority: int = 1) -> dict[str, Any]:
    return {
        "id": rule_id,
        "type": "rank_decay",
        "description": f"Exit when the symbol falls below rank {rank_threshold} on the configured rebalance rank.",
        "visualKey": "rank_decay",
        "scope": "position",
        "priority": priority,
        "action": "exit_full",
        "minHoldBars": 0,
        "rankThreshold": rank_threshold,
    }


def _configured_strategy(
    *,
    universe: str,
    ranking: str,
    rebalance_policy: str,
    risk_policy: str,
    exit_policy: str,
    rebalance: str,
    intrabar_conflict_policy: str = "priority_order",
    top_n: int = 25,
    lookback_window: int = 63,
    holding_period: int = 21,
) -> dict[str, Any]:
    return {
        "componentRefs": {
            "universe": {"name": universe, "version": 1},
            "ranking": {"name": ranking, "version": 1},
            "rebalance": {"name": rebalance_policy, "version": 1},
            "riskPolicy": {"name": risk_policy, "version": 1},
            "exitPolicy": {"name": exit_policy, "version": 1},
        },
        "universeConfigName": universe,
        "universeConfigVersion": 1,
        "rankingSchemaName": ranking,
        "rankingSchemaVersion": 1,
        "riskPolicyName": risk_policy,
        "riskPolicyVersion": 1,
        "exitRuleSetName": exit_policy,
        "exitRuleSetVersion": 1,
        "rebalance": rebalance,
        "longOnly": True,
        "topN": top_n,
        "lookbackWindow": lookback_window,
        "holdingPeriod": holding_period,
        "costModel": "default",
        "intrabarConflictPolicy": intrabar_conflict_policy,
        "exits": [],
    }


DEVELOPED_MARKET_COUNTRIES = ["US", "CA", "GB", "JP", "DE", "FR", "CH", "NL", "SE", "AU"]
DEVELOPED_EX_US_COUNTRIES = ["CA", "GB", "DE", "FR", "NL", "CH", "SE", "JP", "AU", "SG", "HK"]
DECONCENTRATION_COUNTRIES = ["US", "CA", "GB", "DE", "FR", "NL", "CH", "JP", "AU"]
DEFENSIVE_SECTORS = ["Consumer Staples", "Health Care", "Utilities", "Industrials", "Financials"]
CYCLICAL_SECTORS = ["Industrials", "Financials", "Energy", "Materials", "Consumer Discretionary"]


UNIVERSE_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="universe",
        name="u00_spy_benchmark",
        description="Single-symbol SPY universe for buy-and-hold benchmark strategy evaluation.",
        config=_universe(
            [
                _condition("security.symbol", "eq", value="SPY"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u01_us_liquid_core",
        description="Default US research and trading universe with active, liquid, sector-classified names.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=20_000_000),
                _condition("security.country", "eq", value="US"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u02_us_high_capacity",
        description="Very liquid US universe for high-turnover or execution-sensitive strategy research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=10),
                _condition("market.dollar_volume_20d", "gte", value=100_000_000),
                _condition("returns.return_20d", "is_not_null"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u03_developed_market_core",
        description="Broad developed-market liquid universe for cross-country factor and allocation research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=25_000_000),
                _condition("security.country", "in", values=DEVELOPED_MARKET_COUNTRIES),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u04_developed_ex_us",
        description="Non-US developed-market sleeve for reducing single-country dependence.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=15_000_000),
                _condition("security.country", "in", values=DEVELOPED_EX_US_COUNTRIES),
                _condition("security.country", "ne", value="US"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u05_broad_live_research",
        description="Wider active research coverage requiring market data plus at least one auxiliary data join.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "in", values=DEVELOPED_MARKET_COUNTRIES),
                _condition("market.close", "gt", value=0),
                _condition("market.dollar_volume_20d", "gte", value=1_000_000),
                _condition("returns.return_20d", "is_not_null"),
                _group(
                    "or",
                    [
                        _condition("quality.piotroski_f_score", "is_not_null"),
                        _condition("earnings.surprise_pct", "is_not_null"),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u06_survivorship_safe_history",
        description="Historical research universe that does not drop names only because they are now inactive.",
        config=_universe(
            [
                *_market_hygiene_clauses(),
                _condition("security.country", "in", values=DEVELOPED_MARKET_COUNTRIES),
                _condition("market.close", "gt", value=0),
                _condition("market.dollar_volume_20d", "gte", value=500_000),
                _condition("returns.return_20d", "is_not_null"),
                _group(
                    "or",
                    [
                        _condition("security.delisted_at", "is_null"),
                        _condition("security.delisted_at", "is_not_null"),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u07_delisted_audit",
        description="Dead-security control universe for validating delisting coverage and exclusion behavior.",
        config=_universe(
            [
                _condition("security.is_active", "eq", value=False),
                _condition("security.delisted_at", "is_not_null"),
                *_market_hygiene_clauses(),
                _condition("security.country", "in", values=DEVELOPED_MARKET_COUNTRIES),
                _condition("market.close", "is_not_null"),
                _condition("market.dollar_volume_20d", "is_not_null"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u08_quality_eligible_liquid",
        description="Liquid universe with minimum Piotroski health used as an eligibility screen.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(),
                _condition("security.country", "in", values=DEVELOPED_MARKET_COUNTRIES),
                _condition("quality.piotroski_f_score", "gte", value=6),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u09_defensive_quality",
        description="Higher-quality defensive sector sleeve for fragile or defensive market work.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(),
                _condition("quality.piotroski_f_score", "gte", value=7),
                _condition("security.sector", "in", values=DEFENSIVE_SECTORS),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u10_quality_drawdown_pool",
        description="Quality names currently under recent pressure for repair or rebound research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(),
                _condition("quality.piotroski_f_score", "gte", value=7),
                _condition("returns.return_20d", "lte", value=-0.10),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u11_liquid_recent_winners",
        description="Liquid US names with positive 20-day participation for trend participation research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=10),
                _condition("market.dollar_volume_20d", "gte", value=50_000_000),
                _condition("returns.return_20d", "gt", value=0),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u12_liquid_recent_losers",
        description="Very liquid US names with negative 20-day pressure for stress or reversal studies.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=10),
                _condition("market.dollar_volume_20d", "gte", value=75_000_000),
                _condition("returns.return_20d", "lt", value=0),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u13_two_sided_movers",
        description="Large recent movers in either direction for event, volatility, or follow-through research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=5),
                _condition("market.dollar_volume_20d", "gte", value=50_000_000),
                _condition("returns.return_20d", "is_not_null"),
                _group(
                    "or",
                    [
                        _condition("returns.return_20d", "gte", value=0.15),
                        _condition("returns.return_20d", "lte", value=-0.15),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u14_low_shock_stable",
        description="Liquid names without large recent moves for lower-event or lower-shock workflows.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=25_000_000),
                _condition("returns.return_20d", "gte", value=-0.05),
                _condition("returns.return_20d", "lte", value=0.05),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u15_earnings_covered",
        description="Liquid North American names with earnings surprise data present for event research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "in", values=["US", "CA"]),
                _condition("market.close", "gte", value=5),
                _condition("market.dollar_volume_20d", "gte", value=30_000_000),
                _condition("earnings.surprise_pct", "is_not_null"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u16_positive_surprise",
        description="Liquid active names with a positive earnings-surprise event pool.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=25_000_000),
                _condition("earnings.surprise_pct", "gte", value=0.05),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u17_negative_surprise",
        description="Liquid active names with a negative earnings-surprise event pool.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=25_000_000),
                _condition("earnings.surprise_pct", "lte", value=-0.05),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u18_event_shock_controlled",
        description="Liquid universe excluding extreme recent return moves and extreme earnings-surprise cases.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=25_000_000),
                _condition("returns.return_20d", "gte", value=-0.20),
                _condition("returns.return_20d", "lte", value=0.20),
                _group(
                    "or",
                    [
                        _condition("earnings.surprise_pct", "is_null"),
                        _group(
                            "and",
                            [
                                _condition("earnings.surprise_pct", "gte", value=-0.10),
                                _condition("earnings.surprise_pct", "lte", value=0.10),
                            ],
                        ),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u19_sector_deconcentration",
        description="Liquid developed-market pool excluding common mega-cap growth concentration sectors.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=15_000_000),
                _condition("quality.piotroski_f_score", "gte", value=4),
                _condition("security.country", "in", values=DECONCENTRATION_COUNTRIES),
                _condition("security.sector", "not_in", values=["Information Technology", "Communication Services"]),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u20_cyclical_participation",
        description="Liquid cyclical names with positive recent participation for risk-on regime research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_dollar_volume=25_000_000),
                _condition("returns.return_20d", "gt", value=0),
                _condition("security.sector", "in", values=CYCLICAL_SECTORS),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u21_runner_pre_breakout_candidates",
        description="Liquid US runner-watchlist candidates that are still below the prior 20-day high and forming a valid near-pivot base.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=2),
                _condition("market.dollar_volume_20d", "gte", value=5_000_000),
                _condition("qmom.breakout_close_above_20d_high", "eq", value=0),
                _condition("runner.distance_to_20d_high_pct", "gte", value=-0.12),
                _condition("runner.distance_to_20d_high_pct", "lte", value=0),
                _condition("runner.distance_to_55d_high_pct", "is_not_null"),
                _condition("runner.base_age_days", "is_not_null"),
                _condition("runner.volume_dryup_10d_50d", "is_not_null"),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u22_quiver_alt_data_research",
        description="Liquid US research pool with at least one Quiver alternative-data observation available.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                *_basic_tradable_clauses(min_close=5, min_dollar_volume=20_000_000),
                _condition("security.country", "eq", value="US"),
                _any_observed_date_clause(QUIVER_ALT_DATA_OBSERVED_FIELDS),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u23_quiver_high_liquidity_event_research",
        description="Higher-liquidity US pool for political, WSB, insider, contract, and patent event research.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=10),
                _condition("market.dollar_volume_20d", "gte", value=75_000_000),
                _any_observed_date_clause(QUIVER_EVENT_OBSERVED_FIELDS),
            ]
        ),
    ),
    PresetConfiguration(
        family="universe",
        name="u24_qmom_failed_breakout_short_candidates",
        description="Liquid US failed-breakout candidates for short-side research once strategy contracts support shorts.",
        config=_universe(
            [
                *_live_current_clauses(),
                *_market_hygiene_clauses(),
                _condition("security.country", "eq", value="US"),
                _condition("market.close", "gte", value=10),
                _condition("market.dollar_volume_20d", "gte", value=50_000_000),
                _condition("runner.failed_breakout_1d", "eq", value=1),
                _condition("runner.days_since_breakout", "lte", value=5),
                _condition("qmom.volume_ratio_1d_50d", "is_not_null"),
                _condition("qmom.adr_pct_20d", "is_not_null"),
            ]
        ),
    ),
)

REBALANCE_POLICY_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp01_monthly_core_close",
        description="Default monthly production rebalance with moderate drift tolerance and turnover control.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=100,
            max_turnover_per_rebalance=0.25,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp02_monthly_core_next_open",
        description="Monthly core rebalance anchored to next open for cleaner execution timing.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="last_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=100,
            max_turnover_per_rebalance=0.25,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp03_monthly_first_day_refresh",
        description="Month-start refresh after prior-month data, corporate actions, and holdings settle.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="first_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=75,
            max_turnover_per_rebalance=0.30,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp04_monthly_low_turnover_quality",
        description="Low-turnover monthly rebalance for quality or stable compounder portfolios.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=200,
            max_turnover_per_rebalance=0.15,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp05_monthly_tight_drift_control",
        description="Tight monthly drift control for model portfolios where tracking discipline matters.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="last_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=50,
            max_turnover_per_rebalance=0.20,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp06_monthly_momentum_rotation",
        description="Higher-turnover monthly rebalance for momentum or fast factor rotation research.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="first_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=50,
            max_turnover_per_rebalance=0.45,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp07_monthly_capacity_sensitive",
        description="Capacity-aware monthly rebalance that suppresses unnecessary churn.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=150,
            max_turnover_per_rebalance=0.20,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp08_monthly_event_risk_buffer",
        description="Month-start rebalance intended to reduce crowding around month-end event windows.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="first_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=125,
            max_turnover_per_rebalance=0.20,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp09_monthly_tax_turnover_sensitive",
        description="Very low-turnover monthly policy for taxable or high-friction sleeves.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=300,
            max_turnover_per_rebalance=0.10,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp10_monthly_research_agile",
        description="Agile monthly research refresh with no drift gate; not a production default.",
        config=_rebalance_policy(
            cadence="monthly",
            day_rule="first_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=0,
            max_turnover_per_rebalance=0.60,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp11_quarterly_core_close",
        description="Default quarterly allocation rebalance with moderate turnover capacity.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=150,
            max_turnover_per_rebalance=0.35,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp12_quarterly_core_next_open",
        description="Quarterly core rebalance anchored to next open for cleaner execution.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="last_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=150,
            max_turnover_per_rebalance=0.35,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp13_quarterly_first_day_refresh",
        description="Quarter-start refresh after quarter-end holdings, index, and reference data settle.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="first_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=125,
            max_turnover_per_rebalance=0.40,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp14_quarterly_low_turnover_quality",
        description="Slow quality/core rebalance with wider drift tolerance and lower churn.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=250,
            max_turnover_per_rebalance=0.20,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp15_quarterly_deep_value",
        description="Quarterly deep-value or mean-reversion refresh with room for larger rotation.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=200,
            max_turnover_per_rebalance=0.45,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp16_quarterly_capacity_sensitive",
        description="High-capacity institutional rebalance with wide drift tolerance and capped turnover.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="first_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=250,
            max_turnover_per_rebalance=0.25,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp17_quarterly_sector_rotation",
        description="Quarterly sector or style rotation policy with higher turnover allowance.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="first_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=100,
            max_turnover_per_rebalance=0.50,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp18_quarterly_defensive_control",
        description="Defensive quarterly policy prioritizing low turnover and drift tolerance.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="last_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=300,
            max_turnover_per_rebalance=0.15,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp19_quarterly_model_validation",
        description="Validation/control policy with scheduled rebalance and no drift gate.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="first_trading_day",
            anchor="close",
            trade_delay_bars=1,
            drift_threshold_bps=0,
            max_turnover_per_rebalance=0.35,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp20_quarterly_index_aligned",
        description="Quarter-end benchmark-aware rebalance with moderate drift and turnover limits.",
        config=_rebalance_policy(
            cadence="quarterly",
            day_rule="last_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=100,
            max_turnover_per_rebalance=0.30,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp21_daily_active_rotation",
        description="Daily active-rotation rebalance for fast research loops with tight drift and turnover controls.",
        config=_rebalance_policy(
            cadence="daily",
            frequency="daily",
            day_rule="last_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=25,
            max_turnover_per_rebalance=0.12,
        ),
    ),
    PresetConfiguration(
        family="rebalancePolicy",
        name="rp22_weekly_core_rotation",
        description="Weekly core rotation rebalance with moderate drift tolerance and capacity-aware turnover.",
        config=_rebalance_policy(
            cadence="weekly",
            frequency="weekly",
            day_rule="last_trading_day",
            anchor="next_open",
            trade_delay_bars=0,
            drift_threshold_bps=75,
            max_turnover_per_rebalance=0.20,
        ),
    ),
)

RISK_POLICY_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="riskPolicy",
        name="research_observe_only",
        description="Research-only policy with no live orders and strict audit/data-quality gates.",
        config=_complete_risk_policy(
            operating_mode="research_observe_only",
            allowed_sides=["long"],
            max_gross=50,
            max_net=50,
            max_long=50,
            max_short=0,
            max_single_name=3,
            max_sector=15,
            max_theme=20,
            max_correlated_cluster=30,
            max_factor_beta_abs=0.30,
            stop_loss=5,
            reduction=50,
            max_drawdown_block=7,
            max_adv_participation=3,
            min_liquidity_score=70,
            max_exit_horizon_days=2,
            max_bid_ask_spread_bps=50,
            max_slippage_bps=35,
            event_gate=True,
            stress_gate=True,
            min_coverage_pct=95,
        ),
        intended_use="research",
        thesis="Keep unproven signals observable and auditable without allowing live order flow.",
        what_to_monitor=("validation drift", "coverage", "data-quality freezes", "drawdown"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="paper_controlled_pilot",
        description="Paper-trading pilot with tight concentration, liquidity, event, and data-quality controls.",
        config=_complete_risk_policy(
            operating_mode="paper_controlled_pilot",
            allowed_sides=["long"],
            max_gross=75,
            max_net=75,
            max_long=75,
            max_short=0,
            max_single_name=4,
            max_sector=18,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.50,
            stop_loss=6,
            reduction=50,
            max_drawdown_block=8,
            max_adv_participation=4,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            max_bid_ask_spread_bps=75,
            max_slippage_bps=50,
            take_profit=12,
            event_gate=True,
            stress_gate=True,
            min_coverage_pct=96,
        ),
        intended_use="validation",
        thesis="Validate strategy behavior under realistic controls before production-candidate review.",
        what_to_monitor=("paper/live divergence", "event blackouts", "turnover", "drawdown"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="core_diversified_long",
        description="Default production-candidate diversified long-only equity policy with complete risk controls.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            allowed_sides=["long"],
            max_gross=100,
            max_net=100,
            max_long=100,
            max_short=0,
            max_single_name=6,
            max_sector=25,
            max_theme=30,
            max_correlated_cluster=40,
            max_factor_beta_abs=0.75,
            stop_loss=8,
            reduction=50,
            max_drawdown_block=12,
            max_adv_participation=7.5,
            min_liquidity_score=55,
            max_exit_horizon_days=4,
            take_profit=15,
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="production_candidate",
        thesis="Apply broad institutional guardrails to diversified long-only strategies without allowing live orders by default.",
        what_to_monitor=("single-name concentration", "sector concentration", "drawdown", "liquidity"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="core_diversified_long_defensive_nav",
        description="Defensive long-only policy with tighter NAV, concentration, and approval-gated reentry controls.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            allowed_sides=["long"],
            max_gross=80,
            max_net=80,
            max_long=80,
            max_short=0,
            max_single_name=4,
            max_sector=18,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.50,
            stop_loss=5,
            reduction=60,
            max_drawdown_block=7,
            max_adv_participation=5,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            take_profit=10,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="production_candidate",
        thesis="Prioritize capital preservation for higher-volatility or lower-conviction long-only strategies.",
        what_to_monitor=("drawdown blocks", "approval queue", "liquidity stress", "coverage"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="balanced_long_short",
        description="Guarded long/short policy with borrow enforcement, lower net exposure, and factor/correlation caps.",
        config=_complete_risk_policy(
            operating_mode="balanced_long_short",
            allowed_sides=["long", "short"],
            max_gross=150,
            max_net=65,
            max_long=125,
            max_short=75,
            max_single_name=5,
            max_sector=22,
            max_theme=30,
            max_correlated_cluster=40,
            max_factor_beta_abs=0.65,
            max_leverage=1.5,
            stop_loss=7,
            reduction=50,
            max_drawdown_block=10,
            max_adv_participation=6,
            min_liquidity_score=60,
            max_exit_horizon_days=4,
            stress_gate=True,
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="validation",
        thesis="Permit hedged equity research only when borrow, net exposure, factor, and liquidity controls are explicit.",
        what_to_monitor=("borrow locate failures", "factor beta", "correlation shock", "short exposure"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="market_neutral_validation",
        description="Validation-only long/short policy with lower net exposure and stricter factor-beta controls.",
        config=_complete_risk_policy(
            operating_mode="balanced_long_short",
            allowed_sides=["long", "short"],
            max_gross=125,
            max_net=35,
            max_long=90,
            max_short=90,
            max_single_name=4,
            max_sector=18,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.30,
            max_leverage=1.25,
            stop_loss=6,
            reduction=50,
            max_drawdown_block=9,
            max_adv_participation=4,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            require_approval=True,
            stress_gate=True,
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="validation",
        thesis="Validate market-neutral behavior without assuming short-side capacity or borrow availability.",
        what_to_monitor=("net exposure drift", "factor beta", "borrow availability", "short-side slippage"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="liquidity_constrained_smid",
        description="Small/mid-cap policy with tight ADV, spread, concentration, and exit-horizon controls.",
        config=_complete_risk_policy(
            operating_mode="liquidity_constrained_smid",
            allowed_sides=["long"],
            max_gross=80,
            max_net=80,
            max_long=80,
            max_short=0,
            max_single_name=3.5,
            max_sector=18,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.50,
            stop_loss=6,
            reduction=60,
            max_drawdown_block=8,
            max_adv_participation=2.5,
            min_liquidity_score=75,
            max_exit_horizon_days=2,
            max_bid_ask_spread_bps=50,
            max_slippage_bps=35,
            stress_gate=True,
            min_coverage_pct=97,
        ),
        intended_use="validation",
        thesis="Constrain smaller-cap strategies around actual exit capacity rather than only NAV volatility.",
        what_to_monitor=("ADV participation", "exit horizon", "spread", "liquidity stress"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="catalyst_event_guarded",
        description="Catalyst-aware policy that blocks new exposure around earnings, macro, and corporate-action events.",
        config=_complete_risk_policy(
            operating_mode="catalyst_event_guarded",
            allowed_sides=["long"],
            max_gross=90,
            max_net=90,
            max_long=90,
            max_short=0,
            max_single_name=4,
            max_sector=20,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.50,
            stop_loss=5,
            reduction=60,
            max_drawdown_block=7,
            max_adv_participation=5,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            take_profit=12,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            regime_gate_blocked=["liquidity_stress"],
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="validation",
        thesis="Prevent new risk around event windows where gaps and corporate-action uncertainty dominate normal signals.",
        what_to_monitor=("event calendar quality", "blackout frequency", "corporate actions", "gap losses"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="correlation_shock_reducer",
        description="Core long-only policy with stronger correlated-cluster and shock-response controls.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            allowed_sides=["long"],
            max_gross=95,
            max_net=95,
            max_long=95,
            max_short=0,
            max_single_name=5,
            max_sector=22,
            max_theme=25,
            max_correlated_cluster=30,
            max_factor_beta_abs=0.50,
            stop_loss=7,
            reduction=50,
            max_drawdown_block=10,
            max_adv_participation=6,
            min_liquidity_score=60,
            max_exit_horizon_days=4,
            require_approval=True,
            stress_gate=True,
            min_vendor_quorum=2,
            min_coverage_pct=98,
        ),
        intended_use="validation",
        thesis="Reduce concentration that looks diversified by sector but collapses under correlation or theme stress.",
        what_to_monitor=("cluster exposure", "factor crowding", "correlation shock overlays", "sector drift"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="sleeve_volatility_guard",
        description="Sleeve-level volatility containment policy that freezes buys without shutting down the full strategy.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            scope="sleeve",
            allowed_sides=["long"],
            max_gross=60,
            max_net=60,
            max_long=60,
            max_short=0,
            max_single_name=4,
            max_sector=20,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.40,
            stop_loss=6,
            reduction=50,
            max_drawdown_block=9,
            max_adv_participation=5,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            volatility_metric="realized_vol_20d",
            volatility_max_pct=24,
            require_approval=True,
            stress_gate=True,
            min_coverage_pct=97,
        ),
        intended_use="validation",
        thesis="Contain a volatile sleeve while preserving broader strategy governance and auditability.",
        what_to_monitor=("sleeve volatility", "warmup skips", "freeze-buy events", "reentry approvals"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="data_quality_quarantine",
        description="Quarantine policy that blocks new orders when data freshness, identity, coverage, or corporate actions are unreliable.",
        config=_complete_risk_policy(
            operating_mode="stress_de_risk_mode",
            allowed_sides=["long"],
            max_gross=50,
            max_net=50,
            max_long=50,
            max_short=0,
            max_single_name=3,
            max_sector=15,
            max_theme=20,
            max_correlated_cluster=25,
            max_factor_beta_abs=0.25,
            stop_loss=4,
            reduction=50,
            max_drawdown_block=6,
            reduce_only=True,
            max_adv_participation=2,
            min_liquidity_score=80,
            max_exit_horizon_days=2,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            min_vendor_quorum=2,
            min_coverage_pct=99,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
            quote_age_seconds=300,
        ),
        intended_use="validation",
        thesis="Prefer quarantine and exposure reduction over trusting stale, unmapped, or corporate-action-conflicted data.",
        what_to_monitor=("quote freshness", "symbol identity", "corporate-action exceptions", "coverage gaps"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="stress_de_risk_mode",
        description="Reduce-only emergency policy for de-risking without opening new exposure.",
        config=_complete_risk_policy(
            operating_mode="stress_de_risk_mode",
            allowed_sides=["long"],
            max_gross=35,
            max_net=35,
            max_long=35,
            max_short=0,
            max_single_name=2,
            max_sector=10,
            max_theme=15,
            max_correlated_cluster=25,
            max_factor_beta_abs=0.25,
            stop_loss=3,
            reduction=75,
            max_drawdown_block=5,
            reduce_only=True,
            max_adv_participation=2,
            min_liquidity_score=80,
            max_exit_horizon_days=1,
            max_bid_ask_spread_bps=50,
            max_slippage_bps=40,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            regime_gate_blocked=["high_volatility", "liquidity_stress"],
            min_vendor_quorum=2,
            min_coverage_pct=99,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
            quote_age_seconds=300,
        ),
        intended_use="validation",
        thesis="Preserve capital and allow only exposure-reducing actions during stress or unresolved control failures.",
        what_to_monitor=("reduce-only events", "liquidity stress", "drawdown blocks", "approval queue"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_research_micro_observe_only",
        description="Research-only micro policy with strict data, liquidity, event, and drawdown controls.",
        config=_complete_risk_policy(
            operating_mode="research_observe_only",
            allowed_sides=["long"],
            max_gross=40,
            max_net=40,
            max_long=40,
            max_short=0,
            max_single_name=2,
            max_sector=10,
            max_theme=15,
            max_correlated_cluster=20,
            max_factor_beta_abs=0.20,
            stop_loss=3,
            reduction=50,
            max_drawdown_block=5,
            max_adv_participation=2,
            min_liquidity_score=80,
            max_exit_horizon_days=1,
            max_bid_ask_spread_bps=35,
            max_slippage_bps=25,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            min_vendor_quorum=2,
            min_coverage_pct=99,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
            quote_age_seconds=300,
        ),
        intended_use="research",
        thesis="Observe unproven signals with a minimal risk budget and no live-order path.",
        what_to_monitor=("coverage", "data-quality freezes", "drawdown", "false positives"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_paper_momentum_breakout_guarded",
        description="Paper momentum/breakout pilot with moderate exposure, volatility guard, and event/stress blocks.",
        config=_complete_risk_policy(
            operating_mode="paper_controlled_pilot",
            allowed_sides=["long"],
            max_gross=85,
            max_net=85,
            max_long=85,
            max_short=0,
            max_single_name=4,
            max_sector=18,
            max_theme=25,
            max_correlated_cluster=35,
            max_factor_beta_abs=0.55,
            stop_loss=6,
            reduction=50,
            max_drawdown_block=9,
            max_adv_participation=5,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            max_bid_ask_spread_bps=75,
            max_slippage_bps=50,
            take_profit=14,
            event_gate=True,
            stress_gate=True,
            regime_gate_blocked=["high_volatility", "liquidity_stress"],
            volatility_metric="realized_vol_20d",
            volatility_max_pct=30,
            min_vendor_quorum=2,
            min_coverage_pct=97,
        ),
        intended_use="validation",
        thesis="Validate faster momentum behavior only while execution, event, and volatility controls are observable.",
        what_to_monitor=("turnover", "gap losses", "volatility guard triggers", "slippage"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_core_quality_compounder_defensive",
        description="Production-candidate diversified long policy for quality/core signals with defensive NAV controls.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            allowed_sides=["long"],
            max_gross=95,
            max_net=95,
            max_long=95,
            max_short=0,
            max_single_name=5,
            max_sector=22,
            max_theme=28,
            max_correlated_cluster=38,
            max_factor_beta_abs=0.60,
            stop_loss=7,
            reduction=50,
            max_drawdown_block=11,
            max_adv_participation=7,
            min_liquidity_score=58,
            max_exit_horizon_days=4,
            max_bid_ask_spread_bps=75,
            max_slippage_bps=50,
            take_profit=16,
            volatility_metric="realized_vol_60d",
            volatility_max_pct=22,
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="production_candidate",
        thesis="Run core quality exposure near full notional only with concentration, drawdown, and data-quality guardrails.",
        what_to_monitor=("single-name concentration", "sector drift", "drawdown", "coverage"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_liquidity_constrained_smid_defensive",
        description="Small/mid-cap defensive policy centered on exit capacity, spread, and drawdown containment.",
        config=_complete_risk_policy(
            operating_mode="liquidity_constrained_smid",
            allowed_sides=["long"],
            max_gross=70,
            max_net=70,
            max_long=70,
            max_short=0,
            max_single_name=3,
            max_sector=16,
            max_theme=22,
            max_correlated_cluster=28,
            max_factor_beta_abs=0.45,
            stop_loss=5,
            reduction=60,
            max_drawdown_block=7,
            max_adv_participation=2.5,
            min_liquidity_score=78,
            max_exit_horizon_days=2,
            max_bid_ask_spread_bps=45,
            max_slippage_bps=35,
            stress_gate=True,
            regime_gate_blocked=["liquidity_stress"],
            min_coverage_pct=97,
        ),
        intended_use="validation",
        thesis="Constrain smaller-cap strategies around exit friction before model logic is allowed to dominate sizing.",
        what_to_monitor=("ADV participation", "spread", "exit horizon", "liquidity stress"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_catalyst_event_quarantine",
        description="Catalyst-aware long policy that blocks new exposure around event, corporate-action, and stress windows.",
        config=_complete_risk_policy(
            operating_mode="catalyst_event_guarded",
            allowed_sides=["long"],
            max_gross=75,
            max_net=75,
            max_long=75,
            max_short=0,
            max_single_name=4,
            max_sector=18,
            max_theme=22,
            max_correlated_cluster=30,
            max_factor_beta_abs=0.45,
            stop_loss=5,
            reduction=65,
            max_drawdown_block=7,
            max_adv_participation=4,
            min_liquidity_score=68,
            max_exit_horizon_days=3,
            max_bid_ask_spread_bps=60,
            max_slippage_bps=45,
            take_profit=12,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            regime_gate_blocked=["liquidity_stress", "unclassified"],
            min_vendor_quorum=2,
            min_coverage_pct=99,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
            quote_age_seconds=300,
        ),
        intended_use="validation",
        thesis="Quarantine event-driven exposure when gap risk, calendars, or corporate actions dominate normal signal behavior.",
        what_to_monitor=("event blackout frequency", "gap losses", "corporate-action exceptions", "approval queue"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_correlation_shock_deconcentrator",
        description="Long policy for diversified books that need tight correlated-cluster and factor-beta limits.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            allowed_sides=["long"],
            max_gross=90,
            max_net=90,
            max_long=90,
            max_short=0,
            max_single_name=4,
            max_sector=20,
            max_theme=20,
            max_correlated_cluster=25,
            max_factor_beta_abs=0.35,
            stop_loss=6,
            reduction=55,
            max_drawdown_block=9,
            max_adv_participation=5,
            min_liquidity_score=62,
            max_exit_horizon_days=3,
            require_approval=True,
            stress_gate=True,
            regime_gate_blocked=["high_volatility", "liquidity_stress"],
            volatility_metric="realized_vol_60d",
            volatility_max_pct=20,
            min_vendor_quorum=2,
            min_coverage_pct=98,
        ),
        intended_use="validation",
        thesis="Control risk that looks diversified by sector but collapses under factor, theme, or correlation shock.",
        what_to_monitor=("correlation shock overlays", "theme exposure", "factor beta", "sector drift"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_market_neutral_factor_tight",
        description="Long/short validation policy with low net exposure, borrow enforcement, and tight factor controls.",
        config=_complete_risk_policy(
            operating_mode="balanced_long_short",
            allowed_sides=["long", "short"],
            max_gross=130,
            max_net=30,
            max_long=95,
            max_short=85,
            max_single_name=4,
            max_sector=16,
            max_theme=22,
            max_correlated_cluster=30,
            max_factor_beta_abs=0.25,
            max_leverage=1.30,
            stop_loss=6,
            reduction=50,
            max_drawdown_block=9,
            max_adv_participation=4,
            min_liquidity_score=68,
            max_exit_horizon_days=3,
            max_bid_ask_spread_bps=65,
            max_slippage_bps=45,
            require_approval=True,
            stress_gate=True,
            min_vendor_quorum=2,
            min_coverage_pct=98,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
        ),
        intended_use="validation",
        thesis="Keep market-neutral claims honest by constraining net exposure, factor beta, borrow, and short-side liquidity.",
        what_to_monitor=("net exposure drift", "borrow locate failures", "factor beta", "short-side slippage"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_defined_risk_options_pilot",
        description="Paper/validation policy allowing equity plus defined-risk option exposure with strict approvals.",
        config=_complete_risk_policy(
            operating_mode="paper_controlled_pilot",
            allowed_sides=["long"],
            allowed_asset_classes=["equity", "option"],
            options_mode="defined_risk_only",
            max_gross=60,
            max_net=60,
            max_long=60,
            max_short=0,
            max_single_name=3,
            max_sector=14,
            max_theme=18,
            max_correlated_cluster=25,
            max_factor_beta_abs=0.35,
            stop_loss=4,
            reduction=60,
            max_drawdown_block=6,
            max_adv_participation=2.5,
            min_liquidity_score=75,
            max_exit_horizon_days=2,
            max_bid_ask_spread_bps=50,
            max_slippage_bps=40,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            regime_gate_blocked=["high_volatility", "liquidity_stress", "unclassified"],
            volatility_metric="realized_vol_20d",
            volatility_max_pct=18,
            min_vendor_quorum=2,
            min_coverage_pct=99,
            quote_age_seconds=300,
        ),
        intended_use="validation",
        thesis="Allow options only as a narrow defined-risk pilot with low gross exposure and explicit confirmation.",
        what_to_monitor=("options approvals", "slippage", "event exposure", "data coverage"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_sleeve_volatility_quarantine",
        description="Sleeve-level volatility guard that contains unstable sleeves without shutting down the full strategy.",
        config=_complete_risk_policy(
            operating_mode="core_diversified_long",
            scope="sleeve",
            allowed_sides=["long"],
            max_gross=55,
            max_net=55,
            max_long=55,
            max_short=0,
            max_single_name=3,
            max_sector=15,
            max_theme=20,
            max_correlated_cluster=25,
            max_factor_beta_abs=0.35,
            stop_loss=5,
            reduction=60,
            max_drawdown_block=8,
            max_adv_participation=4,
            min_liquidity_score=70,
            max_exit_horizon_days=2,
            require_approval=True,
            stress_gate=True,
            regime_gate_blocked=["high_volatility", "liquidity_stress"],
            volatility_metric="realized_vol_20d",
            volatility_max_pct=18,
            min_coverage_pct=98,
        ),
        intended_use="validation",
        thesis="Freeze or reduce a volatile sleeve locally before forcing the full strategy into stress mode.",
        what_to_monitor=("sleeve volatility", "freeze-buy events", "reentry approvals", "warmup skips"),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="rp_stress_reduce_only_capital_preservation",
        description="Emergency reduce-only policy for stressed, unclassified, or data-impaired conditions.",
        config=_complete_risk_policy(
            operating_mode="stress_de_risk_mode",
            allowed_sides=["long"],
            max_gross=30,
            max_net=30,
            max_long=30,
            max_short=0,
            max_single_name=2,
            max_sector=8,
            max_theme=12,
            max_correlated_cluster=18,
            max_factor_beta_abs=0.20,
            stop_loss=3,
            reduction=75,
            max_drawdown_block=4.5,
            reduce_only=True,
            max_adv_participation=1.5,
            min_liquidity_score=85,
            max_exit_horizon_days=1,
            max_bid_ask_spread_bps=35,
            max_slippage_bps=30,
            require_approval=True,
            event_gate=True,
            stress_gate=True,
            data_quality_quarantine=True,
            regime_gate_blocked=["high_volatility", "liquidity_stress", "unclassified"],
            min_vendor_quorum=2,
            min_coverage_pct=99,
            required_adjustment_statuses=["split_adjusted", "corporate_action_adjusted"],
            quote_age_seconds=300,
        ),
        intended_use="validation",
        thesis="Prioritize capital preservation and orderly exits when regime or data state is unreliable.",
        what_to_monitor=("reduce-only events", "liquidity stress", "drawdown blocks", "data-quality exceptions"),
    ),
)

EXIT_RULE_SET_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="exitRuleSet",
        name="exit_research_rebalance_only",
        description="Research-only exit rule set that relies on scheduled rebalance changes without intraperiod exits.",
        config=_exit_rule_set(intrabar_conflict_policy="stop_first", exits=[]),
        intended_use="research",
        thesis="Keep diagnostics focused on rebalance ranks without adding stop or decay behavior.",
        what_to_monitor=("rebalance cadence", "rank churn", "coverage gaps"),
    ),
    PresetConfiguration(
        family="exitRuleSet",
        name="exit_research_rank_decay_40",
        description="Research-only rank-decay exit when a holding falls below the top 40 at a rank refresh.",
        config=_exit_rule_set(
            intrabar_conflict_policy="priority_order",
            exits=[
                _rank_decay_exit_rule("research-rank-decay-40", rank_threshold=40),
            ],
        ),
        intended_use="research",
        thesis="Remove names whose alternative-data support has decayed outside the high-conviction watchlist.",
        what_to_monitor=("rank decay exits", "turnover", "false decays", "rebalance timing"),
    ),
    PresetConfiguration(
        family="exitRuleSet",
        name="exit_research_rank_decay_60",
        description="Research-only rank-decay exit when a holding falls below the top 60 at a rank refresh.",
        config=_exit_rule_set(
            intrabar_conflict_policy="priority_order",
            exits=[
                _rank_decay_exit_rule("research-rank-decay-60", rank_threshold=60),
            ],
        ),
        intended_use="research",
        thesis="Give faster event/watchlist ranks a wider decay band before dropping observed names.",
        what_to_monitor=("rank decay exits", "weekly churn", "event decay", "coverage gaps"),
    ),
)

# Curated ranking schema presets use current catalog fields and governance text.
RANKING_SCHEMA_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="rankingSchema",
        name="benchmark_spy_identity_rank",
        description=_ranking_description(
            intent="Provide a neutral one-symbol ranking schema for the SPY benchmark strategy.",
            thesis="A single-symbol SPY universe should select SPY at 100% weight without introducing alpha factors.",
            use_only_for="Benchmarking and baseline strategy comparisons.",
            monitor="SPY market-data availability, corporate-action cleanliness, and benchmark run coverage.",
            caveat="This is a benchmark reference, not an alpha model.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "identity",
                    1.0,
                    [
                        _ranking_factor(
                            "close_price_available",
                            "market_data",
                            "close",
                            transforms=_percentile_rank(),
                        )
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quality_momentum_compounder",
        description=_ranking_description(
            intent="Rank liquid names by combined trend, quality, and tradability.",
            thesis="Persistent momentum is more useful when paired with profitable, financially healthy issuers.",
            use_only_for="Core multi-factor research after sector, cost, and capacity validation.",
            monitor="momentum reversal, sector crowding, liquidity bucket returns, and turnover.",
            caveat="Point-in-time fundamentals and out-of-sample net returns must be proven before use.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("momentum", 0.4, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("return_60d", "market_data", "return_60d", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.4, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.34, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.33, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.33, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.6, transforms=_log_percentile_rank()), _ranking_factor("amihud_z_252d", "market_data", "amihud_z_252d", weight=0.4, direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="overlay_defensive_low_vol_quality",
        description=_ranking_description(
            intent="Favor quality names with lower volatility and gap risk.",
            thesis="Defensive ranks should reward stable fundamentals and penalize fragile price behavior.",
            use_only_for="Risk overlay or defensive sleeve research.",
            monitor="beta drift, defensive-sector concentration, and rally underperformance.",
            caveat="This is a risk-control rank, not a standalone return forecast.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("quality", 0.45, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.4, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("risk", 0.35, [_ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("vol_60d", "market_data", "vol_60d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.7, transforms=_log_percentile_rank()), _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_value_quality_blend",
        description=_ranking_description(
            intent="Blend cheapness with quality and balance-sheet strength.",
            thesis="Valuation is more credible when cheap names also show profitability and solvency.",
            use_only_for="Fundamental value research with sector-neutral diagnostics.",
            monitor="sector concentration, value-trap drawdowns, and stale fundamental coverage.",
            caveat="Do not use without point-in-time financial statement lag controls.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("value", 0.45, [_ranking_factor("pe_ratio", "finance_data", "pe_ratio", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_sales", "finance_data", "price_to_sales", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_book", "finance_data", "price_to_book", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("ev_to_ebitda", "finance_data", "ev_to_ebitda", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.35, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.4, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("balance_sheet", 0.2, [_ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.5, transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_deep_value_distress_watch",
        description=_ranking_description(
            intent="Surface very cheap names while retaining solvency and liquidity checks.",
            thesis="Deep value may work only when distress and exit-risk are explicitly controlled.",
            use_only_for="Contrarian research and distress-review queues.",
            monitor="financial distress, liquidity, sector bias, and negative earnings denominators.",
            caveat="High value-trap risk; require manual review before strategy use.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("deep_value", 0.6, [_ranking_factor("price_to_sales", "finance_data", "price_to_sales", weight=0.34, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_book", "finance_data", "price_to_book", weight=0.33, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_free_cash_flow", "finance_data", "price_to_free_cash_flow", weight=0.33, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("safety", 0.25, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.5, transforms=_percentile_rank()), _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="overlay_balance_sheet_safety",
        description=_ranking_description(
            intent="Rank issuers by balance-sheet resilience.",
            thesis="Leverage and liquidity ratios are useful downside controls even when weak as alpha signals.",
            use_only_for="Eligibility, sizing, or de-risk overlays.",
            monitor="statement freshness, restatements, sector leverage norms, and missing coverage.",
            caveat="Accounting lag can make this stale in fast-moving stress.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("liquidity_ratios", 0.55, [_ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.34, transforms=_winsorized_zscore()), _ranking_factor("quick_ratio", "finance_data", "quick_ratio", weight=0.33, transforms=_winsorized_zscore()), _ranking_factor("cash_ratio", "finance_data", "cash_ratio", weight=0.33, transforms=_winsorized_zscore())]),
                _ranking_group("leverage", 0.3, [_ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.15, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", transforms=_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_sectional_momentum",
        description=_ranking_description(
            intent="Rank liquid names by recent cross-sectional price strength.",
            thesis="Multi-horizon momentum can identify leadership when liquidity and trend confirmation agree.",
            use_only_for="Momentum research with crowding and reversal controls.",
            monitor="factor crowding, reversal days, drawdown, turnover, and sector concentration.",
            caveat="Direction and horizons must be frozen before backtest inspection.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("returns", 0.6, [_ranking_factor("return_5d", "market_data", "return_5d", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("return_20d", "market_data", "return_20d", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("return_60d", "market_data", "return_60d", weight=0.4, transforms=_winsorized_zscore())]),
                _ranking_group("trend", 0.25, [_ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("sma_20_gt_sma_50", "market_data", "sma_20_gt_sma_50", weight=0.25, transforms=_percentile_rank()), _ranking_factor("sma_50_gt_sma_200", "market_data", "sma_50_gt_sma_200", weight=0.25, transforms=_percentile_rank())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_donchian_breakout",
        description=_ranking_description(
            intent="Rank breakout candidates with trend, volume, and liquidity confirmation.",
            thesis="Breakouts above 20d and 55d ranges are more credible with volume and trend support.",
            use_only_for="Breakout research and watchlist prioritization.",
            monitor="false breakout rate, earnings proximity, gap risk, and liquidity stress.",
            caveat="Highly regime-sensitive and should not stand alone.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("breakout", 0.45, [_ranking_factor("crosses_above_donchian_high_20d", "market_data", "crosses_above_donchian_high_20d", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("crosses_above_donchian_high_55d", "market_data", "crosses_above_donchian_high_55d", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("dist_donchian_high_20d_atr", "market_data", "dist_donchian_high_20d_atr", weight=0.4, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("volume", 0.25, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.6, transforms=_winsorized_zscore()), _ranking_factor("volume_pct_rank_252d", "market_data", "volume_pct_rank_252d", weight=0.4, transforms=_percentile_rank())]),
                _ranking_group("trend", 0.2, [_ranking_factor("trend_50_200", "market_data", "trend_50_200", transforms=_winsorized_zscore())]),
                _ranking_group("risk", 0.1, [_ranking_factor("gap_atr", "market_data", "gap_atr", direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_qullamaggie_qmom_breakout",
        description=_ranking_description(
            intent="Rank Qullamaggie-style leader breakout research candidates using governed QMom daily fields.",
            thesis="Tight structure, prior-high breakout confirmation, trend alignment, volume expansion, and tradability are stronger together than as isolated chart traits.",
            use_only_for="Research watchlists and next-session ranking review; this preset does not authorize trades, sizing, stops, or re-entry decisions.",
            monitor="false breakouts, stale bars, split artifacts, low-float liquidity, volume-spike reversals, and regime dependence.",
            caveat="All QMom fields are end-of-day research features. Same-day discretionary pivot execution requires a separate intraday engine.",
        ),
        config=_ranking_schema(_qmom_breakout_ranking_groups()),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_qullamaggie_qmom_high_capacity_breakout",
        description=_ranking_description(
            intent="Rank Qullamaggie-style breakout candidates inside a high-capacity US liquidity universe.",
            thesis="The same QMom breakout signal is easier to validate and execute when restricted to higher-dollar-volume names.",
            use_only_for="Capacity-sensitive research backtests and implementation-readiness comparison against the broader QMom rank.",
            monitor="ADV capacity, rank decay, slippage sensitivity, sector crowding, and false breakouts.",
            caveat="Capacity filtering improves implementability, not alpha proof; model-risk validation must compare it with the broad rank.",
        ),
        config=_ranking_schema(_qmom_breakout_ranking_groups()),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_runner_pre_breakout_coil",
        description=_ranking_description(
            intent="Rank liquid leaders coiling near prior highs before an explosive runner-style breakout.",
            thesis="The best pre-breakout candidates combine proximity to a prior high, a mature quiet base, volume dry-up, and existing leadership before the ignition bar appears.",
            use_only_for="Research watchlists and next-session review; this does not model intraday pivot buys, sizing, stops, or re-entry attempts.",
            monitor="false positives from stale bases, low-float pump risk, earnings gaps, liquidity stress, and regime dependence.",
            caveat="This is a daily after-close approximation of a discretionary setup. Intraday pivot fidelity requires a separate execution engine.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "setup_proximity",
                    0.35,
                    [
                        _ranking_factor("runner_distance_to_20d_high_pct", "market_data", "runner_distance_to_20d_high_pct", weight=0.25, transforms=_abs_inverse_minmax()),
                        _ranking_factor("runner_distance_to_55d_high_pct", "market_data", "runner_distance_to_55d_high_pct", weight=0.2, transforms=_abs_inverse_minmax()),
                        _ranking_factor("qmom_breakout_close_above_20d_high", "market_data", "qmom_breakout_close_above_20d_high", weight=0.55, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                    ],
                ),
                _ranking_group(
                    "quiet_base",
                    0.35,
                    [
                        _ranking_factor("runner_base_age_days", "market_data", "runner_base_age_days", weight=0.35, transforms=_percentile_rank()),
                        _ranking_factor("runner_volume_dryup_10d_50d", "market_data", "runner_volume_dryup_10d_50d", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("qmom_range_contraction_5d_20d", "market_data", "qmom_range_contraction_5d_20d", weight=0.3, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "leadership_liquidity",
                    0.3,
                    [
                        _ranking_factor("return_60d", "market_data", "return_60d", weight=0.3, transforms=_winsorized_zscore()),
                        _ranking_factor("qmom_trend_filter", "market_data", "qmom_trend_filter", weight=0.25, transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.3, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.15, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_qmom_failed_breakout_short_candidates",
        description=_ranking_description(
            intent="Rank liquid failed-breakout candidates for short-side research without creating short positions.",
            thesis="A recent failed breakout with weak follow-through, heavy volume, and controlled execution risk can identify candidates for later short-side validation.",
            use_only_for="Short-candidate research screens until StrategyConfig supports non-long-only strategy composition.",
            monitor="borrow availability, recall risk, squeeze gaps, sector beta, liquidity stress, and false failure labels.",
            caveat="This is not a tradable short strategy preset; shared StrategyConfig v1 still requires longOnly=true.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "failure_confirmation",
                    0.35,
                    [
                        _ranking_factor("runner_failed_breakout_1d", "market_data", "runner_failed_breakout_1d", weight=0.45, transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("runner_breakout_hold_1d", "market_data", "runner_breakout_hold_1d", weight=0.25, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("runner_days_since_breakout", "market_data", "runner_days_since_breakout", weight=0.3, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "failed_momentum",
                    0.25,
                    [
                        _ranking_factor("return_1d", "market_data", "return_1d", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("return_5d", "market_data", "return_5d", weight=0.25, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("qmom_breakout_distance_20d_pct", "market_data", "qmom_breakout_distance_20d_pct", weight=0.4, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "stress_confirmation",
                    0.2,
                    [
                        _ranking_factor("qmom_volume_ratio_1d_50d", "market_data", "qmom_volume_ratio_1d_50d", weight=0.45, transforms=_winsorized_zscore()),
                        _ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.3, transforms=_winsorized_zscore()),
                        _ranking_factor("qmom_trend_filter", "market_data", "qmom_trend_filter", weight=0.25, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                    ],
                ),
                _ranking_group(
                    "borrow_execution_proxy",
                    0.2,
                    [
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.2, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_runner_day0_ignition",
        description=_ranking_description(
            intent="Rank day-zero runner ignition bars with breakout, volume, range expansion, and close-near-high confirmation.",
            thesis="A daily runner candidate should clear the prior high, expand range versus prior ATR, trade abnormal volume, and finish near the session high rather than fade.",
            use_only_for="After-close research ranking for the next review cycle; not same-day execution, order routing, or live-trading approval.",
            monitor="gap reversals, failed breakouts, offering/halt risk, liquidity stress, split artifacts, and extended-price chase risk.",
            caveat="Same-day discretionary breakout entries cannot be reproduced from this daily after-close preset.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "ignition_bar",
                    0.45,
                    [
                        _ranking_factor("qmom_breakout_close_above_20d_high", "market_data", "qmom_breakout_close_above_20d_high", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("runner_range_expansion_atr", "market_data", "runner_range_expansion_atr", weight=0.35, transforms=_winsorized_zscore()),
                        _ranking_factor("runner_close_location_value", "market_data", "runner_close_location_value", weight=0.35, transforms=_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "volume_confirmation",
                    0.25,
                    [
                        _ranking_factor("qmom_volume_ratio_1d_50d", "market_data", "qmom_volume_ratio_1d_50d", weight=0.4, transforms=_winsorized_zscore()),
                        _ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.35, transforms=_winsorized_zscore()),
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.25, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "leader_context",
                    0.2,
                    [
                        _ranking_factor("runner_distance_to_20d_high_pct", "market_data", "runner_distance_to_20d_high_pct", weight=0.3, transforms=_winsorized_zscore()),
                        _ranking_factor("qmom_trend_filter", "market_data", "qmom_trend_filter", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("return_20d", "market_data", "return_20d", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("return_60d", "market_data", "return_60d", weight=0.15, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "execution_risk_proxy",
                    0.1,
                    [
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.6, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.4, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_runner_day1_survivor",
        description=_ranking_description(
            intent="Rank runner breakouts that survived the next daily bar instead of immediately losing the breakout pivot.",
            thesis="A breakout that holds the pivot on day one with continued leadership and liquidity is more useful than a one-bar spike that immediately fails.",
            use_only_for="Post-breakout survivor research and watchlist triage; not pyramiding, stops, partial exits, or broker execution.",
            monitor="late chase risk, failed retests, volume collapse, liquidity stress, and event-driven reversals.",
            caveat="This confirms daily survival after the fact; it is not an intraday hold/re-entry model.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "survival",
                    0.45,
                    [
                        _ranking_factor("runner_breakout_hold_1d", "market_data", "runner_breakout_hold_1d", weight=0.45, transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("runner_failed_breakout_1d", "market_data", "runner_failed_breakout_1d", weight=0.35, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("runner_days_since_breakout", "market_data", "runner_days_since_breakout", weight=0.2, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "follow_through",
                    0.25,
                    [
                        _ranking_factor("runner_close_location_value", "market_data", "runner_close_location_value", weight=0.35, transforms=_percentile_rank()),
                        _ranking_factor("runner_range_expansion_atr", "market_data", "runner_range_expansion_atr", weight=0.3, transforms=_winsorized_zscore()),
                        _ranking_factor("qmom_volume_ratio_1d_50d", "market_data", "qmom_volume_ratio_1d_50d", weight=0.35, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "leadership",
                    0.2,
                    [
                        _ranking_factor("qmom_trend_filter", "market_data", "qmom_trend_filter", weight=0.35, transforms=_coalesce_zero_percentile(), missing_policy="zero"),
                        _ranking_factor("return_20d", "market_data", "return_20d", weight=0.35, transforms=_winsorized_zscore()),
                        _ranking_factor("return_60d", "market_data", "return_60d", weight=0.3, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "liquidity",
                    0.1,
                    [
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.7, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.3, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_pullback_in_uptrend",
        description=_ranking_description(
            intent="Find liquid uptrend names pulling back toward support or Fibonacci value zones.",
            thesis="Trend-following entries may improve when price is near support rather than extended.",
            use_only_for="Entry-timing research, not independent alpha approval.",
            monitor="support failure, stale levels, liquidity, and event gaps.",
            caveat="Support/resistance features are fragile and need execution review.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("trend", 0.35, [_ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.6, transforms=_winsorized_zscore()), _ranking_factor("sma_50_gt_sma_200", "market_data", "sma_50_gt_sma_200", weight=0.4, transforms=_percentile_rank())]),
                _ranking_group("pullback", 0.35, [_ranking_factor("sr_in_support_1_zone", "market_data", "sr_in_support_1_zone", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("sr_support_1_dist_atr", "market_data", "sr_support_1_dist_atr", weight=0.35, transforms=_abs_inverse_minmax()), _ranking_factor("fib_in_value_zone", "market_data", "fib_in_value_zone", weight=0.35, transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
                _ranking_group("quality", 0.2, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", transforms=_percentile_rank())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_volatility_compression_breakout",
        description=_ranking_description(
            intent="Rank compressed names with volume and trend confirmation.",
            thesis="Low range and narrow bands can precede expansion when confirmed by liquidity and trend.",
            use_only_for="Pre-breakout research screens.",
            monitor="failed expansion, stale volume, regime dependence, and turnover.",
            caveat="Compression alone is not directional alpha.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("compression", 0.4, [_ranking_factor("compression_score", "market_data", "compression_score", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("bb_width_20d", "market_data", "bb_width_20d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("range_20", "market_data", "range_20", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("volume", 0.3, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("volume_pct_rank_252d", "market_data", "volume_pct_rank_252d", weight=0.5, transforms=_percentile_rank())]),
                _ranking_group("trend", 0.2, [_ranking_factor("trend_50_200", "market_data", "trend_50_200", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_liquid_mean_reversion",
        description=_ranking_description(
            intent="Rank liquid oversold names near technical support.",
            thesis="Short-horizon reversion is more credible when price stress occurs in liquid, quality names.",
            use_only_for="Tactical research and watchlists with strict cost controls.",
            monitor="falling-knife losses, holding period, spreads, and stop behavior.",
            caveat="Use only with short-horizon validation and execution-cost assumptions.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("oversold", 0.4, [_ranking_factor("position_in_20d_range", "market_data", "position_in_20d_range", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("support", 0.25, [_ranking_factor("sr_in_support_1_zone", "market_data", "sr_in_support_1_zone", weight=0.5, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("sr_support_1_strength", "market_data", "sr_support_1_strength", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.25, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.7, transforms=_log_percentile_rank()), _ranking_factor("amihud_z_252d", "market_data", "amihud_z_252d", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.1, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", transforms=_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_low_drawdown_momentum",
        description=_ranking_description(
            intent="Rank momentum while penalizing fragile volatility and drawdown profiles.",
            thesis="Leadership with shallower drawdowns may survive better after costs and risk controls.",
            use_only_for="Risk-adjusted momentum research.",
            monitor="momentum decay, drawdown clustering, volatility state, and liquidity.",
            caveat="Can miss high-beta leadership in strong risk-on regimes.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("momentum", 0.45, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.45, transforms=_winsorized_zscore()), _ranking_factor("return_60d", "market_data", "return_60d", weight=0.55, transforms=_winsorized_zscore())]),
                _ranking_group("risk_adjustment", 0.35, [_ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_dividend_quality_income",
        description=_ranking_description(
            intent="Rank dividend yield only when quality and balance-sheet controls agree.",
            thesis="Income signals need quality overlays to avoid dividend traps and ex-date artifacts.",
            use_only_for="Income-oriented research and defensive sleeve review.",
            monitor="dividend cuts, ex-date handling, leverage, and payout sustainability proxies.",
            caveat="Dividend data must be ex-date correct and split-adjusted.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("income", 0.35, [_ranking_factor("dividend_yield", "finance_data", "dividend_yield", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.35, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.5, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("safety", 0.2, [_ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("event_adjustment", 0.1, [_ranking_factor("is_dividend_day", "market_data", "is_dividend_day", direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_free_cash_flow_value",
        description=_ranking_description(
            intent="Rank cheap cash-generative names with quality controls.",
            thesis="Free-cash-flow valuation is stronger when absolute cash generation and profitability agree.",
            use_only_for="Fundamental value research.",
            monitor="negative denominators, stale statements, sector accounting differences, and liquidity.",
            caveat="Invalid ratio denominators must be excluded, not zero-filled.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("valuation", 0.45, [_ranking_factor("price_to_free_cash_flow", "finance_data", "price_to_free_cash_flow", weight=0.55, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_cash_flow", "finance_data", "price_to_cash_flow", weight=0.45, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("cash_generation", 0.3, [_ranking_factor("free_cash_flow", "finance_data", "free_cash_flow", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.25, [_ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.5, transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_piotroski_deep_value",
        description=_ranking_description(
            intent="Combine Piotroski financial health with deep value fields.",
            thesis="Cheap names with stronger accounting health may avoid the worst cheap-junk traps.",
            use_only_for="Deep-value validation and portfolio construction research.",
            monitor="small-cap capacity, liquidity, sector bias, and accounting lag.",
            caveat="Still requires distress review and liquidity gates.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("value", 0.45, [_ranking_factor("price_to_book", "finance_data", "price_to_book", weight=0.4, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_sales", "finance_data", "price_to_sales", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("pe_ratio", "finance_data", "pe_ratio", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("piotroski", 0.4, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", transforms=_percentile_rank())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_small_cap_liquid_momentum",
        description=_ranking_description(
            intent="Rank smaller-cap names only when liquidity and momentum are adequate.",
            thesis="Size exposure can be researched without accepting dead liquidity.",
            use_only_for="Capacity-bounded small/mid-cap research.",
            monitor="ADV, exit days, spreads, market-cap concentration, and crowding.",
            caveat="Position sizing must be capped by liquidity; this rank is not capacity proof.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("size", 0.25, [_ranking_factor("market_cap", "finance_data", "market_cap", transforms=_log_inverse_percentile_rank())]),
                _ranking_group("liquidity", 0.35, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.6, transforms=_log_percentile_rank()), _ranking_factor("amihud_20d", "market_data", "amihud_20d", weight=0.4, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("momentum", 0.4, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("return_60d", "market_data", "return_60d", weight=0.5, transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_mega_cap_quality_stability",
        description=_ranking_description(
            intent="Rank scalable large-cap quality and stability candidates.",
            thesis="Large, liquid issuers with quality and lower risk are better suited to high-capacity research.",
            use_only_for="Capacity-oriented core sleeve evaluation.",
            monitor="mega-cap crowding, factor overlap, sector concentration, and beta drift.",
            caveat="Scalability does not prove alpha.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("size", 0.25, [_ranking_factor("market_cap", "finance_data", "market_cap", transforms=_log_percentile_rank())]),
                _ranking_group("quality", 0.4, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.4, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("risk", 0.2, [_ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_analyst_revision_momentum",
        description=_ranking_description(
            intent="Rank positive analyst revision momentum with earnings and liquidity support.",
            thesis="Revision breadth and intensity may identify catalysts before fully reflected in price.",
            use_only_for="Catalyst research with timestamp and stale-target controls.",
            monitor="analyst herding, stale targets, earnings proximity, and coverage bias.",
            caveat="Requires strict point-in-time analyst revision availability.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("revisions", 0.55, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("rev_ratio", "price_target_data", "rev_ratio", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_slope_90d", "price_target_data", "tp_mean_slope_90d", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("earnings", 0.25, [_ranking_factor("surprise_pct", "earnings_data", "surprise_pct", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_revision_breadth",
        description=_ranking_description(
            intent="Rank broad analyst upgrade participation and penalize downgrade breadth.",
            thesis="A wider set of upward revisions is cleaner than one-off target changes.",
            use_only_for="Analyst breadth research with coverage-bias diagnostics.",
            monitor="coverage count, stale targets, sector herding, and downgrade reversals.",
            caveat="Sparse coverage should be excluded rather than zero-filled.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("breadth", 0.5, [_ranking_factor("tp_cnt_est_rev_up", "price_target_data", "tp_cnt_est_rev_up", weight=0.55, transforms=_log_percentile_rank()), _ranking_factor("tp_cnt_est_rev_down", "price_target_data", "tp_cnt_est_rev_down", weight=0.45, transforms=_log_inverse_percentile_rank())]),
                _ranking_group("coverage_quality", 0.2, [_ranking_factor("tp_cnt_est", "price_target_data", "tp_cnt_est", transforms=_log_percentile_rank())]),
                _ranking_group("dispersion_control", 0.15, [_ranking_factor("disp_std_norm", "price_target_data", "disp_std_norm", direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("momentum", 0.15, [_ranking_factor("return_20d", "market_data", "return_20d", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_earnings_surprise_drift",
        description=_ranking_description(
            intent="Rank positive earnings surprise names during the post-event drift window.",
            thesis="Positive surprise and recent event timing can support PEAD research.",
            use_only_for="Event-window research with explicit timestamp validation.",
            monitor="pre/post-market timing, event decay, liquidity, and next earnings date.",
            caveat="Future event leakage and consensus revision timing are blocking risks.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("surprise", 0.45, [_ranking_factor("surprise_pct", "earnings_data", "surprise_pct", weight=0.6, transforms=_winsorized_zscore()), _ranking_factor("surprise_mean_4q", "earnings_data", "surprise_mean_4q", weight=0.4, transforms=_winsorized_zscore())]),
                _ranking_group("timing", 0.2, [_ranking_factor("days_since_earnings", "earnings_data", "days_since_earnings", direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("momentum", 0.2, [_ranking_factor("return_5d", "market_data", "return_5d", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("return_20d", "market_data", "return_20d", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_earnings_consistency",
        description=_ranking_description(
            intent="Rank issuers with consistent earnings beats and lower surprise volatility.",
            thesis="Repeated positive surprises may proxy for execution quality when surprise volatility is controlled.",
            use_only_for="Quality-of-beats research.",
            monitor="estimate-cycle crowding, accounting changes, and stale earnings histories.",
            caveat="Backward-looking consistency is not a forward catalyst by itself.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("consistency", 0.5, [_ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("surprise_mean_4q", "earnings_data", "surprise_mean_4q", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("surprise_std_8q", "earnings_data", "surprise_std_8q", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.35, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.5, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("risk", 0.15, [_ranking_factor("gap_atr", "market_data", "gap_atr", direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="overlay_earnings_risk_avoider",
        description=_ranking_description(
            intent="Prefer names away from near-term earnings event risk.",
            thesis="Earnings-day and near-event exposure should be separately controlled from alpha selection.",
            use_only_for="Risk overlay, blackout, or sizing control research.",
            monitor="calendar freshness, future timestamp leakage, gap risk, and liquidity.",
            caveat="This deliberately avoids some catalysts and is not a return-seeking rank.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("event_distance", 0.45, [_ranking_factor("has_upcoming_earnings", "earnings_data", "has_upcoming_earnings", weight=0.35, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("is_earnings_day", "earnings_data", "is_earnings_day", weight=0.35, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("days_until_next_earnings", "earnings_data", "days_until_next_earnings", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.25, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
                _ranking_group("low_vol", 0.3, [_ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_high_dispersion_contrarian",
        description=_ranking_description(
            intent="Rank high-disagreement names with value and quality overlays.",
            thesis="High target dispersion may identify misunderstood securities when cheapness and quality are present.",
            use_only_for="Contrarian research with diversified baskets.",
            monitor="thesis risk, dispersion persistence, coverage bias, and drawdown.",
            caveat="Uncertainty is not edge; this requires the strongest validation.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("disagreement", 0.35, [_ranking_factor("disp_z", "price_target_data", "disp_z", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("disp_norm", "price_target_data", "disp_norm", weight=0.5, transforms=_winsorized_zscore())]),
                _ranking_group("value", 0.35, [_ranking_factor("price_to_book", "finance_data", "price_to_book", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_sales", "finance_data", "price_to_sales", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.2, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", transforms=_percentile_rank())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="diagnostic_consensus_confidence",
        description=_ranking_description(
            intent="Score analyst coverage quality and low target dispersion as a data-confidence diagnostic.",
            thesis="More coverage and lower dispersion can improve interpretability of analyst-driven ranks.",
            use_only_for="Data-confidence filtering or diagnostic reporting.",
            monitor="large-cap bias, stale targets, broker corrections, and sector coverage gaps.",
            caveat="Coverage quality is not alpha and should not drive selection alone.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("coverage", 0.35, [_ranking_factor("tp_cnt_est", "price_target_data", "tp_cnt_est", transforms=_log_percentile_rank())]),
                _ranking_group("agreement", 0.35, [_ranking_factor("disp_abs", "price_target_data", "disp_abs", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("disp_std_norm", "price_target_data", "disp_std_norm", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.2, [_ranking_factor("return_on_assets", "finance_data", "return_on_assets", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="overlay_liquidity_stress_avoider",
        description=_ranking_description(
            intent="Prefer names with better tradability and lower liquidity stress.",
            thesis="Execution survivability should be a first-class overlay for ranking-driven portfolios.",
            use_only_for="Liquidity gate, sizing overlay, or capacity diagnostics.",
            monitor="ADV, Amihud stress, halt/zero-volume handling, and exit days.",
            caveat="Tradability protects execution but does not prove return edge.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("liquidity", 0.6, [_ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("amihud_z_252d", "market_data", "amihud_z_252d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("dollar_volume_z_252d", "market_data", "dollar_volume_z_252d", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.2, transforms=_log_percentile_rank())]),
                _ranking_group("risk", 0.25, [_ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("size", 0.15, [_ranking_factor("market_cap", "finance_data", "market_cap", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="diagnostic_corporate_action_cleanliness",
        description=_ranking_description(
            intent="Rank away from rows likely contaminated by split or dividend event handling.",
            thesis="Corporate-action artifacts can fabricate false returns, volatility, breakouts, and support levels.",
            use_only_for="Data quality diagnostic or exclusion overlay.",
            monitor="split coefficients, ex-date handling, dividend completeness, and unexplained return outliers.",
            caveat="This is a QA overlay, not a security-selection alpha.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("corporate_action_flags", 0.4, [_ranking_factor("is_split_day", "market_data", "is_split_day", weight=0.55, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("is_dividend_day", "market_data", "is_dividend_day", weight=0.45, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
                _ranking_group("liquidity", 0.3, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
                _ranking_group("price_risk", 0.3, [_ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.5, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("true_range", "market_data", "true_range", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_regime_gated_quality_momentum",
        description=_ranking_description(
            intent="Rank liquid quality momentum candidates for use behind an external regime gate.",
            thesis="Momentum is more durable when it is supported by issuer quality, liquidity, and lower fragility.",
            use_only_for="Research ranking when strategy-level regime gates control activation.",
            monitor="regime gate state, beta attribution, momentum reversals, quality drift, and liquidity buckets.",
            caveat="Regime state is not scored here because regime tables are date-level, not issuer-level ranking factors.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("momentum", 0.35, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("return_60d", "market_data", "return_60d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("quality", 0.35, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.34, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.33, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.33, transforms=_winsorized_zscore())]),
                _ranking_group("risk_liquidity", 0.3, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.35, transforms=_log_percentile_rank()), _ranking_factor("vol_60d", "market_data", "vol_60d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("amihud_z_252d", "market_data", "amihud_z_252d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.15, direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_analyst_earnings_confirmation",
        description=_ranking_description(
            intent="Rank analyst revision momentum only when earnings consistency and market confirmation agree.",
            thesis="Revisions are more useful when repeated earnings execution confirms the direction of analyst changes.",
            use_only_for="Research screens after point-in-time earnings and target timestamps are verified.",
            monitor="revision crowding, stale target observations, earnings release timing, and coverage bias.",
            caveat="Do not use as live alpha without strict decision-time alignment for earnings and analyst data.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("analyst_revision", 0.4, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("rev_ratio", "price_target_data", "rev_ratio", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.25, transforms=_winsorized_zscore())]),
                _ranking_group("earnings_confirmation", 0.25, [_ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("surprise_mean_4q", "earnings_data", "surprise_mean_4q", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("surprise_std_8q", "earnings_data", "surprise_std_8q", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("market_confirmation", 0.2, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.35, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_dispersion_fundamental_backstop",
        description=_ranking_description(
            intent="Rank analyst-dispersion collapse candidates with earnings, balance-sheet, and trend backstops.",
            thesis="Consensus formation is more credible when shrinking dispersion is supported by coverage quality and issuer stability.",
            use_only_for="Analyst-dispersion research and post-catalyst watchlists.",
            monitor="stale analyst panels, thin coverage, dispersion re-widening, and earnings instability.",
            caveat="Dispersion collapse can reflect analyst capitulation after price movement rather than forward edge.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("dispersion_collapse", 0.4, [_ranking_factor("disp_z", "price_target_data", "disp_z", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("disp_norm_change_30d", "price_target_data", "disp_norm_change_30d", weight=0.4, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("disp_std_norm", "price_target_data", "disp_std_norm", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("fundamental_backstop", 0.25, [_ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("surprise_std_8q", "earnings_data", "surprise_std_8q", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.25, transforms=_percentile_rank()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("confirmation", 0.2, [_ranking_factor("tp_cnt_est", "price_target_data", "tp_cnt_est", weight=0.35, transforms=_log_percentile_rank()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.35, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_quiet_compounder_low_hype",
        description=_ranking_description(
            intent="Rank quality compounders with stable earnings, compressed volatility, and muted analyst hype.",
            thesis="Lower-noise compounders may be easier to own before revisions and target changes become crowded.",
            use_only_for="Lower-turnover compounder research and pre-crowding watchlists.",
            monitor="sector concentration, stale fundamentals, volatility regime change, and revision intensity.",
            caveat="Low hype is a proxy and can also mean neglect for good reason.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("issuer_quality", 0.35, [_ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.4, transforms=_percentile_rank())]),
                _ranking_group("earnings_stability", 0.25, [_ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("surprise_std_8q", "earnings_data", "surprise_std_8q", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("surprise_mean_4q", "earnings_data", "surprise_mean_4q", weight=0.25, transforms=_winsorized_zscore())]),
                _ranking_group("quiet_market", 0.25, [_ranking_factor("vol_60d", "market_data", "vol_60d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("range_20", "market_data", "range_20", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("bb_width_20d", "market_data", "bb_width_20d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.2, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("low_hype", 0.15, [_ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("disp_norm", "price_target_data", "disp_norm", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.3, transforms=_abs_inverse_minmax())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_quality_value_trend_sanity",
        description=_ranking_description(
            intent="Rank cheap names only when quality, balance-sheet, and trend sanity checks are present.",
            thesis="Value is more investable when the issuer is not financially broken and price action is not deteriorating.",
            use_only_for="Value research after invalid denominator and sector-bias diagnostics.",
            monitor="negative denominators, value traps, sector concentration, and trend breakdowns.",
            caveat="Valuation levels are accounting-lagged and require point-in-time statement controls.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("valuation", 0.35, [_ranking_factor("pe_ratio", "finance_data", "pe_ratio", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("ev_to_ebitda", "finance_data", "ev_to_ebitda", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("ev_to_sales", "finance_data", "ev_to_sales", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_free_cash_flow", "finance_data", "price_to_free_cash_flow", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("quality_balance", 0.3, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.3, transforms=_percentile_rank()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("trend_sanity", 0.2, [_ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.4, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("sma_50_gt_sma_200", "market_data", "sma_50_gt_sma_200", weight=0.25, transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="overlay_cross_domain_capacity_liquid_stability",
        description=_ranking_description(
            intent="Rank names by institutional tradability, stability, and balance-sheet support.",
            thesis="Capacity and exit quality should be explicit before ranking ideas become investable.",
            use_only_for="Sizing, capacity, and risk-control overlays for ranking-driven portfolios.",
            monitor="ADV participation, Amihud stress, liquidity-stress drift, volatility spikes, and market-cap buckets.",
            caveat="This overlay improves implementability but is not an independent return signal.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("capacity_liquidity", 0.45, [_ranking_factor("market_cap", "finance_data", "market_cap", weight=0.25, transforms=_log_percentile_rank()), _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.3, transforms=_log_percentile_rank()), _ranking_factor("amihud_20d", "market_data", "amihud_20d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.2, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("stability", 0.3, [_ranking_factor("vol_60d", "market_data", "vol_60d", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.35, transforms=_winsorized_zscore())]),
                _ranking_group("balance_quality", 0.25, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.35, transforms=_percentile_rank()), _ranking_factor("cash_ratio", "finance_data", "cash_ratio", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.35, transforms=_winsorized_zscore())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_contract_momentum_quality",
        description=_ranking_description(
            intent="Rank government-contract momentum only when financial sanity and market liquidity support it.",
            thesis="Procurement activity is more useful when issuer mapping is clean, balance sheets are sane, and controversy signals are controlled.",
            use_only_for="Government-signal research sleeves after issuer mapping and event timestamp audits.",
            monitor="contract feed freshness, mapping quality, protests, terminations, cancellations, and sector concentration.",
            caveat="Government contract activity does not guarantee shareholder value and is sparse across the broader universe.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("contract_tailwind", 0.35, [_ranking_factor("contract_award_count_90d", "government_signal_issuer_daily", "contract_award_count_90d", weight=0.3, transforms=_percentile_rank()), _ranking_factor("contract_obligation_delta_usd_90d", "government_signal_issuer_daily", "contract_obligation_delta_usd_90d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("contract_outlay_delta_usd_90d", "government_signal_issuer_daily", "contract_outlay_delta_usd_90d", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("contract_unique_awarding_agencies_90d", "government_signal_issuer_daily", "contract_unique_awarding_agencies_90d", weight=0.15, transforms=_percentile_rank())]),
                _ranking_group("controversy_penalty", 0.15, [_ranking_factor("contract_protest_count_90d", "government_signal_issuer_daily", "contract_protest_count_90d", weight=0.4, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("contract_termination_count_90d", "government_signal_issuer_daily", "contract_termination_count_90d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("contract_cancellation_count_90d", "government_signal_issuer_daily", "contract_cancellation_count_90d", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("financial_sanity", 0.25, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.35, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("free_cash_flow", "finance_data", "free_cash_flow", weight=0.15, transforms=_winsorized_zscore())]),
                _ranking_group("market_confirmation", 0.25, [_ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.4, transforms=_log_percentile_rank()), _ranking_factor("market_cap", "finance_data", "market_cap", weight=0.25, transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_policy_spend_inflection",
        description=_ranking_description(
            intent="Rank policy-spend inflection candidates with analyst and cash-flow confirmation.",
            thesis="Rising contract activity is more credible when analysts and cash generation begin to confirm the inflection.",
            use_only_for="Specialist policy-spend research after government data freshness checks.",
            monitor="award-to-revenue conversion, contract modifications, feed latency, revision fade, and liquidity.",
            caveat="Government-signal sparsity can bias the rank toward a narrow contractor universe.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("policy_spend", 0.35, [_ranking_factor("contract_award_count_30d", "government_signal_issuer_daily", "contract_award_count_30d", weight=0.25, transforms=_percentile_rank()), _ranking_factor("contract_award_count_90d", "government_signal_issuer_daily", "contract_award_count_90d", weight=0.2, transforms=_percentile_rank()), _ranking_factor("contract_obligation_delta_usd_30d", "government_signal_issuer_daily", "contract_obligation_delta_usd_30d", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("contract_obligation_delta_usd_90d", "government_signal_issuer_daily", "contract_obligation_delta_usd_90d", weight=0.25, transforms=_winsorized_zscore())]),
                _ranking_group("analyst_confirmation", 0.25, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("rev_ratio", "price_target_data", "rev_ratio", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_slope_90d", "price_target_data", "tp_mean_slope_90d", weight=0.35, transforms=_winsorized_zscore())]),
                _ranking_group("cash_quality", 0.25, [_ranking_factor("free_cash_flow", "finance_data", "free_cash_flow", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.35, transforms=_percentile_rank())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quiver_alt_data_confirmation",
        description=_ranking_description(
            intent="Rank issuers where independent Quiver contract, insider, sponsorship, patent, and attention signals confirm one another.",
            thesis="Alternative-data confirmation is more credible when procurement, insider accumulation, institutions, and innovation all point the same way.",
            use_only_for="Research watchlists and validation studies using existing Quiver Gold data.",
            monitor="Quiver feed lag, issuer mapping quality, sparse coverage, WSB crowding, and factor overlap.",
            caveat="Quiver fields are lagged and proxy-derived; this is not a live trading approval or recommendation.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "contract_momentum",
                    0.35,
                    [
                        _ranking_factor("quiver_contract_award_count_90d", "quiver_government_contracts_daily", "award_count_90d", weight=0.35, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_award_amount_90d", "quiver_government_contracts_daily", "award_amount_90d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_large_award_flag_90d", "quiver_government_contracts_daily", "large_award_flag_90d", weight=0.20, transforms=_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "insider_accumulation",
                    0.25,
                    [
                        _ranking_factor("quiver_insider_buy_count_30d", "quiver_insider_trading_daily", "buy_count_30d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_notional_proxy_90d", "quiver_insider_trading_daily", "notional_proxy_90d", weight=0.55, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "institutional_sponsorship",
                    0.20,
                    [
                        _ranking_factor("quiver_institutional_breadth_90d", "quiver_institutional_holding_changes_daily", "breadth_90d", weight=0.35, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_institutional_net_change_pct_90d", "quiver_institutional_holding_changes_daily", "net_change_pct_90d", weight=0.40, transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_institutional_held_normalized_90d", "quiver_institutional_holding_changes_daily", "held_normalized_90d", weight=0.25, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "patent_persistence",
                    0.10,
                    [
                        _ranking_factor("quiver_patent_count_90d", "quiver_patents_daily", "patent_count_90d", weight=0.65, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_patent_active_days_90d", "quiver_patents_daily", "active_days_90d", weight=0.35, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "wsb_attention",
                    0.05,
                    [
                        _ranking_factor("quiver_wsb_mentions_30d", "quiver_wall_street_bets_daily", "mentions_30d", weight=0.6, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_wsb_active_days_30d", "quiver_wall_street_bets_daily", "active_days_30d", weight=0.4, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "controversy_penalty",
                    0.05,
                    [
                        _ranking_factor("quiver_political_sale_count_30d", "quiver_political_trading_daily", "sale_count_30d", weight=0.45, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_insider_sell_count_30d", "quiver_insider_trading_daily", "sell_count_30d", weight=0.55, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quiver_contract_quality",
        description=_ranking_description(
            intent="Rank government-contract tailwinds with financial sanity and liquidity constraints.",
            thesis="Contract awards matter more when the issuer has usable liquidity and balance-sheet support.",
            use_only_for="Government contract research and procurement event watchlists.",
            monitor="award latency, one-off large awards, low-quality issuers, and liquidity stress.",
            caveat="Contract award amount is not revenue recognition and may be delayed or proxy-derived.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "contract_tailwind",
                    0.45,
                    [
                        _ranking_factor("quiver_contract_award_count_30d", "quiver_government_contracts_daily", "award_count_30d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_award_count_90d", "quiver_government_contracts_daily", "award_count_90d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_award_amount_90d", "quiver_government_contracts_daily", "award_amount_90d", weight=0.35, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_large_award_flag_90d", "quiver_government_contracts_daily", "large_award_flag_90d", weight=0.15, transforms=_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "contract_controversy_penalty",
                    0.15,
                    [
                        _ranking_factor("quiver_political_sale_count_90d", "quiver_political_trading_daily", "sale_count_90d", weight=0.55, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_wsb_mentions_90d", "quiver_wall_street_bets_daily", "mentions_90d", weight=0.45, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "financial_sanity",
                    0.25,
                    [
                        _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.30, transforms=_percentile_rank()),
                        _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("free_cash_flow", "finance_data", "free_cash_flow", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.20, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "liquidity",
                    0.15,
                    [
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.65, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quiver_insider_accumulation",
        description=_ranking_description(
            intent="Rank insider accumulation with quality, balance-sheet, trend, and liquidity support.",
            thesis="Insider buying is cleaner when selling pressure is muted and the issuer is financially usable.",
            use_only_for="Research watchlists after insider reporting lag and issuer mapping checks.",
            monitor="filing lag, cluster buys, sell pressure, liquidity capacity, and post-event drift.",
            caveat="Insider notional is a proxy and should not be treated as verified economic exposure.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "insider_buys_notional",
                    0.45,
                    [
                        _ranking_factor("quiver_insider_buy_count_30d", "quiver_insider_trading_daily", "buy_count_30d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_buy_count_90d", "quiver_insider_trading_daily", "buy_count_90d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_notional_proxy_30d", "quiver_insider_trading_daily", "notional_proxy_30d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_notional_proxy_90d", "quiver_insider_trading_daily", "notional_proxy_90d", weight=0.25, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "insider_sell_penalty",
                    0.10,
                    [
                        _ranking_factor("quiver_insider_sell_count_30d", "quiver_insider_trading_daily", "sell_count_30d", weight=0.55, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_insider_sell_count_90d", "quiver_insider_trading_daily", "sell_count_90d", weight=0.45, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "quality_balance",
                    0.20,
                    [
                        _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.35, transforms=_percentile_rank()),
                        _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.35, transforms=_winsorized_zscore()),
                        _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.30, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "trend_liquidity",
                    0.25,
                    [
                        _ranking_factor("return_20d", "market_data", "return_20d", weight=0.30, transforms=_winsorized_zscore()),
                        _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.30, transforms=_winsorized_zscore()),
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.40, transforms=_log_percentile_rank()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quiver_political_contract_convergence",
        description=_ranking_description(
            intent="Rank names where political trading accumulation and government contracts converge.",
            thesis="Political accumulation is more defensible when contract activity independently confirms the same issuer.",
            use_only_for="Specialist research queues after political-reporting lag and data-source mapping review.",
            monitor="late filings, political activity gaps, contract feed lag, WSB crowding, and committee/breadth proxies.",
            caveat="Political trades and contract awards are lagged public disclosures and can be proxy-derived.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "political_accumulation",
                    0.25,
                    [
                        _ranking_factor("quiver_political_purchase_count_30d", "quiver_political_trading_daily", "purchase_count_30d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_political_purchase_count_90d", "quiver_political_trading_daily", "purchase_count_90d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_political_net_amount_proxy_30d", "quiver_political_trading_daily", "net_amount_proxy_30d", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_political_net_amount_proxy_90d", "quiver_political_trading_daily", "net_amount_proxy_90d", weight=0.25, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "contract_confirmation",
                    0.35,
                    [
                        _ranking_factor("quiver_contract_award_count_90d", "quiver_government_contracts_daily", "award_count_90d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_award_amount_90d", "quiver_government_contracts_daily", "award_amount_90d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_contract_large_award_flag_90d", "quiver_government_contracts_daily", "large_award_flag_90d", weight=0.25, transforms=_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "breadth_committee_context",
                    0.15,
                    [
                        _ranking_factor("quiver_political_senate_count_90d", "quiver_political_trading_daily", "senate_count_90d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_political_house_count_90d", "quiver_political_trading_daily", "house_count_90d", weight=0.25, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_congress_holding_count_90d", "quiver_congress_holdings_daily", "holding_count_90d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_congress_holding_active_days_90d", "quiver_congress_holdings_daily", "active_days_90d", weight=0.20, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "delay_controversy_penalty",
                    0.15,
                    [
                        _ranking_factor("quiver_political_sale_count_30d", "quiver_political_trading_daily", "sale_count_30d", weight=0.45, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_political_sale_count_90d", "quiver_political_trading_daily", "sale_count_90d", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_wsb_mentions_30d", "quiver_wall_street_bets_daily", "mentions_30d", weight=0.20, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "liquidity",
                    0.10,
                    [
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.65, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quiver_quiet_sponsorship",
        description=_ranking_description(
            intent="Rank institutional and insider sponsorship while preferring low retail-message-board attention.",
            thesis="Quiet sponsorship can surface names accumulating support before WSB attention creates crowding risk.",
            use_only_for="Research watchlists and low-hype sponsorship diagnostics.",
            monitor="WSB mention spikes, holdings-report lag, institutional churn, and liquidity drift.",
            caveat="Institutional holdings are lagged and low WSB attention can also indicate lack of interest.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "institutional_accumulation",
                    0.35,
                    [
                        _ranking_factor("quiver_institutional_breadth_90d", "quiver_institutional_holding_changes_daily", "breadth_90d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_institutional_net_change_pct_90d", "quiver_institutional_holding_changes_daily", "net_change_pct_90d", weight=0.45, transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_institutional_held_normalized_90d", "quiver_institutional_holding_changes_daily", "held_normalized_90d", weight=0.25, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "insider_confirmation",
                    0.20,
                    [
                        _ranking_factor("quiver_insider_buy_count_90d", "quiver_insider_trading_daily", "buy_count_90d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_notional_proxy_90d", "quiver_insider_trading_daily", "notional_proxy_90d", weight=0.55, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "low_wsb_attention",
                    0.20,
                    [
                        _ranking_factor("quiver_wsb_mentions_30d", "quiver_wall_street_bets_daily", "mentions_30d", weight=0.45, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_wsb_mentions_90d", "quiver_wall_street_bets_daily", "mentions_90d", weight=0.35, direction="asc", transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_wsb_active_days_90d", "quiver_wall_street_bets_daily", "active_days_90d", weight=0.20, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "quality_liquidity",
                    0.25,
                    [
                        _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.25, transforms=_percentile_rank()),
                        _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.20, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="diagnostic_quiver_crowding_risk",
        description=_ranking_description(
            intent="Rank alternative-data crowding and liquidity fragility as a diagnostic risk surface.",
            thesis="High WSB attention, political headlines, insider event intensity, liquidity stress, and volatility can identify crowded names.",
            use_only_for="Risk diagnostics, quarantine review, and research triage.",
            monitor="WSB spikes, headline concentration, liquidity stress, gap risk, and false positives in mega-cap names.",
            caveat="This is a crowding-risk rank, not a long candidate rank.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "wsb_attention",
                    0.35,
                    [
                        _ranking_factor("quiver_wsb_mentions_30d", "quiver_wall_street_bets_daily", "mentions_30d", weight=0.40, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_wsb_mentions_90d", "quiver_wall_street_bets_daily", "mentions_90d", weight=0.35, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_wsb_active_days_30d", "quiver_wall_street_bets_daily", "active_days_30d", weight=0.25, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "political_headline_activity",
                    0.20,
                    [
                        _ranking_factor("quiver_political_purchase_count_30d", "quiver_political_trading_daily", "purchase_count_30d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_political_sale_count_30d", "quiver_political_trading_daily", "sale_count_30d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_political_senate_count_30d", "quiver_political_trading_daily", "senate_count_30d", weight=0.20, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_political_house_count_30d", "quiver_political_trading_daily", "house_count_30d", weight=0.20, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "insider_event_intensity",
                    0.15,
                    [
                        _ranking_factor("quiver_insider_buy_count_30d", "quiver_insider_trading_daily", "buy_count_30d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_sell_count_30d", "quiver_insider_trading_daily", "sell_count_30d", weight=0.35, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_notional_proxy_30d", "quiver_insider_trading_daily", "notional_proxy_30d", weight=0.20, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "liquidity_fragility",
                    0.20,
                    [
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.45, transforms=_winsorized_zscore()),
                        _ranking_factor("amihud_z_252d", "market_data", "amihud_z_252d", weight=0.35, transforms=_winsorized_zscore()),
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.20, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "volatility_gap_risk",
                    0.10,
                    [
                        _ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.55, transforms=_winsorized_zscore()),
                        _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.45, transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_quiver_innovation_sponsorship",
        description=_ranking_description(
            intent="Rank patent activity that is confirmed by institutional sponsorship, insider buying, quality, and trend.",
            thesis="Innovation signals are cleaner when ownership and operating quality support the patent activity.",
            use_only_for="Research watchlists and innovation-sponsorship validation.",
            monitor="patent feed lag, patent clustering, institutional delay, insider confirmation, and liquidity stress.",
            caveat="Patent counts are activity proxies and do not measure patent quality or monetization.",
        ),
        config=_ranking_schema(
            [
                _ranking_group(
                    "patent_activity",
                    0.30,
                    [
                        _ranking_factor("quiver_patent_count_30d", "quiver_patents_daily", "patent_count_30d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_patent_count_90d", "quiver_patents_daily", "patent_count_90d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_patent_active_days_90d", "quiver_patents_daily", "active_days_90d", weight=0.25, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "institutional_sponsorship",
                    0.25,
                    [
                        _ranking_factor("quiver_institutional_breadth_90d", "quiver_institutional_holding_changes_daily", "breadth_90d", weight=0.30, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_institutional_net_change_pct_90d", "quiver_institutional_holding_changes_daily", "net_change_pct_90d", weight=0.45, transforms=_winsorized_zscore()),
                        _ranking_factor("quiver_institutional_held_normalized_90d", "quiver_institutional_holding_changes_daily", "held_normalized_90d", weight=0.25, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "insider_confirmation",
                    0.15,
                    [
                        _ranking_factor("quiver_insider_buy_count_90d", "quiver_insider_trading_daily", "buy_count_90d", weight=0.45, transforms=_log_percentile_rank()),
                        _ranking_factor("quiver_insider_notional_proxy_90d", "quiver_insider_trading_daily", "notional_proxy_90d", weight=0.55, transforms=_log_percentile_rank()),
                    ],
                ),
                _ranking_group(
                    "quality_trend",
                    0.20,
                    [
                        _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.25, transforms=_percentile_rank()),
                        _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("return_60d", "market_data", "return_60d", weight=0.25, transforms=_winsorized_zscore()),
                        _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.25, transforms=_winsorized_zscore()),
                    ],
                ),
                _ranking_group(
                    "liquidity",
                    0.10,
                    [
                        _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.70, transforms=_log_percentile_rank()),
                        _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.30, direction="asc", transforms=_winsorized_zscore()),
                    ],
                ),
            ],
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_earnings_drift_macro_clearance",
        description=_ranking_description(
            intent="Rank post-earnings drift candidates for use only when macro and event gates are clear.",
            thesis="Positive earnings behavior is more actionable when revisions and price follow-through confirm it.",
            use_only_for="Post-earnings research with external macro-event and blackout gates.",
            monitor="earnings timestamp alignment, revision fade, next earnings proximity, gap reversals, and market regime.",
            caveat="Macro clearance is handled outside this issuer-level ranking schema.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("earnings_drift", 0.35, [_ranking_factor("surprise_pct", "earnings_data", "surprise_pct", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("surprise_mean_4q", "earnings_data", "surprise_mean_4q", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("days_since_earnings", "earnings_data", "days_since_earnings", weight=0.2, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("analyst_support", 0.25, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.4, transforms=_winsorized_zscore())]),
                _ranking_group("market_follow_through", 0.25, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.35, transforms=_winsorized_zscore())]),
                _ranking_group("risk_liquidity", 0.15, [_ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.45, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.55, transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_vol_compression_before_catalyst",
        description=_ranking_description(
            intent="Rank volatility-compression candidates with upcoming catalyst and analyst support.",
            thesis="Compression is more interesting when a near catalyst and positive revisions can unlock expansion.",
            use_only_for="Catalyst watchlists with external earnings-window and regime gates.",
            monitor="earnings date drift, false breakouts, stale revisions, volume expansion, and liquidity.",
            caveat="Ranking cannot express the desired catalyst window bounds; gate those in strategy configuration.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("compression", 0.3, [_ranking_factor("range_20", "market_data", "range_20", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("bb_width_20d", "market_data", "bb_width_20d", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("compression_score", "market_data", "compression_score", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("catalyst_context", 0.2, [_ranking_factor("has_upcoming_earnings", "earnings_data", "has_upcoming_earnings", weight=0.4, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("days_until_next_earnings", "earnings_data", "days_until_next_earnings", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("surprise_std_8q", "earnings_data", "surprise_std_8q", weight=0.35, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("analyst_support", 0.2, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("disp_norm", "price_target_data", "disp_norm", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("expansion_confirmation", 0.2, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.4, transforms=_winsorized_zscore()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_cross_domain_target_dislocation_stability",
        description=_ranking_description(
            intent="Rank target-price dislocation candidates only when analyst support and price stabilization agree.",
            thesis="Oversold names with positive target support need liquidity and stabilization to avoid falling-knife behavior.",
            use_only_for="Mean-reversion research and watchlists with explicit execution controls.",
            monitor="target staleness, dispersion expansion, support failure, liquidity stress, and downgrade risk.",
            caveat="This approximates target dislocation; the ranking schema does not compute target upside directly.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("analyst_support", 0.3, [_ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("disp_norm_change_30d", "price_target_data", "disp_norm_change_30d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("disp_norm", "price_target_data", "disp_norm", weight=0.2, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("price_dislocation", 0.25, [_ranking_factor("return_5d", "market_data", "return_5d", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("position_in_20d_range", "market_data", "position_in_20d_range", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("stabilization", 0.25, [_ranking_factor("sr_in_support_1_zone", "market_data", "sr_in_support_1_zone", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("sr_support_1_strength", "market_data", "sr_support_1_strength", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.2, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="overlay_cross_domain_defensive_balance_sheet_risk_off",
        description=_ranking_description(
            intent="Rank defensive balance-sheet survivors for use during externally gated risk-off regimes.",
            thesis="In fragile markets, low leverage, liquidity ratios, low volatility, and earnings stability matter more than raw upside.",
            use_only_for="Risk-off overlays and defensive sleeve research with strategy-level regime activation.",
            monitor="credit stress, defensive-sector concentration, liquidity stress, earnings stability, and dividend traps.",
            caveat="This is a defensive overlay; regime activation is outside the issuer-level ranking schema.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("balance_sheet", 0.4, [_ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("quick_ratio", "finance_data", "quick_ratio", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("cash_ratio", "finance_data", "cash_ratio", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("quality_income", 0.2, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.4, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("dividend_yield", "finance_data", "dividend_yield", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("market_defense", 0.25, [_ranking_factor("vol_60d", "market_data", "vol_60d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("liquidity_stress_score", "market_data", "liquidity_stress_score", weight=0.2, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("event_liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.6, transforms=_log_percentile_rank()), _ranking_factor("is_dividend_day", "market_data", "is_dividend_day", weight=0.2, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("is_split_day", "market_data", "is_split_day", weight=0.2, direction="asc", transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
            ]
        ),
    ),
)

RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_broken_growth_improving_internals",
        description=_ranking_description(
            intent="Approximate broken-growth names with improving internals using available executable factors.",
            thesis="A large drawdown can be worth researching when analyst revisions, profitability, and cash generation improve.",
            use_only_for="Research triage where revenue slope and EBITDA margin deltas are not yet available as ranking factors.",
            monitor="drawdown severity, analyst revision breadth, dispersion narrowing, free-cash-flow quality, and liquidity.",
            caveat="Revenue YoY, revenue slope, and EBITDA margin stabilization are proxied, not directly measured.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("broken_price", 0.2, [_ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.7, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("return_60d", "market_data", "return_60d", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("internal_quality_proxy", 0.3, [_ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("free_cash_flow", "finance_data", "free_cash_flow", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.25, transforms=_percentile_rank())]),
                _ranking_group("analyst_improvement", 0.35, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("disp_norm_change_30d", "price_target_data", "disp_norm_change_30d", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_quiet_compounders_pre_rerating",
        description=_ranking_description(
            intent="Approximate quiet compounders with low volatility, consistent fundamentals, and low analyst hype.",
            thesis="Low-noise quality names can re-rate when consistency persists before target changes become crowded.",
            use_only_for="Long-horizon compounder research and pre-rerating watchlists.",
            monitor="volatility compression, range compression, earnings surprise volatility, revision intensity, and coverage drift.",
            caveat="Revenue-growth stability and 90d target-change neutrality are approximated with available fields.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("quiet_price", 0.25, [_ranking_factor("vol_60d", "market_data", "vol_60d", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("range_20", "market_data", "range_20", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("bb_width_20d", "market_data", "bb_width_20d", weight=0.25, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.15, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("financial_consistency_proxy", 0.4, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.25, transforms=_percentile_rank()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("beat_rate_8q", "earnings_data", "beat_rate_8q", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("surprise_std_8q", "earnings_data", "surprise_std_8q", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("low_hype", 0.2, [_ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.35, transforms=_abs_inverse_minmax()), _ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("disp_norm", "price_target_data", "disp_norm", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_analyst_dispersion_collapse",
        description=_ranking_description(
            intent="Rank analyst-dispersion collapse candidates with positive trend confirmation.",
            thesis="A narrowing target range after high disagreement can mark consensus formation when price confirms.",
            use_only_for="Analyst-dispersion event research and watchlist prioritization.",
            monitor="stale target updates, coverage count, dispersion reversals, and trend confirmation decay.",
            caveat="Dispersion collapse is a catalyst proxy, not a standalone entry signal.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("collapse_event", 0.45, [_ranking_factor("disp_z", "price_target_data", "disp_z", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("disp_norm_change_30d", "price_target_data", "disp_norm_change_30d", weight=0.4, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("disp_std_norm", "price_target_data", "disp_std_norm", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("confirmation", 0.25, [_ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.4, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.25, transforms=_winsorized_zscore())]),
                _ranking_group("coverage_quality", 0.2, [_ranking_factor("tp_cnt_est", "price_target_data", "tp_cnt_est", transforms=_log_percentile_rank())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_earnings_growth_over_price_growth",
        description=_ranking_description(
            intent="Approximate earnings-growth-over-price-growth by rewarding earnings/cash-flow strength and penalizing recent price run-up.",
            thesis="Fundamental growth may be underappreciated when earnings proxies improve faster than recent price momentum.",
            use_only_for="Research until explicit 3y price CAGR and income-statement growth factors exist.",
            monitor="EPS quality, cash-flow quality, valuation traps, and stale or negative denominator effects.",
            caveat="This is a proxy; it does not compute price CAGR, EPS YoY, or net-income CAGR directly.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("earnings_growth_proxy", 0.35, [_ranking_factor("earnings_per_share", "finance_data", "earnings_per_share", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("free_cash_flow", "finance_data", "free_cash_flow", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("return_on_assets", "finance_data", "return_on_assets", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("return_on_equity", "finance_data", "return_on_equity", weight=0.25, transforms=_winsorized_zscore())]),
                _ranking_group("price_growth_penalty", 0.2, [_ranking_factor("return_60d", "market_data", "return_60d", weight=0.6, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("return_20d", "market_data", "return_20d", weight=0.4, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("valuation_support", 0.3, [_ranking_factor("pe_ratio", "finance_data", "pe_ratio", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_cash_flow", "finance_data", "price_to_cash_flow", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_free_cash_flow", "finance_data", "price_to_free_cash_flow", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_ai_augmented_deep_value_proxy",
        description=_ranking_description(
            intent="Rank deep-value candidates with trend and balance-sheet sanity checks for explanation workflows.",
            thesis="Cheap multiples are more useful when the name is not a falling knife and solvency/liquidity are acceptable.",
            use_only_for="Fact-grounded screener inputs for research narratives; explanations must cite computed fields only.",
            monitor="negative denominators, stale fundamentals, trend breaks, leverage, liquidity, and sector concentration.",
            caveat="Forward PE, debt-to-assets, and LLM judgment are not encoded in this ranking schema.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("value_composite", 0.4, [_ranking_factor("pe_ratio", "finance_data", "pe_ratio", weight=0.2, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("ev_to_sales", "finance_data", "ev_to_sales", weight=0.2, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("ev_to_ebitda", "finance_data", "ev_to_ebitda", weight=0.2, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_book", "finance_data", "price_to_book", weight=0.2, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("price_to_free_cash_flow", "finance_data", "price_to_free_cash_flow", weight=0.2, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("not_falling_knife", 0.25, [_ranking_factor("sma_50_gt_sma_200", "market_data", "sma_50_gt_sma_200", weight=0.35, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.35, transforms=_winsorized_zscore())]),
                _ranking_group("balance_sheet_sanity", 0.25, [_ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("current_ratio", "finance_data", "current_ratio", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.3, transforms=_percentile_rank())]),
                _ranking_group("liquidity", 0.1, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_earnings_overreaction_mean_reversion",
        description=_ranking_description(
            intent="Rank earnings overreaction candidates for mean-reversion research.",
            thesis="Large earnings gaps with volume confirmation can overextend and later mean-revert in liquid names.",
            use_only_for="Short-horizon tactical research with strict event and execution controls.",
            monitor="earnings timestamp quality, gap direction, volume spike, falling-knife losses, and holding period.",
            caveat="The schema ranks event stress; entry, target, and stop logic must be handled outside the preset.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("earnings_event", 0.2, [_ranking_factor("is_earnings_day", "earnings_data", "is_earnings_day", weight=0.45, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("surprise_pct", "earnings_data", "surprise_pct", weight=0.3, transforms=_abs_minmax()), _ranking_factor("days_since_earnings", "earnings_data", "days_since_earnings", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("overreaction", 0.3, [_ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("return_1d", "market_data", "return_1d", weight=0.35, transforms=_abs_minmax()), _ranking_factor("vol_20d", "market_data", "vol_20d", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("volume_confirmation", 0.2, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", transforms=_winsorized_zscore())]),
                _ranking_group("stabilization_anchor", 0.1, [_ranking_factor("sr_in_support_1_zone", "market_data", "sr_in_support_1_zone", weight=0.5, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("position_in_20d_range", "market_data", "position_in_20d_range", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_target_driven_momentum_continuation",
        description=_ranking_description(
            intent="Rank target-driven momentum continuation candidates with revision burst and trend confirmation.",
            thesis="Analyst target upgrades can reinforce price momentum when volume and liquidity confirm.",
            use_only_for="Two-to-four-week catalyst momentum research with explicit trend-break exits.",
            monitor="revision crowding, stale targets, earnings proximity, trend breaks, and turnover.",
            caveat="Pullback/breakout entry rules and exits are outside this ranking schema.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("revision_burst", 0.4, [_ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("rev_intensity", "price_target_data", "rev_intensity", weight=0.25, transforms=_winsorized_zscore()), _ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("rev_ratio", "price_target_data", "rev_ratio", weight=0.2, transforms=_winsorized_zscore())]),
                _ranking_group("trend_confirmation", 0.3, [_ranking_factor("return_20d", "market_data", "return_20d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("trend_50_200", "market_data", "trend_50_200", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
                _ranking_group("volume_confirmation", 0.15, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_volatility_compression_expansion",
        description=_ranking_description(
            intent="Rank volatility compression candidates that are beginning to expand through breakout confirmation.",
            thesis="Low range and narrow bands matter more when a 20d breakout and volume expansion appear together.",
            use_only_for="Long-only expansion research and watchlist ordering.",
            monitor="false breakouts, event gaps, stale volume, and regime sensitivity.",
            caveat="Compression and breakout ranking does not define position sizing or stop placement.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("compression", 0.3, [_ranking_factor("range_20", "market_data", "range_20", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("bb_width_20d", "market_data", "bb_width_20d", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("compression_score", "market_data", "compression_score", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("breakout_trigger", 0.3, [_ranking_factor("crosses_above_donchian_high_20d", "market_data", "crosses_above_donchian_high_20d", weight=0.45, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("above_donchian_high_20d", "market_data", "above_donchian_high_20d", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("dist_donchian_high_20d_atr", "market_data", "dist_donchian_high_20d_atr", weight=0.25, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("volume_expansion", 0.25, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.15, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_target_price_dislocation_mean_reversion",
        description=_ranking_description(
            intent="Approximate target-price dislocation mean reversion using positive target revisions and oversold price action.",
            thesis="Oversold names with non-bearish analyst revisions and controlled dispersion can rebound after dislocation.",
            use_only_for="Mean-reversion research until explicit target-upside factors are available.",
            monitor="target staleness, dispersion expansion, downgrade risk, capitulation volume, and stabilization.",
            caveat="Upside-to-target is not directly computed because ranking schemas cannot divide target price by current price.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("target_support_proxy", 0.3, [_ranking_factor("tp_mean_change_30d", "price_target_data", "tp_mean_change_30d", weight=0.35, transforms=_winsorized_zscore()), _ranking_factor("rev_net", "price_target_data", "rev_net", weight=0.3, transforms=_winsorized_zscore()), _ranking_factor("rev_ratio", "price_target_data", "rev_ratio", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("disp_norm_change_30d", "price_target_data", "disp_norm_change_30d", weight=0.15, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("price_dislocation", 0.3, [_ranking_factor("return_5d", "market_data", "return_5d", weight=0.4, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("position_in_20d_range", "market_data", "position_in_20d_range", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("drawdown_1y", "market_data", "drawdown_1y", weight=0.3, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("capitulation_or_stabilization", 0.2, [_ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.5, transforms=_winsorized_zscore()), _ranking_factor("above_sma_50", "market_data", "above_sma_50", weight=0.5, transforms=_coalesce_zero_percentile(), missing_policy="zero")]),
                _ranking_group("liquidity", 0.2, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", transforms=_log_percentile_rank())]),
            ]
        ),
    ),
    PresetConfiguration(
        family="rankingSchema",
        name="research_strategy_liquidity_vacuum_rebound",
        description=_ranking_description(
            intent="Rank liquidity-vacuum rebound candidates after sharp low-volume down moves.",
            thesis="A large down day on weak relative volume and wide range can create short-term rebound setups in liquid names.",
            use_only_for="Tactical rebound research with strict liquidity, slippage, and stop controls.",
            monitor="news catalysts, continued selling, spread widening, volume confirmation, and exit discipline.",
            caveat="The preset approximates volume/average-volume with volume_z_20d and does not encode exit targets.",
        ),
        config=_ranking_schema(
            [
                _ranking_group("vacuum_event", 0.35, [_ranking_factor("return_1d", "market_data", "return_1d", weight=0.35, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("volume_z_20d", "market_data", "volume_z_20d", weight=0.3, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("true_range", "market_data", "true_range", weight=0.2, transforms=_winsorized_zscore()), _ranking_factor("gap_atr", "market_data", "gap_atr", weight=0.15, transforms=_winsorized_zscore())]),
                _ranking_group("rebound_anchor", 0.2, [_ranking_factor("position_in_20d_range", "market_data", "position_in_20d_range", weight=0.4, direction="asc", transforms=_winsorized_zscore()), _ranking_factor("sr_in_support_1_zone", "market_data", "sr_in_support_1_zone", weight=0.3, transforms=_coalesce_zero_percentile(), missing_policy="zero"), _ranking_factor("sr_support_1_strength", "market_data", "sr_support_1_strength", weight=0.3, transforms=_winsorized_zscore())]),
                _ranking_group("quality_sanity", 0.15, [_ranking_factor("piotroski_f_score", "finance_data", "piotroski_f_score", weight=0.5, transforms=_percentile_rank()), _ranking_factor("debt_to_equity", "finance_data", "debt_to_equity", weight=0.5, direction="asc", transforms=_winsorized_zscore())]),
                _ranking_group("liquidity", 0.3, [_ranking_factor("dollar_volume_20d", "market_data", "dollar_volume_20d", weight=0.65, transforms=_log_percentile_rank()), _ranking_factor("amihud_z_252d", "market_data", "amihud_z_252d", weight=0.35, direction="asc", transforms=_winsorized_zscore())]),
            ]
        ),
    ),
)

# Only research strategies backed by the current gold-factor surface should flow
# through the normal rankingSchema provisioning path.
PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES: tuple[str, ...] = (
    "research_strategy_broken_growth_improving_internals",
    "research_strategy_quiet_compounders_pre_rerating",
    "research_strategy_analyst_dispersion_collapse",
    "research_strategy_ai_augmented_deep_value_proxy",
    "research_strategy_target_driven_momentum_continuation",
)

_PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAME_SET = frozenset(
    PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAMES
)

PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS: tuple[PresetConfiguration, ...] = tuple(
    preset
    for preset in RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS
    if preset.name in _PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESET_NAME_SET
)

PROVISIONED_RANKING_SCHEMA_PRESETS: tuple[PresetConfiguration, ...] = (
    *RANKING_SCHEMA_PRESETS,
    *PUBLISHED_RESEARCH_STRATEGY_RANKING_SCHEMA_PRESETS,
)

STRATEGY_PRESETS: tuple[PresetConfiguration, ...] = (
    PresetConfiguration(
        family="strategy",
        name="benchmark_spy_buy_hold",
        description="Long-only SPY buy-and-hold benchmark strategy for baseline backtest comparisons.",
        config={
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
        },
    ),
    PresetConfiguration(
        family="strategy",
        name="research_qullamaggie_qmom_breakout_long_strategy",
        description="Research-only long QMom breakout strategy composition using the broad liquid US universe.",
        config=_configured_strategy(
            universe="u01_us_liquid_core",
            ranking="research_qullamaggie_qmom_breakout",
            rebalance_policy="rp22_weekly_core_rotation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="weekly",
            top_n=25,
            lookback_window=90,
            holding_period=10,
        ),
        intended_use="research",
        thesis="Observe whether governed QMom breakout ranks retain useful next-cycle leadership in the broad liquid US pool.",
        what_to_monitor=("false breakouts", "rank decay", "turnover", "regime beta", "slippage"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_qullamaggie_qmom_capacity_long_strategy",
        description="Research-only long QMom breakout strategy composition for high-capacity liquidity validation.",
        config=_configured_strategy(
            universe="u02_us_high_capacity",
            ranking="research_qullamaggie_qmom_high_capacity_breakout",
            rebalance_policy="rp07_monthly_capacity_sensitive",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="monthly",
            top_n=30,
            lookback_window=90,
            holding_period=21,
        ),
        intended_use="research",
        thesis="Compare QMom breakout behavior when capacity and turnover are constrained before implementation review.",
        what_to_monitor=("ADV capacity", "rank monotonicity", "sector crowding", "drawdown", "cost sensitivity"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_runner_pre_breakout_coil_long_strategy",
        description="Research-only long runner pre-breakout coil strategy composition.",
        config=_configured_strategy(
            universe="u21_runner_pre_breakout_candidates",
            ranking="research_runner_pre_breakout_coil",
            rebalance_policy="rp21_daily_active_rotation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="daily",
            top_n=20,
            lookback_window=63,
            holding_period=5,
        ),
        intended_use="research",
        thesis="Observe whether near-pivot quiet bases create better watchlist candidates before a breakout appears.",
        what_to_monitor=("stale bases", "earnings gaps", "rank churn", "failed ignition", "liquidity stress"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_runner_day0_ignition_long_strategy",
        description="Research-only long runner day-zero ignition strategy composition.",
        config=_configured_strategy(
            universe="u01_us_liquid_core",
            ranking="research_runner_day0_ignition",
            rebalance_policy="rp21_daily_active_rotation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="daily",
            intrabar_conflict_policy="stop_first",
            top_n=20,
            lookback_window=63,
            holding_period=5,
        ),
        intended_use="research",
        thesis="Validate after-close ignition bars separately from pre-breakout candidates and day-one survivors.",
        what_to_monitor=("gap reversals", "late chase risk", "volume fade", "slippage", "offering or halt risk"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_runner_day1_survivor_long_strategy",
        description="Research-only long runner day-one survivor strategy composition.",
        config=_configured_strategy(
            universe="u01_us_liquid_core",
            ranking="research_runner_day1_survivor",
            rebalance_policy="rp22_weekly_core_rotation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_60",
            rebalance="weekly",
            top_n=25,
            lookback_window=63,
            holding_period=10,
        ),
        intended_use="research",
        thesis="Test whether breakouts that hold the pivot on the next bar have better follow-through than day-zero spikes.",
        what_to_monitor=("failed retests", "volume collapse", "rank decay", "drawdown", "turnover"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_quiver_alt_data_confirmation_strategy",
        description="Research-only monthly Quiver alternative-data confirmation strategy preset.",
        config=_configured_strategy(
            universe="u22_quiver_alt_data_research",
            ranking="research_quiver_alt_data_confirmation",
            rebalance_policy="rp10_monthly_research_agile",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="monthly",
            top_n=25,
            lookback_window=90,
            holding_period=21,
        ),
        intended_use="research",
        thesis="Observe whether independent Quiver alternative-data signals confirm stronger ranked watchlists.",
        what_to_monitor=("rank decay", "coverage", "Quiver lag", "WSB crowding", "turnover"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_quiver_contract_quality_strategy",
        description="Research-only weekly Quiver contract-quality event strategy preset.",
        config=_configured_strategy(
            universe="u23_quiver_high_liquidity_event_research",
            ranking="research_quiver_contract_quality",
            rebalance_policy="rp22_weekly_core_rotation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_60",
            rebalance="weekly",
            top_n=30,
            lookback_window=90,
            holding_period=10,
        ),
        intended_use="research",
        thesis="Validate whether Quiver contract award momentum remains useful after quality and liquidity sanity checks.",
        what_to_monitor=("award lag", "large-award one-offs", "quality failures", "rank decay"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_quiver_insider_accumulation_strategy",
        description="Research-only monthly Quiver insider-accumulation strategy preset.",
        config=_configured_strategy(
            universe="u22_quiver_alt_data_research",
            ranking="research_quiver_insider_accumulation",
            rebalance_policy="rp10_monthly_research_agile",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="monthly",
            top_n=25,
            lookback_window=90,
            holding_period=21,
        ),
        intended_use="research",
        thesis="Observe whether lagged insider-buy clusters add useful signal after sell-pressure and quality controls.",
        what_to_monitor=("filing lag", "sell clusters", "liquidity buckets", "rank turnover"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_quiver_political_contract_convergence_strategy",
        description="Research-only weekly Quiver political-contract convergence strategy preset.",
        config=_configured_strategy(
            universe="u23_quiver_high_liquidity_event_research",
            ranking="research_quiver_political_contract_convergence",
            rebalance_policy="rp22_weekly_core_rotation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_60",
            rebalance="weekly",
            top_n=30,
            lookback_window=90,
            holding_period=10,
        ),
        intended_use="research",
        thesis="Validate whether political accumulation plus contract confirmation improves research watchlist quality.",
        what_to_monitor=("political coverage gaps", "contract lag", "WSB spikes", "rank decay"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_quiver_quiet_sponsorship_strategy",
        description="Research-only quarterly Quiver quiet-sponsorship strategy preset.",
        config=_configured_strategy(
            universe="u22_quiver_alt_data_research",
            ranking="research_quiver_quiet_sponsorship",
            rebalance_policy="rp19_quarterly_model_validation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="quarterly",
            top_n=20,
            lookback_window=126,
            holding_period=63,
        ),
        intended_use="research",
        thesis="Observe whether institutional and insider sponsorship before retail attention is useful in slower validation windows.",
        what_to_monitor=("holdings lag", "WSB attention spikes", "sponsorship churn", "liquidity"),
    ),
    PresetConfiguration(
        family="strategy",
        name="diagnostic_quiver_crowding_risk_strategy",
        description="Diagnostic weekly Quiver crowding-risk rank strategy preset.",
        config=_configured_strategy(
            universe="u23_quiver_high_liquidity_event_research",
            ranking="diagnostic_quiver_crowding_risk",
            rebalance_policy="rp22_weekly_core_rotation",
            risk_policy="data_quality_quarantine",
            exit_policy="exit_research_rebalance_only",
            rebalance="weekly",
            intrabar_conflict_policy="stop_first",
            top_n=50,
            lookback_window=30,
            holding_period=5,
        ),
        intended_use="validation",
        thesis="Surface crowded or fragile names as a diagnostic risk rank without adding trading intent.",
        what_to_monitor=("WSB spikes", "liquidity stress", "gap risk", "data-quality quarantine"),
    ),
    PresetConfiguration(
        family="strategy",
        name="research_quiver_innovation_sponsorship_strategy",
        description="Research-only quarterly Quiver innovation-sponsorship strategy preset.",
        config=_configured_strategy(
            universe="u22_quiver_alt_data_research",
            ranking="research_quiver_innovation_sponsorship",
            rebalance_policy="rp19_quarterly_model_validation",
            risk_policy="research_observe_only",
            exit_policy="exit_research_rank_decay_40",
            rebalance="quarterly",
            top_n=25,
            lookback_window=126,
            holding_period=63,
        ),
        intended_use="research",
        thesis="Validate patent activity only when institutional sponsorship, insider support, and quality/trend agree.",
        what_to_monitor=("patent lag", "sponsorship confirmation", "innovation theme crowding", "liquidity"),
    ),
)

PRESETS_BY_FAMILY: dict[str, tuple[PresetConfiguration, ...]] = {
    "universe": UNIVERSE_PRESETS,
    "rankingSchema": PROVISIONED_RANKING_SCHEMA_PRESETS,
    "rebalancePolicy": REBALANCE_POLICY_PRESETS,
    "riskPolicy": RISK_POLICY_PRESETS,
    "exitRuleSet": EXIT_RULE_SET_PRESETS,
    "strategy": STRATEGY_PRESETS,
}


def iter_presets(families: Iterable[str] | None = None) -> tuple[PresetConfiguration, ...]:
    requested = tuple(families or PRESETS_BY_FAMILY)
    presets: list[PresetConfiguration] = []
    unknown = sorted(set(requested) - set(PRESETS_BY_FAMILY))
    if unknown:
        raise ValueError(f"Unknown preset configuration family: {', '.join(unknown)}")
    for family in requested:
        presets.extend(PRESETS_BY_FAMILY[family])
    return tuple(presets)
