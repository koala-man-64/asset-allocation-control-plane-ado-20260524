from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional

from asset_allocation_runtime_common.foundation.postgres import connect

logger = logging.getLogger(__name__)


def stable_config_hash(config: dict[str, Any]) -> str:
    payload = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def _coerce_config_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Config library payload must be a JSON object.")


def _coerce_monitor_payload(value: Any) -> list[str]:
    if value is None:
        return []
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


@dataclass(frozen=True)
class ConfigFamily:
    key: str
    table: str
    revision_table: str
    revision_name_column: str
    strategy_name_field: str | None
    component_ref_field: str


RISK_POLICY_FAMILY = ConfigFamily(
    key="riskPolicy",
    table="core.risk_policy_configs",
    revision_table="core.risk_policy_config_revisions",
    revision_name_column="policy_name",
    strategy_name_field="riskPolicyName",
    component_ref_field="riskPolicy",
)
EXIT_RULE_SET_FAMILY = ConfigFamily(
    key="exitRuleSet",
    table="core.exit_rule_sets",
    revision_table="core.exit_rule_set_revisions",
    revision_name_column="rule_set_name",
    strategy_name_field="exitRuleSetName",
    component_ref_field="exitPolicy",
)
REBALANCE_POLICY_FAMILY = ConfigFamily(
    key="rebalancePolicy",
    table="core.rebalance_policy_configs",
    revision_table="core.rebalance_policy_config_revisions",
    revision_name_column="policy_name",
    strategy_name_field=None,
    component_ref_field="rebalance",
)
OPTION_STRATEGY_FAMILY = ConfigFamily(
    key="optionStrategy",
    table="core.option_strategy_configs",
    revision_table="core.option_strategy_config_revisions",
    revision_name_column="strategy_name",
    strategy_name_field=None,
    component_ref_field="optionStrategy",
)

FAMILIES_BY_KEY = {
    RISK_POLICY_FAMILY.key: RISK_POLICY_FAMILY,
    EXIT_RULE_SET_FAMILY.key: EXIT_RULE_SET_FAMILY,
    REBALANCE_POLICY_FAMILY.key: REBALANCE_POLICY_FAMILY,
    OPTION_STRATEGY_FAMILY.key: OPTION_STRATEGY_FAMILY,
}


