import os
import json
import hashlib
import logging
from typing import Any, Optional, Dict

from asset_allocation_runtime_common.foundation.postgres import connect
from core.ranking_engine.naming import slugify_strategy_output_table

logger = logging.getLogger(__name__)
STRATEGIES_TABLE = "core.strategies"


def _stable_config_hash(config: Dict) -> str:
    payload = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def _coerce_config_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Strategy config payload must be a JSON object.")


def normalize_strategy_config_document(config: Any) -> Dict:
    if not isinstance(config, dict):
        return {}

    normalized = json.loads(json.dumps(config))

    regime_policy = normalized.get("regimePolicy")
    if isinstance(regime_policy, dict):
        if regime_policy.get("enabled") is False:
            normalized.pop("regimePolicy", None)
        else:
            regime_policy.pop("enabled", None)
            normalized["regimePolicy"] = regime_policy
            if normalized.get("regimeSource") in (None, {}):
                normalized["regimeSource"] = {
                    "modelName": regime_policy.get("modelName") or "default-regime",
                    "modelVersion": regime_policy.get("modelVersion"),
                }

    raw_exits = normalized.get("exits")
    if isinstance(raw_exits, list):
        cleaned_exits: list[dict[str, Any]] = []
        for raw_rule in raw_exits:
            if not isinstance(raw_rule, dict):
                continue
            if raw_rule.get("enabled") is False:
                continue
            cleaned_rule = dict(raw_rule)
            cleaned_rule.pop("enabled", None)
            cleaned_exits.append(cleaned_rule)
        normalized["exits"] = cleaned_exits

    return normalized


def _as_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {}


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


_COMPONENT_REF_KEYS = {
    "universe": ("universeConfigName", "universeConfigVersion"),
    "ranking": ("rankingSchemaName", "rankingSchemaVersion"),
    "regimePolicy": ("regimePolicyConfigName", "regimePolicyConfigVersion"),
    "riskPolicy": ("riskPolicyName", "riskPolicyVersion"),
    "exitPolicy": ("exitRuleSetName", "exitRuleSetVersion"),
    "rebalance": (None, None),
}


def _component_ref(config: dict[str, Any], key: str) -> tuple[str | None, int | None]:
    refs = _as_mapping(config.get("componentRefs"))
    ref = _as_mapping(refs.get(key))
    name = str(ref.get("name") or "").strip() or None
    version = _optional_int(ref.get("version"))
    return name, version


def _set_component_ref(config: dict[str, Any], key: str, name: str | None, version: int | None) -> None:
    if not name:
        return
    refs = _as_mapping(config.get("componentRefs"))
    refs[key] = {"name": name, "version": int(version or 1)}
    config["componentRefs"] = refs


def _remove_component_ref(config: dict[str, Any], key: str) -> None:
    refs = _as_mapping(config.get("componentRefs"))
    if key not in refs:
        return
    refs = dict(refs)
    refs.pop(key, None)
    if refs:
        config["componentRefs"] = refs
    else:
        config.pop("componentRefs", None)


def _iter_regime_gate_strategy_refs(config: dict[str, Any]) -> list[tuple[str, str, int]]:
    gate_refs: list[tuple[str, str, int]] = []
    raw_gates = _as_mapping(config.get("regimeGates"))
    for raw_gate_name, raw_gate in raw_gates.items():
        gate_name = str(raw_gate_name or "").strip()
        if not gate_name:
            raise ValueError("regimeGates keys must be non-empty gate names.")
        gate = _as_mapping(raw_gate)
        allocations = gate.get("allocations")
        if not isinstance(allocations, list) or not allocations:
            raise ValueError(f"regimeGates.{gate_name}.allocations must contain at least one strategy allocation.")
        for index, raw_allocation in enumerate(allocations):
            allocation = _as_mapping(raw_allocation)
            strategy_ref = _as_mapping(allocation.get("strategyRef"))
            ref_name = str(strategy_ref.get("name") or "").strip()
            ref_version = _optional_int(strategy_ref.get("version"))
            try:
                weight = float(allocation.get("weight"))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"regimeGates.{gate_name}.allocations[{index}].weight must be positive.") from exc
            if not ref_name or ref_version is None:
                raise ValueError(
                    f"regimeGates.{gate_name}.allocations[{index}].strategyRef must include name and version."
                )
            if weight <= 0:
                raise ValueError(f"regimeGates.{gate_name}.allocations[{index}].weight must be positive.")
            gate_refs.append((gate_name, ref_name, ref_version))
    return gate_refs


