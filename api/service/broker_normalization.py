from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from asset_allocation_contracts.trade_desk import (
    TradeAccountSummary,
    TradeBlotterRow,
    TradeNormalizationWarning,
    TradeOrder,
    TradePosition,
)


def normalization_warning(
    code: str,
    message: str,
    *,
    provider_field: str | None = None,
    raw_value: Any = None,
) -> TradeNormalizationWarning:
    return TradeNormalizationWarning(
        code=code,
        message=message,
        providerField=provider_field,
        rawValue=None if raw_value is None else str(raw_value),
    )


def positions_from_payload(
    account: TradeAccountSummary,
    payload: Any,
    *,
    checked_at: datetime,
    sync_run_id: str,
) -> list[TradePosition]:
    positions: list[TradePosition] = []
    for item in _extract_items(payload, "positions", "position", "Position", "market_positions", "event_positions"):
        raw = _as_mapping(item)
        instrument = _instrument_from_payload(raw)
        provider_instrument_id = _first_present(raw, "ticker", "symbol", "instrumentSymbol", "event_ticker")
        raw_symbol = str(provider_instrument_id or "").strip().upper()
        if not raw_symbol:
            raw_symbol = str(_first_present(instrument, "symbol") or "").strip().upper()
        if not raw_symbol:
            continue

        symbol, warnings = _contract_symbol(raw_symbol)
        asset_class = (
            "prediction_market"
            if account.provider == "kalshi"
            else _asset_class(_first_present(raw, "assetClass", "securityType") or _first_present(instrument, "assetType", "securityType"))
        )
        quantity = (
            _to_float(_first_present(raw, "quantity", "qty", "longQuantity", "position_fp", "total_cost_shares_fp"))
            or 0.0
        )
        market_value = (
            _to_float(_first_present(raw, "marketValue", "market_value", "market_exposure_dollars", "event_exposure_dollars"))
            or 0.0
        )
        observed_at = _to_datetime(_first_present(raw, "asOf", "last_updated_ts", "updatedAt")) or checked_at
        try:
            positions.append(
                TradePosition(
                    accountId=account.accountId,
                    symbol=symbol,
                    assetClass=asset_class,
                    providerPositionId=_optional_text(_first_present(raw, "positionId", "position_id", "ticker", "event_ticker")),
                    providerInstrumentId=_optional_text(provider_instrument_id or raw_symbol),
                    instrumentName=_optional_text(
                        _first_present(raw, "instrumentName", "title", "name")
                        or _first_present(instrument, "description", "name")
                    ),
                    outcomeSide=_outcome_side(_first_present(raw, "outcomeSide", "outcome", "side")),
                    rawProviderStatus=_optional_text(_first_present(raw, "status")),
                    quantity=quantity,
                    marketValue=market_value,
                    averageEntryPrice=_to_float(_first_present(raw, "averageEntryPrice", "avgEntryPrice", "averagePrice")),
                    lastPrice=_to_float(_first_present(raw, "lastPrice", "currentPrice", "current_price")),
                    costBasis=_to_float(_first_present(raw, "costBasis", "cost_basis", "total_cost_dollars")),
                    unrealizedPnl=_to_float(
                        _first_present(
                            raw,
                            "unrealizedPnl",
                            "unrealizedPL",
                            "unrealized_pl",
                            "openProfitLoss",
                            "longOpenProfitLoss",
                            "shortOpenProfitLoss",
                        )
                    ),
                    unrealizedPnlPercent=_to_float(_first_present(raw, "unrealizedPnlPercent", "unrealizedPLPct", "unrealized_plpc")),
                    dayPnl=_to_float(
                        _first_present(
                            raw,
                            "dayPnl",
                            "unrealizedDayGain",
                            "unrealized_intraday_pl",
                            "currentDayProfitLoss",
                        )
                    ),
                    asOf=observed_at,
                    sourceObservedAt=observed_at,
                    ingestedAt=checked_at,
                    syncRunId=sync_run_id,
                    sourcePayloadHash=_payload_hash(raw),
                    normalizationWarnings=warnings,
                )
            )
        except ValueError:
            continue
    return positions


