from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any, Optional

from asset_allocation_runtime_common.foundation.postgres import connect

logger = logging.getLogger(__name__)

RANKING_SCHEMAS_TABLE = "core.ranking_schemas"


def _stable_config_hash(config: dict[str, Any]) -> str:
    payload = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def _coerce_config_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Ranking schema config payload must be a JSON object.")


def _coerce_monitor_payload(value: Any) -> list[str]:
    if value is None:
        return []
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _usage_name_expression() -> str:
    ref_expr = "NULLIF(BTRIM(config #>> '{componentRefs,ranking,name}'), '')"
    legacy_expr = "NULLIF(BTRIM(config ->> 'rankingSchemaName'), '')"
    return f"COALESCE({legacy_expr}, {ref_expr})"


def _normalize_summary_payload(payload: dict[str, Any]) -> dict[str, Any]:
    payload["whatToMonitor"] = _coerce_monitor_payload(payload.get("whatToMonitor"))
    payload["config"] = _coerce_config_payload(payload.get("config"))
    return payload


def _normalize_revision_payload(payload: dict[str, Any]) -> dict[str, Any]:
    payload["whatToMonitor"] = _coerce_monitor_payload(payload.get("whatToMonitor"))
    payload["config"] = _coerce_config_payload(payload.get("config"))
    return payload


def _upsert_published_ranking_schema_revision(
    cur: Any,
    *,
    name: str,
    version: int,
    description: str,
    payload: str,
    status: str,
    intended_use: str,
    thesis: str,
    what_to_monitor_payload: str,
    config_hash: str,
) -> None:
    cur.execute(
        """
        INSERT INTO core.ranking_schema_revisions (
            schema_name,
            version,
            description,
            config,
            status,
            intended_use,
            thesis,
            what_to_monitor,
            config_hash,
            published_at,
            created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
        ON CONFLICT (schema_name, version)
        DO UPDATE SET
            description = EXCLUDED.description,
            config = EXCLUDED.config,
            status = EXCLUDED.status,
            intended_use = EXCLUDED.intended_use,
            thesis = EXCLUDED.thesis,
            what_to_monitor = EXCLUDED.what_to_monitor,
            config_hash = EXCLUDED.config_hash,
            published_at = COALESCE(core.ranking_schema_revisions.published_at, EXCLUDED.published_at)
        """,
        (
            name,
            version,
            description,
            payload,
            status,
            intended_use,
            thesis,
            what_to_monitor_payload,
            config_hash,
        ),
    )


