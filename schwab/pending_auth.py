"""Durable Schwab OAuth pending authorization coordination."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol

from asset_allocation_runtime_common.foundation.postgres import connect


DEFAULT_PENDING_AUTH_TTL_SECONDS = 600
PENDING_AUTH_STATUSES = {"pending", "completed", "expired", "cancelled"}


class SchwabPendingAuthorizationError(RuntimeError):
    """Raised when pending Schwab OAuth state cannot be persisted or consumed."""


def utcnow() -> datetime:
    return datetime.now(UTC)


def coerce_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def pending_auth_ttl_seconds_from_env() -> int:
    raw = (os.environ.get("SCHWAB_PENDING_AUTH_TTL_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_PENDING_AUTH_TTL_SECONDS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("SCHWAB_PENDING_AUTH_TTL_SECONDS must be an integer.") from exc
    if not 60 <= value <= 3600:
        raise ValueError("SCHWAB_PENDING_AUTH_TTL_SECONDS must be between 60 and 3600.")
    return value


@dataclass(frozen=True)
class SchwabPendingAuthorization:
    state: str
    subject: str | None
    source: str
    callback_url: str | None
    authorize_url: str
    status: str
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None = None
    email_sent_at: datetime | None = None
    email_to: str | None = None
    email_sent_count: int = 0

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"

    def expires_at_iso(self) -> str:
        return self.expires_at.astimezone(UTC).isoformat().replace("+00:00", "Z")


class SchwabPendingAuthorizationRepository(Protocol):
    def create_or_return_active(
        self,
        *,
        state: str,
        subject: str | None,
        source: str,
        callback_url: str | None,
        authorize_url: str,
        now: datetime,
        ttl: timedelta,
    ) -> SchwabPendingAuthorization:
        ...

    def get_active(self, *, now: datetime) -> SchwabPendingAuthorization | None:
        ...

    def get_pending_by_state(self, *, state: str, now: datetime) -> SchwabPendingAuthorization | None:
        ...

    def consume(self, *, state: str, now: datetime) -> SchwabPendingAuthorization | None:
        ...

    def expire(self, *, now: datetime) -> int:
        ...

    def cancel_all(self, *, now: datetime) -> int:
        ...

    def mark_email_sent(self, *, state: str, email_to: str | None, now: datetime) -> None:
        ...


def _row_to_pending(row: object) -> SchwabPendingAuthorization:
    if row is None:
        raise SchwabPendingAuthorizationError("Cannot map empty Schwab pending authorization row.")
    values = list(row)  # psycopg rows and test doubles are sequence-like.
    return SchwabPendingAuthorization(
        state=str(values[0]),
        subject=_optional_text(values[1]),
        source=str(values[2]),
        callback_url=_optional_text(values[3]),
        authorize_url=str(values[4]),
        status=str(values[5]),
        created_at=coerce_utc(values[6]),
        expires_at=coerce_utc(values[7]),
        completed_at=coerce_utc(values[8]) if values[8] is not None else None,
        email_sent_at=coerce_utc(values[9]) if values[9] is not None else None,
        email_to=_optional_text(values[10]),
        email_sent_count=int(values[11] or 0),
    )


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class PostgresSchwabPendingAuthorizationRepository:
    """Postgres-backed store for Schwab OAuth pending requests.

    Schwab browser redirects may omit ``state``. The schema and this repository
    therefore maintain exactly one active pending Schwab authorization globally.
    """

    _SELECT_COLUMNS = """
        state,
        subject,
        source,
        callback_url,
        authorize_url,
        status,
        created_at,
        expires_at,
        completed_at,
        email_sent_at,
        email_to,
        email_sent_count
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = str(dsn or "").strip()
        if not self._dsn:
            raise ValueError("POSTGRES_DSN is required for Schwab pending OAuth authorizations.")

    def create_or_return_active(
        self,
        *,
        state: str,
        subject: str | None,
        source: str,
        callback_url: str | None,
        authorize_url: str,
        now: datetime,
        ttl: timedelta,
    ) -> SchwabPendingAuthorization:
        current_time = coerce_utc(now)
        expires_at = current_time + ttl
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext('schwab_oauth_pending_authorizations'))")
                self._expire_with_cursor(cur, now=current_time)
                cur.execute(
                    f"""
                    SELECT {self._SELECT_COLUMNS}
                    FROM core.schwab_oauth_pending_authorizations
                    WHERE provider = 'schwab' AND status = 'pending'
                    ORDER BY created_at ASC
                    LIMIT 1
                    FOR UPDATE
                    """
                )
                row = cur.fetchone()
                if row is not None:
                    return _row_to_pending(row)

                cur.execute(
                    """
                    INSERT INTO core.schwab_oauth_pending_authorizations (
                        provider,
                        state,
                        subject,
                        source,
                        callback_url,
                        authorize_url,
                        status,
                        created_at,
                        expires_at,
                        updated_at
                    )
                    VALUES ('schwab', %s, %s, %s, %s, %s, 'pending', %s, %s, %s)
                    RETURNING
                        state,
                        subject,
                        source,
                        callback_url,
                        authorize_url,
                        status,
                        created_at,
                        expires_at,
                        completed_at,
                        email_sent_at,
                        email_to,
                        email_sent_count
                    """,
                    (
                        state,
                        subject,
                        source,
                        callback_url,
                        authorize_url,
                        current_time,
                        expires_at,
                        current_time,
                    ),
                )
                row = cur.fetchone()
        return _row_to_pending(row)

    def get_active(self, *, now: datetime) -> SchwabPendingAuthorization | None:
        current_time = coerce_utc(now)
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                self._expire_with_cursor(cur, now=current_time)
                cur.execute(
                    f"""
                    SELECT {self._SELECT_COLUMNS}
                    FROM core.schwab_oauth_pending_authorizations
                    WHERE provider = 'schwab' AND status = 'pending'
                    ORDER BY created_at ASC
                    LIMIT 1
                    """,
                )
                row = cur.fetchone()
        return _row_to_pending(row) if row is not None else None

    def get_pending_by_state(self, *, state: str, now: datetime) -> SchwabPendingAuthorization | None:
        current_time = coerce_utc(now)
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                self._expire_with_cursor(cur, now=current_time)
                cur.execute(
                    f"""
                    SELECT {self._SELECT_COLUMNS}
                    FROM core.schwab_oauth_pending_authorizations
                    WHERE provider = 'schwab' AND status = 'pending' AND state = %s
                    """,
                    (state,),
                )
                row = cur.fetchone()
        return _row_to_pending(row) if row is not None else None

    def consume(self, *, state: str, now: datetime) -> SchwabPendingAuthorization | None:
        current_time = coerce_utc(now)
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext('schwab_oauth_pending_authorizations'))")
                self._expire_with_cursor(cur, now=current_time)
                cur.execute(
                    f"""
                    UPDATE core.schwab_oauth_pending_authorizations
                    SET
                        status = 'completed',
                        completed_at = %s,
                        updated_at = %s
                    WHERE provider = 'schwab'
                      AND status = 'pending'
                      AND state = %s
                    RETURNING {self._SELECT_COLUMNS}
                    """,
                    (current_time, current_time, state),
                )
                row = cur.fetchone()
        return _row_to_pending(row) if row is not None else None

    def expire(self, *, now: datetime) -> int:
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                return self._expire_with_cursor(cur, now=coerce_utc(now))

    def cancel_all(self, *, now: datetime) -> int:
        current_time = coerce_utc(now)
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE core.schwab_oauth_pending_authorizations
                    SET status = 'cancelled', updated_at = %s
                    WHERE provider = 'schwab' AND status = 'pending'
                    """,
                    (current_time,),
                )
                return int(cur.rowcount or 0)

    def mark_email_sent(self, *, state: str, email_to: str | None, now: datetime) -> None:
        current_time = coerce_utc(now)
        with connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE core.schwab_oauth_pending_authorizations
                    SET
                        email_sent_at = %s,
                        email_to = %s,
                        email_sent_count = email_sent_count + 1,
                        updated_at = %s
                    WHERE provider = 'schwab' AND state = %s
                    """,
                    (current_time, email_to, current_time, state),
                )

    @staticmethod
    def _expire_with_cursor(cur: object, *, now: datetime) -> int:
        cur.execute(
            """
            UPDATE core.schwab_oauth_pending_authorizations
            SET status = 'expired', updated_at = %s
            WHERE provider = 'schwab'
              AND status = 'pending'
              AND expires_at <= %s
            """,
            (now, now),
        )
        return int(getattr(cur, "rowcount", 0) or 0)