def _validate_regime_gate_strategy_refs(cur, *, current_strategy_name: str, config: dict[str, Any]) -> None:
    gate_refs = _iter_regime_gate_strategy_refs(config)
    if not gate_refs:
        return
    if config.get("regimeSource") in (None, {}):
        raise ValueError("regimeSource is required when strategy regimeGates are configured.")

    current_key = str(current_strategy_name or "").strip().casefold()
    for gate_name, ref_name, ref_version in gate_refs:
        if ref_name.casefold() == current_key:
            raise ValueError(f"regimeGates.{gate_name} cannot reference strategy '{current_strategy_name}' itself.")
        referenced_revision = _resolve_revision(
            cur,
            table="core.strategy_revisions",
            name_column="strategy_name",
            label="Strategy",
            name=ref_name,
            version=ref_version,
        )
        referenced_config = _as_mapping(referenced_revision.get("config"))
        if _as_mapping(referenced_config.get("regimeGates")):
            raise ValueError(
                f"regimeGates.{gate_name} references strategy '{ref_name}' version {ref_version}, "
                "but nested regime playbooks are not supported in v1."
            )


def _dual_write_component_ref(
    config: dict[str, Any],
    key: str,
    *,
    name: str | None,
    version: int | None,
) -> None:
    _set_component_ref(config, key, name, version)
    name_field, version_field = _COMPONENT_REF_KEYS[key]
    if name and name_field:
        config[name_field] = name
    if version is not None and version_field:
        config[version_field] = int(version)


def _resolve_revision(
    cur,
    *,
    table: str,
    name_column: str,
    label: str,
    name: str,
    version: int | None,
) -> dict[str, Any]:
    if version is None:
        cur.execute(
            f"""
            SELECT {name_column}, version, description, config
            FROM {table}
            WHERE {name_column} = %s
            ORDER BY version DESC
            LIMIT 1
            """,
            (name,),
        )
    else:
        cur.execute(
            f"""
            SELECT {name_column}, version, description, config
            FROM {table}
            WHERE {name_column} = %s AND version = %s
            """,
            (name, int(version)),
        )
    row = cur.fetchone()
    if not row:
        suffix = f" version {version}" if version is not None else ""
        raise ValueError(f"{label} '{name}'{suffix} not found.")
    return dict(zip(["name", "version", "description", "config"], row))


def _generated_provenance_id(strategy_name: str, strategy_version: int, generation_request_id: str) -> str:
    seed = f"{strategy_name}:{strategy_version}:{generation_request_id}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    normalized_name = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in strategy_name.strip())
    return f"{normalized_name[:80]}:{strategy_version}:{digest}"


def _insert_generated_strategy_provenance(
    cur: Any,
    *,
    strategy_name: str,
    strategy_version: int,
    provenance: Dict[str, Any],
    actor: str | None,
) -> str:
    generation_request_id = str(provenance.get("generationRequestId") or "").strip()
    provenance_id = _generated_provenance_id(strategy_name, strategy_version, generation_request_id)
    cur.execute(
        """
        INSERT INTO core.generated_strategy_provenance (
            provenance_id,
            strategy_name,
            strategy_version,
            generation_request_id,
            prompt_fingerprint,
            prompt_summary,
            source_context,
            model,
            generated_at,
            output_fingerprint,
            assumptions,
            warnings,
            unresolved_requirements,
            actor,
            created_at,
            updated_at
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s,
            %s::jsonb, %s::jsonb, %s::jsonb, %s, NOW(), NOW()
        )
        """,
        (
            provenance_id,
            strategy_name,
            strategy_version,
            generation_request_id,
            str(provenance.get("promptFingerprint") or "").strip(),
            str(provenance.get("promptSummary") or "").strip(),
            json.dumps(provenance.get("sourceContext") or []),
            str(provenance.get("model") or "").strip(),
            provenance.get("generatedAt"),
            str(provenance.get("outputFingerprint") or "").strip(),
            json.dumps(provenance.get("assumptions") or []),
            json.dumps(provenance.get("warnings") or []),
            json.dumps(provenance.get("unresolvedRequirements") or []),
            actor,
        ),
    )
    return provenance_id


