from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class PresetConfiguration:
    family: str
    name: str
    description: str
    config: dict[str, Any]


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


DEVELOPED_MARKET_COUNTRIES = ["US", "CA", "GB", "JP", "DE", "FR", "CH", "NL", "SE", "AU"]
DEVELOPED_EX_US_COUNTRIES = ["CA", "GB", "DE", "FR", "NL", "CH", "SE", "JP", "AU", "SG", "HK"]
DECONCENTRATION_COUNTRIES = ["US", "CA", "GB", "DE", "FR", "NL", "CH", "JP", "AU"]
DEFENSIVE_SECTORS = ["Consumer Staples", "Health Care", "Utilities", "Industrials", "Financials"]
CYCLICAL_SECTORS = ["Industrials", "Financials", "Energy", "Materials", "Consumer Discretionary"]


UNIVERSE_PRESETS: tuple[PresetConfiguration, ...] = (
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
        name="ncb01_strategy_soft_freeze",
        description="Early strategy-level NAV drawdown circuit breaker that freezes new buys before forced de-risking.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=4.0,
            stop_loss_action="freeze_buys",
            cooldown_bars=1,
        ),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="ncb02_strategy_core_band",
        description="Default strategy-level NAV band with an 8% drawdown cut and 15% gain rebalance.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=8.0,
            stop_loss_action="reduce_exposure",
            stop_loss_reduction_pct=50.0,
            take_profit_threshold_pct=15.0,
            take_profit_action="rebalance_to_target",
            cooldown_bars=5,
        ),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="ncb03_strategy_pilot_band",
        description="Production-candidate pilot NAV band with tighter drawdown control and approval-gated re-entry.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=6.0,
            stop_loss_action="reduce_exposure",
            stop_loss_reduction_pct=50.0,
            take_profit_threshold_pct=12.0,
            take_profit_action="rebalance_to_target",
            cooldown_bars=5,
            require_approval=True,
        ),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="ncb04_strategy_defensive_band",
        description="Capital-preservation NAV band with tighter drawdown control and approval-gated re-entry.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=5.0,
            stop_loss_action="reduce_exposure",
            stop_loss_reduction_pct=60.0,
            take_profit_threshold_pct=10.0,
            take_profit_action="rebalance_to_target",
            cooldown_bars=5,
            require_approval=True,
        ),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="ncb05_strategy_long_short_band",
        description="Long/short strategy NAV band with drawdown control and gain rebalancing.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=7.0,
            stop_loss_action="reduce_exposure",
            stop_loss_reduction_pct=50.0,
            take_profit_threshold_pct=14.0,
            take_profit_action="rebalance_to_target",
            cooldown_bars=5,
        ),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="ncb06_catalyst_event_guarded",
        description="Catalyst-aware NAV guard that freezes new buys after a drawdown instead of forcing gap-driven selling.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=5.0,
            stop_loss_action="freeze_buys",
            take_profit_threshold_pct=12.0,
            take_profit_action="rebalance_to_target",
            cooldown_bars=3,
            require_approval=True,
        ),
    ),
    PresetConfiguration(
        family="riskPolicy",
        name="ncb07_strategy_stress_de_risk",
        description="Stress-only NAV circuit breaker for aggressive de-risking without making liquidation the default path.",
        config=_nav_circuit_breaker_policy(
            stop_loss_threshold_pct=3.0,
            stop_loss_action="reduce_exposure",
            stop_loss_reduction_pct=75.0,
            cooldown_bars=10,
            require_approval=True,
        ),
    ),
)

PRESETS_BY_FAMILY: dict[str, tuple[PresetConfiguration, ...]] = {
    "universe": UNIVERSE_PRESETS,
    "rebalancePolicy": REBALANCE_POLICY_PRESETS,
    "riskPolicy": RISK_POLICY_PRESETS,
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