class ConfigLibraryRepository:
    def __init__(self, dsn: Optional[str] = None):
        self.dsn = dsn or os.environ.get("POSTGRES_DSN")
        if not self.dsn:
            logger.warning("POSTGRES_DSN not set. ConfigLibraryRepository will not function.")

    def _require_dsn(self) -> str:
        if not self.dsn:
            raise ValueError("Database connection not configured")
        return self.dsn

    def _family(self, key: str) -> ConfigFamily:
        try:
            return FAMILIES_BY_KEY[key]
        except KeyError as exc:
            raise ValueError(f"Unknown config family '{key}'.") from exc

    def _usage_name_expression(self, family: ConfigFamily) -> str:
        ref_expr = f"NULLIF(BTRIM(config #>> '{{componentRefs,{family.component_ref_field},name}}'), '')"
        if not family.strategy_name_field:
            return ref_expr
        return f"COALESCE(NULLIF(BTRIM(config ->> '{family.strategy_name_field}'), ''), {ref_expr})"

    def list_configs(self, family_key: str, *, include_archived: bool = False) -> list[dict[str, Any]]:
        family = self._family(family_key)
        archived_filter = "" if include_archived else "WHERE c.archived = FALSE"
        usage_name_expression = self._usage_name_expression(family)
        sql = f"""
            WITH usage AS (
                SELECT
                    {usage_name_expression} AS name,
                    COUNT(*) AS usage_count
                FROM core.strategies
                WHERE {usage_name_expression} IS NOT NULL
                GROUP BY {usage_name_expression}
            )
            SELECT
                c.name,
                c.description,
                c.version,
                c.archived,
                COALESCE(usage.usage_count, 0),
                c.status,
                c.intended_use,
                c.thesis,
                c.what_to_monitor,
                c.updated_at,
                c.config
            FROM {family.table} AS c
            LEFT JOIN usage
              ON usage.name = c.name
            {archived_filter}
            ORDER BY c.name
        """
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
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
                items: list[dict[str, Any]] = []
                for row in cur.fetchall():
                    payload = dict(zip(columns, row))
                    payload["whatToMonitor"] = _coerce_monitor_payload(payload.get("whatToMonitor"))
                    payload["config"] = _coerce_config_payload(payload.get("config"))
                    items.append(payload)
                return items

    def get_config(self, family_key: str, name: str) -> dict[str, Any] | None:
        family = self._family(family_key)
        usage_name_expression = self._usage_name_expression(family)
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    WITH usage AS (
                        SELECT COUNT(*) AS usage_count
                        FROM core.strategies
                        WHERE {usage_name_expression} = %s
                    )
                    SELECT
                        c.name,
                        c.description,
                        c.version,
                        c.archived,
                        COALESCE(usage.usage_count, 0),
                        c.status,
                        c.intended_use,
                        c.thesis,
                        c.what_to_monitor,
                        c.updated_at,
                        c.config
                    FROM {family.table} AS c
                    CROSS JOIN usage
                    WHERE c.name = %s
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
                payload = dict(zip(columns, row))
                payload["whatToMonitor"] = _coerce_monitor_payload(payload.get("whatToMonitor"))
                payload["config"] = _coerce_config_payload(payload.get("config"))
                return payload

    def save_config(
        self,
        family_key: str,
        *,
        name: str,
        config: dict[str, Any],
        description: str = "",
        status: str = "active",
        intended_use: str = "research",
        thesis: str = "",
        what_to_monitor: list[str] | None = None,
    ) -> dict[str, Any]:
        family = self._family(family_key)
        payload = json.dumps(config)
        monitor_payload = json.dumps(what_to_monitor or [])
        config_hash = stable_config_hash(config)
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT version FROM {family.table} WHERE name = %s", (name,))
                row = cur.fetchone()
                next_version = (int(row[0]) + 1) if row else 1
                cur.execute(
                    f"""
                    INSERT INTO {family.table} (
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
                    (name, description, next_version, payload, status, intended_use, thesis, monitor_payload),
                )
                cur.execute(
                    f"""
                    INSERT INTO {family.revision_table} (
                        {family.revision_name_column},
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
                    ON CONFLICT ({family.revision_name_column}, version) DO NOTHING
                    """,
                    (
                        name,
                        next_version,
                        description,
                        payload,
                        status,
                        intended_use,
                        thesis,
                        monitor_payload,
                        config_hash,
                    ),
                )
        return {
            "name": name,
            "description": description,
            "version": next_version,
            "archived": False,
            "status": status,
            "intendedUse": intended_use,
            "thesis": thesis,
            "whatToMonitor": what_to_monitor or [],
            "config": config,
        }

    def create_config_if_missing(
        self,
        family_key: str,
        *,
        name: str,
        config: dict[str, Any],
        description: str = "",
        status: str = "active",
        intended_use: str = "research",
        thesis: str = "",
        what_to_monitor: list[str] | None = None,
    ) -> dict[str, Any]:
        family = self._family(family_key)
        payload = json.dumps(config)
        monitor_payload = json.dumps(what_to_monitor or [])
        config_hash = stable_config_hash(config)
        with connect(self._require_dsn()) as conn:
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
                    FROM {family.table}
                    WHERE name = %s
                    """,
                    (name,),
                )
                row = cur.fetchone()
                if row:
                    existing_config = _coerce_config_payload(row[2])
                    if stable_config_hash(existing_config) != config_hash:
                        raise ValueError(
                            f"{family.key} config '{name}' already exists with different config. "
                            "Rename the preset or reconcile the existing row before provisioning."
                        )
                    return {
                        "name": name,
                        "description": str(row[1] or ""),
                        "version": int(row[0]),
                        "archived": False,
                        "status": str(row[3] or ""),
                        "intendedUse": str(row[4] or ""),
                        "thesis": str(row[5] or ""),
                        "whatToMonitor": _coerce_monitor_payload(row[6]),
                        "config": existing_config,
                        "created": False,
                    }

                cur.execute(
                    f"""
                    INSERT INTO {family.table} (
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
                cur.execute(
                    f"""
                    INSERT INTO {family.revision_table} (
                        {family.revision_name_column},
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
                    VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
                    """,
                    (name, description, payload, status, intended_use, thesis, monitor_payload, config_hash),
                )
        return {
            "name": name,
            "description": description,
            "version": 1,
            "archived": False,
            "status": status,
            "intendedUse": intended_use,
            "thesis": thesis,
            "whatToMonitor": what_to_monitor or [],
            "config": config,
            "created": True,
        }

    def get_revision(self, family_key: str, name: str, version: int | None = None) -> dict[str, Any] | None:
        family = self._family(family_key)
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                if version is None:
                    cur.execute(
                        f"""
                        SELECT
                            {family.revision_name_column},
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
                        FROM {family.revision_table}
                        WHERE {family.revision_name_column} = %s
                        ORDER BY version DESC
                        LIMIT 1
                        """,
                        (name,),
                    )
                else:
                    cur.execute(
                        f"""
                        SELECT
                            {family.revision_name_column},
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
                        FROM {family.revision_table}
                        WHERE {family.revision_name_column} = %s AND version = %s
                        """,
                        (name, int(version)),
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
                payload = dict(zip(columns, row))
                payload["whatToMonitor"] = _coerce_monitor_payload(payload.get("whatToMonitor"))
                payload["config"] = _coerce_config_payload(payload.get("config"))
                return payload

    def list_revisions(self, family_key: str, name: str) -> list[dict[str, Any]]:
        family = self._family(family_key)
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                        {family.revision_name_column},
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
                    FROM {family.revision_table}
                    WHERE {family.revision_name_column} = %s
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
                items: list[dict[str, Any]] = []
                for row in cur.fetchall():
                    payload = dict(zip(columns, row))
                    payload["whatToMonitor"] = _coerce_monitor_payload(payload.get("whatToMonitor"))
                    payload["config"] = _coerce_config_payload(payload.get("config"))
                    items.append(payload)
                return items

    def archive_config(self, family_key: str, name: str) -> bool:
        family = self._family(family_key)
        with connect(self._require_dsn()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    UPDATE {family.table}
                    SET archived = TRUE, updated_at = NOW()
                    WHERE name = %s
                    RETURNING name
                    """,
                    (name,),
                )
                return cur.fetchone() is not None
