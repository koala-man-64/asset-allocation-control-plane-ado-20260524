from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.configuration_presets import PRESETS_BY_FAMILY  # noqa: E402


FAMILY_SCHEMA_REQUIREMENTS = {
    "universe": {
        "objects": ("core.universe_configs", "core.universe_config_revisions"),
        "columns": (
            ("core", "universe_config_revisions", "status"),
            ("core", "universe_config_revisions", "config_hash"),
            ("core", "universe_config_revisions", "published_at"),
        ),
    },
    "rebalancePolicy": {
        "objects": ("core.rebalance_policy_configs", "core.rebalance_policy_config_revisions"),
        "columns": (
            ("core", "rebalance_policy_configs", "status"),
            ("core", "rebalance_policy_configs", "intended_use"),
            ("core", "rebalance_policy_configs", "thesis"),
            ("core", "rebalance_policy_configs", "what_to_monitor"),
            ("core", "rebalance_policy_config_revisions", "status"),
            ("core", "rebalance_policy_config_revisions", "intended_use"),
            ("core", "rebalance_policy_config_revisions", "thesis"),
            ("core", "rebalance_policy_config_revisions", "what_to_monitor"),
            ("core", "rebalance_policy_config_revisions", "config_hash"),
            ("core", "rebalance_policy_config_revisions", "published_at"),
        ),
    },
    "exitRuleSet": {
        "objects": ("core.exit_rule_sets", "core.exit_rule_set_revisions"),
        "columns": (
            ("core", "exit_rule_sets", "status"),
            ("core", "exit_rule_sets", "intended_use"),
            ("core", "exit_rule_sets", "thesis"),
            ("core", "exit_rule_sets", "what_to_monitor"),
            ("core", "exit_rule_set_revisions", "status"),
            ("core", "exit_rule_set_revisions", "intended_use"),
            ("core", "exit_rule_set_revisions", "thesis"),
            ("core", "exit_rule_set_revisions", "what_to_monitor"),
            ("core", "exit_rule_set_revisions", "config_hash"),
            ("core", "exit_rule_set_revisions", "published_at"),
        ),
    },
    "rankingSchema": {
        "objects": ("core.ranking_schemas", "core.ranking_schema_revisions"),
        "columns": (
            ("core", "ranking_schema_revisions", "status"),
            ("core", "ranking_schema_revisions", "config_hash"),
            ("core", "ranking_schema_revisions", "published_at"),
        ),
    },
    "strategy": {
        "objects": ("core.strategies", "core.strategy_revisions"),
        "columns": (
            ("core", "strategies", "output_table_name"),
            ("core", "strategy_revisions", "ranking_schema_name"),
            ("core", "strategy_revisions", "ranking_schema_version"),
            ("core", "strategy_revisions", "universe_name"),
            ("core", "strategy_revisions", "universe_version"),
            ("core", "strategy_revisions", "risk_profile_name"),
            ("core", "strategy_revisions", "risk_profile_version"),
            ("core", "strategy_revisions", "regime_policy_name"),
            ("core", "strategy_revisions", "regime_policy_version"),
            ("core", "strategy_revisions", "risk_policy_name"),
            ("core", "strategy_revisions", "risk_policy_version"),
            ("core", "strategy_revisions", "rebalance_policy_name"),
            ("core", "strategy_revisions", "rebalance_policy_version"),
            ("core", "strategy_revisions", "exit_rule_set_name"),
            ("core", "strategy_revisions", "exit_rule_set_version"),
            ("core", "strategy_revisions", "status"),
            ("core", "strategy_revisions", "config_hash"),
            ("core", "strategy_revisions", "published_at"),
        ),
    },
    "riskPolicy": {
        "objects": ("core.risk_policy_configs", "core.risk_policy_config_revisions"),
        "columns": (
            ("core", "risk_policy_configs", "status"),
            ("core", "risk_policy_configs", "intended_use"),
            ("core", "risk_policy_configs", "thesis"),
            ("core", "risk_policy_configs", "what_to_monitor"),
            ("core", "risk_policy_config_revisions", "status"),
            ("core", "risk_policy_config_revisions", "intended_use"),
            ("core", "risk_policy_config_revisions", "thesis"),
            ("core", "risk_policy_config_revisions", "what_to_monitor"),
            ("core", "risk_policy_config_revisions", "config_hash"),
            ("core", "risk_policy_config_revisions", "published_at"),
        ),
    },
}


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Provision preset configuration rows into Postgres.")
    parser.add_argument("--dsn", required=True, help="Postgres DSN for the control-plane database.")
    parser.add_argument(
        "--family",
        action="append",
        choices=sorted(PRESETS_BY_FAMILY),
        help="Preset configuration family to provision. Defaults to all registered families.",
    )
    return parser.parse_args(argv)


