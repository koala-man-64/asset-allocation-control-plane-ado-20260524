from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Tuple

SUPPORTED_GOLD_LOOKUP_TABLES: Tuple[str, ...] = (
    "market_data",
    "finance_data",
    "earnings_data",
    "price_target_data",
    "government_signal_issuer_daily",
    "quiver_political_trading_daily",
    "quiver_government_contracts_daily",
    "quiver_insider_trading_daily",
    "quiver_institutional_holding_changes_daily",
    "quiver_wall_street_bets_daily",
    "quiver_patents_daily",
    "quiver_congress_holdings_daily",
    "regime_inputs_daily",
    "regime_macro_inputs_daily",
    "regime_history",
    "regime_latest",
    "regime_transitions",
)

TABLE_SOURCE_JOBS: Dict[str, str] = {
    "market_data": "tasks.market_data.gold_market_data",
    "finance_data": "tasks.finance_data.gold_finance_data",
    "earnings_data": "tasks.earnings_data.gold_earnings_data",
    "price_target_data": "tasks.price_target_data.gold_price_target_data",
    "government_signal_issuer_daily": "tasks.government_signal_data.gold_government_signal_data",
    "quiver_political_trading_daily": "tasks.quiver_data.gold_quiver_data",
    "quiver_government_contracts_daily": "tasks.quiver_data.gold_quiver_data",
    "quiver_insider_trading_daily": "tasks.quiver_data.gold_quiver_data",
    "quiver_institutional_holding_changes_daily": "tasks.quiver_data.gold_quiver_data",
    "quiver_wall_street_bets_daily": "tasks.quiver_data.gold_quiver_data",
    "quiver_patents_daily": "tasks.quiver_data.gold_quiver_data",
    "quiver_congress_holdings_daily": "tasks.quiver_data.gold_quiver_data",
    "regime_inputs_daily": "tasks.regime_data.gold_regime_data",
    "regime_macro_inputs_daily": "tasks.regime_data.gold_regime_data",
    "regime_history": "tasks.regime_data.gold_regime_data",
    "regime_latest": "tasks.regime_data.gold_regime_data",
    "regime_transitions": "tasks.regime_data.gold_regime_data",
}

GOVERNMENT_SIGNAL_ISSUER_DAILY_COLUMNS: Tuple[str, ...] = (
    "as_of_date",
    "symbol",
    "issuer_name",
    "congress_purchase_count_1d",
    "congress_purchase_count_7d",
    "congress_purchase_count_30d",
    "congress_purchase_count_90d",
    "congress_sale_count_1d",
    "congress_sale_count_7d",
    "congress_sale_count_30d",
    "congress_sale_count_90d",
    "congress_net_amount_proxy_usd_30d",
    "congress_net_amount_proxy_usd_90d",
    "congress_amendment_rate_90d",
    "congress_late_filing_rate_90d",
    "congress_unique_members_90d",
    "congress_unique_committees_90d",
    "contract_award_count_30d",
    "contract_award_count_90d",
    "contract_obligation_delta_usd_30d",
    "contract_obligation_delta_usd_90d",
    "contract_outlay_delta_usd_30d",
    "contract_outlay_delta_usd_90d",
    "contract_modification_count_90d",
    "contract_option_exercise_count_90d",
    "contract_termination_count_90d",
    "contract_cancellation_count_90d",
    "contract_protest_count_90d",
    "contract_unique_awarding_agencies_90d",
    "contract_unique_naics_90d",
    "contract_unique_psc_90d",
    "last_congress_trade_at",
    "last_contract_event_at",
    "mapping_status",
)

QUIVER_TABLE_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "quiver_political_trading_daily": (
        "as_of_date",
        "symbol",
        "purchase_count_30d",
        "purchase_count_90d",
        "sale_count_30d",
        "sale_count_90d",
        "net_amount_proxy_30d",
        "net_amount_proxy_90d",
        "senate_count_30d",
        "senate_count_90d",
        "house_count_30d",
        "house_count_90d",
    ),
    "quiver_government_contracts_daily": (
        "as_of_date",
        "symbol",
        "award_count_30d",
        "award_count_90d",
        "award_amount_30d",
        "award_amount_90d",
        "large_award_flag_30d",
        "large_award_flag_90d",
    ),
    "quiver_insider_trading_daily": (
        "as_of_date",
        "symbol",
        "buy_count_30d",
        "buy_count_90d",
        "sell_count_30d",
        "sell_count_90d",
        "notional_proxy_30d",
        "notional_proxy_90d",
    ),
    "quiver_institutional_holding_changes_daily": (
        "as_of_date",
        "symbol",
        "breadth_30d",
        "breadth_90d",
        "net_change_pct_30d",
        "net_change_pct_90d",
        "abs_change_pct_30d",
        "abs_change_pct_90d",
        "held_normalized_30d",
        "held_normalized_90d",
    ),
    "quiver_wall_street_bets_daily": (
        "as_of_date",
        "symbol",
        "mentions_30d",
        "mentions_90d",
        "active_days_30d",
        "active_days_90d",
    ),
    "quiver_patents_daily": (
        "as_of_date",
        "symbol",
        "patent_count_30d",
        "patent_count_90d",
        "active_days_30d",
        "active_days_90d",
    ),
    "quiver_congress_holdings_daily": (
        "as_of_date",
        "symbol",
        "holding_count_30d",
        "holding_count_90d",
        "active_days_30d",
        "active_days_90d",
    ),
}