def orders_from_payload(
    account: TradeAccountSummary,
    payload: Any,
    *,
    checked_at: datetime,
    sync_run_id: str,
) -> list[TradeOrder]:
    orders: list[TradeOrder] = []
    for item in _extract_items(payload, "orders", "order", "Order"):
        raw = _as_mapping(item)
        provider_order_id = _optional_text(_first_present(raw, "id", "orderId", "order_id"))
        leg = _first_mapping_from_collections(raw, "orderLegCollection", "orderLegs", "legs")
        instrument = _instrument_from_payload(raw)
        provider_instrument_id = _optional_text(
            _first_present(raw, "ticker", "symbol", "instrumentSymbol") or _first_present(instrument, "symbol")
        )
        raw_symbol = str(provider_instrument_id or "").strip().upper()
        if not provider_order_id or not raw_symbol:
            continue

        symbol, warnings = _contract_symbol(raw_symbol)
        raw_status = _optional_text(_first_present(raw, "status", "orderStatus"))
        status = _order_status(raw_status)
        observed_at = _to_datetime(
            _first_present(raw, "updatedAt", "last_update_time", "closeTime", "createdAt", "enteredTime", "created_time")
        ) or checked_at
        asset_class = (
            "prediction_market"
            if account.provider == "kalshi"
            else _asset_class(_first_present(raw, "assetClass", "securityType") or _first_present(instrument, "assetType", "securityType"))
        )
        try:
            orders.append(
                TradeOrder(
                    orderId=_row_id(account.accountId, provider_order_id),
                    accountId=account.accountId,
                    provider=account.provider,
                    environment=account.environment,
                    status=status,
                    symbol=symbol,
                    side=_order_side(_first_present(raw, "action", "side", "orderAction") or _first_present(leg, "instruction")),
                    orderType=_order_type(_first_present(raw, "type", "orderType", "priceType")),
                    timeInForce=_time_in_force(_first_present(raw, "timeInForce", "duration", "orderTerm")),
                    assetClass=asset_class,
                    clientRequestId=_optional_text(_first_present(raw, "clientRequestId", "client_order_id", "clientOrderId")),
                    providerOrderId=provider_order_id,
                    providerInstrumentId=provider_instrument_id,
                    instrumentName=_optional_text(
                        _first_present(raw, "instrumentName", "title", "name")
                        or _first_present(instrument, "description", "name")
                    ),
                    outcomeSide=_outcome_side(_first_present(raw, "outcomeSide", "outcome", "side")),
                    rawProviderStatus=raw_status,
                    quantity=_to_float(
                        _first_present(raw, "qty", "quantity", "orderedQuantity", "initial_count_fp")
                        or _first_present(leg, "quantity")
                    ),
                    notional=_to_float(_first_present(raw, "notional")),
                    limitPrice=_to_float(_first_present(raw, "limitPrice", "limit_price", "yes_price_dollars", "no_price_dollars")),
                    stopPrice=_to_float(_first_present(raw, "stopPrice", "stop_price")),
                    filledQuantity=_to_float(_first_present(raw, "filledQty", "filledQuantity", "fill_count_fp")) or 0.0,
                    averageFillPrice=_to_float(_first_present(raw, "filledAvgPrice", "averageExecutionPrice")),
                    submittedAt=_to_datetime(_first_present(raw, "submittedAt", "enteredTime", "created_time")),
                    createdAt=_to_datetime(_first_present(raw, "createdAt", "enteredTime", "created_time")) or checked_at,
                    updatedAt=observed_at,
                    sourceObservedAt=observed_at,
                    ingestedAt=checked_at,
                    syncRunId=sync_run_id,
                    sourcePayloadHash=_payload_hash(raw),
                    normalizationWarnings=warnings,
                    reconciliationRequired=status == "unknown_reconcile_required",
                )
            )
        except ValueError:
            continue
    return orders


