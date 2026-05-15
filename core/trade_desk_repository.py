from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from asset_allocation_contracts.trade_desk import (
    TradeAccountDetail,
    TradeAccountListResponse,
    TradeAccountSummary,
    TradeBlotterResponse,
    TradeBlotterRow,
    TradeDeskAuditEvent,
    TradeDeskAuditEventListResponse,
    TradeOrder,
    TradeOrderHistoryResponse,
    TradePosition,
    TradePositionListResponse,
)
from asset_allocation_contracts.kalshi_accounts import KalshiAccountSnapshot
from asset_allocation_runtime_common.foundation.postgres import connect


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def stable_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _json_payload(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return json.loads(value)
    return value


@dataclass(frozen=True)
class TradeAccountRecord:
    account: TradeAccountSummary
    detail: TradeAccountDetail
    providerAccountKey: str | None


@dataclass(frozen=True)
class TradeAccountSeedState:
    accountId: str
    enabled: bool
    provider: str
    environment: str
    providerAccountKey: str | None


@dataclass(frozen=True)
class IdempotencyRecord:
    requestHash: str
    responsePayload: dict[str, Any]


class TradeDeskRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    @property
    def dsn(self) -> str:
        return self._dsn

    def list_accounts(self) -> TradeAccountListResponse:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT account_payload
                    FROM core.trade_accounts
                    WHERE enabled = true
                    ORDER BY name, account_id
                    """
                )
                rows = cur.fetchall()
        accounts = [TradeAccountSummary.model_validate(_json_payload(row[0])) for row in rows]
        return TradeAccountListResponse(accounts=accounts, generatedAt=utc_now())

    def get_account_record(self, account_id: str) -> TradeAccountRecord | None:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT account_payload, detail_payload, provider_account_key
                    FROM core.trade_accounts
                    WHERE account_id = %s AND enabled = true
                    """,
                    (account_id,),
                )
                row = cur.fetchone()
        if not row:
            return None

        account = TradeAccountSummary.model_validate(_json_payload(row[0]))
        detail_payload = _json_payload(row[1])
        detail = (
            TradeAccountDetail.model_validate(detail_payload) if detail_payload else TradeAccountDetail(account=account)
        )
        provider_account_key = str(row[2]).strip() if row[2] else None
        return TradeAccountRecord(account=account, detail=detail, providerAccountKey=provider_account_key or None)

    def get_account_seed_state(self, account_id: str) -> TradeAccountSeedState | None:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT account_id, enabled, provider, environment, provider_account_key
                    FROM core.trade_accounts
                    WHERE account_id = %s
                    """,
                    (account_id,),
                )
                row = cur.fetchone()
        if not row:
            return None
        provider_account_key = str(row[4]).strip() if row[4] else None
        return TradeAccountSeedState(
            accountId=str(row[0]),
            enabled=bool(row[1]),
            provider=str(row[2]),
            environment=str(row[3]),
            providerAccountKey=provider_account_key or None,
        )

    def disable_account(self, account_id: str) -> bool:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE core.trade_accounts
                    SET enabled = false, updated_at = %s
                    WHERE account_id = %s AND enabled = true
                    """,
                    (utc_now(), account_id),
                )
                return bool(cur.rowcount)

    def list_account_records(self, *, limit: int | None = None) -> list[TradeAccountRecord]:
        query = """
            SELECT account_payload, detail_payload, provider_account_key
            FROM core.trade_accounts
            WHERE enabled = true
            ORDER BY name, account_id
        """
        params: tuple[Any, ...] = ()
        if limit is not None:
            query = f"{query}\nLIMIT %s"
            params = (max(1, int(limit)),)

        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(query, params)
                rows = cur.fetchall()

        records: list[TradeAccountRecord] = []
        for row in rows:
            account = TradeAccountSummary.model_validate(_json_payload(row[0]))
            detail_payload = _json_payload(row[1])
            detail = (
                TradeAccountDetail.model_validate(detail_payload)
                if detail_payload
                else TradeAccountDetail(account=account)
            )
            provider_account_key = str(row[2]).strip() if row[2] else None
            records.append(
                TradeAccountRecord(
                    account=account,
                    detail=detail,
                    providerAccountKey=provider_account_key or None,
                )
            )
        return records

    def upsert_account_seed(
        self,
        *,
        account: TradeAccountSummary,
        detail: TradeAccountDetail | None = None,
        provider_account_key: str | None,
        live_trading_allowed: bool = False,
        kill_switch_active: bool = False,
    ) -> tuple[bool, bool]:
        current = self.get_account_seed_state(account.accountId)
        created = current is None
        reenabled = current is not None and not current.enabled
        now = utc_now()
        account_payload = account.model_dump(mode="json")
        detail_payload = (detail or TradeAccountDetail(account=account)).model_dump(mode="json")

        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO core.trade_accounts (
                        account_id,
                        name,
                        provider,
                        environment,
                        provider_account_key,
                        account_number_masked,
                        base_currency,
                        enabled,
                        live_trading_allowed,
                        kill_switch_active,
                        account_payload,
                        detail_payload,
                        created_at,
                        updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, true, %s, %s, %s::jsonb, %s::jsonb, %s, %s)
                    ON CONFLICT (account_id) DO UPDATE
                    SET
                        name = EXCLUDED.name,
                        provider = EXCLUDED.provider,
                        environment = EXCLUDED.environment,
                        provider_account_key = EXCLUDED.provider_account_key,
                        account_number_masked = EXCLUDED.account_number_masked,
                        base_currency = EXCLUDED.base_currency,
                        enabled = true,
                        live_trading_allowed = EXCLUDED.live_trading_allowed,
                        kill_switch_active = EXCLUDED.kill_switch_active,
                        account_payload = EXCLUDED.account_payload,
                        detail_payload = EXCLUDED.detail_payload,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        account.accountId,
                        account.name,
                        account.provider,
                        account.environment,
                        provider_account_key,
                        account.accountNumberMasked,
                        account.baseCurrency,
                        bool(live_trading_allowed),
                        bool(kill_switch_active),
                        _json_dumps(account_payload),
                        _json_dumps(detail_payload),
                        now,
                        now,
                    ),
                )
        return created, reenabled

    @contextmanager
    def account_refresh_lock(self, account_id: str) -> Iterator[bool]:
        namespace = "broker_account_status_refresh"
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_try_advisory_lock(hashtext(%s), hashtext(%s))",
                    (namespace, account_id),
                )
                acquired = bool(cur.fetchone()[0])
                try:
                    yield acquired
                finally:
                    if acquired:
                        cur.execute(
                            "SELECT pg_advisory_unlock(hashtext(%s), hashtext(%s))",
                            (namespace, account_id),
                        )

    def save_account_snapshot(
        self,
        *,
        account: TradeAccountSummary,
        detail: TradeAccountDetail | None = None,
        positions: list[TradePosition] | None = None,
        orders: list[TradeOrder] | None = None,
        activity: list[TradeBlotterRow] | None = None,
        activities: list[TradeBlotterRow] | None = None,
        kalshi_snapshot: KalshiAccountSnapshot | None = None,
    ) -> None:
        account_payload = account.model_dump(mode="json")
        detail_payload = (detail or TradeAccountDetail(account=account)).model_dump(mode="json")
        activity_rows = activities if activities is not None else activity
        kalshi_snapshot_payload = kalshi_snapshot.model_dump(mode="json") if kalshi_snapshot is not None else None
        now = utc_now()
        terminal_statuses = ["filled", "cancelled", "rejected", "expired"]

        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE core.trade_accounts
                    SET
                        name = %s,
                        account_number_masked = %s,
                        base_currency = %s,
                        account_payload = %s::jsonb,
                        detail_payload = %s::jsonb,
                        updated_at = %s
                    WHERE account_id = %s AND enabled = true
                    """,
                    (
                        account.name,
                        account.accountNumberMasked,
                        account.baseCurrency,
                        _json_dumps(account_payload),
                        _json_dumps(detail_payload),
                        now,
                        account.accountId,
                    ),
                )

                if positions is not None:
                    cur.execute("DELETE FROM core.trade_positions WHERE account_id = %s", (account.accountId,))
                    for position in positions:
                        position_payload = position.model_dump(mode="json")
                        cur.execute(
                            """
                            INSERT INTO core.trade_positions (
                                account_id,
                                symbol,
                                position_payload,
                                as_of,
                                updated_at
                            )
                            VALUES (%s, %s, %s::jsonb, %s, %s)
                            ON CONFLICT (account_id, symbol) DO UPDATE
                            SET
                                position_payload = EXCLUDED.position_payload,
                                as_of = EXCLUDED.as_of,
                                updated_at = EXCLUDED.updated_at
                            """,
                            (
                                position.accountId,
                                position.symbol,
                                _json_dumps(position_payload),
                                position.asOf,
                                now,
                            ),
                        )

                if orders is not None:
                    cur.execute(
                        """
                        DELETE FROM core.trade_orders
                        WHERE account_id = %s AND status <> ALL(%s)
                        """,
                        (account.accountId, terminal_statuses),
                    )
                    for order in orders:
                        order_payload = order.model_dump(mode="json")
                        cur.execute(
                            """
                            INSERT INTO core.trade_orders (
                                order_id,
                                account_id,
                                provider,
                                environment,
                                status,
                                symbol,
                                side,
                                client_request_id,
                                idempotency_key,
                                provider_order_id,
                                request_hash,
                                request_payload,
                                response_payload,
                                order_payload,
                                reconciliation_required,
                                created_at,
                                updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}'::jsonb, '{}'::jsonb, %s::jsonb, %s, %s, %s)
                            ON CONFLICT (order_id) DO UPDATE
                            SET
                                status = EXCLUDED.status,
                                provider_order_id = EXCLUDED.provider_order_id,
                                order_payload = EXCLUDED.order_payload,
                                reconciliation_required = EXCLUDED.reconciliation_required,
                                updated_at = EXCLUDED.updated_at
                            """,
                            (
                                order.orderId,
                                order.accountId,
                                order.provider,
                                order.environment,
                                order.status,
                                order.symbol,
                                order.side,
                                order.clientRequestId,
                                order.idempotencyKey,
                                order.providerOrderId,
                                None,
                                _json_dumps(order_payload),
                                order.reconciliationRequired,
                                order.createdAt or now,
                                order.updatedAt or now,
                            ),
                        )

                if activity_rows is not None:
                    for row in activity_rows:
                        row_payload = row.model_dump(mode="json")
                        cur.execute(
                            """
                            INSERT INTO core.trade_blotter_activity (
                                row_id,
                                account_id,
                                provider,
                                environment,
                                provider_event_id,
                                provider_order_id,
                                event_type,
                                symbol,
                                source_observed_at,
                                occurred_at,
                                ingested_at,
                                event_payload,
                                created_at,
                                updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                            ON CONFLICT (row_id) DO UPDATE
                            SET
                                provider_event_id = EXCLUDED.provider_event_id,
                                provider_order_id = EXCLUDED.provider_order_id,
                                event_type = EXCLUDED.event_type,
                                symbol = EXCLUDED.symbol,
                                source_observed_at = EXCLUDED.source_observed_at,
                                occurred_at = EXCLUDED.occurred_at,
                                ingested_at = EXCLUDED.ingested_at,
                                event_payload = EXCLUDED.event_payload,
                                updated_at = EXCLUDED.updated_at
                            """,
                            (
                                row.rowId,
                                row.accountId,
                                row.provider,
                                row.environment,
                                row.providerEventId,
                                row.providerOrderId,
                                row.eventType,
                                row.symbol,
                                row.sourceObservedAt,
                                row.occurredAt,
                                row.ingestedAt or now,
                                _json_dumps(row_payload),
                                now,
                                now,
                            ),
                        )

                if kalshi_snapshot_payload is not None and kalshi_snapshot is not None:
                    cur.execute(
                        """
                        INSERT INTO core.kalshi_account_snapshots (
                            account_id,
                            provider_environment,
                            subaccount,
                            sync_run_id,
                            snapshot_payload,
                            generated_at,
                            updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)
                        ON CONFLICT (account_id) DO UPDATE
                        SET
                            provider_environment = EXCLUDED.provider_environment,
                            subaccount = EXCLUDED.subaccount,
                            sync_run_id = EXCLUDED.sync_run_id,
                            snapshot_payload = EXCLUDED.snapshot_payload,
                            generated_at = EXCLUDED.generated_at,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            account.accountId,
                            kalshi_snapshot.environment,
                            kalshi_snapshot.subaccount,
                            kalshi_snapshot.balance.lineage.sync_run_id if kalshi_snapshot.balance.lineage else None,
                            _json_dumps(kalshi_snapshot_payload),
                            kalshi_snapshot.generated_at,
                            now,
                        ),
                    )

    def get_kalshi_account_snapshot(self, account_id: str) -> KalshiAccountSnapshot | None:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT snapshot_payload
                    FROM core.kalshi_account_snapshots
                    WHERE account_id = %s
                    """,
                    (account_id,),
                )
                row = cur.fetchone()
        if not row:
            return None
        return KalshiAccountSnapshot.model_validate(_json_payload(row[0]))

    def list_positions(self, account_id: str) -> TradePositionListResponse:
        record = self.get_account_record(account_id)
        if record is None:
            raise LookupError(f"Trade account '{account_id}' not found.")

        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT position_payload
                    FROM core.trade_positions
                    WHERE account_id = %s
                    ORDER BY symbol
                    """,
                    (account_id,),
                )
                rows = cur.fetchall()
        positions = [TradePosition.model_validate(_json_payload(row[0])) for row in rows]
        return TradePositionListResponse(
            accountId=account_id,
            positions=positions,
            generatedAt=utc_now(),
            freshness=record.account.freshness,
            sourceObservedAt=record.account.sourceObservedAt,
            syncRunId=record.account.syncRunId,
            normalizationWarnings=record.account.normalizationWarnings,
            quarantinedRowCount=record.account.quarantinedRowCount,
        )

    def list_orders(self, account_id: str, *, include_terminal: bool = False) -> TradeOrderHistoryResponse:
        record = self.get_account_record(account_id)
        if record is None:
            raise LookupError(f"Trade account '{account_id}' not found.")

        terminal = ("filled", "cancelled", "rejected", "expired")
        predicate = "" if include_terminal else "AND status <> ALL(%s)"
        params: tuple[Any, ...] = (account_id,) if include_terminal else (account_id, list(terminal))
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT order_payload
                    FROM core.trade_orders
                    WHERE account_id = %s
                    {predicate}
                    ORDER BY updated_at DESC, created_at DESC
                    LIMIT 500
                    """,
                    params,
                )
                rows = cur.fetchall()
        orders = [TradeOrder.model_validate(_json_payload(row[0])) for row in rows]
        return TradeOrderHistoryResponse(
            accountId=account_id,
            orders=orders,
            generatedAt=utc_now(),
            sourceObservedAt=record.account.sourceObservedAt,
            syncRunId=record.account.syncRunId,
            normalizationWarnings=record.account.normalizationWarnings,
            quarantinedRowCount=record.account.quarantinedRowCount,
        )

    def get_order(self, account_id: str, order_id: str) -> TradeOrder | None:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT order_payload
                    FROM core.trade_orders
                    WHERE account_id = %s AND order_id = %s
                    """,
                    (account_id, order_id),
                )
                row = cur.fetchone()
        if not row:
            return None
        return TradeOrder.model_validate(_json_payload(row[0]))

    def list_history(self, account_id: str) -> TradeOrderHistoryResponse:
        return self.list_orders(account_id, include_terminal=True)

    def list_activity(
        self,
        account_id: str,
        *,
        since: datetime | None = None,
        limit: int = 500,
    ) -> TradeBlotterResponse:
        record = self.get_account_record(account_id)
        if record is None:
            raise LookupError(f"Trade account '{account_id}' not found.")

        predicate = "AND occurred_at >= %s" if since is not None else ""
        params: tuple[Any, ...] = (
            (account_id, since, max(1, min(int(limit), 1000)))
            if since is not None
            else (account_id, max(1, min(int(limit), 1000)))
        )
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT event_payload
                    FROM core.trade_blotter_activity
                    WHERE account_id = %s
                    {predicate}
                    ORDER BY occurred_at DESC, row_id DESC
                    LIMIT %s
                    """,
                    params,
                )
                rows = cur.fetchall()
        activity = [TradeBlotterRow.model_validate(_json_payload(row[0])) for row in rows]
        return TradeBlotterResponse(
            accountId=account_id,
            rows=activity,
            generatedAt=utc_now(),
            sourceObservedAt=record.account.sourceObservedAt,
            syncRunId=record.account.syncRunId,
            normalizationWarnings=record.account.normalizationWarnings,
            quarantinedRowCount=record.account.quarantinedRowCount,
        )

    def list_activities(self, account_id: str) -> TradeBlotterResponse:
        return self.list_activity(account_id)

    def list_audit_events(self, account_id: str, *, limit: int = 100) -> TradeDeskAuditEventListResponse:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT event_payload
                    FROM core.trade_desk_audit_events
                    WHERE account_id = %s
                    ORDER BY occurred_at DESC, event_id DESC
                    LIMIT %s
                    """,
                    (account_id, limit),
                )
                rows = cur.fetchall()
        events = [TradeDeskAuditEvent.model_validate(_json_payload(row[0])) for row in rows]
        return TradeDeskAuditEventListResponse(accountId=account_id, events=events, generatedAt=utc_now())

    def save_order(
        self,
        order: TradeOrder,
        *,
        request_payload: dict[str, Any] | None,
        response_payload: dict[str, Any] | None,
        request_hash: str | None,
    ) -> None:
        payload = order.model_dump(mode="json")
        now = utc_now()
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO core.trade_orders (
                        order_id,
                        account_id,
                        provider,
                        environment,
                        status,
                        symbol,
                        side,
                        client_request_id,
                        idempotency_key,
                        provider_order_id,
                        request_hash,
                        request_payload,
                        response_payload,
                        order_payload,
                        reconciliation_required,
                        created_at,
                        updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s)
                    ON CONFLICT (order_id) DO UPDATE
                    SET
                        status = EXCLUDED.status,
                        provider_order_id = EXCLUDED.provider_order_id,
                        response_payload = EXCLUDED.response_payload,
                        request_payload = EXCLUDED.request_payload,
                        order_payload = EXCLUDED.order_payload,
                        reconciliation_required = EXCLUDED.reconciliation_required,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        order.orderId,
                        order.accountId,
                        order.provider,
                        order.environment,
                        order.status,
                        order.symbol,
                        order.side,
                        order.clientRequestId,
                        order.idempotencyKey,
                        order.providerOrderId,
                        request_hash,
                        _json_dumps(request_payload or {}),
                        _json_dumps(response_payload or {}),
                        _json_dumps(payload),
                        order.reconciliationRequired,
                        now,
                        now,
                    ),
                )

    def get_order_request_payload(self, account_id: str, order_id: str) -> dict[str, Any]:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT request_payload
                    FROM core.trade_orders
                    WHERE account_id = %s AND order_id = %s
                    """,
                    (account_id, order_id),
                )
                row = cur.fetchone()
        if not row:
            return {}
        return _json_payload(row[0]) or {}

    def get_idempotency(self, account_id: str, action: str, idempotency_key: str) -> IdempotencyRecord | None:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT request_hash, response_payload
                    FROM core.trade_order_idempotency
                    WHERE account_id = %s AND action = %s AND idempotency_key = %s
                    """,
                    (account_id, action, idempotency_key),
                )
                row = cur.fetchone()
                if row:
                    cur.execute(
                        """
                        UPDATE core.trade_order_idempotency
                        SET replay_count = replay_count + 1, last_replayed_at = %s
                        WHERE account_id = %s AND action = %s AND idempotency_key = %s
                        """,
                        (utc_now(), account_id, action, idempotency_key),
                    )
        if not row:
            return None
        return IdempotencyRecord(requestHash=str(row[0]), responsePayload=_json_payload(row[1]) or {})

    def save_idempotency(
        self,
        *,
        account_id: str,
        action: str,
        idempotency_key: str,
        request_hash: str,
        actor: str | None,
        response_payload: dict[str, Any],
        provider_order_id: str | None,
    ) -> None:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO core.trade_order_idempotency (
                        account_id,
                        action,
                        idempotency_key,
                        request_hash,
                        actor,
                        response_payload,
                        provider_order_id,
                        created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                    ON CONFLICT (account_id, action, idempotency_key) DO NOTHING
                    """,
                    (
                        account_id,
                        action,
                        idempotency_key,
                        request_hash,
                        actor,
                        _json_dumps(response_payload),
                        provider_order_id,
                        utc_now(),
                    ),
                )

    def save_audit_event(self, event: TradeDeskAuditEvent) -> None:
        payload = event.model_dump(mode="json")
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO core.trade_desk_audit_events (
                        event_id,
                        account_id,
                        order_id,
                        provider,
                        environment,
                        event_type,
                        severity,
                        actor,
                        client_request_id,
                        idempotency_key,
                        status_before,
                        status_after,
                        event_payload,
                        occurred_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (event_id) DO NOTHING
                    """,
                    (
                        event.eventId,
                        event.accountId,
                        event.orderId,
                        event.provider,
                        event.environment,
                        event.eventType,
                        event.severity,
                        event.actor,
                        event.clientRequestId,
                        event.idempotencyKey,
                        event.statusBefore,
                        event.statusAfter,
                        _json_dumps(payload),
                        event.occurredAt,
                    ),
                )


def new_trade_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"
