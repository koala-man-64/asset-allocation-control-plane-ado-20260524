from __future__ import annotations

import pytest

from scripts.automation import validate_deploy_inputs


def test_symbol_enrichment_deploy_validation_requires_ai_relay(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("SYMBOL_ENRICHMENT_ENABLED", "true")
    monkeypatch.setenv("SYMBOL_ENRICHMENT_ALLOWED_JOBS", "symbol-cleanup-job")
    monkeypatch.setenv("AI_RELAY_ENABLED", "false")

    with pytest.raises(SystemExit):
        validate_deploy_inputs.validate_symbol_enrichment_configuration()

    assert (
        "::error::SYMBOL_ENRICHMENT_ENABLED=true requires AI_RELAY_ENABLED=true."
        in capsys.readouterr().out
    )


def test_symbol_enrichment_deploy_validation_accepts_ai_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYMBOL_ENRICHMENT_ENABLED", "true")
    monkeypatch.setenv("SYMBOL_ENRICHMENT_ALLOWED_JOBS", "symbol-cleanup-job")
    monkeypatch.setenv("AI_RELAY_ENABLED", "true")

    validate_deploy_inputs.validate_symbol_enrichment_configuration()


def test_ai_relay_deploy_validation_openai_requires_api_key(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("AI_RELAY_ENABLED", "true")
    monkeypatch.setenv("AI_RELAY_PROVIDER", "openai")
    monkeypatch.delenv("AI_RELAY_API_KEY", raising=False)
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")

    with pytest.raises(SystemExit):
        validate_deploy_inputs.validate_ai_relay_configuration()

    assert "::error::Missing required GitHub Actions value: AI_RELAY_API_KEY" in capsys.readouterr().out


def test_ai_relay_deploy_validation_azure_requires_https_endpoint(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("AI_RELAY_ENABLED", "true")
    monkeypatch.setenv("AI_RELAY_PROVIDER", "azure_openai")
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "http://asset-allocation-openai.openai.azure.com")
    monkeypatch.delenv("AI_RELAY_API_KEY", raising=False)

    with pytest.raises(SystemExit):
        validate_deploy_inputs.validate_ai_relay_configuration()

    assert "::error::AZURE_OPENAI_ENDPOINT must be an absolute https:// URL." in capsys.readouterr().out


def test_ai_relay_deploy_validation_azure_accepts_endpoint_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_RELAY_ENABLED", "true")
    monkeypatch.setenv("AI_RELAY_PROVIDER", "azure_openai")
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://asset-allocation-openai.openai.azure.com")
    monkeypatch.delenv("AI_RELAY_API_KEY", raising=False)

    validate_deploy_inputs.validate_ai_relay_configuration()