def activity_rows_from_payload(
    account: TradeAccountSummary,
    payload: Any,
    *,
    checked_at: datetime,
    sync_run_id: str,
) -> list[TradeBlotterRow]:
    rows: list[TradeBlotterRow] = []
    for item in _extract_items(
        payload,
        "activities",
        "activity",
        "transactions",
        "transaction",
        "Transaction",
        "orders",
        "order",
        "Order",
    ):
        raw = _as_mapping(item)
        provider_activity_id = _optional_text(_first_present(raw, "activityId", "activity_id", "id"))
        provider_activity_type = _optional_text(_first_present(raw, "activityType", "activity_type", "type"))
        transfer_item = _first_mapping_from_collections(raw, "transferItems", "transferItem", "items")
        instrument = _instrument_from_payload(raw)
        provider_event_id = (
            _optional_text(
                _first_present(
                    raw,
                    "activityId",
                    "activity_id",
                    "transactionId",
                    "transaction_id",
                    "id",
                    "orderId",
                    "order_id",
                )
            )
            or _payload_hash(raw)
        )
        provider_instrument_id = _optional_text(
            _first_present(raw, "ticker", "symbol", "instrumentSymbol") or _first_present(instrument, "symbol")
        )
        raw_symbol = str(provider_instrument_id or "").strip().upper()
        symbol, warnings = _contract_symbol(raw_symbol) if raw_symbol else (None, [])
        raw_status = _optional_text(
            _first_present(
                raw,
                "status",
                "orderStatus",
                "order_status",
                "transactionType",
                "transaction_type",
                "activityType",
                "activity_type",
                "type",
            )
        )
        occurred_at = _to_datetime(
            _first_present(
                raw,
                "occurredAt",
                "occurred_at",
                "transactionDate",
                "transaction_date",
                "transactionTime",
                "transaction_time",
                "activityDate",
                "activity_date",
                "updatedAt",
                "updated_at",
                "last_update_time",
                "createdAt",
                "created_at",
                "created_time",
                "enteredTime",
                "entered_time",
            )
        ) or checked_at
        asset_class = (
            "prediction_market"
            if account.provider == "kalshi"
            else _asset_class(_first_present(raw, "assetClass", "securityType") or _first_present(instrument, "assetType", "securityType"))
        )
        event_type = _activity_event_type(raw_status, raw)
        try:
            rows.append(
                TradeBlotterRow(
                    rowId=_row_id(account.accountId, provider_event_id),
                    accountId=account.accountId,
                    provider=account.provider,
                    environment=account.environment,
                    eventType=event_type,
                    occurredAt=occurred_at,
                    orderId=_optional_text(_first_present(raw, "orderId", "order_id")),
                    providerOrderId=_optional_text(_first_present(raw, "orderId", "order_id")),
                    providerActivityId=provider_activity_id,
                    providerActivityType=provider_activity_type,
                    providerEventId=provider_event_id,
                    providerInstrumentId=provider_instrument_id,
                    instrumentName=_optional_text(
                        _first_present(raw, "instrumentName", "title", "name")
                        or _first_present(instrument, "description", "name")
                    ),
                    clientRequestId=_optional_text(_first_present(raw, "clientRequestId", "client_order_id", "clientOrderId")),
                    symbol=symbol,
                    assetClass=asset_class,
                    side=_optional_order_side(_first_present(raw, "action", "side", "orderAction")),
                    outcomeSide=_outcome_side(_first_present(raw, "outcomeSide", "outcome", "side")),
                    status=_optional_order_status(raw_status),
                    rawProviderStatus=raw_status,
                    quantity=_to_float(
                        _first_present(raw, "qty", "quantity", "orderedQuantity", "initial_count_fp", "fill_count_fp")
                        or _first_present(transfer_item, "amount", "quantity")
                    ),
                    price=_to_float(
                        _first_present(raw, "price", "limitPrice", "limit_price", "yes_price_dollars", "no_price_dollars")
                        or _first_present(transfer_item, "price")
                    ),
                    fees=_to_float(_first_present(raw, "fees", "fee", "commission", "taker_fees_dollars", "maker_fees_dollars")),
                    realizedPnl=_to_float(_first_present(raw, "realizedPnl", "realized_pnl_dollars")),
                    cashImpact=_to_float(_first_present(raw, "cashImpact", "amount", "netAmount", "taker_fill_cost_dollars", "maker_fill_cost_dollars")),
                    sourceObservedAt=occurred_at,
                    ingestedAt=checked_at,
                    syncRunId=sync_run_id,
                    sourcePayloadHash=_payload_hash(raw),
                    normalizationWarnings=warnings,
                    reconciliationRequired=_order_status(raw_status) == "unknown_reconcile_required",
                    note=_optional_text(_first_present(raw, "description", "note")),
                )
            )
        except ValueError:
            continue
    return rows


def _extract_items(payload: Any, *names: str) -> list[Any]:
    if payload is None:
        return []
    if isinstance(payload, (list, tuple)):
        return list(payload)
    root = _as_mapping(payload)
    if not root:
        return [payload]
    target_names = {name.lower() for name in names}
    matches: list[Any] = []

    def visit(node: Any) -> None:
        mapping = _as_mapping(node)
        if mapping:
            for key, value in mapping.items():
                if str(key).lower() in target_names:
                    if isinstance(value, (list, tuple)):
                        matches.extend(value)
                    elif value is not None:
                        matches.append(value)
                visit(value)
            return
        if isinstance(node, (list, tuple)):
            for child in node:
                visit(child)

    visit(root)
    return matches or [payload]


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if is_dataclass(value):
        return asdict(value)
    return {}


