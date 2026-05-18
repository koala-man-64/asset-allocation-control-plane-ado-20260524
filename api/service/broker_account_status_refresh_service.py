from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from asset_allocation_contracts.broker_accounts import (
    BrokerAccountActionResponse,
    BrokerAccountActionStatus,
    BrokerAccountActionType,
    BrokerConnectionHealth,
)
from asset_allocation_contracts.kalshi_accounts import (
    KalshiAccountSnapshot,
    KalshiStreamFreshness,
    KalshiWarning,
)
from asset_allocation_contracts.trade_desk import (
    TradeAccountSummary,
    TradeBlotterRow,
    TradeDataFreshness,
    TradeOrder,
    TradePnlSnapshot,
    TradePosition,
)
from asset_allocation_runtime_common.kalshi_accounts import (
    normalize_kalshi_account_snapshot,
    project_kalshi_fills,
    project_kalshi_orders,
    project_kalshi_positions,
)
from alpaca import (
    AlpacaAuthError,
    AlpacaInvalidResponseError,
    AlpacaNetworkError,
    AlpacaNotConfiguredError,
    AlpacaPermissionError,
    AlpacaServerError,
    AlpacaTimeoutError,
)

from api.service.alpaca_gateway import AlpacaGateway
from api.service.broker_normalization import (
    activity_rows_from_payload,
    orders_from_payload,
    positions_from_payload,
)
from api.service.etrade_gateway import ETradeGateway
from api.service.kalshi_gateway import KalshiGateway
from api.service.schwab_gateway import SchwabGateway, SchwabGatewaySessionExpiredError
from api.service.settings import BrokerAccountStatusRefreshSettings
from core.trade_desk_repository import TradeAccountRecord, TradeDeskRepository, stable_hash, utc_now
from kalshi import serialize_payload as serialize_kalshi_payload
from schwab.notify_email import EmailConfigurationError, EmailNotifier

logger = logging.getLogger("asset-allocation.api.broker_account_refresh")

RefreshTrigger = Literal["scheduled", "manual", "reconnect"]

_CONNECTIVITY_REASON_MARKERS = (
    "auth",
    "connect",
    "credential",
    "oauth",
    "reauth",
    "reconnect",
    "session",
    "token",
)
_REFRESH_FAILURE_REASON_MARKERS = (
    "api timeout",
    "connection reset",
    "gateway",
    "internal server error",
    "provider failure",
    "read timeout",
    "request timeout",
    "service unavailable",
    "status=",
    "temporarily unavailable",
    "timed out",
    "timeout",
    "too many requests",
)
_KALSHI_REFRESH_PAGE_LIMIT = 1000
_KALSHI_REFRESH_MAX_PAGES = 25


@dataclass(frozen=True)
class BrokerAccountRefreshOutcome:
    account: TradeAccountSummary
    status: BrokerAccountActionStatus
    message: str
    refreshed: bool


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, Mapping):
        return [value]
    return []


def _get_value(payload: Any, *keys: str) -> Any:
    for key in keys:
        if isinstance(payload, Mapping) and key in payload:
            value = payload.get(key)
            if value is not None and value != "":
                return value
        value = getattr(payload, key, None)
        if value is not None and value != "":
            return value

    lower_keys = {key.lower() for key in keys}
    if isinstance(payload, Mapping):
        for actual_key, value in payload.items():
            if str(actual_key).lower() in lower_keys and value is not None and value != "":
                return value
    return None


def _first_present(payload: Any, *keys: str) -> Any:
    snake_keys: list[str] = []
    for key in keys:
        snake_keys.append(key)
        snake_keys.append(_camel_to_snake(key))
    return _get_value(payload, *snake_keys)


def _latest_timestamp(*values: datetime | None) -> datetime | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _sum_optional_values(values: list[float | None], *, empty_value: float | None = None) -> float | None:
    if not values:
        return empty_value

    total = 0.0
    for value in values:
        if value is None:
            return None
        numeric = float(value)
        if not math.isfinite(numeric):
            return None
        total += numeric
    return total


def _position_snapshot_as_of(positions: list[TradePosition] | None) -> datetime | None:
    if positions is None:
        return None
    return _latest_timestamp(*[(position.asOf or position.sourceObservedAt) for position in positions])


def _activity_realized_pnl_snapshot(
    activities: list[TradeBlotterRow] | None,
) -> tuple[float | None, datetime | None]:
    if activities is None:
        return None, None

    realized_rows = [row for row in activities if row.realizedPnl is not None]
    if not realized_rows:
        return None, None

    realized_total = _sum_optional_values([row.realizedPnl for row in realized_rows])
    realized_as_of = _latest_timestamp(*[row.occurredAt for row in realized_rows])
    return realized_total, realized_as_of


def _kalshi_realized_pnl_snapshot(snapshot: KalshiAccountSnapshot) -> tuple[float | None, datetime | None]:
    realized_values: list[float | None] = []
    as_of_values: list[datetime | None] = []
    for position in snapshot.positions.market_positions:
        realized_values.append(_to_float(position.realized_pnl_dollars))
        as_of_values.append(_to_datetime(position.last_updated_ts) or snapshot.generated_at)

    realized_total = _sum_optional_values(realized_values)
    if realized_total is None:
        return None, None
    realized_as_of = _latest_timestamp(*as_of_values) or snapshot.generated_at
    return realized_total, realized_as_of


def _account_pnl_snapshot(
    *,
    positions: list[TradePosition] | None,
    activities: list[TradeBlotterRow] | None = None,
    checked_at: datetime,
    realized_pnl: float | None = None,
    realized_as_of: datetime | None = None,
) -> TradePnlSnapshot | None:
    day_pnl = None if positions is None else _sum_optional_values([position.dayPnl for position in positions], empty_value=0.0)
    unrealized_pnl = (
        None if positions is None else _sum_optional_values([position.unrealizedPnl for position in positions], empty_value=0.0)
    )

    if realized_pnl is None:
        realized_pnl, realized_as_of = _activity_realized_pnl_snapshot(activities)

    if day_pnl is None and unrealized_pnl is None and realized_pnl is None:
        return None

    position_as_of = _position_snapshot_as_of(positions)
    if positions is not None and position_as_of is None:
        position_as_of = checked_at
    if realized_pnl is not None and realized_as_of is None:
        realized_as_of = checked_at

    return TradePnlSnapshot(
        asOf=_latest_timestamp(position_as_of, realized_as_of) or checked_at,
        dayPnl=day_pnl,
        realizedPnl=realized_pnl,
        unrealizedPnl=unrealized_pnl,
    )