REGIME_TABLE_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "regime_inputs_daily": (
        "as_of_date",
        "spy_close",
        "qqq_close",
        "iwm_close",
        "acwi_close",
        "spy_return_20d",
        "qqq_return_20d",
        "iwm_return_20d",
        "acwi_return_20d",
        "sma_20d",
        "sma_50d",
        "sma_200d",
        "rsi_14d",
        "bb_width_20d",
        "atr_14d",
        "atr_14d_pct_of_close",
        "gap_atr",
        "volume_pct_rank_252d",
        "vix_spot_close",
        "vix3m_close",
        "rate_2y",
        "rate_10y",
        "curve_2s10s",
        "hy_oas",
        "hy_oas_z_20d",
        "rates_event_flag",
        "inputs_complete_flag",
        "computed_at",
    ),
    "regime_macro_inputs_daily": (
        "as_of_date",
        "rate_2y",
        "rate_10y",
        "curve_2s10s",
        "hy_oas",
        "hy_oas_z_20d",
        "rates_event_flag",
        "computed_at",
    ),
    "regime_history": (
        "as_of_date",
        "effective_from_date",
        "model_name",
        "model_version",
        "regime_code",
        "display_name",
        "signal_state",
        "score",
        "activation_threshold",
        "is_active",
        "matched_rule_id",
        "halt_flag",
        "halt_reason",
        "evidence_json",
        "computed_at",
    ),
    "regime_latest": (
        "model_name",
        "model_version",
        "as_of_date",
        "effective_from_date",
        "regime_code",
        "display_name",
        "signal_state",
        "score",
        "activation_threshold",
        "is_active",
        "matched_rule_id",
        "halt_flag",
        "halt_reason",
        "evidence_json",
        "computed_at",
    ),
    "regime_transitions": (
        "model_name",
        "model_version",
        "effective_from_date",
        "regime_code",
        "transition_type",
        "prior_score",
        "new_score",
        "activation_threshold",
        "trigger_rule_id",
        "computed_at",
    ),
}


def _seed_lookup_columns() -> Dict[str, Tuple[str, ...]]:
    seed_path = Path(__file__).with_name("metadata") / "gold_column_lookup_seed.json"
    payload = json.loads(seed_path.read_text(encoding="utf-8"))
    columns_by_table: dict[str, set[str]] = {}

    for entry in payload.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        table_name = str(entry.get("table_name") or "").strip()
        column_name = str(entry.get("column_name") or "").strip()
        if not table_name or not column_name or table_name not in SUPPORTED_GOLD_LOOKUP_TABLES:
            continue
        columns_by_table.setdefault(table_name, set()).add(column_name)

    return {table_name: tuple(sorted(columns)) for table_name, columns in columns_by_table.items()}


def expected_gold_lookup_columns() -> Dict[str, Tuple[str, ...]]:
    from core.gold_sync_contracts import get_sync_config

    sync_columns = {
        "market_data": tuple(get_sync_config("market").columns),
        "finance_data": tuple(get_sync_config("finance").columns),
        "earnings_data": tuple(get_sync_config("earnings").columns),
        "price_target_data": tuple(get_sync_config("price-target").columns),
        "government_signal_issuer_daily": GOVERNMENT_SIGNAL_ISSUER_DAILY_COLUMNS,
        **QUIVER_TABLE_COLUMNS,
        **REGIME_TABLE_COLUMNS,
    }
    seed_columns = _seed_lookup_columns()

    return {
        table_name: tuple(sorted(set(columns) | set(seed_columns.get(table_name, ()))))
        for table_name, columns in sync_columns.items()
    }
