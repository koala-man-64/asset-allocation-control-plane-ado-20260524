from __future__ import annotations

from typing import Any

import pytest

from core.configuration_presets import UNIVERSE_PRESETS, iter_presets
from core.strategy_engine.contracts import UniverseDefinition
from core.strategy_engine.universe import UNIVERSE_FIELD_MAP


EXPECTED_UNIVERSE_PRESET_NAMES = [
    "u01_us_liquid_core",
    "u02_us_high_capacity",
    "u03_developed_market_core",
    "u04_developed_ex_us",
    "u05_broad_live_research",
    "u06_survivorship_safe_history",
    "u07_delisted_audit",
    "u08_quality_eligible_liquid",
    "u09_defensive_quality",
    "u10_quality_drawdown_pool",
    "u11_liquid_recent_winners",
    "u12_liquid_recent_losers",
    "u13_two_sided_movers",
    "u14_low_shock_stable",
    "u15_earnings_covered",
    "u16_positive_surprise",
    "u17_negative_surprise",
    "u18_event_shock_controlled",
    "u19_sector_deconcentration",
    "u20_cyclical_participation",
]


def _walk(value: Any):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    else:
        yield value


def test_universe_presets_have_expected_unique_names() -> None:
    names = [preset.name for preset in UNIVERSE_PRESETS]

    assert names == EXPECTED_UNIVERSE_PRESET_NAMES
    assert len(names) == 20
    assert len(set(names)) == len(names)


def test_universe_presets_validate_against_universe_definition() -> None:
    for preset in UNIVERSE_PRESETS:
        assert preset.family == "universe"
        assert preset.config["source"] == "postgres_gold"
        UniverseDefinition.model_validate(preset.config)


def test_universe_presets_only_use_supported_fields_and_literal_values() -> None:
    supported_fields = set(UNIVERSE_FIELD_MAP)

    for preset in UNIVERSE_PRESETS:
        fields = {
            str(node["field"])
            for node in _walk(preset.config)
            if isinstance(node, dict) and node.get("kind") == "condition"
        }
        assert fields <= supported_fields
        assert not any(
            isinstance(value, str) and ("${" in value or "}" in value)
            for value in _walk(preset.config)
        ), preset.name


def test_earnings_surprise_thresholds_are_decimal_ratios() -> None:
    thresholds: set[float] = set()
    for preset in UNIVERSE_PRESETS:
        for node in _walk(preset.config):
            if (
                isinstance(node, dict)
                and node.get("kind") == "condition"
                and node.get("field") == "earnings.surprise_pct"
                and "value" in node
            ):
                thresholds.add(float(node["value"]))

    assert {0.05, -0.05, 0.10, -0.10} <= thresholds
    assert all(abs(value) < 1 for value in thresholds)


def test_iter_presets_defaults_to_universe_and_rejects_unknown_family() -> None:
    assert iter_presets() == UNIVERSE_PRESETS

    with pytest.raises(ValueError, match="Unknown preset configuration family"):
        iter_presets(["universe", "ranking"])