def _camel_to_snake(value: str) -> str:
    result: list[str] = []
    for char in value:
        if char.isupper() and result:
            result.append("_")
        result.append(char.lower())
    return "".join(result)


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
    text = str(value).strip()
    if not text:
        return None
    try:
        normalized = text.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _to_utc_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _mask_account(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) <= 4:
        return f"***{text}"
    return f"***{text[-4:]}"


def _summarize_error(exc: Exception) -> str:
    detail = str(exc).strip() or type(exc).__name__
    status_code = getattr(exc, "status_code", None)
    if status_code is not None and not detail.lower().startswith(f"status={status_code}"):
        detail = f"status={status_code} {detail}"
    if len(detail) > 240:
        detail = f"{detail[:237]}..."
    return detail


def _is_connectivity_reason(value: str | None) -> bool:
    text = str(value or "").lower()
    return any(marker in text for marker in _CONNECTIVITY_REASON_MARKERS)


def _is_clearable_refresh_failure_reason(value: str | None) -> bool:
    text = str(value or "").lower()
    if not text:
        return False
    if _is_connectivity_reason(text):
        return True
    if any(marker in text for marker in _REFRESH_FAILURE_REASON_MARKERS):
        return True
    return "relation " in text and " does not exist" in text


def _collect_named_nodes(payload: Any, *names: str) -> list[Mapping[str, Any]]:
    matches: list[Mapping[str, Any]] = []
    target_names = {name.lower() for name in names}

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                if str(key).lower() in target_names:
                    for item in _as_list(value):
                        mapping = _as_mapping(item)
                        if mapping:
                            matches.append(mapping)
                visit(value)
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                visit(item)

    visit(payload)
    return matches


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
        "partially_filled": "partially_filled",
        "partial": "partially_filled",
        "filled": "filled",
        "done_for_day": "accepted",
        "canceled": "cancelled",
        "cancelled": "cancelled",
        "cancel_pending": "cancel_pending",
        "rejected": "rejected",
        "expired": "expired",
    }.get(normalized, "unknown_reconcile_required")


