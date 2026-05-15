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

PRESETS_BY_FAMILY: dict[str, tuple[PresetConfiguration, ...]] = {
    "universe": UNIVERSE_PRESETS,
}


def iter_presets(families: Iterable[str] | None = None) -> tuple[PresetConfiguration, ...]:
    requested = tuple(families or ("universe",))
    presets: list[PresetConfiguration] = []
    unknown = sorted(set(requested) - set(PRESETS_BY_FAMILY))
    if unknown:
        raise ValueError(f"Unknown preset configuration family: {', '.join(unknown)}")
    for family in requested:
        presets.extend(PRESETS_BY_FAMILY[family])
    return tuple(presets)
