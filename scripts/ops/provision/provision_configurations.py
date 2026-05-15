from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Provision preset configuration rows into Postgres.")
    parser.add_argument("--dsn", required=True, help="Postgres DSN for the control-plane database.")
    parser.add_argument(
        "--family",
        action="append",
        choices=["universe"],
        help="Preset configuration family to provision. Defaults to universe.",
    )
    return parser.parse_args(argv)


def _assert_universe_tables_exist(dsn: str) -> None:
    from asset_allocation_runtime_common.foundation.postgres import connect

    table_sql = """
    WITH required(object_name) AS (
      VALUES
        ('core.universe_configs'),
        ('core.universe_config_revisions')
    )
    SELECT object_name
    FROM required
    WHERE to_regclass(object_name) IS NULL
    ORDER BY object_name;
    """
    with connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(table_sql)
            missing = [str(row[0]) for row in cur.fetchall()]
            cur.execute(
                """
                WITH required(table_schema, table_name, column_name) AS (
                  VALUES
                    ('core', 'universe_config_revisions', 'status'),
                    ('core', 'universe_config_revisions', 'config_hash'),
                    ('core', 'universe_config_revisions', 'published_at')
                )
                SELECT table_schema || '.' || table_name || '.' || column_name
                FROM required
                WHERE NOT EXISTS (
                  SELECT 1
                  FROM information_schema.columns AS c
                  WHERE c.table_schema = required.table_schema
                    AND c.table_name = required.table_name
                    AND c.column_name = required.column_name
                )
                ORDER BY 1;
                """
            )
            missing.extend(str(row[0]) for row in cur.fetchall())
    if missing:
        raise RuntimeError(
            "Preset configuration provisioning requires Postgres migrations first. "
            f"Missing required schema objects: {', '.join(missing)}"
        )


def provision_preset_configurations(dsn: str, families: list[str] | None = None) -> dict[str, Any]:
    from core.configuration_presets import iter_presets
    from core.strategy_engine.contracts import UniverseDefinition
    from core.universe_repository import UniverseRepository

    requested_families = families or ["universe"]
    if "universe" in requested_families:
        _assert_universe_tables_exist(dsn)

    repo = UniverseRepository(dsn)
    results: list[dict[str, Any]] = []
    for preset in iter_presets(requested_families):
        if preset.family != "universe":
            raise ValueError(f"Unsupported preset family '{preset.family}'.")
        normalized_config = UniverseDefinition.model_validate(preset.config).model_dump(exclude_none=True)
        saved = repo.create_universe_config_if_missing(
            name=preset.name,
            description=preset.description,
            config=normalized_config,
        )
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
    summary = provision_preset_configurations(args.dsn, args.family or ["universe"])
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