def _as_items(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        return [value]
    return []


def _first_mapping_from_collections(payload: Any, *keys: str) -> Mapping[str, Any]:
    mapping = _as_mapping(payload)
    for key in keys:
        for item in _as_items(_first_present(mapping, key)):
            item_mapping = _as_mapping(item)
            if item_mapping:
                return item_mapping
    return {}


def _instrument_from_payload(payload: Any) -> Mapping[str, Any]:
    mapping = _as_mapping(payload)
    direct = _as_mapping(_first_present(mapping, "instrument", "Instrument"))
    if direct:
        return direct
    for collection in ("orderLegCollection", "orderLegs", "legs", "transferItems", "transferItem", "items"):
        item = _first_mapping_from_collections(mapping, collection)
        nested = _as_mapping(_first_present(item, "instrument", "Instrument"))
        if nested:
            return nested
    return {}


def _first_present(payload: Any, *keys: str) -> Any:
    mapping = _as_mapping(payload)
    for key in keys:
        value = mapping.get(key) if mapping else None
        if value is None:
            value = getattr(payload, key, None)
        if value is not None and value != "":
            return value
    lower_keys = {key.lower() for key in keys}
    for actual_key, value in mapping.items():
        if str(actual_key).lower() in lower_keys and value is not None and value != "":
            return value
    return None


def _to_float(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    text = str(value).strip().replace(",", "")
    if text.startswith("$"):
        text = text[1:]
    try:
        return float(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def _to_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _asset_class(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"etf", "option", "crypto", "mutual_fund", "prediction_market"}:
        return normalized
    if normalized in {"equity", "stock", "common_stock", "common stock"}:
        return "equity"
    return "unknown"


def _order_status(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return {
        "new": "accepted",
        "pending_new": "submitted",
        "pending": "submitted",
        "open": "accepted",
        "submitted": "submitted",
        "accepted": "accepted",
        "working": "accepted",
        "resting": "accepted",
        "partially_filled": "partially_filled",
        "partial": "partially_filled",
        "filled": "filled",
        "executed": "filled",
        "done_for_day": "accepted",
        "canceled": "cancelled",
        "cancelled": "cancelled",
        "cancel_pending": "cancel_pending",
        "rejected": "rejected",
        "expired": "expired",
    }.get(normalized, "unknown_reconcile_required")


def _optional_order_status(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return _order_status(value)


def _order_side(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return "sell" if "sell" in normalized else "buy"


def _optional_order_side(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return _order_side(value)


def _outcome_side(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    if normalized in {"yes", "y"}:
        return "yes"
    if normalized in {"no", "n"}:
        return "no"
    return None


def _order_type(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("_", " ")
    if "stop" in normalized and "limit" in normalized:
        return "stop_limit"
    if "stop" in normalized:
        return "stop"
    if "limit" in normalized:
        return "limit"
    return "market"


def _time_in_force(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return {
        "good_for_day": "day",
        "day": "day",
        "gtc": "gtc",
        "good_until_cancel": "gtc",
        "opg": "opg",
        "cls": "cls",
        "ioc": "ioc",
        "immediate_or_cancel": "ioc",
        "fok": "fok",
        "fill_or_kill": "fok",
    }.get(normalized, "day")


def _activity_event_type(status: Any, raw: Mapping[str, Any]) -> str:
    text = " ".join(
        str(value or "").lower()
        for value in (
            status,
            _first_present(raw, "transactionType", "activityType", "type", "description"),
            _first_present(raw, "transaction_type", "activity_type"),
        )
    )
    if "dividend" in text:
        return "dividend"
    if "interest" in text:
        return "interest"
    if "fee" in text or "commission" in text:
        return "fee"
    if "deposit" in text:
        return "deposit"
    if "withdraw" in text:
        return "withdrawal"
    if "cash" in text:
        return "cash_adjustment"
    if "settle" in text:
        return "settlement"
    if "cancel" in text:
        return "cancel"
    if "fill" in text or "execut" in text:
        return "fill"
    if _first_present(raw, "orderId", "order_id", "client_order_id"):
        return "order"
    return "other"


def _optional_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _payload_hash(raw: Any) -> str:
    payload = _as_mapping(raw) or raw
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


def _row_id(account_id: str, provider_event_id: str) -> str:
    raw = f"{account_id}:{provider_event_id}"
    if len(raw) <= 128:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"{raw[:111]}:{digest}"


def _contract_symbol(raw_symbol: str) -> tuple[str, list[TradeNormalizationWarning]]:
    symbol = str(raw_symbol or "").strip().upper()
    if len(symbol) <= 32:
        return symbol, []
    digest = hashlib.sha256(symbol.encode("utf-8")).hexdigest()[:7].upper()
    shortened = f"{symbol[:24]}-{digest}"
    return shortened, [
        normalization_warning(
            "symbol_shortened",
            "Provider instrument identifier exceeded the canonical symbol length and was shortened.",
            provider_field="symbol",
            raw_value=symbol,
        )
    ]