class StrategyRepository:
    def __init__(self, dsn: Optional[str] = None):
        self.dsn = dsn or os.environ.get("POSTGRES_DSN")
        if not self.dsn:
            logger.warning("POSTGRES_DSN not set. StrategyRepository will not function.")

    def get_strategy_config(self, name: str) -> Optional[Dict]:
        """
        Retrieves a strategy configuration by name.
        Returns the 'config' JSONB content as a dictionary.
        """
        if not self.dsn:
            return None
            
        try:
            with connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT config FROM {STRATEGIES_TABLE} WHERE name = %s",
                        (name,)
                    )
                    row = cur.fetchone()
                    if row:
                        return normalize_strategy_config_document(row[0])
                    return None
        except Exception as e:
            logger.error(f"Failed to fetch strategy '{name}': {e}")
            raise

    def get_strategy(self, name: str) -> Optional[Dict]:
        """
        Retrieves metadata and configuration for a strategy by name.
        """
        if not self.dsn:
            return None

        try:
            with connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"""
                        SELECT name, type, description, output_table_name, updated_at, config
                        FROM {STRATEGIES_TABLE}
                        WHERE name = %s
                        """,
                        (name,),
                    )
                    row = cur.fetchone()
                    if not row:
                        return None
                    columns = ["name", "type", "description", "output_table_name", "updated_at", "config"]
                    payload = dict(zip(columns, row))
                    payload["config"] = normalize_strategy_config_document(payload.get("config"))
                    return payload
        except Exception as e:
            logger.error(f"Failed to fetch strategy detail '{name}': {e}")
            raise

    def save_strategy(
        self,
        name: str,
        config: Dict,
        strategy_type: str = "configured",
        description: str = "",
        *,
        generated_provenance: Dict[str, Any] | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """
        Upserts a strategy configuration.
        """
        if not self.dsn:
            raise ValueError("Database connection not configured")
        normalized_config = normalize_strategy_config_document(config)

        try:
            with connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    output_table_name = slugify_strategy_output_table(name)
                    ranking_ref_name, ranking_ref_version = _component_ref(normalized_config, "ranking")
                    universe_ref_name, universe_ref_version = _component_ref(normalized_config, "universe")
                    regime_ref_name, regime_ref_version = _component_ref(normalized_config, "regimePolicy")
                    risk_ref_name, risk_ref_version = _component_ref(normalized_config, "riskPolicy")
                    exit_ref_name, exit_ref_version = _component_ref(normalized_config, "exitPolicy")
                    rebalance_ref_name, rebalance_ref_version = _component_ref(normalized_config, "rebalance")

                    ranking_schema_name = (
                        ranking_ref_name or str(normalized_config.get("rankingSchemaName") or "").strip() or None
                    )
                    universe_name = (
                        universe_ref_name or str(normalized_config.get("universeConfigName") or "").strip() or None
                    )
                    ranking_schema_version = ranking_ref_version or _optional_int(
                        normalized_config.get("rankingSchemaVersion")
                    )
                    universe_version = universe_ref_version or _optional_int(normalized_config.get("universeConfigVersion"))
                    if ranking_schema_name:
                        ranking_revision = _resolve_revision(
                            cur,
                            table="core.ranking_schema_revisions",
                            name_column="schema_name",
                            label="Ranking schema",
                            name=ranking_schema_name,
                            version=ranking_schema_version,
                        )
                        ranking_schema_version = int(ranking_revision["version"])
                        _dual_write_component_ref(
                            normalized_config,
                            "ranking",
                            name=ranking_schema_name,
                            version=ranking_schema_version,
                        )

                    if universe_name:
                        universe_revision = _resolve_revision(
                            cur,
                            table="core.universe_config_revisions",
                            name_column="universe_name",
                            label="Universe config",
                            name=universe_name,
                            version=universe_version,
                        )
                        universe_version = int(universe_revision["version"])
                        _dual_write_component_ref(
                            normalized_config,
                            "universe",
                            name=universe_name,
                            version=universe_version,
                        )

                    regime_policy_name = (
                        regime_ref_name or str(normalized_config.get("regimePolicyConfigName") or "").strip() or None
                    )
                    regime_policy_version = regime_ref_version or _optional_int(
                        normalized_config.get("regimePolicyConfigVersion")
                    )
                    if normalized_config.get("regimeSource") in (None, {}) and isinstance(normalized_config.get("regimePolicy"), dict):
                        regime_policy_config = _as_mapping(normalized_config.get("regimePolicy"))
                        normalized_config["regimeSource"] = {
                            "modelName": regime_policy_config.get("modelName") or "default-regime",
                            "modelVersion": regime_policy_config.get("modelVersion"),
                        }
                    if normalized_config.get("regimeSource") in (None, {}) and regime_policy_name:
                        regime_policy_revision = _resolve_revision(
                            cur,
                            table="core.regime_policy_config_revisions",
                            name_column="policy_name",
                            label="Regime policy config",
                            name=regime_policy_name,
                            version=regime_policy_version,
                        )
                        regime_policy_version = int(regime_policy_revision["version"])
                        resolved_regime_policy = _as_mapping(regime_policy_revision.get("config"))
                        normalized_config["regimeSource"] = {
                            "modelName": resolved_regime_policy.get("modelName") or "default-regime",
                            "modelVersion": resolved_regime_policy.get("modelVersion"),
                        }
                    regime_policy_name = None
                    regime_policy_version = None
                    normalized_config.pop("regimePolicy", None)
                    normalized_config.pop("regimePolicyConfigName", None)
                    normalized_config.pop("regimePolicyConfigVersion", None)
                    _remove_component_ref(normalized_config, "regimePolicy")

                    rebalance_policy_name = rebalance_ref_name
                    rebalance_policy_version = rebalance_ref_version
                    if rebalance_policy_name:
                        rebalance_policy_revision = _resolve_revision(
                            cur,
                            table="core.rebalance_policy_config_revisions",
                            name_column="policy_name",
                            label="Rebalance policy config",
                            name=rebalance_policy_name,
                            version=rebalance_policy_version,
                        )
                        rebalance_policy_version = int(rebalance_policy_revision["version"])
                        _dual_write_component_ref(
                            normalized_config,
                            "rebalance",
                            name=rebalance_policy_name,
                            version=rebalance_policy_version,
                        )
                        rebalance_policy_config = _as_mapping(rebalance_policy_revision.get("config"))
                        resolved_rebalance_policy = _as_mapping(
                            rebalance_policy_config.get("policy", rebalance_policy_config)
                        )
                        if rebalance_policy_config.get("regimeGate") is not None:
                            resolved_rebalance_policy["regimeGate"] = rebalance_policy_config.get("regimeGate")
                        normalized_config["rebalancePolicy"] = resolved_rebalance_policy

                    risk_policy_name = risk_ref_name or str(normalized_config.get("riskPolicyName") or "").strip() or None
                    risk_policy_version = risk_ref_version or _optional_int(normalized_config.get("riskPolicyVersion"))
                    if risk_policy_name:
                        risk_policy_revision = _resolve_revision(
                            cur,
                            table="core.risk_policy_config_revisions",
                            name_column="policy_name",
                            label="Risk policy config",
                            name=risk_policy_name,
                            version=risk_policy_version,
                        )
                        risk_policy_version = int(risk_policy_revision["version"])
                        _dual_write_component_ref(
                            normalized_config,
                            "riskPolicy",
                            name=risk_policy_name,
                            version=risk_policy_version,
                        )
                        risk_policy_config = _as_mapping(risk_policy_revision.get("config"))
                        resolved_policy = _as_mapping(risk_policy_config.get("policy", risk_policy_config))
                        normalized_config["strategyRiskPolicy"] = resolved_policy
                        if risk_policy_config.get("regimeGate") is not None:
                            normalized_config["riskRegimeGate"] = risk_policy_config.get("regimeGate")

                    exit_rule_set_name = (
                        exit_ref_name or str(normalized_config.get("exitRuleSetName") or "").strip() or None
                    )
                    exit_rule_set_version = exit_ref_version or _optional_int(normalized_config.get("exitRuleSetVersion"))
                    if exit_rule_set_name:
                        exit_rule_set_revision = _resolve_revision(
                            cur,
                            table="core.exit_rule_set_revisions",
                            name_column="rule_set_name",
                            label="Exit rule set",
                            name=exit_rule_set_name,
                            version=exit_rule_set_version,
                        )
                        exit_rule_set_version = int(exit_rule_set_revision["version"])
                        _dual_write_component_ref(
                            normalized_config,
                            "exitPolicy",
                            name=exit_rule_set_name,
                            version=exit_rule_set_version,
                        )
                        exit_rule_set_config = _as_mapping(exit_rule_set_revision.get("config"))
                        normalized_config["intrabarConflictPolicy"] = (
                            str(exit_rule_set_config.get("intrabarConflictPolicy") or "").strip() or "stop_first"
                        )
                        normalized_config["exits"] = (
                            exit_rule_set_config.get("exits")
                            if isinstance(exit_rule_set_config.get("exits"), list)
                            else []
                        )
                        if exit_rule_set_config.get("regimeGate") is not None:
                            normalized_config["exitRegimeGate"] = exit_rule_set_config.get("regimeGate")

                    _validate_regime_gate_strategy_refs(cur, current_strategy_name=name, config=normalized_config)

                    requires_regime_source = (
                        bool(_as_mapping(normalized_config.get("rebalancePolicy")).get("regimeGate"))
                        or normalized_config.get("riskRegimeGate") is not None
                        or normalized_config.get("exitRegimeGate") is not None
                        or _as_mapping(normalized_config.get("positionPolicy")).get("regimeGate") is not None
                    )
                    if requires_regime_source and normalized_config.get("regimeSource") in (None, {}):
                        raise ValueError(
                            "regimeSource is required when rebalance, risk, exit, or position configuration uses regimeGate."
                        )

                    risk_profile_name = str(normalized_config.get("riskProfileName") or "").strip() or None
                    risk_profile_version: int | None = None
                    if risk_profile_name:
                        cur.execute(
                            "SELECT version FROM core.strategy_risk_profiles WHERE name = %s",
                            (risk_profile_name,),
                        )
                        risk_profile_row = cur.fetchone()
                        if risk_profile_row:
                            risk_profile_version = int(risk_profile_row[0])

                    config_hash = _stable_config_hash(normalized_config)
                    cur.execute(
                        f"""
                        INSERT INTO {STRATEGIES_TABLE} (name, config, type, description, output_table_name, updated_at)
                        VALUES (%s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (name)
                        DO UPDATE SET
                            config = EXCLUDED.config,
                            type = EXCLUDED.type,
                            description = EXCLUDED.description,
                            output_table_name = EXCLUDED.output_table_name,
                            updated_at = NOW()
                        """,
                        (name, json.dumps(normalized_config), strategy_type, description, output_table_name)
                    )

                    cur.execute(
                        """
                        SELECT COALESCE(MAX(version), 0) + 1
                        FROM core.strategy_revisions
                        WHERE strategy_name = %s
                        """,
                        (name,),
                    )
                    revision_row = cur.fetchone()
                    next_version = int(revision_row[0]) if revision_row and revision_row[0] else 1
                    cur.execute(
                        """
                        INSERT INTO core.strategy_revisions (
                            strategy_name,
                            version,
                            description,
                            config,
                            ranking_schema_name,
                            ranking_schema_version,
                            universe_name,
                            universe_version,
                            risk_profile_name,
                            risk_profile_version,
                            regime_policy_name,
                            regime_policy_version,
                            risk_policy_name,
                            risk_policy_version,
                            rebalance_policy_name,
                            rebalance_policy_version,
                            exit_rule_set_name,
                            exit_rule_set_version,
                            status,
                            config_hash,
                            published_at,
                            created_at
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, 'published', %s, NOW(), NOW()
                        )
                        """,
                        (
                            name,
                            next_version,
                            description,
                            json.dumps(normalized_config),
                            ranking_schema_name,
                            ranking_schema_version,
                            universe_name,
                            universe_version,
                            risk_profile_name,
                            risk_profile_version,
                            regime_policy_name,
                            regime_policy_version,
                            risk_policy_name,
                            risk_policy_version,
                            rebalance_policy_name,
                            rebalance_policy_version,
                            exit_rule_set_name,
                            exit_rule_set_version,
                            config_hash,
                        ),
                    )
                    provenance_id = None
                    if generated_provenance is not None:
                        provenance_id = _insert_generated_strategy_provenance(
                            cur,
                            strategy_name=name,
                            strategy_version=next_version,
                            provenance=generated_provenance,
                            actor=actor,
                        )
                    return {
                        "name": name,
                        "version": next_version,
                        "provenance_id": provenance_id,
                    }
        except Exception as e:
            logger.error(f"Failed to save strategy '{name}': {e}")
            raise

    def create_strategy_if_missing(
        self,
        *,
        name: str,
        config: Dict,
        strategy_type: str = "configured",
        description: str = "",
    ) -> dict[str, Any]:
        if not self.dsn:
            raise ValueError("Database connection not configured")

        normalized_config = normalize_strategy_config_document(config)
        config_hash = _stable_config_hash(normalized_config)
        with connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT name, type, description, config
                    FROM {STRATEGIES_TABLE}
                    WHERE name = %s
                    """,
                    (name,),
                )
                row = cur.fetchone()
                if row:
                    existing_config = normalize_strategy_config_document(_coerce_config_payload(row[3]))
                    if _stable_config_hash(existing_config) != config_hash:
                        raise ValueError(
                            f"Strategy '{name}' already exists with different config. "
                            "Rename the preset or reconcile the existing row before provisioning."
                        )
                    cur.execute(
                        """
                        SELECT COALESCE(MAX(version), 0)
                        FROM core.strategy_revisions
                        WHERE strategy_name = %s
                        """,
                        (name,),
                    )
                    revision_row = cur.fetchone()
                    existing_version = int(revision_row[0]) if revision_row and revision_row[0] else 1
                    return {
                        "name": str(row[0] or name),
                        "type": str(row[1] or "configured"),
                        "description": str(row[2] or ""),
                        "version": existing_version,
                        "config": existing_config,
                        "created": False,
                    }

        self.save_strategy(
            name=name,
            config=normalized_config,
            strategy_type=strategy_type,
            description=description,
        )
        revision = self.get_strategy_revision(name)
        return {
            "name": name,
            "type": strategy_type,
            "description": description,
            "version": int(revision["version"]) if revision and revision.get("version") else 1,
            "config": normalized_config,
            "created": True,
        }

    def delete_strategy(self, name: str) -> bool:
        """
        Deletes a strategy by name.
        Returns True when a row was removed.
        """
        if not self.dsn:
            raise ValueError("Database connection not configured")

        try:
            with connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"DELETE FROM {STRATEGIES_TABLE} WHERE name = %s RETURNING name",
                        (name,),
                    )
                    return cur.fetchone() is not None
        except Exception as e:
            logger.error(f"Failed to delete strategy '{name}': {e}")
            raise

    def list_strategies(self) -> list[Dict]:
        """
        Returns a list of all strategies metadata.
        """
        if not self.dsn:
            return []
            
        try:
            with connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT name, type, description, output_table_name, updated_at FROM {STRATEGIES_TABLE} ORDER BY name"
                    )
                    columns = ["name", "type", "description", "output_table_name", "updated_at"]
                    return [dict(zip(columns, row)) for row in cur.fetchall()]
        except Exception as e:
            logger.error(f"Failed to list strategies: {e}")
            raise

    def get_strategy_revision(self, name: str, version: int | None = None) -> Optional[Dict]:
        """
        Retrieves a strategy revision with pinned ranking/universe references.
        """
        if not self.dsn:
            return None

        try:
            with connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    if version is None:
                        cur.execute(
                            """
                            SELECT
                                strategy_name,
                                version,
                                description,
                                config,
                                ranking_schema_name,
                                ranking_schema_version,
                                universe_name,
                                universe_version,
                                risk_profile_name,
                                risk_profile_version,
                                regime_policy_name,
                                regime_policy_version,
                                risk_policy_name,
                                risk_policy_version,
                                rebalance_policy_name,
                                rebalance_policy_version,
                                exit_rule_set_name,
                                exit_rule_set_version,
                                status,
                                config_hash,
                                published_at,
                                created_at
                            FROM core.strategy_revisions
                            WHERE strategy_name = %s
                            ORDER BY version DESC
                            LIMIT 1
                            """,
                            (name,),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT
                                strategy_name,
                                version,
                                description,
                                config,
                                ranking_schema_name,
                                ranking_schema_version,
                                universe_name,
                                universe_version,
                                risk_profile_name,
                                risk_profile_version,
                                regime_policy_name,
                                regime_policy_version,
                                risk_policy_name,
                                risk_policy_version,
                                rebalance_policy_name,
                                rebalance_policy_version,
                                exit_rule_set_name,
                                exit_rule_set_version,
                                status,
                                config_hash,
                                published_at,
                                created_at
                            FROM core.strategy_revisions
                            WHERE strategy_name = %s AND version = %s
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
                        "ranking_schema_name",
                        "ranking_schema_version",
                        "universe_name",
                        "universe_version",
                        "risk_profile_name",
                        "risk_profile_version",
                        "regime_policy_name",
                        "regime_policy_version",
                        "risk_policy_name",
                        "risk_policy_version",
                        "rebalance_policy_name",
                        "rebalance_policy_version",
                        "exit_rule_set_name",
                        "exit_rule_set_version",
                        "status",
                        "config_hash",
                        "published_at",
                        "created_at",
                    ]
                    payload = dict(zip(columns, row))
                    payload["config"] = normalize_strategy_config_document(payload.get("config"))
                    return payload
        except Exception as e:
            logger.error(f"Failed to fetch strategy revision '{name}': {e}")
            raise
