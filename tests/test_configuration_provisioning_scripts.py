from __future__ import annotations

from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_configuration_provisioner_wrapper_resolves_dsn_and_delegates_to_python_helper() -> None:
    script = _repo_root() / "scripts" / "ops" / "provision" / "provision_configurations.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$Dsn = ""' in text
    assert '[string[]]$Family = @("universe")' in text
    assert "POSTGRES_DSN" in text
    assert '".env", ".env.web"' in text
    assert "Import-EnvFile" in text
    assert "[Environment]::SetEnvironmentVariable" in text
    assert "$env:POSTGRES_DSN = $resolvedDsn" in text
    assert "provision_configurations.py" in text
    assert '"--family"' in text
    assert "Preset configuration provisioning failed." in text


def test_configuration_provisioner_python_helper_fails_fast_on_missing_universe_tables() -> None:
    helper = _repo_root() / "scripts" / "ops" / "provision" / "provision_configurations.py"
    text = helper.read_text(encoding="utf-8")

    assert "to_regclass(object_name) IS NULL" in text
    assert "core.universe_configs" in text
    assert "core.universe_config_revisions" in text
    assert "information_schema.columns" in text
    assert "config_hash" in text
    assert "published_at" in text
    assert "Postgres migrations first" in text
    assert "create_universe_config_if_missing" in text
