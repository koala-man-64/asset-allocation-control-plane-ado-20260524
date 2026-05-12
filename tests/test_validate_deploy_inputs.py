from __future__ import annotations

import pytest

from scripts.automation import validate_deploy_inputs


def test_symbol_enrichment_deploy_validation_accepts_required_numeric_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SYMBOL_ENRICHMENT_CONFIDENCE_MIN", "0.82")
    monkeypatch.setenv("SYMBOL_ENRICHMENT_MAX_SYMBOLS_PER_RUN", "250")

    validate_deploy_inputs.validate_symbol_enrichment_configuration()


def test_symbol_enrichment_deploy_validation_rejects_invalid_confidence(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SYMBOL_ENRICHMENT_CONFIDENCE_MIN", "1.5")

    with pytest.raises(SystemExit):
        validate_deploy_inputs.validate_symbol_enrichment_configuration()

    assert "::error::SYMBOL_ENRICHMENT_CONFIDENCE_MIN must be between 0.0 and 1.0." in capsys.readouterr().out


def test_ai_relay_deploy_validation_openai_requires_api_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AI_RELAY_PROVIDER", "openai")
    monkeypatch.delenv("AI_RELAY_API_KEY", raising=False)
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")

    with pytest.raises(SystemExit):
        validate_deploy_inputs.validate_ai_relay_configuration()

    assert "::error::Missing required GitHub Actions value: AI_RELAY_API_KEY" in capsys.readouterr().out


def test_ai_relay_deploy_validation_azure_requires_https_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AI_RELAY_PROVIDER", "azure_openai")
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "http://asset-allocation-openai.openai.azure.com")
    monkeypatch.delenv("AI_RELAY_API_KEY", raising=False)

    with pytest.raises(SystemExit):
        validate_deploy_inputs.validate_ai_relay_configuration()

    assert "::error::AZURE_OPENAI_ENDPOINT must be an absolute https:// URL." in capsys.readouterr().out


def test_ai_relay_deploy_validation_azure_accepts_endpoint_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AI_RELAY_PROVIDER", "azure_openai")
    monkeypatch.setenv("AI_RELAY_REQUIRED_ROLES", "AssetAllocation.AiRelay.Use")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://asset-allocation-openai.openai.azure.com")
    monkeypatch.delenv("AI_RELAY_API_KEY", raising=False)

    validate_deploy_inputs.validate_ai_relay_configuration()
