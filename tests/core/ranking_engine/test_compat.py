from __future__ import annotations

import pytest

from core.ranking_engine.compat import normalize_ranking_schema_config_payload


def test_normalize_ranking_schema_config_payload_rejects_legacy_universe_key_even_when_null() -> None:
    with pytest.raises(ValueError, match="universeConfigName"):
        normalize_ranking_schema_config_payload(
            {
                "universeConfigName": None,
                "groups": [],
                "overallTransforms": [],
            }
        )


def test_normalize_ranking_schema_config_payload_keeps_regime_gate_compatibility_cleanup() -> None:
    assert normalize_ranking_schema_config_payload(
        {
            "groups": [],
            "overallTransforms": [],
            "regimeGate": {"blockedRegimes": ["high_volatility"]},
        }
    ) == {
        "groups": [],
        "overallTransforms": [],
    }