class RankingRepository:
    def __init__(self, dsn: Optional[str] = None):
        self.dsn = dsn or os.environ.get("POSTGRES_DSN")
        if not self.dsn:
            logger.warning("POSTGRES_DSN not set. RankingRepository will not function.")

    def _require_dsn(self) -> str:
        if not self.dsn:
            raise ValueError("Database connection not configured")
        return self.dsn

    def get_ranking_schema(self, name: str) -> Optional[dict[str, Any]]:
        if not self.dsn:
            return None
        usage_name_expression = _usage_name_expression()
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    WITH usage AS (
                        SELECT COUNT(*) AS usage_count
                        FROM core.strategies
                        WHERE {usage_name_expression} = %s
                    )
                    SELECT
                        s.name,
                        s.description,
                        s.version,
                        s.archived,
                        COALESCE(usage.usage_count, 0),
                        s.status,
                        s.intended_use,
                        s.thesis,
                        s.what_to_monitor,
                        s.updated_at,
                        s.config
                    FROM {RANKING_SCHEMAS_TABLE} AS s
                    CROSS JOIN usage
                    WHERE s.name = %s
                    """,
                    (name, name),
                )
                row = cur.fetchone()
                if not row:
                    return None
                columns = [
                    "name",
                    "description",
                    "version",
                    "archived",
                    "usageCount",
                    "status",
                    "intendedUse",
                    "thesis",
                    "whatToMonitor",
                    "updatedAt",
                    "config",
                ]
                return _normalize_summary_payload(dict(zip(columns, row)))

    def list_ranking_schemas(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        if not self.dsn:
            return []
        usage_name_expression = _usage_name_expression()
        archived_filter = "" if include_archived else "WHERE s.archived = FALSE"
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    WITH usage AS (
                        SELECT
                            {usage_name_expression} AS name,
                            COUNT(*) AS usage_count
                        FROM core.strategies
                        WHERE {usage_name_expression} IS NOT NULL
                        GROUP BY {usage_name_expression}
                    )
                    SELECT
                        s.name,
                        s.description,
                        s.version,
                        s.archived,
                        COALESCE(usage.usage_count, 0),
                        s.status,
                        s.intended_use,
                        s.thesis,
                        s.what_to_monitor,
                        s.updated_at,
                        s.config
                    FROM {RANKING_SCHEMAS_TABLE} AS s
                    LEFT JOIN usage
                      ON usage.name = s.name
                    {archived_filter}
                    ORDER BY s.name
                    """
                )
                columns = [
                    "name",
                    "description",
                    "version",
                    "archived",
                    "usageCount",
                    "status",
                    "intendedUse",
                    "thesis",
                    "whatToMonitor",
                    "updatedAt",
                    "config",
                ]
                return [_normalize_summary_payload(dict(zip(columns, row))) for row in cur.fetchall()]

    def save_ranking_schema(
        self,
        *,
        name: str,
        config: dict[str, Any],
        description: str = "",
        status: str = "active",
        intended_use: str = "research",
        thesis: str = "",
        what_to_monitor: list[str] | None = None,
    ) -> dict[str, Any]:
        dsn = self._require_dsn()
        monitor_payload = json.dumps(what_to_monitor or [])
        payload = json.dumps(config)
        config_hash = _stable_config_hash(config)
        with connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT version FROM {RANKING_SCHEMAS_TABLE} WHERE name = %s", (name,))
                row = cur.fetchone()
                next_version = (int(row[0]) + 1) if row else 1
                cur.execute(
                    f"""
                    INSERT INTO {RANKING_SCHEMAS_TABLE} (
                        name,
                        description,
                        version,
                        config,
                        archived,
                        status,
                        intended_use,
                        thesis,
                        what_to_monitor,
                        created_at,
                        updated_at
                    )
                    VALUES (%s, %s, %s, %s, FALSE, %s, %s, %s, %s, NOW(), NOW())
                    ON CONFLICT (name)
                    DO UPDATE SET
                        description = EXCLUDED.description,
                        version = EXCLUDED.version,
                        config = EXCLUDED.config,
                        archived = FALSE,
                        status = EXCLUDED.status,
                        intended_use = EXCLUDED.intended_use,
                        thesis = EXCLUDED.thesis,
                        what_to_monitor = EXCLUDED.what_to_monitor,
                        updated_at = NOW()
                    """,
                    (
                        name,
                        description,
                        next_version,
                        payload,
                        status,
                        intended_use,
                        thesis,
                        monitor_payload,
                    ),
                )
                _upsert_published_ranking_schema_revision(
                    cur,
                    name=name,
                    version=next_version,
                    description=description,
                    payload=payload,
                    status=status,
                    intended_use=intended_use,
                    thesis=thesis,
                    what_to_monitor_payload=monitor_payload,
                    config_hash=config_hash,
                )
        return {
            "name": name,
            "version": next_version,
            "description": description,
            "archived": False,
            "status": status,
            "intendedUse": intended_use,
            "thesis": thesis,
            "whatToMonitor": what_to_monitor or [],
            "config": config,
        }

    def create_ranking_schema_if_missing(
        self,
        *,
        name: str,
        config: dict[str, Any],
        description: str = "",
        status: str = "active",
        intended_use: str = "research",
        thesis: str = "",
        what_to_monitor: list[str] | None = None,
    ) -> dict[str, Any]:
        dsn = self._require_dsn()
        payload = json.dumps(config)
        config_hash = _stable_config_hash(config)
        monitor_payload = json.dumps(what_to_monitor or [])
        with connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                        version,
                        description,
                        config,
                        status,
                        intended_use,
                        thesis,
                        what_to_monitor
                    FROM {RANKING_SCHEMAS_TABLE}
                    WHERE name = %s
                    """,
                    (name,),
                )
                row = cur.fetchone()
                if row:
                    existing_config = _coerce_config_payload(row[2])
                    if _stable_config_hash(existing_config) != config_hash:
                        raise ValueError(
                            f"Ranking schema '{name}' already exists with different config. "
                            "Rename the preset or reconcile the existing row before provisioning."
                        )
                    existing_version = int(row[0])
                    existing_description = str(row[1] or "")
                    existing_status = str(row[3] or "active")
                    existing_intended_use = str(row[4] or "research")
                    existing_thesis = str(row[5] or "")
                    existing_monitor = _coerce_monitor_payload(row[6])
                    _upsert_published_ranking_schema_revision(
                        cur,
                        name=name,
                        version=existing_version,
                        description=existing_description,
                        payload=json.dumps(existing_config),
                        status=existing_status,
                        intended_use=existing_intended_use,
                        thesis=existing_thesis,
                        what_to_monitor_payload=json.dumps(existing_monitor),
                        config_hash=config_hash,
                    )
                    return {
                        "name": name,
                        "version": existing_version,
                        "description": existing_description,
                        "archived": False,
                        "status": existing_status,
                        "intendedUse": existing_intended_use,
                        "thesis": existing_thesis,
                        "whatToMonitor": existing_monitor,
                        "config": existing_config,
                        "created": False,
                    }

                cur.execute(
                    f"""
                    INSERT INTO {RANKING_SCHEMAS_TABLE} (
                        name,
                        description,
                        version,
                        config,
                        archived,
                        status,
                        intended_use,
                        thesis,
                        what_to_monitor,
                        created_at,
                        updated_at
                    )
                    VALUES (%s, %s, 1, %s, FALSE, %s, %s, %s, %s, NOW(), NOW())
                    """,
                    (name, description, payload, status, intended_use, thesis, monitor_payload),
                )
                _upsert_published_ranking_schema_revision(
                    cur,
                    name=name,
                    version=1,
                    description=description,
                    payload=payload,
                    status=status,
                    intended_use=intended_use,
                    thesis=thesis,
                    what_to_monitor_payload=monitor_payload,
                    config_hash=config_hash,
                )
        return {
            "name": name,
            "version": 1,
            "description": description,
            "archived": False,
            "status": status,
            "intendedUse": intended_use,
            "thesis": thesis,
            "whatToMonitor": what_to_monitor or [],
            "config": config,
            "created": True,
        }

    def get_ranking_schema_revision(self, name: str, version: int | None = None) -> Optional[dict[str, Any]]:
        if not self.dsn:
            return None
        resolved_version = int(version) if version is not None else None
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                if resolved_version is None:
                    cur.execute(
                        """
                        SELECT
                            schema_name,
                            version,
                            description,
                            config,
                            status,
                            intended_use,
                            thesis,
                            what_to_monitor,
                            config_hash,
                            published_at,
                            created_at
                        FROM core.ranking_schema_revisions
                        WHERE schema_name = %s
                        ORDER BY version DESC
                        LIMIT 1
                        """,
                        (name,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT
                            schema_name,
                            version,
                            description,
                            config,
                            status,
                            intended_use,
                            thesis,
                            what_to_monitor,
                            config_hash,
                            published_at,
                            created_at
                        FROM core.ranking_schema_revisions
                        WHERE schema_name = %s AND version = %s
                        """,
                        (name, resolved_version),
                    )
                row = cur.fetchone()
                if not row:
                    return None
                columns = [
                    "name",
                    "version",
                    "description",
                    "config",
                    "status",
                    "intendedUse",
                    "thesis",
                    "whatToMonitor",
                    "configHash",
                    "publishedAt",
                    "createdAt",
                ]
                return _normalize_revision_payload(dict(zip(columns, row)))

    def list_ranking_schema_revisions(self, name: str) -> list[dict[str, Any]]:
        if not self.dsn:
            return []
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        schema_name,
                        version,
                        description,
                        config,
                        status,
                        intended_use,
                        thesis,
                        what_to_monitor,
                        config_hash,
                        published_at,
                        created_at
                    FROM core.ranking_schema_revisions
                    WHERE schema_name = %s
                    ORDER BY version DESC
                    """,
                    (name,),
                )
                columns = [
                    "name",
                    "version",
                    "description",
                    "config",
                    "status",
                    "intendedUse",
                    "thesis",
                    "whatToMonitor",
                    "configHash",
                    "publishedAt",
                    "createdAt",
                ]
                return [_normalize_revision_payload(dict(zip(columns, row))) for row in cur.fetchall()]

    def archive_ranking_schema(self, name: str) -> bool:
        dsn = self._require_dsn()
        with connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    UPDATE {RANKING_SCHEMAS_TABLE}
                    SET archived = TRUE, updated_at = NOW()
                    WHERE name = %s
                    RETURNING name
                    """,
                    (name,),
                )
                return cur.fetchone() is not None
