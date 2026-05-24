from __future__ import annotations

import argparse
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.gold_column_lookup_catalog import SUPPORTED_GOLD_LOOKUP_TABLES, TABLE_SOURCE_JOBS


class PostgresError(RuntimeError):
    """Raised when generated gold-column lookup metadata is invalid."""


def _text_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _first_present(*values: object) -> Any:
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _metadata_value(
    *,
    field_name: str,
    existing: Mapping[str, Any] | None,
    seed: Mapping[str, Any] | None,
    default: Any = None,
    force_metadata: bool,
) -> Any:
    if force_metadata:
        return _first_present(seed.get(field_name) if seed else None, existing.get(field_name) if existing else None, default)
    return _first_present(existing.get(field_name) if existing else None, seed.get(field_name) if seed else None, default)


def _build_lookup_row(
    *,
    live_row: Mapping[str, Any],
    existing: Mapping[str, Any] | None,
    seed: Mapping[str, Any] | None,
    updated_by: str,
    force_metadata: bool,
) -> dict[str, Any]:
    schema_name = _text_or_none(live_row.get("schema_name")) or "gold"
    table_name = _text_or_none(live_row.get("table_name"))
    column_name = _text_or_none(live_row.get("column_name"))
    data_type = _text_or_none(live_row.get("data_type"))
    if not table_name or not column_name or not data_type:
        raise PostgresError("Live column metadata must include table_name, column_name, and data_type.")

    placeholder_description = f"TODO: Describe {schema_name}.{table_name}.{column_name}."
    description = _text_or_none(
        _metadata_value(
            field_name="description",
            existing=existing,
            seed=seed,
            default=placeholder_description,
            force_metadata=force_metadata,
        )
    )
    status = _text_or_none(
        _metadata_value(
            field_name="status",
            existing=existing,
            seed=seed,
            default="draft",
            force_metadata=force_metadata,
        )
    ) or "draft"

    if status == "approved" and (description or "").lower().startswith("todo: describe"):
        raise PostgresError("Approved metadata cannot use placeholder description.")

    dependencies = _metadata_value(
        field_name="calculation_dependencies",
        existing=existing,
        seed=seed,
        default=[],
        force_metadata=force_metadata,
    )
    if dependencies is None:
        dependencies = []

    return {
        "schema_name": schema_name,
        "table_name": table_name,
        "column_name": column_name,
        "data_type": data_type,
        "description": description or placeholder_description,
        "is_nullable": bool(live_row.get("is_nullable", True)),
        "calculation_type": _text_or_none(
            _metadata_value(
                field_name="calculation_type",
                existing=existing,
                seed=seed,
                default="source",
                force_metadata=force_metadata,
            )
        )
        or "source",
        "calculation_notes": _metadata_value(
            field_name="calculation_notes",
            existing=existing,
            seed=seed,
            default=None,
            force_metadata=force_metadata,
        ),
        "calculation_expression": _metadata_value(
            field_name="calculation_expression",
            existing=existing,
            seed=seed,
            default=None,
            force_metadata=force_metadata,
        ),
        "calculation_dependencies": list(dependencies),
        "source_job": _metadata_value(
            field_name="source_job",
            existing=existing,
            seed=seed,
            default=TABLE_SOURCE_JOBS.get(table_name),
            force_metadata=force_metadata,
        ),
        "status": status,
        "updated_by": updated_by,
    }


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _load_env_value(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" not in line:
            continue
        current_key, raw_value = line.split("=", 1)
        if current_key.strip() == key:
            return raw_value.strip().strip('"').strip("'") or None
    return None


def _resolve_dsn(explicit_dsn: str | None, *, repo_root: Path) -> str:
    dsn = explicit_dsn or os.environ.get("POSTGRES_DSN")
    if not dsn:
        dsn = _load_env_value(repo_root / ".env", "POSTGRES_DSN")
    if not dsn:
        dsn = _load_env_value(repo_root / ".env.web", "POSTGRES_DSN")
    if not dsn:
        raise PostgresError("POSTGRES_DSN is not configured. Pass --dsn or set POSTGRES_DSN.")
    return dsn


def _lookup_key(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        _text_or_none(row.get("schema_name")) or "gold",
        _text_or_none(row.get("table_name")) or "",
        _text_or_none(row.get("column_name")) or "",
    )


def _load_seed_rows(seed_path: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    payload = json.loads(seed_path.read_text(encoding="utf-8"))
    table_defaults = payload.get("table_defaults") or {}
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise PostgresError(f"{seed_path} must contain an entries array.")

    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise PostgresError(f"{seed_path} contains a non-object seed entry.")
        table_name = _text_or_none(entry.get("table_name"))
        column_name = _text_or_none(entry.get("column_name"))
        if not table_name or not column_name:
            raise PostgresError(f"{seed_path} contains a seed entry without table_name or column_name.")
        default = table_defaults.get(table_name) if isinstance(table_defaults, dict) else None
        merged = {
            **(default if isinstance(default, dict) else {}),
            **entry,
            "schema_name": _text_or_none(entry.get("schema_name")) or "gold",
            "table_name": table_name,
            "column_name": column_name,
        }
        rows[_lookup_key(merged)] = merged
    return rows


def _fetch_live_columns(conn: Any, tables: tuple[str, ...]) -> list[dict[str, Any]]:
    placeholders = ", ".join(["%s"] * len(tables))
    query = f"""
        SELECT table_schema, table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'gold'
          AND table_name IN ({placeholders})
        ORDER BY table_schema, table_name, ordinal_position
    """
    with conn.cursor() as cur:
        cur.execute(query, list(tables))
        rows = cur.fetchall()

    return [
        {
            "schema_name": schema_name,
            "table_name": table_name,
            "column_name": column_name,
            "data_type": data_type,
            "is_nullable": str(is_nullable).strip().upper() == "YES",
        }
        for schema_name, table_name, column_name, data_type, is_nullable in rows
    ]


def _fetch_existing_lookup_rows(conn: Any, tables: tuple[str, ...]) -> dict[tuple[str, str, str], dict[str, Any]]:
    placeholders = ", ".join(["%s"] * len(tables))
    query = f"""
        SELECT
          schema_name,
          table_name,
          column_name,
          data_type,
          description,
          is_nullable,
          calculation_type,
          calculation_notes,
          calculation_expression,
          calculation_dependencies,
          source_job,
          status
        FROM gold.column_lookup
        WHERE schema_name = 'gold'
          AND table_name IN ({placeholders})
        ORDER BY schema_name, table_name, column_name
    """
    with conn.cursor() as cur:
        cur.execute(query, list(tables))
        rows = cur.fetchall()

    existing: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        (
            schema_name,
            table_name,
            column_name,
            data_type,
            description,
            is_nullable,
            calculation_type,
            calculation_notes,
            calculation_expression,
            calculation_dependencies,
            source_job,
            status,
        ) = row
        item = {
            "schema_name": schema_name,
            "table_name": table_name,
            "column_name": column_name,
            "data_type": data_type,
            "description": description,
            "is_nullable": bool(is_nullable),
            "calculation_type": calculation_type,
            "calculation_notes": calculation_notes,
            "calculation_expression": calculation_expression,
            "calculation_dependencies": list(calculation_dependencies or []),
            "source_job": source_job,
            "status": status,
        }
        existing[_lookup_key(item)] = item
    return existing


def _build_lookup_rows(
    *,
    live_rows: list[dict[str, Any]],
    existing_rows: Mapping[tuple[str, str, str], Mapping[str, Any]],
    seed_rows: Mapping[tuple[str, str, str], Mapping[str, Any]],
    updated_by: str,
    force_metadata: bool,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for live_row in live_rows:
        key = _lookup_key(live_row)
        rows.append(
            _build_lookup_row(
                live_row=live_row,
                existing=existing_rows.get(key),
                seed=seed_rows.get(key),
                updated_by=updated_by,
                force_metadata=force_metadata,
            )
        )
    return rows


def _upsert_lookup_rows(conn: Any, rows: list[dict[str, Any]]) -> None:
    query = """
        INSERT INTO gold.column_lookup (
          schema_name,
          table_name,
          column_name,
          data_type,
          description,
          is_nullable,
          calculation_type,
          calculation_notes,
          calculation_expression,
          calculation_dependencies,
          source_job,
          status,
          updated_by
        )
        VALUES (
          %(schema_name)s,
          %(table_name)s,
          %(column_name)s,
          %(data_type)s,
          %(description)s,
          %(is_nullable)s,
          %(calculation_type)s,
          %(calculation_notes)s,
          %(calculation_expression)s,
          %(calculation_dependencies)s,
          %(source_job)s,
          %(status)s,
          %(updated_by)s
        )
        ON CONFLICT (schema_name, table_name, column_name)
        DO UPDATE SET
          data_type = EXCLUDED.data_type,
          description = EXCLUDED.description,
          is_nullable = EXCLUDED.is_nullable,
          calculation_type = EXCLUDED.calculation_type,
          calculation_notes = EXCLUDED.calculation_notes,
          calculation_expression = EXCLUDED.calculation_expression,
          calculation_dependencies = EXCLUDED.calculation_dependencies,
          source_job = EXCLUDED.source_job,
          status = EXCLUDED.status,
          updated_at = NOW(),
          updated_by = EXCLUDED.updated_by
    """
    with conn.cursor() as cur:
        cur.executemany(query, rows)


def sync_gold_column_lookup(
    *,
    dsn: str,
    seed_path: Path,
    tables: tuple[str, ...],
    updated_by: str,
    force_metadata: bool = False,
    dry_run: bool = False,
    connect_fn=None,
) -> dict[str, Any]:
    if not tables:
        raise PostgresError("At least one table must be selected.")

    if connect_fn is None:
        import psycopg

        connect_fn = psycopg.connect

    seed_rows = _load_seed_rows(seed_path)
    with connect_fn(dsn) as conn:
        live_rows = _fetch_live_columns(conn, tables)
        existing_rows = _fetch_existing_lookup_rows(conn, tables)
        lookup_rows = _build_lookup_rows(
            live_rows=live_rows,
            existing_rows=existing_rows,
            seed_rows=seed_rows,
            updated_by=updated_by,
            force_metadata=force_metadata,
        )
        if not dry_run and lookup_rows:
            _upsert_lookup_rows(conn, lookup_rows)
            conn.commit()

    reviewed_count = sum(1 for row in lookup_rows if str(row.get("status") or "").strip().lower() == "reviewed")
    draft_count = sum(1 for row in lookup_rows if str(row.get("status") or "").strip().lower() == "draft")
    seeded_count = sum(1 for row in lookup_rows if _lookup_key(row) in seed_rows)
    return {
        "tables": list(tables),
        "live_columns": len(live_rows),
        "existing_rows": len(existing_rows),
        "seeded_rows": seeded_count,
        "upserted_rows": 0 if dry_run else len(lookup_rows),
        "would_upsert_rows": len(lookup_rows) if dry_run else 0,
        "reviewed_rows": reviewed_count,
        "draft_rows": draft_count,
        "force_metadata": force_metadata,
        "dry_run": dry_run,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Synchronize gold.column_lookup metadata from live Postgres columns.")
    parser.add_argument("--dsn", default=None, help="Postgres DSN. Defaults to POSTGRES_DSN or repo .env/.env.web.")
    parser.add_argument(
        "--seed-path",
        type=Path,
        default=_repo_root() / "core" / "metadata" / "gold_column_lookup_seed.json",
        help="Path to the repo-backed gold column lookup seed JSON.",
    )
    parser.add_argument(
        "--table",
        action="append",
        choices=SUPPORTED_GOLD_LOOKUP_TABLES,
        help="Gold table to sync. Repeat to sync a subset. Defaults to all supported tables.",
    )
    parser.add_argument("--updated-by", default=os.environ.get("USERNAME") or "sync_gold_column_lookup")
    parser.add_argument("--force-metadata", action="store_true", help="Prefer seed metadata over existing curated values.")
    parser.add_argument("--dry-run", action="store_true", help="Build rows and print summary without writing.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary.")
    return parser.parse_args()


def main() -> int:
    repo_root = _repo_root()
    args = _parse_args()
    tables = tuple(args.table or SUPPORTED_GOLD_LOOKUP_TABLES)
    dsn = _resolve_dsn(args.dsn, repo_root=repo_root)
    summary = sync_gold_column_lookup(
        dsn=dsn,
        seed_path=args.seed_path,
        tables=tables,
        updated_by=args.updated_by,
        force_metadata=args.force_metadata,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(summary, sort_keys=True))
    else:
        action = "Would upsert" if args.dry_run else "Upserted"
        print(
            f"{action} {summary['would_upsert_rows'] or summary['upserted_rows']} gold.column_lookup rows "
            f"across {len(tables)} tables "
            f"(live={summary['live_columns']}, seeded={summary['seeded_rows']}, "
            f"reviewed={summary['reviewed_rows']}, draft={summary['draft_rows']})."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