class InMemorySchwabPendingAuthorizationRepository:
    """Small test double that preserves the one-active-pending invariant."""

    def __init__(self) -> None:
        self.rows: dict[str, SchwabPendingAuthorization] = {}

    def create_or_return_active(
        self,
        *,
        state: str,
        subject: str | None,
        source: str,
        callback_url: str | None,
        authorize_url: str,
        now: datetime,
        ttl: timedelta,
    ) -> SchwabPendingAuthorization:
        self.expire(now=now)
        active = self.get_active(now=now)
        if active is not None:
            return active
        pending = SchwabPendingAuthorization(
            state=state,
            subject=subject,
            source=source,
            callback_url=callback_url,
            authorize_url=authorize_url,
            status="pending",
            created_at=coerce_utc(now),
            expires_at=coerce_utc(now) + ttl,
        )
        self.rows[state] = pending
        return pending

    def get_active(self, *, now: datetime) -> SchwabPendingAuthorization | None:
        self.expire(now=now)
        pending = [row for row in self.rows.values() if row.status == "pending"]
        return min(pending, key=lambda row: row.created_at) if pending else None

    def get_pending_by_state(self, *, state: str, now: datetime) -> SchwabPendingAuthorization | None:
        self.expire(now=now)
        row = self.rows.get(state)
        return row if row is not None and row.status == "pending" else None

    def consume(self, *, state: str, now: datetime) -> SchwabPendingAuthorization | None:
        self.expire(now=now)
        row = self.rows.get(state)
        if row is None or row.status != "pending":
            return None
        consumed = replace(row, status="completed", completed_at=coerce_utc(now))
        self.rows[state] = consumed
        return consumed

    def expire(self, *, now: datetime) -> int:
        count = 0
        current_time = coerce_utc(now)
        for state, row in list(self.rows.items()):
            if row.status == "pending" and row.expires_at <= current_time:
                self.rows[state] = replace(row, status="expired")
                count += 1
        return count

    def cancel_all(self, *, now: datetime) -> int:
        count = 0
        for state, row in list(self.rows.items()):
            if row.status == "pending":
                self.rows[state] = replace(row, status="cancelled")
                count += 1
        return count

    def mark_email_sent(self, *, state: str, email_to: str | None, now: datetime) -> None:
        row = self.rows.get(state)
        if row is None:
            return
        self.rows[state] = replace(
            row,
            email_sent_at=coerce_utc(now),
            email_to=email_to,
            email_sent_count=row.email_sent_count + 1,
        )


__all__ = [
    "DEFAULT_PENDING_AUTH_TTL_SECONDS",
    "InMemorySchwabPendingAuthorizationRepository",
    "PostgresSchwabPendingAuthorizationRepository",
    "SchwabPendingAuthorization",
    "SchwabPendingAuthorizationError",
    "SchwabPendingAuthorizationRepository",
    "pending_auth_ttl_seconds_from_env",
    "utcnow",
]
