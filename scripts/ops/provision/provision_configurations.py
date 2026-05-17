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
    if missing:
        raise RuntimeError(
            "Preset configuration provisioning requires Postgres migrations first. "
            f"Missing required schema objects: {', '.join(sorted(missing))}"
        )


def provision_preset_configurations(dsn: str, families: list[str] | None = None) -> dict[str, Any]:
    from core.config_library_repository import ConfigLibraryRepository
    from core.configuration_presets import iter_presets
    from core.strategy_engine.contracts import RebalancePolicy, StrategyRiskPolicy, UniverseDefinition
    from core.universe_repository import UniverseRepository

    requested_families = families or list(PRESETS_BY_FAMILY)
    _assert_family_schema_exists(dsn, requested_families)

    universe_repo = UniverseRepository(dsn)
    config_library_repo = ConfigLibraryRepository(dsn)
    results: list[dict[str, Any]] = []
    for preset in iter_presets(requested_families):
        if preset.family == "universe":
            normalized_config = UniverseDefinition.model_validate(preset.config).model_dump(exclude_none=True)
            saved = universe_repo.create_universe_config_if_missing(
                name=preset.name,
                description=preset.description,
                config=normalized_config,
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
            raw_policy = preset.config.get("policy") if isinstance(preset.config.get("policy"), dict) else preset.config
            normalized_config = {
                "policy": StrategyRiskPolicy.model_validate(raw_policy).model_dump(
                    mode="json",
                    exclude_none=True,
                    exclude_unset=True,
                )
            }
            saved = config_library_repo.create_config_if_missing(
                "riskPolicy",
                name=preset.name,
                description=preset.description,
                config=normalized_config,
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
