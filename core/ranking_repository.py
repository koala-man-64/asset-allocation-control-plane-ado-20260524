from __future__ import annotations

import json
import logging
import os
import hashlib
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


def _upsert_published_ranking_schema_revision(
    cur: Any,
    *,
    name: str,
    version: int,
    description: str,
    payload: str,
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
            config_hash,
            published_at,
            created_at
        )
        VALUES (%s, %s, %s, %s, 'published', %s, NOW(), NOW())
        ON CONFLICT (schema_name, version)
        DO UPDATE SET
            description = EXCLUDED.description,
            config = EXCLUDED.config,
            status = EXCLUDED.status,
            config_hash = EXCLUDED.config_hash,
            published_at = COALESCE(core.ranking_schema_revisions.published_at, EXCLUDED.published_at)
        """,
        (name, version, description, payload, config_hash),
    )


class RankingRepository:
    def __init__(self, dsn: Optional[str] = None):
        self.dsn = dsn or os.environ.get("POSTGRES_DSN")
        if not self.dsn:
            logger.warning("POSTGRES_DSN not set. RankingRepository will not function.")

    def get_ranking_schema(self, name: str) -> Optional[dict[str, Any]]:
        if not self.dsn:
            return None
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT name, description, version, updated_at, config
                    FROM {RANKING_SCHEMAS_TABLE}
                    WHERE name = %s
                    """,
                    (name,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                columns = ["name", "description", "version", "updated_at", "config"]
                return dict(zip(columns, row))

    def list_ranking_schemas(self) -> list[dict[str, Any]]:
        if not self.dsn:
            return []
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT name, description, version, updated_at
                    FROM {RANKING_SCHEMAS_TABLE}
                    ORDER BY name
                    """
                )
                columns = ["name", "description", "version", "updated_at"]
                return [dict(zip(columns, row)) for row in cur.fetchall()]

    def save_ranking_schema(self, *, name: str, config: dict[str, Any], description: str = "") -> dict[str, Any]:
        if not self.dsn:
            raise ValueError("Database connection not configured")
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT version FROM {RANKING_SCHEMAS_TABLE} WHERE name = %s",
                    (name,),
                )
                row = cur.fetchone()
                next_version = (int(row[0]) + 1) if row else 1
                payload = json.dumps(config)
                config_hash = _stable_config_hash(config)
                cur.execute(
                    f"""
                    INSERT INTO {RANKING_SCHEMAS_TABLE} (name, description, version, config, updated_at)
                    VALUES (%s, %s, %s, %s, NOW())
                    ON CONFLICT (name)
                    DO UPDATE SET
                        description = EXCLUDED.description,
                        version = EXCLUDED.version,
                        config = EXCLUDED.config,
                        updated_at = NOW()
                    """,
                    (name, description, next_version, payload),
                )
                cur.execute(
                    """
                    INSERT INTO core.ranking_schema_revisions (
                        schema_name,
                        version,
                        description,
                        config,
                        status,
                        config_hash,
                        published_at,
                        created_at
                    )
                    VALUES (%s, %s, %s, %s, 'published', %s, NOW(), NOW())
                    ON CONFLICT (schema_name, version) DO NOTHING
                    """,
                    (name, next_version, description, payload, config_hash),
                )
        return {"name": name, "version": next_version, "description": description, "config": config}

    def create_ranking_schema_if_missing(
        self,
        *,
        name: str,
        config: dict[str, Any],
        description: str = "",
    ) -> dict[str, Any]:
        if not self.dsn:
            raise ValueError("Database connection not configured")

        payload = json.dumps(config)
        config_hash = _stable_config_hash(config)
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT version, description, config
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
                    _upsert_published_ranking_schema_revision(
                        cur,
                        name=name,
                        version=existing_version,
                        description=existing_description,
                        payload=json.dumps(existing_config),
                        config_hash=config_hash,
                    )
                    return {
                        "name": name,
                        "version": existing_version,
                        "description": existing_description,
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
                        created_at,
                        updated_at
                    )
                    VALUES (%s, %s, 1, %s, NOW(), NOW())
                    """,
                    (name, description, payload),
                )
                _upsert_published_ranking_schema_revision(
                    cur,
                    name=name,
                    version=1,
                    description=description,
                    payload=payload,
                    config_hash=config_hash,
                )
        return {"name": name, "version": 1, "description": description, "config": config, "created": True}

    def get_ranking_schema_revision(self, name: str, version: int | None = None) -> Optional[dict[str, Any]]:
        if not self.dsn:
            return None
        resolved_version = int(version) if version is not None else None
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                if resolved_version is None:
                    cur.execute(
                        """
                        SELECT schema_name, version, description, config, status, config_hash, published_at, created_at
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
                        SELECT schema_name, version, description, config, status, config_hash, published_at, created_at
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
                    "config_hash",
                    "published_at",
                    "created_at",
                ]
                return dict(zip(columns, row))

    def delete_ranking_schema(self, name: str) -> bool:
        if not self.dsn:
            raise ValueError("Database connection not configured")
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"DELETE FROM {RANKING_SCHEMAS_TABLE} WHERE name = %s RETURNING name",
                    (name,),
                )
                return cur.fetchone() is not None
