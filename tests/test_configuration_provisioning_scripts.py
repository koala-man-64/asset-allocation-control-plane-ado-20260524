from __future__ import annotations

from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_configuration_provisioner_wrapper_resolves_dsn_and_delegates_to_python_helper() -> None:
    script = _repo_root() / "scripts" / "ops" / "provision" / "provision_configurations.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$Dsn = ""' in text
    assert "[string[]]$Family = @()" in text
    assert "POSTGRES_DSN" in text
    assert '".env", ".env.web"' in text
    assert "Import-EnvFile" in text
    assert "[Environment]::SetEnvironmentVariable" in text
    assert "$env:POSTGRES_DSN = $resolvedDsn" in text
    assert "provision_configurations.py" in text
    assert '"--family"' in text
    assert "all registered families" in text
    assert "Preset configuration provisioning failed." in text


def test_configuration_provisioner_python_helper_fails_fast_on_missing_universe_tables() -> None:
    helper = _repo_root() / "scripts" / "ops" / "provision" / "provision_configurations.py"
    text = helper.read_text(encoding="utf-8")

    assert "to_regclass" in text
    assert "core.universe_configs" in text
    assert "core.universe_config_revisions" in text
    assert "core.rebalance_policy_configs" in text
    assert "core.rebalance_policy_config_revisions" in text
    assert "core.risk_policy_configs" in text
    assert "core.risk_policy_config_revisions" in text
    assert "information_schema.columns" in text
    assert "config_hash" in text
    assert "published_at" in text
    assert "Postgres migrations first" in text
    assert "create_universe_config_if_missing" in text
    assert "create_config_if_missing" in text
    assert "rebalancePolicy" in text
    assert "riskPolicy" in text


def test_configuration_provisioner_defaults_to_all_registered_families(monkeypatch) -> None:
    from scripts.ops.provision import provision_configurations as provisioner

    schema_checks: list[list[str]] = []
    library_families: list[str] = []

    def fake_schema_check(_dsn: str, families: list[str]) -> None:
        schema_checks.append(families)

    def fake_universe_create(self, *, name, config, description=""):  # type: ignore[no-untyped-def]
        return {"name": name, "version": 1, "description": description, "config": config, "created": False}

    def fake_config_create(self, family_key, *, name, config, description="", **_metadata):  # type: ignore[no-untyped-def]
        library_families.append(family_key)
        return {"name": name, "version": 1, "description": description, "config": config, "created": False}

    monkeypatch.setattr(provisioner, "_assert_family_schema_exists", fake_schema_check)
    monkeypatch.setattr(
        "core.universe_repository.UniverseRepository.create_universe_config_if_missing",
        fake_universe_create,
    )
    monkeypatch.setattr(
        "core.config_library_repository.ConfigLibraryRepository.create_config_if_missing",
        fake_config_create,
    )

    summary = provisioner.provision_preset_configurations("postgresql://user:pass@localhost/db")

    assert schema_checks == [["universe", "rebalancePolicy", "riskPolicy"]]
    assert summary["families"] == ["universe", "rebalancePolicy", "riskPolicy"]
    assert summary["created"] == 0
    assert summary["skipped"] == 49
    assert library_families == ["rebalancePolicy"] * 22 + ["riskPolicy"] * 7