def _assert_family_schema_exists(dsn: str, families: list[str]) -> None:
    from asset_allocation_runtime_common.foundation.postgres import connect

    missing: list[str] = []
    ranking_factor_columns = _ranking_schema_factor_columns() if "rankingSchema" in families else set()
    with connect(dsn) as conn:
        with conn.cursor() as cur:
            for family in families:
                requirements = FAMILY_SCHEMA_REQUIREMENTS.get(family)
                if requirements is None:
                    continue
                for object_name in requirements["objects"]:
                    cur.execute("SELECT to_regclass(%s)", (object_name,))
                    if cur.fetchone()[0] is None:
                        missing.append(str(object_name))
                for table_schema, table_name, column_name in requirements["columns"]:
                    cur.execute(
                        """
                        SELECT 1
                        FROM information_schema.columns
                        WHERE table_schema = %s
                          AND table_name = %s
                          AND column_name = %s
                        """,
                        (table_schema, table_name, column_name),
                    )
                    if cur.fetchone() is None:
                        missing.append(f"{table_schema}.{table_name}.{column_name}")
            for table_schema, table_name, column_name in sorted(ranking_factor_columns):
                cur.execute(
                    """
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_schema = %s
                      AND table_name = %s
                      AND column_name = %s
                    """,
                    (table_schema, table_name, column_name),
                )
                if cur.fetchone() is None:
                    missing.append(f"{table_schema}.{table_name}.{column_name}")
    if missing:
        raise RuntimeError(
            "Preset configuration provisioning requires Postgres migrations first. "
            f"Missing required schema objects: {', '.join(sorted(missing))}"
        )


def _normalize_requested_families(families: list[str] | None) -> list[str]:
    requested = set(families or PRESETS_BY_FAMILY)
    unknown = sorted(requested - set(PRESETS_BY_FAMILY))
    if unknown:
        raise ValueError(f"Unknown preset families: {', '.join(unknown)}")
    return [family for family in PRESETS_BY_FAMILY if family in requested]


def _ranking_schema_factor_refs(config: dict[str, Any]) -> set[tuple[str, str]]:
    refs: set[tuple[str, str]] = set()
    for group in config.get("groups") or []:
        if not isinstance(group, dict):
            continue
        for factor in group.get("factors") or []:
            if not isinstance(factor, dict):
                continue
            table = str(factor.get("table") or "").strip()
            column = str(factor.get("column") or "").strip()
            if table and column:
                refs.add((table, column))
    return refs


def _ranking_schema_factor_columns() -> set[tuple[str, str, str]]:
    columns: set[tuple[str, str, str]] = set()
    for preset in PRESETS_BY_FAMILY.get("rankingSchema", ()):
        for table_name, column_name in _ranking_schema_factor_refs(preset.config):
            table_schema = "core" if table_name == "symbols" else "gold"
            columns.add((table_schema, table_name, column_name))
    return columns


def _assert_ranking_schema_factor_refs_supported(preset_name: str, config: dict[str, Any]) -> None:
    from core.gold_column_lookup_catalog import expected_gold_lookup_columns

    supported_columns = expected_gold_lookup_columns()
    missing = sorted(
        f"{table_name}.{column_name}"
        for table_name, column_name in _ranking_schema_factor_refs(config)
        if column_name not in supported_columns.get(table_name, ())
    )
    if missing:
        raise ValueError(
            f"Ranking schema preset '{preset_name}' references unsupported factor columns: "
            f"{', '.join(missing)}"
        )


