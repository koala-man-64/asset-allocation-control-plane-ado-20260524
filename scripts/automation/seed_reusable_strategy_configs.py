from __future__ import annotations

import argparse
import json
import os
import sys
from itertools import product
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config_library_repository import ConfigLibraryRepository
from core.ranking_repository import RankingRepository
from core.universe_repository import UniverseRepository


UNIVERSES: dict[str, dict[str, Any]] = {
    "us_large_liquid": {
        "description": "US primary-listed large-cap liquid equities.",
        "config": {
            "source": "postgres_gold",
            "root": {
                "kind": "group",
                "operator": "and",
                "clauses": [
                    {"kind": "condition", "field": "security.country", "operator": "eq", "value": "US"},
                    {"kind": "condition", "field": "security.primary_listing", "operator": "eq", "value": True},
                    {"kind": "condition", "field": "security.market_cap", "operator": "gte", "value": 10000000000},
                    {"kind": "condition", "field": "market.dollar_volume_20d", "operator": "gte", "value": 50000000},
                    {"kind": "condition", "field": "security.is_price_liquidity_eligible", "operator": "eq", "value": True},
                ],
            },
        },
    },
    "us_mid_large_liquid": {
        "description": "US primary-listed mid and large-cap liquid equities.",
        "config": {
            "source": "postgres_gold",
            "root": {
                "kind": "group",
                "operator": "and",
                "clauses": [
                    {"kind": "condition", "field": "security.country", "operator": "eq", "value": "US"},
                    {"kind": "condition", "field": "security.primary_listing", "operator": "eq", "value": True},
                    {"kind": "condition", "field": "security.market_cap", "operator": "gte", "value": 2000000000},
                    {"kind": "condition", "field": "market.dollar_volume_20d", "operator": "gte", "value": 25000000},
                    {"kind": "condition", "field": "security.is_price_liquidity_eligible", "operator": "eq", "value": True},
                ],
            },
        },
    },
    "sector_balanced_large": {
        "description": "Documented starter universe for later sector-balanced large-cap experiments.",
        "config": {
            "source": "postgres_gold",
            "root": {
                "kind": "group",
                "operator": "and",
                "clauses": [
                    {"kind": "condition", "field": "security.country", "operator": "eq", "value": "US"},
                    {"kind": "condition", "field": "security.primary_listing", "operator": "eq", "value": True},
                    {"kind": "condition", "field": "security.market_cap", "operator": "gte", "value": 10000000000},
                    {"kind": "condition", "field": "security.is_price_liquidity_eligible", "operator": "eq", "value": True},
                ],
            },
        },
    },
}

