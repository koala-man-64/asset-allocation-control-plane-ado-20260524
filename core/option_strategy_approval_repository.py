from __future__ import annotations

import json
import os
import uuid
from typing import Any

from asset_allocation_runtime_common.foundation.postgres import connect


class OptionStrategyApprovalRepository:
    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or os.environ.get("POSTGRES_DSN")

    def _require_dsn(self) -> str:
        if not self.dsn:
            raise ValueError("Database connection not configured")
        return self.dsn

    def save_event(
        self,
        *,
        strategy_name: str | None,
        actor: str | None,
        event_type: str,
        severity: str,
        blocked: bool,
        summary: str,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        event_id = f"option-audit-{uuid.uuid4().hex}"
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO core.option_strategy_approval_audit (
                        event_id,
                        strategy_name,
                        actor,
                        event_type,
                        severity,
                        blocked,
                        summary,
                        details,
                        created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
                    RETURNING event_id, strategy_name, actor, event_type, severity, blocked, summary, details, created_at
                    """,
                    (
                        event_id,
                        strategy_name,
                        actor,
                        event_type,
                        severity,
                        bool(blocked),
                        summary,
                        json.dumps(details),
                    ),
                )
                row = cur.fetchone()
        columns = [
            "eventId",
            "strategyName",
            "actor",
            "eventType",
            "severity",
            "blocked",
            "summary",
            "details",
            "createdAt",
        ]
        return dict(zip(columns, row))

    def list_events(self, *, strategy_name: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        params: tuple[object, ...]
        where_clause = ""
        if strategy_name:
            where_clause = "WHERE strategy_name = %s"
            params = (strategy_name, limit)
        else:
            params = (limit,)
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                        event_id,
                        strategy_name,
                        actor,
                        event_type,
                        severity,
                        blocked,
                        summary,
                        details,
                        created_at
                    FROM core.option_strategy_approval_audit
                    {where_clause}
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    params,
                )
                rows = cur.fetchall()
        columns = [
            "eventId",
            "strategyName",
            "actor",
            "eventType",
            "severity",
            "blocked",
            "summary",
            "details",
            "createdAt",
        ]
        return [dict(zip(columns, row)) for row in rows]
