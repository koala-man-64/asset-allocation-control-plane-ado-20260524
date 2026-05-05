from __future__ import annotations

import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import pytest


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _smoke_dsn() -> str:
    dsn = os.environ.get("POSTGRES_MIGRATION_SMOKE_DSN", "").strip()
    if not dsn:
        pytest.skip("Set POSTGRES_MIGRATION_SMOKE_DSN to run the destructive disposable-Postgres migration smoke test.")

    database_name = urlparse(dsn).path.strip("/").lower()
    if "test" not in database_name and "smoke" not in database_name:
        pytest.fail("POSTGRES_MIGRATION_SMOKE_DSN database name must include 'test' or 'smoke'.")
    return dsn


def _run_powershell(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["powershell", "-ExecutionPolicy", "Bypass", *args],
        cwd=_repo_root(),
        check=True,
        text=True,
        capture_output=True,
    )


def test_postgres_migrations_apply_once_then_skip_on_second_run() -> None:
    dsn = _smoke_dsn()
    repo_root = _repo_root()

    _run_powershell(
        [
            "-File",
            str(repo_root / "scripts" / "ops" / "data" / "reset_postgres_from_scratch.ps1"),
            "-Dsn",
            dsn,
            "-Force",
        ]
    )

    second_run = _run_powershell(
        [
            "-File",
            str(repo_root / "scripts" / "ops" / "data" / "apply_postgres_migrations.ps1"),
            "-Dsn",
            dsn,
        ]
    )

    assert "Skipping already applied migration 0002_init_schemas.sql" in second_run.stdout
    assert "Applying migration 0002_init_schemas.sql" not in second_run.stdout