def provision_preset_configurations(dsn: str, families: list[str] | None = None) -> dict[str, Any]:
    from core.config_library_repository import ConfigLibraryRepository
    from core.configuration_presets import iter_presets
    from core.ranking_engine.compat import normalize_ranking_schema_config_payload
    from core.ranking_engine.contracts import RankingSchemaConfig
    from core.ranking_repository import RankingRepository
    from core.strategy_engine.contracts import (
        ExitRuleSetConfig,
        RebalancePolicy,
        RiskPolicyConfig,
        StrategyConfig,
        UniverseDefinition,
    )
    from core.strategy_repository import StrategyRepository
    from core.universe_repository import UniverseRepository

    requested_families = _normalize_requested_families(families)
    _assert_family_schema_exists(dsn, requested_families)

    universe_repo = UniverseRepository(dsn)
    ranking_repo = RankingRepository(dsn)
    strategy_repo = StrategyRepository(dsn)
    config_library_repo = ConfigLibraryRepository(dsn)
    provisioned_universe_names: set[str] = set()
    results: list[dict[str, Any]] = []
    for preset in iter_presets(requested_families):
        if preset.family == "universe":
            normalized_config = UniverseDefinition.model_validate(preset.config).model_dump(exclude_none=True)
            saved = universe_repo.create_universe_config_if_missing(
                name=preset.name,
                description=preset.description,
                config=normalized_config,
            )
            provisioned_universe_names.add(preset.name)
        elif preset.family == "rankingSchema":
            normalized_config = RankingSchemaConfig.model_validate(
                normalize_ranking_schema_config_payload(preset.config)
            ).model_dump(
                mode="json",
                exclude_none=True,
            )
            _assert_ranking_schema_factor_refs_supported(preset.name, normalized_config)
            universe_config_name = str(normalized_config.get("universeConfigName") or "")
            if universe_config_name and universe_config_name not in provisioned_universe_names:
                if universe_repo.get_universe_config(universe_config_name) is None:
                    raise ValueError(
                        f"Ranking schema preset '{preset.name}' references missing universe "
                        f"config '{universe_config_name}'. Provision the universe family first."
                    )
            saved = ranking_repo.create_ranking_schema_if_missing(
                name=preset.name,
                description=preset.description,
                config=normalized_config,
            )
        elif preset.family == "strategy":
            normalized_config = StrategyConfig.model_validate(preset.config).model_dump(
                mode="json",
                exclude_none=True,
            )
            saved = strategy_repo.create_strategy_if_missing(
                name=preset.name,
                description=preset.description,
                config=normalized_config,
                strategy_type="configured",
            )
        elif preset.family == "rebalancePolicy":
            normalized_config = RebalancePolicy.model_validate(preset.config).model_dump(
                mode="json",
                exclude_none=True,
                exclude_unset=True,
            )
            saved = config_library_repo.create_config_if_missing(
                "rebalancePolicy",
                name=preset.name,
                description=preset.description,
                config=normalized_config,
            )
        elif preset.family == "riskPolicy":
            normalized_config = RiskPolicyConfig.model_validate(preset.config).model_dump(
                mode="json",
                exclude_none=True,
                exclude_unset=True,
            )
            saved = config_library_repo.create_config_if_missing(
                "riskPolicy",
                name=preset.name,
                description=preset.description,
                config=normalized_config,
                status=preset.status,
                intended_use=preset.intended_use,
                thesis=preset.thesis,
                what_to_monitor=list(preset.what_to_monitor),
            )
        elif preset.family == "exitRuleSet":
            normalized_config = ExitRuleSetConfig.model_validate(preset.config).model_dump(
                mode="json",
                exclude_none=True,
                exclude_unset=True,
            )
            saved = config_library_repo.create_config_if_missing(
                "exitRuleSet",
                name=preset.name,
                description=preset.description,
                config=normalized_config,
                status=preset.status,
                intended_use=preset.intended_use,
                thesis=preset.thesis,
                what_to_monitor=list(preset.what_to_monitor),
            )
        else:
            raise ValueError(f"Unsupported preset family '{preset.family}'.")
        results.append(
            {
                "family": preset.family,
                "name": preset.name,
                "version": int(saved["version"]),
                "status": "created" if saved.get("created") else "skipped",
            }
        )

    return {
        "families": requested_families,
        "created": sum(1 for result in results if result["status"] == "created"),
        "skipped": sum(1 for result in results if result["status"] == "skipped"),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(list(argv or sys.argv[1:]))
    summary = provision_preset_configurations(args.dsn, args.family)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
