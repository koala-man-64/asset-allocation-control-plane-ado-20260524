from __future__ import annotations

import json
from typing import Any


def normalize_ranking_schema_config_payload(value: Any) -> dict[str, Any]:
    payload = _ranking_schema_config_payload(value)
    payload.pop("regimeGate", None)
    payload.pop("universeConfigName", None)
    payload.pop("universeConfigVersion", None)
    return payload


def legacy_ranking_regime_gate_payload(value: Any) -> dict[str, Any] | None:
    payload = _ranking_schema_config_payload(value)
    regime_gate = payload.get("regimeGate")
    if not isinstance(regime_gate, dict):
        return None
    return json.loads(json.dumps(regime_gate))


def _ranking_schema_config_payload(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, str):
        loaded = json.loads(value)
        return dict(loaded) if isinstance(loaded, dict) else {}
    if hasattr(value, "model_dump"):
        dumped = value.model_dump(exclude_none=True)
        return dict(dumped) if isinstance(dumped, dict) else {}
    if isinstance(value, dict):
        return json.loads(json.dumps(value))
    return dict(value or {})