def _order_side(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return "sell" if "sell" in normalized else "buy"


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


def _asset_class(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"etf", "option", "crypto", "mutual_fund"}:
        return normalized
    if normalized in {"equity", "stock", "common_stock", "common stock"}:
        return "equity"
    return "unknown"


def _activity_event_type(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if "fill" in normalized:
        return "fill"
    if "cancel" in normalized:
        return "cancel"
    if "fee" in normalized:
        return "fee"
    if normalized.startswith("div") or "dividend" in normalized:
        return "dividend"
    if normalized.startswith("int") or "interest" in normalized:
        return "interest"
    if normalized.startswith("jnl") or "journal" in normalized or "transfer" in normalized:
        return "journal"
    return "cash_adjustment"


def _activity_status(value: Any) -> str | None:
    event_type = _activity_event_type(value)
    if event_type == "fill":
        return "filled"
    if event_type == "cancel":
        return "cancelled"
    return None


class BrokerAccountStatusRefreshService:
    def __init__(
        self,
        trade_repo: TradeDeskRepository,
        settings: BrokerAccountStatusRefreshSettings,
        *,
        alpaca_gateway: AlpacaGateway | None = None,
        etrade_gateway: ETradeGateway | None = None,
        schwab_gateway: SchwabGateway | None = None,
        kalshi_gateway: KalshiGateway | None = None,
    ) -> None:
        self._trade_repo = trade_repo
        self._settings = settings
        self._alpaca_gateway = alpaca_gateway
        self._etrade_gateway = etrade_gateway
        self._schwab_gateway = schwab_gateway
        self._kalshi_gateway = kalshi_gateway

    def refresh_due_accounts(
        self, *, force: bool = False, trigger: RefreshTrigger = "scheduled"
    ) -> list[BrokerAccountRefreshOutcome]:
        outcomes: list[BrokerAccountRefreshOutcome] = []
        for record in self._trade_repo.list_account_records(limit=self._settings.batch_size):
            if not force and not self._is_due(record.account):
                continue
            outcomes.append(self.refresh_record(record, trigger=trigger))
        return outcomes

    def refresh_account(self, account_id: str, *, trigger: RefreshTrigger = "manual") -> BrokerAccountRefreshOutcome:
        record = self._trade_repo.get_account_record(account_id)
        if record is None:
            raise LookupError(f"Trade account '{account_id}' not found.")
        return self.refresh_record(record, trigger=trigger)

    def refresh_record(
        self,
        record: TradeAccountRecord,
        *,
        trigger: RefreshTrigger = "manual",
    ) -> BrokerAccountRefreshOutcome:
        account = record.account
        started_at = utc_now()
        with self._trade_repo.account_refresh_lock(account.accountId) as acquired:
            if not acquired:
                return BrokerAccountRefreshOutcome(
                    account=account,
                    status="in_progress",
                    message="Broker account refresh is already running.",
                    refreshed=False,
                )
            try:
                if account.provider == "alpaca":
                    outcome = self._refresh_alpaca(record, checked_at=started_at)
                elif account.provider == "etrade":
                    outcome = self._refresh_etrade(record, checked_at=started_at)
                elif account.provider == "schwab":
                    outcome = self._refresh_schwab(record, checked_at=started_at, trigger=trigger)
                elif account.provider == "kalshi":
                    outcome = self._refresh_kalshi(record, checked_at=started_at)
                else:
                    outcome = self._save_unreadable_account(
                        record,
                        checked_at=started_at,
                        message=f"Unsupported broker provider '{account.provider}'.",
                    )
            except Exception as exc:
                message = _summarize_error(exc)
                reconnect_required = isinstance(exc, SchwabGatewaySessionExpiredError)
                if self._should_degrade_alpaca_refresh_failure(account, exc):
                    outcome = self._save_degraded_account(
                        record,
                        checked_at=started_at,
                        message=message,
                    )
                    logger.warning(
                        "Broker account refresh degraded account_id=%s provider=%s environment=%s trigger=%s error=%s",
                        account.accountId,
                        account.provider,
                        account.environment,
                        trigger,
                        message,
                        exc_info=True,
                    )
                    logger.info(
                        "Broker account refresh completed account_id=%s provider=%s environment=%s trigger=%s status=%s",
                        outcome.account.accountId,
                        outcome.account.provider,
                        outcome.account.environment,
                        trigger,
                        outcome.status,
                    )
                    return outcome
                logger.warning(
                    "Broker account refresh failed account_id=%s provider=%s environment=%s trigger=%s error=%s",
                    account.accountId,
                    account.provider,
                    account.environment,
                    trigger,
                    message,
                    exc_info=True,
                )
                outcome = self._save_unreadable_account(
                    record,
                    checked_at=started_at,
                    message=message,
                    reconnect_required=reconnect_required,
                )

        logger.info(
            "Broker account refresh completed account_id=%s provider=%s environment=%s trigger=%s status=%s",
            outcome.account.accountId,
            outcome.account.provider,
            outcome.account.environment,
            trigger,
            outcome.status,
        )
        return outcome

    def action_response(
        self,
        *,
        account_id: str,
        action: BrokerAccountActionType,
        trigger: RefreshTrigger,
    ) -> BrokerAccountActionResponse:
        outcome = self.refresh_account(account_id, trigger=trigger)
        return BrokerAccountActionResponse(
            actionId=f"{action}-{uuid.uuid4().hex}",
            accountId=outcome.account.accountId,
            action=action,
            status=outcome.status,
            requestedAt=utc_now(),
            message=outcome.message,
            resultingConnectionHealth=self._connection_health(outcome.account),
            tradeReadiness=outcome.account.readiness,
            syncPaused=False,
        )

    def _is_due(self, account: TradeAccountSummary) -> bool:
        latest = _latest_timestamp(
            account.lastSyncedAt,
            account.snapshotAsOf,
            account.freshness.balancesAsOf,
            account.freshness.positionsAsOf,
            account.freshness.ordersAsOf,
        )
        if latest is None:
            return True
        return latest <= utc_now() - timedelta(seconds=self._settings.stale_after_seconds)

    @staticmethod
    def _sync_run_id() -> str:
        return f"broker-refresh-{uuid.uuid4().hex}"

    def _refresh_alpaca(
        self,
        record: TradeAccountRecord,
        *,
        checked_at: datetime,
    ) -> BrokerAccountRefreshOutcome:
        if self._alpaca_gateway is None:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Alpaca gateway is not initialized.",
            )
        sync_run_id = self._sync_run_id()
        activity_start = checked_at - timedelta(days=90)
        account_payload = self._alpaca_gateway.get_account(
            environment=record.account.environment,
            subject="broker-account-refresh",
        )
        positions_payload = self._alpaca_gateway.list_positions(
            environment=record.account.environment,
            subject="broker-account-refresh",
        )
        orders_payload = self._alpaca_gateway.list_orders(
            environment=record.account.environment,
            subject="broker-account-refresh",
            status="open",
        )
        activities_payload = self._alpaca_gateway.list_activities(
            environment=record.account.environment,
            subject="broker-account-refresh",
            activity_types=None,
            after=activity_start,
            until=checked_at,
            direction="desc",
            page_size=100,
        )
        positions = positions_from_payload(
            record.account, positions_payload, checked_at=checked_at, sync_run_id=sync_run_id
        )
        orders = orders_from_payload(record.account, orders_payload, checked_at=checked_at, sync_run_id=sync_run_id)
        activities = activity_rows_from_payload(
            record.account,
            activities_payload,
            checked_at=checked_at,
            sync_run_id=sync_run_id,
        )
        warnings = []
        updated = self._connected_account(
            record.account,
            checked_at=checked_at,
            sync_run_id=sync_run_id,
            normalization_warnings=warnings,
            cash=_to_float(_first_present(account_payload, "cash")),
            buying_power=_to_float(_first_present(account_payload, "buyingPower", "buying_power")),
            equity=_to_float(_first_present(account_payload, "equity", "portfolioValue", "portfolio_value")),
            account_number_masked=_mask_account(_first_present(account_payload, "accountNumber", "account_number")),
            base_currency=str(
                _first_present(account_payload, "currency", "baseCurrency") or record.account.baseCurrency
            ),
            position_count=len(positions),
            open_order_count=len(orders),
            pnl=_account_pnl_snapshot(
                positions=positions,
                activities=activities,
                checked_at=checked_at,
            ),
        )
        detail = record.detail.model_copy(update={"account": updated})
        self._trade_repo.save_account_snapshot(
            account=updated,
            detail=detail,
            positions=positions,
            orders=orders,
            activities=activities,
        )
        return BrokerAccountRefreshOutcome(
            account=updated,
            status="completed",
            message="Broker account refreshed.",
            refreshed=True,
        )

    def _refresh_etrade(
        self,
        record: TradeAccountRecord,
        *,
        checked_at: datetime,
    ) -> BrokerAccountRefreshOutcome:
        if self._etrade_gateway is None:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="E*TRADE gateway is not initialized.",
                reconnect_required=True,
            )
        session = self._etrade_gateway.get_session_state(environment=record.account.environment)
        if not session.get("configured"):
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message=f"E*TRADE {record.account.environment} credentials are not configured.",
            )
        if not session.get("connected"):
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message=f"E*TRADE {record.account.environment} OAuth session is not connected. Reconnect required.",
                reconnect_required=True,
            )
        if not record.providerAccountKey:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Configured E*TRADE account is missing provider_account_key.",
            )

        sync_run_id = self._sync_run_id()
        activity_start = checked_at - timedelta(days=90)
        balance = self._etrade_gateway.get_balance(
            environment=record.account.environment,
            account_key=record.providerAccountKey,
            subject="broker-account-refresh",
        )
        portfolio = self._etrade_gateway.get_portfolio(
            environment=record.account.environment,
            account_key=record.providerAccountKey,
            subject="broker-account-refresh",
        )
        orders_payload = self._etrade_gateway.list_orders(
            environment=record.account.environment,
            account_key=record.providerAccountKey,
            subject="broker-account-refresh",
            status="OPEN",
        )
        transactions_payload = self._etrade_gateway.list_transactions(
            environment=record.account.environment,
            account_key=record.providerAccountKey,
            subject="broker-account-refresh",
            start_date=activity_start.date().isoformat(),
            end_date=checked_at.date().isoformat(),
            count=500,
        )
        positions = positions_from_payload(
            record.account,
            _collect_named_nodes(portfolio, "Position", "position"),
            checked_at=checked_at,
            sync_run_id=sync_run_id,
        )
        orders = orders_from_payload(
            record.account,
            _collect_named_nodes(orders_payload, "Order", "order"),
            checked_at=checked_at,
            sync_run_id=sync_run_id,
        )
        activity = activity_rows_from_payload(
            record.account, transactions_payload, checked_at=checked_at, sync_run_id=sync_run_id
        )
        updated = self._connected_account(
            record.account,
            checked_at=checked_at,
            sync_run_id=sync_run_id,
            cash=self._etrade_cash(balance),
            buying_power=self._etrade_buying_power(balance),
            equity=self._etrade_equity(balance),
            position_count=len(positions),
            open_order_count=len(orders),
            pnl=_account_pnl_snapshot(
                positions=positions,
                activities=activity,
                checked_at=checked_at,
            ),
        )
        detail = record.detail.model_copy(update={"account": updated})
        self._trade_repo.save_account_snapshot(
            account=updated, detail=detail, positions=positions, orders=orders, activity=activity
        )
        return BrokerAccountRefreshOutcome(
            account=updated,
            status="completed",
            message="Broker account refreshed.",
            refreshed=True,
        )

    def _refresh_schwab(
        self,
        record: TradeAccountRecord,
        *,
        checked_at: datetime,
        trigger: RefreshTrigger,
    ) -> BrokerAccountRefreshOutcome:
        if self._schwab_gateway is None:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Schwab gateway is not initialized.",
                reconnect_required=True,
            )
        session = self._schwab_gateway.get_session_state()
        if not session.get("configured"):
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Schwab credentials are not configured.",
            )
        if not session.get("connected"):
            message = "Schwab OAuth session is not connected. Reconnect required."
            if trigger == "reconnect":
                message = self._start_schwab_auth_and_email(source="account_operations_reconnect")
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message=message,
                reconnect_required=True,
            )
        if not record.providerAccountKey:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Configured Schwab account is missing provider_account_key.",
            )

        sync_run_id = self._sync_run_id()
        activity_start = checked_at - timedelta(days=90)
        activity_start_text = _to_utc_z(activity_start)
        checked_at_text = _to_utc_z(checked_at)
        balance = self._schwab_gateway.get_balance(
            account_number=record.providerAccountKey,
            subject="broker-account-refresh",
        )
        positions_payload = self._schwab_gateway.get_positions(
            account_number=record.providerAccountKey,
            subject="broker-account-refresh",
        )
        orders_payload = self._schwab_gateway.list_orders(
            account_number=record.providerAccountKey,
            subject="broker-account-refresh",
            max_results=3000,
            from_entered_time=activity_start_text,
            to_entered_time=checked_at_text,
            status="WORKING",
        )
        transactions_payload = self._schwab_gateway.list_transactions(
            account_number=record.providerAccountKey,
            subject="broker-account-refresh",
            start_date=activity_start_text,
            end_date=checked_at_text,
        )
        positions = positions_from_payload(
            record.account,
            _collect_named_nodes(positions_payload, "positions", "position"),
            checked_at=checked_at,
            sync_run_id=sync_run_id,
        )
        orders = orders_from_payload(record.account, orders_payload, checked_at=checked_at, sync_run_id=sync_run_id)
        activity = activity_rows_from_payload(
            record.account, transactions_payload, checked_at=checked_at, sync_run_id=sync_run_id
        )
        updated = self._connected_account(
            record.account,
            checked_at=checked_at,
            sync_run_id=sync_run_id,
            cash=self._schwab_balance(balance, "cashBalance", "cashAvailableForWithdrawal", "availableFunds"),
            buying_power=self._schwab_balance(balance, "buyingPower", "cashAvailableForTrading", "availableFunds"),
            equity=self._schwab_balance(balance, "liquidationValue", "accountValue", "equity"),
            position_count=len(positions),
            open_order_count=len(orders),
            pnl=_account_pnl_snapshot(
                positions=positions,
                activities=activity,
                checked_at=checked_at,
            ),
        )
        detail = record.detail.model_copy(update={"account": updated})
        self._trade_repo.save_account_snapshot(
            account=updated, detail=detail, positions=positions, orders=orders, activity=activity
        )
        return BrokerAccountRefreshOutcome(
            account=updated,
            status="completed",
            message="Broker account refreshed.",
            refreshed=True,
        )

    def _start_schwab_auth_and_email(self, *, source: str) -> str:
        if self._schwab_gateway is None:
            return "Schwab OAuth session is not connected. Reconnect required."
        try:
            pending = self._schwab_gateway.start_connect(subject="account-operations", source=source)
        except Exception as exc:
            return (
                f"Schwab OAuth session is not connected. Failed to create authorization link: {_summarize_error(exc)}"
            )
        try:
            notifier = EmailNotifier()
            notifier.send_cloud_auth_link(
                str(pending["authorize_url"]),
                expires_at=str(pending.get("state_expires_at") or ""),
            )
            self._schwab_gateway.mark_connect_email_sent(
                state=str(pending["state"]),
                email_to=getattr(notifier, "to_address", None),
            )
        except EmailConfigurationError as exc:
            return (
                "Schwab OAuth session is not connected. Authorization link was created, "
                f"but email is not configured: {_summarize_error(exc)}"
            )
        except Exception as exc:
            return (
                "Schwab OAuth session is not connected. Authorization link was created, "
                f"but email delivery failed: {_summarize_error(exc)}"
            )
        return "Schwab OAuth session is not connected. A Schwab authorization link was emailed to the operator."

    def _refresh_kalshi(
        self,
        record: TradeAccountRecord,
        *,
        checked_at: datetime,
    ) -> BrokerAccountRefreshOutcome:
        if record.account.environment not in {"paper", "live"}:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Kalshi account operations v1 supports paper and live environments.",
            )
        if self._kalshi_gateway is None:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Kalshi gateway is not initialized.",
            )

        provider_key = str(record.providerAccountKey or "0").strip() or "0"
        try:
            subaccount = int(provider_key)
        except ValueError:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Configured Kalshi account has an invalid provider_account_key.",
            )
        if subaccount < 0:
            return self._save_unreadable_account(
                record,
                checked_at=checked_at,
                message="Configured Kalshi account has an invalid provider_account_key.",
            )

        provider_environment = "demo" if record.account.environment == "paper" else "live"
        sync_run_id = self._sync_run_id()
        balance = self._kalshi_payload(
            self._kalshi_gateway.get_balance(
                environment=provider_environment,
                subaccount=subaccount,
                subject="broker-account-refresh",
            )
        )

        failures: dict[str, str] = {}
        positions_payload: dict[str, Any] | None = None
        orders_payload: dict[str, Any] | None = None
        fills_payload: dict[str, Any] | None = None
        account_limits_payload: dict[str, Any] | None = None
        historical_cutoff_payload: dict[str, Any] | None = None

        try:
            positions_payload = self._collect_kalshi_pages(
                fetch=lambda cursor: self._kalshi_gateway.list_positions(
                    environment=provider_environment,
                    cursor=cursor,
                    limit=_KALSHI_REFRESH_PAGE_LIMIT,
                    subaccount=subaccount,
                    subject="broker-account-refresh",
                ),
                collection_keys=("market_positions", "event_positions"),
            )
        except Exception as exc:
            failures["positions"] = _summarize_error(exc)

        try:
            orders_payload = self._collect_kalshi_pages(
                fetch=lambda cursor: self._kalshi_gateway.list_orders(
                    environment=provider_environment,
                    cursor=cursor,
                    limit=_KALSHI_REFRESH_PAGE_LIMIT,
                    subaccount=subaccount,
                    subject="broker-account-refresh",
                ),
                collection_keys=("orders",),
            )
        except Exception as exc:
            failures["orders"] = _summarize_error(exc)

        try:
            fills_payload = self._collect_kalshi_pages(
                fetch=lambda cursor: self._kalshi_gateway.list_fills(
                    environment=provider_environment,
                    cursor=cursor,
                    limit=_KALSHI_REFRESH_PAGE_LIMIT,
                    subaccount=subaccount,
                    subject="broker-account-refresh",
                ),
                collection_keys=("fills",),
            )
        except Exception as exc:
            failures["fills"] = _summarize_error(exc)

        try:
            account_limits_payload = self._kalshi_payload(
                self._kalshi_gateway.get_account_limits(
                    environment=provider_environment,
                    subject="broker-account-refresh",
                )
            )
        except Exception as exc:
            failures["account_limits"] = _summarize_error(exc)

        try:
            historical_cutoff_payload = self._kalshi_payload(
                self._kalshi_gateway.get_historical_cutoff(
                    environment=provider_environment,
                    subject="broker-account-refresh",
                )
            )
        except Exception as exc:
            failures["historical_cutoff"] = _summarize_error(exc)

        warnings = [
            KalshiWarning(
                code="kalshi_domain_refresh_failed",
                message=f"Kalshi {domain} refresh failed: {message}",
                severity="warning",
                domain=domain,
            )
            for domain, message in sorted(failures.items())
        ]
        snapshot = normalize_kalshi_account_snapshot(
            account_id=record.account.accountId,
            environment=provider_environment,
            sync_run_id=sync_run_id,
            balance_payload=balance,
            positions_payload=positions_payload,
            orders_payload=orders_payload,
            fills_payload=fills_payload,
            account_limits_payload=account_limits_payload,
            historical_cutoff_payload=historical_cutoff_payload,
            source_observed_at=checked_at,
            ingested_at=checked_at,
            subaccount=subaccount,
            warnings=warnings,
        )
        if failures:
            snapshot = self._mark_kalshi_snapshot_degraded(snapshot, failures=failures, checked_at=checked_at)

        positions = project_kalshi_positions(snapshot) if "positions" not in failures else None
        orders = project_kalshi_orders(snapshot) if "orders" not in failures else None
        activities = project_kalshi_fills(snapshot) if "fills" not in failures else None
        realized_pnl, realized_as_of = _kalshi_realized_pnl_snapshot(snapshot)
        open_order_count = len(
            [order for order in orders or [] if order.status not in {"filled", "cancelled", "rejected", "expired"}]
        )
        cash = self._kalshi_money(balance, "balance")
        equity = self._kalshi_money(balance, "portfolioValue", "portfolio_value", "balance")
        updated = self._connected_kalshi_account(
            record.account,
            checked_at=checked_at,
            sync_run_id=sync_run_id,
            cash=cash,
            buying_power=cash,
            equity=equity,
            position_count=len(positions or []),
            open_order_count=open_order_count,
            degraded_domains=failures,
            pnl=_account_pnl_snapshot(
                positions=positions,
                activities=activities,
                checked_at=checked_at,
                realized_pnl=realized_pnl,
                realized_as_of=realized_as_of,
            ),
        )
        detail = record.detail.model_copy(update={"account": updated})
        self._trade_repo.save_account_snapshot(
            account=updated,
            detail=detail,
            positions=positions,
            orders=orders,
            activities=activities,
            kalshi_snapshot=snapshot,
        )
        message = "Kalshi account data refreshed."
        if failures:
            message = "Kalshi account data refreshed with degraded domains: " + ", ".join(sorted(failures))
        return BrokerAccountRefreshOutcome(
            account=updated,
            status="completed",
            message=message,
            refreshed=True,
        )

    def _connected_account(
        self,
        account: TradeAccountSummary,
        *,
        checked_at: datetime,
        sync_run_id: str,
        normalization_warnings: list | None = None,
        cash: float | None = None,
        buying_power: float | None = None,
        equity: float | None = None,
        account_number_masked: str | None = None,
        base_currency: str | None = None,
        position_count: int = 0,
        open_order_count: int = 0,
        pnl: TradePnlSnapshot | None = None,
    ) -> TradeAccountSummary:
        readiness = account.readiness
        readiness_reason = account.readinessReason
        if account.readiness != "blocked" and _is_clearable_refresh_failure_reason(account.readinessReason):
            readiness = "ready"
            readiness_reason = None
        elif account.readiness == "review" and not account.readinessReason:
            readiness = "ready"

        capabilities = account.capabilities.model_copy(
            update={
                "canReadAccount": True,
                "canReadPositions": True,
                "canReadOrders": True,
                "canReadHistory": True,
                "unsupportedReason": None,
            }
        )
        return account.model_copy(
            update={
                "accountNumberMasked": account_number_masked or account.accountNumberMasked,
                "baseCurrency": str(base_currency or account.baseCurrency).upper(),
                "readiness": readiness,
                "readinessReason": readiness_reason,
                "capabilities": capabilities,
                "cash": cash if cash is not None else account.cash,
                "buyingPower": buying_power if buying_power is not None else account.buyingPower,
                "equity": equity if equity is not None else account.equity,
                "openOrderCount": max(0, open_order_count),
                "positionCount": max(0, position_count),
                "pnl": pnl,
                "lastSyncedAt": checked_at,
                "snapshotAsOf": checked_at,
                "sourceObservedAt": checked_at,
                "syncRunId": sync_run_id,
                "normalizationWarnings": normalization_warnings or [],
                "freshness": TradeDataFreshness(
                    balancesState="fresh",
                    positionsState="fresh",
                    ordersState="fresh",
                    balancesAsOf=checked_at,
                    positionsAsOf=checked_at,
                    ordersAsOf=checked_at,
                    maxAgeSeconds=self._settings.stale_after_seconds,
                ),
            }
        )

    def _connected_kalshi_account(
        self,
        account: TradeAccountSummary,
        *,
        checked_at: datetime,
        sync_run_id: str,
        cash: float | None,
        buying_power: float | None,
        equity: float | None,
        position_count: int,
        open_order_count: int,
        degraded_domains: Mapping[str, str],
        pnl: TradePnlSnapshot | None = None,
    ) -> TradeAccountSummary:
        degraded = bool(degraded_domains)
        readiness = (
            "review"
            if degraded and account.readiness != "blocked"
            else "ready"
            if account.readiness != "blocked"
            else account.readiness
        )
        degraded_reason = None
        if degraded:
            degraded_reason = "Kalshi refresh degraded: " + ", ".join(
                f"{domain}={message}" for domain, message in sorted(degraded_domains.items())
            )
        capabilities = account.capabilities.model_copy(
            update={
                "canReadAccount": True,
                "canReadPositions": "positions" not in degraded_domains,
                "canReadOrders": "orders" not in degraded_domains,
                "canReadHistory": "fills" not in degraded_domains and "historical_cutoff" not in degraded_domains,
                "canPreview": False,
                "canSubmitPaper": account.environment == "paper",
                "canSubmitSandbox": False,
                "canSubmitLive": account.environment == "live",
                "canCancel": account.environment in {"paper", "live"},
                "supportsMarketOrders": False,
                "supportsLimitOrders": True,
                "supportsEquities": False,
                "supportsEtfs": False,
                "readOnly": False,
                "unsupportedReason": None,
            }
        )
        positions_state = "stale" if "positions" in degraded_domains else "fresh"
        orders_state = "stale" if {"orders", "fills"}.intersection(degraded_domains) else "fresh"
        return account.model_copy(
            update={
                "baseCurrency": "USD",
                "readiness": readiness,
                "readinessReason": degraded_reason
                if degraded
                else None
                if readiness == "ready"
                else account.readinessReason,
                "capabilities": capabilities,
                "cash": cash if cash is not None else account.cash,
                "buyingPower": buying_power if buying_power is not None else account.buyingPower,
                "equity": equity if equity is not None else account.equity,
                "openOrderCount": max(0, open_order_count),
                "positionCount": max(0, position_count),
                "pnl": pnl,
                "lastSyncedAt": checked_at,
                "snapshotAsOf": checked_at,
                "sourceObservedAt": checked_at,
                "syncRunId": sync_run_id,
                "freshness": TradeDataFreshness(
                    balancesState="fresh",
                    positionsState=positions_state,
                    ordersState=orders_state,
                    balancesAsOf=checked_at,
                    positionsAsOf=checked_at if positions_state == "fresh" else None,
                    ordersAsOf=checked_at if orders_state == "fresh" else None,
                    maxAgeSeconds=self._settings.stale_after_seconds,
                    staleReason=degraded_reason,
                ),
            }
        )

    def _should_degrade_alpaca_refresh_failure(self, account: TradeAccountSummary, exc: Exception) -> bool:
        if account.provider != "alpaca":
            return False
        if not self._had_successful_snapshot(account):
            return False
        if isinstance(exc, (AlpacaAuthError, AlpacaPermissionError, AlpacaNotConfiguredError, AlpacaInvalidResponseError)):
            return False
        return isinstance(exc, (AlpacaTimeoutError, AlpacaNetworkError, AlpacaServerError))

    def _had_successful_snapshot(self, account: TradeAccountSummary) -> bool:
        return _latest_timestamp(
            account.lastSyncedAt,
            account.freshness.balancesAsOf,
            account.freshness.positionsAsOf,
            account.freshness.ordersAsOf,
        ) is not None

    def _save_degraded_account(
        self,
        record: TradeAccountRecord,
        *,
        checked_at: datetime,
        message: str,
    ) -> BrokerAccountRefreshOutcome:
        account = self._degraded_account(record.account, message=message)
        detail = record.detail.model_copy(update={"account": account})
        self._trade_repo.save_account_snapshot(account=account, detail=detail)
        return BrokerAccountRefreshOutcome(
            account=account,
            status="failed",
            message=message,
            refreshed=True,
        )

    def _degraded_account(
        self,
        account: TradeAccountSummary,
        *,
        message: str,
    ) -> TradeAccountSummary:
        readiness = account.readiness
        readiness_reason = account.readinessReason
        if account.readiness != "blocked":
            readiness = "review"
            readiness_reason = message
        capabilities = account.capabilities.model_copy(
            update={
                "canReadAccount": True,
                "canReadPositions": True,
                "canReadOrders": True,
                "canReadHistory": True,
                "readOnly": False,
                "unsupportedReason": None,
            }
        )
        freshness = account.freshness.model_copy(
            update={
                "balancesState": "stale",
                "positionsState": "stale",
                "ordersState": "stale",
                "maxAgeSeconds": self._settings.stale_after_seconds,
                "staleReason": message,
            }
        )
        return account.model_copy(
            update={
                "readiness": readiness,
                "readinessReason": readiness_reason,
                "capabilities": capabilities,
                "freshness": freshness,
            }
        )

    def _save_unreadable_account(
        self,
        record: TradeAccountRecord,
        *,
        checked_at: datetime,
        message: str,
        reconnect_required: bool = False,
    ) -> BrokerAccountRefreshOutcome:
        account = self._unreadable_account(
            record.account,
            checked_at=checked_at,
            message=message,
            reconnect_required=reconnect_required,
        )
        detail = record.detail.model_copy(update={"account": account})
        self._trade_repo.save_account_snapshot(account=account, detail=detail)
        return BrokerAccountRefreshOutcome(
            account=account,
            status="completed" if reconnect_required else "failed",
            message=message,
            refreshed=True,
        )

    def _unreadable_account(
        self,
        account: TradeAccountSummary,
        *,
        checked_at: datetime,
        message: str,
        reconnect_required: bool,
    ) -> TradeAccountSummary:
        had_success = _latest_timestamp(
            account.lastSyncedAt,
            account.freshness.balancesAsOf,
            account.freshness.positionsAsOf,
            account.freshness.ordersAsOf,
        )
        state = "stale" if had_success else "unknown"
        capabilities = account.capabilities.model_copy(
            update={
                "canReadAccount": False,
                "canReadPositions": False,
                "canReadOrders": False,
                "readOnly": True,
                "unsupportedReason": message,
            }
        )
        readiness_reason = message
        if reconnect_required and "reconnect" not in message.lower():
            readiness_reason = f"{message} Reconnect required."
        return account.model_copy(
            update={
                "readiness": "review" if account.readiness != "blocked" else account.readiness,
                "readinessReason": readiness_reason,
                "capabilities": capabilities,
                "snapshotAsOf": checked_at,
                "freshness": TradeDataFreshness(
                    balancesState=state,
                    positionsState=state,
                    ordersState=state,
                    maxAgeSeconds=self._settings.stale_after_seconds,
                    staleReason=readiness_reason,
                ),
            }
        )

    def _positions_from_payload(
        self,
        account: TradeAccountSummary,
        payload: Any,
        *,
        checked_at: datetime,
    ) -> list[TradePosition]:
        positions: list[TradePosition] = []
        for item in _as_list(payload):
            mapping = _as_mapping(item)
            raw = mapping or item
            symbol = str(_first_present(raw, "symbol", "instrumentSymbol") or "").strip().upper()
            if not symbol:
                instrument = _as_mapping(_first_present(raw, "instrument"))
                symbol = str(_first_present(instrument, "symbol") or "").strip().upper()
            if not symbol:
                continue
            try:
                positions.append(
                    TradePosition(
                        accountId=account.accountId,
                        symbol=symbol,
                        assetClass=_asset_class(_first_present(raw, "assetClass", "securityType")),
                        quantity=_to_float(_first_present(raw, "quantity", "qty", "longQuantity")) or 0.0,
                        marketValue=_to_float(_first_present(raw, "marketValue", "market_value")) or 0.0,
                        averageEntryPrice=_to_float(
                            _first_present(raw, "averageEntryPrice", "avgEntryPrice", "averagePrice")
                        ),
                        lastPrice=_to_float(_first_present(raw, "lastPrice", "currentPrice", "current_price")),
                        costBasis=_to_float(_first_present(raw, "costBasis", "cost_basis")),
                        unrealizedPnl=_to_float(_first_present(raw, "unrealizedPnl", "unrealizedPL", "unrealized_pl")),
                        unrealizedPnlPercent=_to_float(
                            _first_present(raw, "unrealizedPnlPercent", "unrealizedPLPct", "unrealized_plpc")
                        ),
                        dayPnl=_to_float(_first_present(raw, "dayPnl", "unrealizedDayGain", "unrealized_intraday_pl")),
                        asOf=checked_at,
                    )
                )
            except ValueError:
                logger.debug(
                    "Skipping invalid broker position payload account_id=%s symbol=%s", account.accountId, symbol
                )
        return positions

    def _orders_from_payload(
        self,
        account: TradeAccountSummary,
        payload: Any,
        *,
        checked_at: datetime,
    ) -> list[TradeOrder]:
        orders: list[TradeOrder] = []
        for item in _as_list(payload):
            raw = _as_mapping(item) or item
            provider_order_id = str(_first_present(raw, "id", "orderId", "order_id") or "").strip()
            symbol = str(_first_present(raw, "symbol") or "").strip().upper()
            if not symbol:
                instrument = _as_mapping(_first_present(raw, "instrument"))
                symbol = str(_first_present(instrument, "symbol") or "").strip().upper()
            if not provider_order_id or not symbol:
                continue
            order_id = f"{account.accountId}:{provider_order_id}"[:128]
            try:
                orders.append(
                    TradeOrder(
                        orderId=order_id,
                        accountId=account.accountId,
                        provider=account.provider,
                        environment=account.environment,
                        status=_order_status(_first_present(raw, "status", "orderStatus")),
                        symbol=symbol,
                        side=_order_side(_first_present(raw, "side", "orderAction")),
                        orderType=_order_type(_first_present(raw, "type", "orderType", "priceType")),
                        timeInForce=_time_in_force(_first_present(raw, "timeInForce", "duration", "orderTerm")),
                        assetClass=_asset_class(_first_present(raw, "assetClass", "securityType")),
                        providerOrderId=provider_order_id,
                        quantity=_to_float(_first_present(raw, "qty", "quantity", "orderedQuantity")),
                        notional=_to_float(_first_present(raw, "notional")),
                        limitPrice=_to_float(_first_present(raw, "limitPrice", "limit_price")),
                        stopPrice=_to_float(_first_present(raw, "stopPrice", "stop_price")),
                        filledQuantity=_to_float(_first_present(raw, "filledQty", "filledQuantity")) or 0.0,
                        averageFillPrice=_to_float(_first_present(raw, "filledAvgPrice", "averageExecutionPrice")),
                        submittedAt=_to_datetime(_first_present(raw, "submittedAt", "enteredTime")),
                        createdAt=_to_datetime(_first_present(raw, "createdAt", "enteredTime")) or checked_at,
                        updatedAt=_to_datetime(_first_present(raw, "updatedAt", "closeTime")) or checked_at,
                    )
                )
            except ValueError:
                logger.debug(
                    "Skipping invalid broker order payload account_id=%s provider_order_id=%s",
                    account.accountId,
                    provider_order_id,
                )
        return orders

    def _activities_from_payload(
        self,
        account: TradeAccountSummary,
        payload: Any,
        *,
        checked_at: datetime,
    ) -> list[TradeBlotterRow]:
        activities: list[TradeBlotterRow] = []
        for item in _as_list(payload):
            raw = _as_mapping(item) or item
            provider_activity_id = str(
                _first_present(raw, "id", "activityId", "activity_id", "providerActivityId") or ""
            ).strip()
            provider_activity_type = str(
                _first_present(raw, "activityType", "activity_type", "type", "providerActivityType") or ""
            ).strip()
            if not provider_activity_id or not provider_activity_type:
                continue
            occurred_at = (
                _to_datetime(
                    _first_present(raw, "transactionTime", "transaction_time", "createdAt", "created_at", "date")
                )
                or checked_at
            )
            if occurred_at.tzinfo is None:
                occurred_at = occurred_at.replace(tzinfo=timezone.utc)
            provider_order_id = str(_first_present(raw, "orderId", "order_id", "providerOrderId") or "").strip() or None
            symbol = str(_first_present(raw, "symbol") or "").strip().upper() or None
            side_raw = str(_first_present(raw, "side") or "").strip().lower()
            side = side_raw if side_raw in {"buy", "sell"} else None
            row_id = f"{account.accountId}:{provider_activity_id}"[:128]
            if not row_id:
                row_id = f"{account.accountId}:{stable_hash({'activity': raw})[:32]}"
            try:
                activities.append(
                    TradeBlotterRow(
                        rowId=row_id,
                        accountId=account.accountId,
                        provider=account.provider,
                        environment=account.environment,
                        eventType=_activity_event_type(provider_activity_type),
                        occurredAt=occurred_at,
                        orderId=f"{account.accountId}:{provider_order_id}"[:128] if provider_order_id else None,
                        providerOrderId=provider_order_id,
                        providerActivityId=provider_activity_id,
                        providerActivityType=provider_activity_type,
                        symbol=symbol,
                        side=side,
                        status=_activity_status(provider_activity_type),
                        quantity=_to_float(_first_present(raw, "qty", "quantity", "cumQty", "cum_qty")),
                        price=_to_float(_first_present(raw, "price")),
                        fees=_to_float(_first_present(raw, "fee", "fees")),
                        realizedPnl=_to_float(_first_present(raw, "realizedPnl", "realized_pnl", "realizedPL")),
                        cashImpact=_to_float(_first_present(raw, "netAmount", "net_amount", "amount")),
                        note=str(_first_present(raw, "description", "note") or "").strip() or None,
                    )
                )
            except ValueError:
                logger.debug(
                    "Skipping invalid broker activity payload account_id=%s provider_activity_id=%s",
                    account.accountId,
                    provider_activity_id,
                )
        return activities

    @staticmethod
    def _etrade_balance_views(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        root = _as_mapping(payload.get("BalanceResponse") or payload)
        return [
            root,
            _as_mapping(root.get("Computed") or root.get("computed")),
            _as_mapping(root.get("accountBalance") or root.get("AccountBalance")),
            _as_mapping(root.get("Cash") or root.get("cash")),
            _as_mapping(root.get("Margin") or root.get("margin")),
        ]

    def _etrade_equity(self, payload: Mapping[str, Any]) -> float | None:
        return self._first_numeric_from_views(
            self._etrade_balance_views(payload),
            "netAccountValue",
            "totalAccountValue",
            "accountValue",
            "netLiquidation",
            "equity",
        )

    def _etrade_cash(self, payload: Mapping[str, Any]) -> float | None:
        return self._first_numeric_from_views(
            self._etrade_balance_views(payload),
            "cashBalance",
            "cashAvailableForWithdrawal",
            "cashAvailableForInvestment",
            "netCash",
            "availableCash",
        )

    def _etrade_buying_power(self, payload: Mapping[str, Any]) -> float | None:
        return self._first_numeric_from_views(
            self._etrade_balance_views(payload),
            "buyingPower",
            "marginBuyingPower",
            "cashBuyingPower",
            "cashAvailableForInvestment",
        )

    def _schwab_balance(self, payload: Mapping[str, Any], *keys: str) -> float | None:
        account_payload = _as_mapping(payload.get("securitiesAccount"))
        views = [
            payload,
            _as_mapping(payload.get("currentBalances")),
            _as_mapping(payload.get("initialBalances")),
            _as_mapping(account_payload.get("currentBalances")),
            _as_mapping(account_payload.get("initialBalances")),
        ]
        return self._first_numeric_from_views(views, *keys)

    @staticmethod
    def _kalshi_payload(payload: Any) -> dict[str, Any]:
        serialized = serialize_kalshi_payload(payload)
        return dict(serialized) if isinstance(serialized, Mapping) else {}

    def _collect_kalshi_pages(self, *, fetch, collection_keys: tuple[str, ...]) -> dict[str, Any]:
        combined: dict[str, Any] = {key: [] for key in collection_keys}
        cursor: str | None = None
        for _page_number in range(_KALSHI_REFRESH_MAX_PAGES):
            page = self._kalshi_payload(fetch(cursor))
            for key in collection_keys:
                combined[key].extend(_as_list(page.get(key)))
            cursor = str(page.get("cursor") or "").strip() or None
            if cursor is None:
                combined["cursor"] = None
                return combined
        combined["cursor"] = cursor
        return combined

    @staticmethod
    def _mark_kalshi_snapshot_degraded(
        snapshot: KalshiAccountSnapshot,
        *,
        failures: Mapping[str, str],
        checked_at: datetime,
    ) -> KalshiAccountSnapshot:
        updates = {
            domain: KalshiStreamFreshness(
                state="failed",
                as_of=checked_at,
                row_count=0,
                cursor_exhausted=False,
                stale_reason=message,
                warning_count=1,
            )
            for domain, message in failures.items()
        }
        return snapshot.model_copy(update={"freshness": snapshot.freshness.model_copy(update=updates)})

    @staticmethod
    def _kalshi_money(payload: Any, *keys: str) -> float | None:
        cents = _to_float(_first_present(payload, *keys))
        return cents / 100.0 if cents is not None else None

    @staticmethod
    def _first_numeric_from_views(views: list[Mapping[str, Any]], *keys: str) -> float | None:
        for view in views:
            value = _first_present(view, *keys)
            numeric = _to_float(value)
            if numeric is not None:
                return numeric
        return None

    @staticmethod
    def _sync_status(freshness: TradeDataFreshness) -> str:
        states = [freshness.balancesState, freshness.positionsState, freshness.ordersState]
        if all(state == "fresh" for state in states):
            return "fresh"
        if any(state == "stale" for state in states):
            return "stale"
        if all(state == "unknown" for state in states):
            return "never_synced"
        return "stale"

    def _connection_health(self, account: TradeAccountSummary) -> BrokerConnectionHealth:
        sync_status = self._sync_status(account.freshness)
        can_read = account.capabilities.canReadAccount
        latest = _latest_timestamp(
            account.lastSyncedAt,
            account.snapshotAsOf,
            account.freshness.balancesAsOf,
            account.freshness.positionsAsOf,
            account.freshness.ordersAsOf,
        )
        reconnect_required = (not can_read) and _is_connectivity_reason(
            account.capabilities.unsupportedReason or account.readinessReason or account.freshness.staleReason
        )
        connection_state = "connected"
        if reconnect_required:
            connection_state = "reconnect_required"
        elif not can_read:
            connection_state = "disconnected"
        elif sync_status != "fresh":
            connection_state = "degraded"

        return BrokerConnectionHealth(
            overallStatus="healthy"
            if can_read and sync_status == "fresh" and account.readiness == "ready"
            else "warning",
            authStatus="reauth_required" if reconnect_required else "authenticated" if can_read else "not_connected",
            connectionState=connection_state,
            syncStatus=sync_status,
            lastCheckedAt=latest or utc_now(),
            lastSuccessfulSyncAt=latest if can_read and sync_status in {"fresh", "stale"} else None,
            lastFailedSyncAt=latest if not can_read else None,
            staleReason=account.freshness.staleReason if sync_status in {"stale", "never_synced"} else None,
            failureMessage=account.capabilities.unsupportedReason if not can_read else None,
            syncPaused=False,
        )

async def run_broker_account_status_refresh_loop(
    service: BrokerAccountStatusRefreshService,
    settings: BrokerAccountStatusRefreshSettings,
    stop_event: asyncio.Event,
) -> None:
    logger.info(
        "Broker account status refresh worker starting interval_seconds=%s stale_after_seconds=%s batch_size=%s",
        settings.interval_seconds,
        settings.stale_after_seconds,
        settings.batch_size,
    )
    await asyncio.to_thread(service.refresh_due_accounts, force=True, trigger="scheduled")

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.interval_seconds)
            break
        except asyncio.TimeoutError:
            pass
        await asyncio.to_thread(service.refresh_due_accounts, trigger="scheduled")

    logger.info("Broker account status refresh worker stopped.")
