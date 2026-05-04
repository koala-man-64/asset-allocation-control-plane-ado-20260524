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