RANKINGS: dict[str, dict[str, Any]] = {
    "momentum_12_1": {
        "description": "12 minus 1 month momentum starter ranking.",
        "config": {
            "universeConfigName": "us_large_liquid",
            "groups": [
                {
                    "name": "momentum",
                    "weight": 1.0,
                    "factors": [
                        {
                            "name": "return_252d",
                            "table": "market_data",
                            "column": "return_252d",
                            "weight": 1.0,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        },
                        {
                            "name": "return_21d_reversal",
                            "table": "market_data",
                            "column": "return_21d",
                            "weight": 0.35,
                            "direction": "asc",
                            "missingValuePolicy": "neutral",
                            "transforms": [],
                        },
                    ],
                    "transforms": [],
                }
            ],
            "overallTransforms": [],
        },
    },
    "quality_momentum": {
        "description": "Momentum with profitability and balance-sheet quality tilt.",
        "config": {
            "universeConfigName": "us_large_liquid",
            "groups": [
                {
                    "name": "momentum",
                    "weight": 0.6,
                    "factors": [
                        {
                            "name": "return_252d",
                            "table": "market_data",
                            "column": "return_252d",
                            "weight": 1.0,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                },
                {
                    "name": "quality",
                    "weight": 0.4,
                    "factors": [
                        {
                            "name": "return_on_equity",
                            "table": "fundamentals",
                            "column": "return_on_equity",
                            "weight": 0.6,
                            "direction": "desc",
                            "missingValuePolicy": "neutral",
                            "transforms": [],
                        },
                        {
                            "name": "debt_to_equity",
                            "table": "fundamentals",
                            "column": "debt_to_equity",
                            "weight": 0.4,
                            "direction": "asc",
                            "missingValuePolicy": "neutral",
                            "transforms": [],
                        },
                    ],
                    "transforms": [],
                },
            ],
            "overallTransforms": [],
        },
    },
    "value_quality_momentum": {
        "description": "Value, quality, and momentum blend for validation.",
        "config": {
            "universeConfigName": "us_large_liquid",
            "groups": [
                {
                    "name": "value",
                    "weight": 0.3,
                    "factors": [
                        {
                            "name": "earnings_yield",
                            "table": "fundamentals",
                            "column": "earnings_yield",
                            "weight": 1.0,
                            "direction": "desc",
                            "missingValuePolicy": "neutral",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                },
                {
                    "name": "quality",
                    "weight": 0.3,
                    "factors": [
                        {
                            "name": "return_on_equity",
                            "table": "fundamentals",
                            "column": "return_on_equity",
                            "weight": 1.0,
                            "direction": "desc",
                            "missingValuePolicy": "neutral",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                },
                {
                    "name": "momentum",
                    "weight": 0.4,
                    "factors": [
                        {
                            "name": "return_252d",
                            "table": "market_data",
                            "column": "return_252d",
                            "weight": 1.0,
                            "direction": "desc",
                            "missingValuePolicy": "exclude",
                            "transforms": [],
                        }
                    ],
                    "transforms": [],
                },
            ],
            "overallTransforms": [],
        },
    },
}

REBALANCE_POLICIES: dict[str, dict[str, Any]] = {
    "daily_last_trading_day": {
        "description": "Daily rebalance on last trading day at close, next-bar execution.",
        "config": {
            "frequency": "daily",
            "cadence": "daily",
            "dayRule": "last_trading_day",
            "anchor": "close",
            "tradeDelayBars": 1,
            "driftThresholdBps": 25,
            "maxTurnoverPerRebalance": 0.12,
        },
    },
    "weekly_last_trading_day": {
        "description": "Weekly rebalance on last trading day at close, next-bar execution.",
        "config": {
            "frequency": "weekly",
            "cadence": "weekly",
            "dayRule": "last_trading_day",
            "anchor": "close",
            "tradeDelayBars": 1,
            "driftThresholdBps": 75,
            "maxTurnoverPerRebalance": 0.20,
        },
    },
    "monthly_last_trading_day": {
        "description": "Monthly rebalance on last trading day at close, next-bar execution.",
        "config": {
            "cadence": "monthly",
            "dayRule": "last_trading_day",
            "anchor": "close",
            "tradeDelayBars": 1,
            "driftThresholdBps": 100,
            "maxTurnoverPerRebalance": 0.25,
        },
    },
    "quarterly_last_trading_day": {
        "description": "Quarterly rebalance on last trading day at close, next-bar execution.",
        "config": {
            "cadence": "quarterly",
            "dayRule": "last_trading_day",
            "anchor": "close",
            "tradeDelayBars": 1,
            "driftThresholdBps": 150,
            "maxTurnoverPerRebalance": 0.35,
        },
    },
}

REGIME_POLICIES = {
    "observe_only_default": {
        "description": "Observe default-regime signals without trading action.",
        "config": {"modelName": "default-regime", "modelVersion": 3, "mode": "observe_only"},
    }
}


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
    allow_live_orders: bool = False,
    reduce_only: bool = False,
    max_adv_participation: float = 10,
    min_liquidity_score: float = 50,
    max_exit_horizon_days: int = 5,
    max_drawdown_block: float = 12,
    event_gate: bool = False,
    stress_gate: bool = False,
) -> dict[str, Any]:
    overlays: dict[str, list[dict[str, Any]]] = {
        "regime": [
            {
                "id": f"{operating_mode}-high-vol-de-risk",
                "trigger": "regime=high_volatility",
                "action": "reduce_exposure",
                "exposureReductionPct": reduction,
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
            }
        ],
        "dataQuality": [
            {
                "id": f"{operating_mode}-data-quality-freeze",
                "trigger": "data_quality=degraded",
                "action": "block_new_orders",
            }
        ],
    }
    if event_gate:
        overlays["event"].append(
            {
                "id": f"{operating_mode}-event-blackout",
                "trigger": "earnings_or_macro_within_window=true",
                "action": "block_new_orders",
                "requireApproval": True,
            }
        )
    if stress_gate:
        overlays["liquidityStress"].append(
            {
                "id": f"{operating_mode}-liquidity-stress-reduce-only",
                "trigger": "liquidity_stress=true",
                "action": "reduce_only",
            }
        )
    return {
        "policy": {
            "enabled": True,
            "operatingMode": operating_mode,
            "scope": "strategy",
            "stopLoss": {
                "thresholdPct": stop_loss,
                "action": "reduce_exposure",
                "reductionPct": reduction,
            },
            "reentry": {"cooldownBars": 5, "requireApproval": stop_loss <= 5},
            "exposureLimits": {
                "maxGrossExposurePct": max_gross,
                "maxNetExposurePct": max_net,
                "maxSingleNamePct": max_single_name,
                "maxSectorPct": max_sector,
                "maxCorrelatedClusterPct": min(60, max_sector + 15),
                "maxLeverageMultiple": round(max_gross / 100, 2),
                "dailyLossLimitPct": max(1.0, round(stop_loss / 3, 2)),
                "weeklyLossLimitPct": max(2.0, round(stop_loss / 1.5, 2)),
                "drawdownReducePct": stop_loss,
                "drawdownBlockPct": max_drawdown_block,
            },
            "tradingPermissions": {
                "allowedSides": allowed_sides,
                "allowedAssetClasses": ["equity"],
                "optionsMode": "blocked",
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
                "maxBidAskSpreadBps": 75,
                "maxSlippageBps": 50,
            },
            "overlays": overlays,
            "dataQualityGates": {
                "maxQuoteAgeSeconds": 900,
                "maxSecurityMasterAgeSeconds": 86400,
                "minVendorQuorum": 1,
                "requireSymbolIdentityLock": True,
                "corporateActionPolicy": "freeze",
                "requiredAdjustmentStatuses": ["split_adjusted"],
                "minCoveragePct": 95,
            },
            "audit": {
                "auditRetentionDays": 2555,
                "requirePolicySnapshotHash": True,
                "recordTriggeredOverlays": True,
            },
        }
    }


RISK_POLICIES = {
    "research_observe_only": {
        "description": "Research-only policy; no live orders and every material overlay is audit-visible.",
        "config": _complete_risk_policy(
            operating_mode="research_observe_only",
            allowed_sides=["long"],
            max_gross=50,
            max_net=50,
            max_single_name=3,
            max_sector=15,
            stop_loss=5,
            reduction=50,
            max_adv_participation=3,
            min_liquidity_score=70,
            max_exit_horizon_days=2,
            max_drawdown_block=7,
            event_gate=True,
            stress_gate=True,
        ),
    },
    "paper_controlled_pilot": {
        "description": "Paper-trading pilot with tight concentration, liquidity, and data-quality gates.",
        "config": _complete_risk_policy(
            operating_mode="paper_controlled_pilot",
            allowed_sides=["long"],
            max_gross=75,
            max_net=75,
            max_single_name=4,
            max_sector=18,
            stop_loss=6,
            reduction=50,
            max_adv_participation=4,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            max_drawdown_block=8,
            event_gate=True,
            stress_gate=True,
        ),
    },
    "core_diversified_long": {
        "description": "Production-candidate diversified long-only equity risk policy.",
        "config": _complete_risk_policy(
            operating_mode="core_diversified_long",
            allowed_sides=["long"],
            max_gross=100,
            max_net=100,
            max_single_name=6,
            max_sector=25,
            stop_loss=8,
            reduction=50,
            max_adv_participation=7.5,
            min_liquidity_score=55,
            max_exit_horizon_days=4,
            max_drawdown_block=12,
        ),
    },
    "balanced_long_short": {
        "description": "Balanced long/short policy with borrow enforcement and lower net exposure.",
        "config": _complete_risk_policy(
            operating_mode="balanced_long_short",
            allowed_sides=["long", "short"],
            max_gross=150,
            max_net=65,
            max_single_name=5,
            max_sector=22,
            stop_loss=7,
            reduction=50,
            max_adv_participation=6,
            min_liquidity_score=60,
            max_exit_horizon_days=4,
            max_drawdown_block=10,
            stress_gate=True,
        ),
    },
    "liquidity_constrained_smid": {
        "description": "Small/mid-cap liquidity-constrained policy with tight ADV and exit-horizon controls.",
        "config": _complete_risk_policy(
            operating_mode="liquidity_constrained_smid",
            allowed_sides=["long"],
            max_gross=80,
            max_net=80,
            max_single_name=3.5,
            max_sector=18,
            stop_loss=6,
            reduction=60,
            max_adv_participation=2.5,
            min_liquidity_score=75,
            max_exit_horizon_days=2,
            max_drawdown_block=8,
            stress_gate=True,
        ),
    },
    "catalyst_event_guarded": {
        "description": "Catalyst-aware policy that blocks new exposure around earnings, macro, and corporate-action events.",
        "config": _complete_risk_policy(
            operating_mode="catalyst_event_guarded",
            allowed_sides=["long"],
            max_gross=90,
            max_net=90,
            max_single_name=4,
            max_sector=20,
            stop_loss=5,
            reduction=60,
            max_adv_participation=5,
            min_liquidity_score=65,
            max_exit_horizon_days=3,
            max_drawdown_block=7,
            event_gate=True,
            stress_gate=True,
        ),
    },
    "stress_de_risk_mode": {
        "description": "Reduce-only stress policy for de-risking without opening new exposure.",
        "config": _complete_risk_policy(
            operating_mode="stress_de_risk_mode",
            allowed_sides=["long"],
            max_gross=35,
            max_net=35,
            max_single_name=2,
            max_sector=10,
            stop_loss=3,
            reduction=75,
            reduce_only=True,
            max_adv_participation=2,
            min_liquidity_score=80,
            max_exit_horizon_days=1,
            max_drawdown_block=5,
            event_gate=True,
            stress_gate=True,
        ),
    },
    "balanced_long_only": {
        "description": "Balanced long-only strategy stop policy.",
        "config": {
            "policy": {
                "enabled": True,
                "scope": "strategy",
                "stopLoss": {
                    "thresholdPct": 8,
                    "action": "reduce_exposure",
                    "reductionPct": 50,
                },
                "reentry": {"cooldownBars": 5, "requireApproval": False},
            }
        },
    }
}

EXIT_POLICIES = {
    "rebalance_only": {
        "description": "No explicit exits; portfolio changes happen through scheduled rebalance.",
        "config": {"intrabarConflictPolicy": "stop_first", "exits": []},
    },
    "rank_decay_exit": {
        "description": "Exit held names when rank decays past the configured threshold.",
        "config": {
            "intrabarConflictPolicy": "priority_order",
            "exits": [{"id": "rank-decay", "type": "rank_decay", "rankThreshold": 40, "priority": 0}],
        },
    },
}


def _same_config(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return json.dumps(left, sort_keys=True, separators=(",", ":")) == json.dumps(
        right,
        sort_keys=True,
        separators=(",", ":"),
    )


def _ensure_universe(repo: UniverseRepository, name: str, preset: dict[str, Any]) -> None:
    existing = repo.get_universe_config(name)
    if existing:
        if not _same_config(dict(existing.get("config") or {}), preset["config"]):
            raise RuntimeError(f"Universe preset '{name}' already exists with different config.")
        return
    repo.save_universe_config(name=name, description=preset["description"], config=preset["config"])


def _ensure_ranking(repo: RankingRepository, name: str, preset: dict[str, Any]) -> None:
    existing = repo.get_ranking_schema(name)
    if existing:
        if not _same_config(dict(existing.get("config") or {}), preset["config"]):
            raise RuntimeError(f"Ranking preset '{name}' already exists with different config.")
        return
    repo.save_ranking_schema(name=name, description=preset["description"], config=preset["config"])


def _ensure_library_config(repo: ConfigLibraryRepository, family: str, name: str, preset: dict[str, Any]) -> None:
    existing = repo.get_config(family, name)
    if existing:
        if not _same_config(dict(existing.get("config") or {}), preset["config"]):
            raise RuntimeError(f"{family} preset '{name}' already exists with different config.")
        return
    repo.save_config(
        family,
        name=name,
        description=preset["description"],
        config=preset["config"],
        status="active",
        intended_use="research",
        thesis="Starter preset for reusable strategy-config backtests.",
        what_to_monitor=["validation metrics", "turnover", "drawdown", "data coverage"],
    )


def seed_presets(dsn: str) -> None:
    universe_repo = UniverseRepository(dsn)
    ranking_repo = RankingRepository(dsn)
    library_repo = ConfigLibraryRepository(dsn)
    for name, preset in UNIVERSES.items():
        _ensure_universe(universe_repo, name, preset)
    for name, preset in RANKINGS.items():
        _ensure_ranking(ranking_repo, name, preset)
    for name, preset in REBALANCE_POLICIES.items():
        _ensure_library_config(library_repo, "rebalancePolicy", name, preset)
    for name, preset in REGIME_POLICIES.items():
        _ensure_library_config(library_repo, "regimePolicy", name, preset)
    for name, preset in RISK_POLICIES.items():
        _ensure_library_config(library_repo, "riskPolicy", name, preset)
    for name, preset in EXIT_POLICIES.items():
        _ensure_library_config(library_repo, "exitRuleSet", name, preset)


def first_pass_matrix() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for universe, ranking, rebalance, exit_policy in product(
        ["us_large_liquid", "us_mid_large_liquid"],
        ["momentum_12_1", "quality_momentum", "value_quality_momentum"],
        [
            "daily_last_trading_day",
            "weekly_last_trading_day",
            "monthly_last_trading_day",
            "quarterly_last_trading_day",
        ],
        ["rebalance_only", "rank_decay_exit"],
    ):
        rebalance_cadence = rebalance.split("_", 1)[0]
        rows.append(
            {
                "name": f"{universe}__{ranking}__{rebalance}__{exit_policy}",
                "config": {
                    "componentRefs": {
                        "universe": {"name": universe, "version": 1},
                        "ranking": {"name": ranking, "version": 1},
                        "rebalance": {"name": rebalance, "version": 1},
                        "regimePolicy": {"name": "observe_only_default", "version": 1},
                        "riskPolicy": {"name": "core_diversified_long", "version": 1},
                        "exitPolicy": {"name": exit_policy, "version": 1},
                    },
                    "universeConfigName": universe,
                    "universeConfigVersion": 1,
                    "rankingSchemaName": ranking,
                    "rankingSchemaVersion": 1,
                    "regimePolicyConfigName": "observe_only_default",
                    "regimePolicyConfigVersion": 1,
                    "riskPolicyName": "core_diversified_long",
                    "riskPolicyVersion": 1,
                    "exitRuleSetName": exit_policy,
                    "exitRuleSetVersion": 1,
                    "rebalance": rebalance_cadence,
                    "longOnly": True,
                    "topN": 25,
                    "lookbackWindow": 252,
                    "holdingPeriod": 21,
                    "costModel": "default",
                },
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed reusable strategy config starters and emit the 48-run matrix.")
    parser.add_argument("--dsn", default=os.environ.get("POSTGRES_DSN"))
    parser.add_argument("--seed", action="store_true", help="Seed starter presets into Postgres.")
    parser.add_argument("--emit-matrix", action="store_true", help="Print the first-pass 48-run matrix as JSON.")
    args = parser.parse_args()

    if args.seed:
        if not args.dsn:
            raise SystemExit("--dsn or POSTGRES_DSN is required when --seed is used.")
        seed_presets(str(args.dsn))
    if args.emit_matrix or not args.seed:
        print(json.dumps(first_pass_matrix(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
