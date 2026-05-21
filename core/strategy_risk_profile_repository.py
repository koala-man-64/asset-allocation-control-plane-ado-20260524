from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any, Optional

from asset_allocation_runtime_common.foundation.postgres import connect

logger = logging.getLogger(__name__)
STRATEGY_RISK_PROFILES_TABLE = "core.strategy_risk_profiles"


def _stable_config_hash(config: dict[str, Any]) -> str:
    payload = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def _position_policy_regime_gate(config: Any) -> Any | None:
    if not isinstance(config, dict):
        return None
    position_policy = config.get("positionPolicy")
    if not isinstance(position_policy, dict):
        return None
    return position_policy.get("regimeGate")


class StrategyRiskProfileRepository:
    def __init__(self, dsn: Optional[str] = None):
        self.dsn = dsn or os.environ.get("POSTGRES_DSN")
        if not self.dsn:
            logger.warning("POSTGRES_DSN not set. StrategyRiskProfileRepository will not function.")

    def get_strategy_risk_profile(self, name: str) -> Optional[dict[str, Any]]:
        if not self.dsn:
            return None
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                        name,
                        description,
                        preset_class,
                        version,
                        is_system,
                        updated_at,
                        config,
                        (
                            SELECT COUNT(*)
                            FROM core.strategies AS s
                            WHERE COALESCE(NULLIF(BTRIM(s.config ->> 'riskProfileName'), ''), '') = srp.name
                        ) AS usage_count
                    FROM {STRATEGY_RISK_PROFILES_TABLE} AS srp
                    WHERE name = %s
                    """,
                    (name,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                columns = [
                    "name",
                    "description",
                    "presetClass",
                    "version",
                    "isSystem",
                    "updatedAt",
                    "config",
                    "usageCount",
                ]
                return dict(zip(columns, row))

    def list_strategy_risk_profiles(self) -> list[dict[str, Any]]:
        if not self.dsn:
            return []
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                        srp.name,
                        srp.description,
                        srp.preset_class,
                        srp.version,
                        srp.is_system,
                        srp.updated_at,
                        srp.config,
                        (
                            SELECT COUNT(*)
                            FROM core.strategies AS s
                            WHERE COALESCE(NULLIF(BTRIM(s.config ->> 'riskProfileName'), ''), '') = srp.name
                        ) AS usage_count
                    FROM {STRATEGY_RISK_PROFILES_TABLE} AS srp
                    ORDER BY srp.is_system DESC, srp.name
                    """
                )
                columns = [
                    "name",
                    "description",
                    "presetClass",
                    "version",
                    "isSystem",
                    "updatedAt",
                    "config",
                    "usageCount",
                ]
                summaries: list[dict[str, Any]] = []
                for row in cur.fetchall():
                    summary = dict(zip(columns, row))
                    summary["regimeGate"] = _position_policy_regime_gate(summary.get("config"))
                    summary.pop("config", None)
                    summaries.append(summary)
                return summaries

    def save_strategy_risk_profile(
        self,
        *,
        name: str,
        description: str = "",
        config: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.dsn:
            raise ValueError("Database connection not configured")

        preset_class = str(config.get("presetClass") or "").strip()
        if not preset_class:
            raise ValueError("Strategy risk profile config must include presetClass.")

        payload = json.dumps(config)
        config_hash = _stable_config_hash(config)

        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT version, is_system
                    FROM {STRATEGY_RISK_PROFILES_TABLE}
                    WHERE name = %s
                    """,
                    (name,),
                )
                row = cur.fetchone()
                if row and bool(row[1]):
                    raise ValueError(f"System strategy risk profile '{name}' is immutable. Clone it to make changes.")
                next_version = (int(row[0]) + 1) if row else 1

                cur.execute(
                    f"""
                    INSERT INTO {STRATEGY_RISK_PROFILES_TABLE} (
                        name,
                        description,
                        preset_class,
                        version,
                        is_system,
                        config,
                        updated_at
                    )
                    VALUES (%s, %s, %s, %s, FALSE, %s, NOW())
                    ON CONFLICT (name)
                    DO UPDATE SET
                        description = EXCLUDED.description,
                        preset_class = EXCLUDED.preset_class,
                        version = EXCLUDED.version,
                        config = EXCLUDED.config,
                        updated_at = NOW()
                    """,
                    (name, description, preset_class, next_version, payload),
                )
                cur.execute(
                    """
                    INSERT INTO core.strategy_risk_profile_revisions (
                        risk_profile_name,
                        version,
                        description,
                        preset_class,
                        is_system,
                        config,
                        status,
                        config_hash,
                        published_at,
                        created_at
                    )
                    VALUES (%s, %s, %s, %s, FALSE, %s, 'published', %s, NOW(), NOW())
                    ON CONFLICT (risk_profile_name, version) DO NOTHING
                    """,
                    (name, next_version, description, preset_class, payload, config_hash),
                )

        return {
            "name": name,
            "description": description,
            "presetClass": preset_class,
            "version": next_version,
            "isSystem": False,
            "config": config,
        }

    def get_strategy_risk_profile_revision(self, name: str, version: int | None = None) -> Optional[dict[str, Any]]:
        if not self.dsn:
            return None
        resolved_version = int(version) if version is not None else None
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                if resolved_version is None:
                    cur.execute(
                        """
                        SELECT
                            risk_profile_name,
                            version,
                            description,
                            preset_class,
                            is_system,
                            config,
                            status,
                            config_hash,
                            published_at,
                            created_at
                        FROM core.strategy_risk_profile_revisions
                        WHERE risk_profile_name = %s
                        ORDER BY version DESC
                        LIMIT 1
                        """,
                        (name,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT
                            risk_profile_name,
                            version,
                            description,
                            preset_class,
                            is_system,
                            config,
                            status,
                            config_hash,
                            published_at,
                            created_at
                        FROM core.strategy_risk_profile_revisions
                        WHERE risk_profile_name = %s AND version = %s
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
                    "presetClass",
                    "isSystem",
                    "config",
                    "status",
                    "configHash",
                    "publishedAt",
                    "createdAt",
                ]
                return dict(zip(columns, row))

    def get_strategy_risk_profile_references(self, name: str) -> dict[str, list[str]]:
        if not self.dsn:
            return {"strategies": []}
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT name
                    FROM core.strategies
                    WHERE COALESCE(NULLIF(BTRIM(config ->> 'riskProfileName'), ''), '') = %s
                    ORDER BY name
                    """,
                    (name,),
                )
                strategies = [str(row[0]) for row in cur.fetchall()]
        return {"strategies": strategies}

    def delete_strategy_risk_profile(self, name: str) -> bool:
        if not self.dsn:
            raise ValueError("Database connection not configured")
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    DELETE FROM {STRATEGY_RISK_PROFILES_TABLE}
                    WHERE name = %s
                      AND is_system = FALSE
                    RETURNING name
                    """,
                    (name,),
                )
                return cur.fetchone() is not None
