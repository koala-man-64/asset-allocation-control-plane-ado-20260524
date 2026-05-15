from __future__ import annotations

from typing import Any, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator

try:  # pragma: no cover - default once asset-allocation-contracts 3.31.0 is installed.
    from asset_allocation_contracts.strategy import (  # type: ignore[attr-defined]
        ExitPolicyPinImpactRequest,
        ExitPolicyPinImpactResponse,
        ExitRuleDiagnostic,
        ExitRulePinImpact,
        ExitRulePreviewCandidate,
        ExitRulePreviewRequest,
        ExitRulePreviewResponse,
        ExitRuleSetConfig,
    )
except Exception:  # pragma: no cover - exercised locally until 3.31.0 is published.
    ExitRuleType = Literal[
        "stop_loss_fixed",
        "take_profit_fixed",
        "trailing_stop_pct",
        "trailing_stop_atr",
        "time_stop",
        "rank_decay",
    ]
    ExitRuleVisualKey = Literal[
        "stop_loss_fixed",
        "take_profit_fixed",
        "trailing_stop_pct",
        "trailing_stop_atr",
        "time_stop",
        "rank_decay",
    ]
    ExitRuleAction = Literal["exit_full"]
    ExitRulePriceField = Literal["open", "high", "low", "close"]
    ExitRuleReference = Literal["entry_price", "highest_since_entry"]
    IntrabarConflictPolicy = Literal["stop_first", "take_profit_first", "priority_order"]
    ExitRuleDiagnosticSeverity = Literal["info", "warning", "error"]
    ExitRuleDiagnosticCode = Literal[
        "duplicate_rule_id",
        "missing_priority",
        "duplicate_priority",
        "non_monotonic_priority",
        "missing_atr_column",
        "missing_sample_price_field",
        "intrabar_conflict_candidate",
        "unsupported_evaluator",
        "pin_revision_changed",
        "invalid_rule",
    ]
    ExitRulePreviewVerdict = Literal["pass", "warning", "block"]
    ExitRulePinImpactChangeType = Literal["unchanged", "added", "removed", "modified", "reordered"]
    ExitRuleDiagnosticDetail: TypeAlias = str | int | float | bool | None

    class ExitRule(BaseModel):
        model_config = ConfigDict(extra="forbid")

        id: str = Field(..., min_length=1, max_length=128)
        type: ExitRuleType
        description: str = Field(default="", max_length=2048)
        visualKey: ExitRuleVisualKey | None = None
        scope: Literal["position"] = "position"
        priceField: ExitRulePriceField | None = None
        value: float | None = None
        atrColumn: str | None = Field(default=None, min_length=1, max_length=128)
        priority: int | None = Field(default=None, ge=0)
        action: ExitRuleAction = "exit_full"
        minHoldBars: int = Field(default=0, ge=0)
        reference: ExitRuleReference | None = None
        rankThreshold: int | None = Field(default=None, ge=1)

        @model_validator(mode="before")
        @classmethod
        def default_visual_key(cls, data: object) -> object:
            if not isinstance(data, dict):
                return data
            if "visualKey" in data or "type" not in data:
                return data
            return {**data, "visualKey": data["type"]}

        @model_validator(mode="after")
        def validate_rule(self) -> "ExitRule":
            if self.type in {"stop_loss_fixed", "take_profit_fixed", "trailing_stop_pct", "trailing_stop_atr"}:
                if self.value is None or self.value <= 0:
                    raise ValueError(f"{self.type} requires value > 0.")
                if self.type == "trailing_stop_atr" and not self.atrColumn:
                    raise ValueError("trailing_stop_atr requires atrColumn.")
                if self.rankThreshold is not None:
                    raise ValueError(f"{self.type} does not support rankThreshold.")
            elif self.type == "time_stop":
                if self.value is None or self.value <= 0 or not float(self.value).is_integer():
                    raise ValueError("time_stop requires an integer value.")
                if self.priceField is None:
                    self.priceField = "close"
                elif self.priceField != "close":
                    raise ValueError("time_stop only supports priceField='close'.")
            elif self.type == "rank_decay":
                if self.rankThreshold is None:
                    raise ValueError("rank_decay requires rankThreshold.")
                if self.value is not None or self.reference is not None or self.atrColumn is not None or self.priceField is not None:
                    raise ValueError("rank_decay does not support price stop fields.")
            return self


    class ExitRuleSetConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        intrabarConflictPolicy: IntrabarConflictPolicy = "stop_first"
        exits: list[ExitRule] = Field(default_factory=list)

        @model_validator(mode="after")
        def normalize_exits(self) -> "ExitRuleSetConfig":
            seen_ids: set[str] = set()
            for idx, rule in enumerate(self.exits):
                if rule.id in seen_ids:
                    raise ValueError(f"Duplicate exit rule id '{rule.id}'.")
                seen_ids.add(rule.id)
                if rule.priority is None:
                    rule.priority = idx
            return self


    class ExitRuleDiagnostic(BaseModel):
        model_config = ConfigDict(extra="forbid")

        code: ExitRuleDiagnosticCode
        severity: ExitRuleDiagnosticSeverity
        message: str = Field(..., min_length=1, max_length=512)
        ruleId: str | None = Field(default=None, min_length=1, max_length=128)
        field: str | None = Field(default=None, min_length=1, max_length=128)
        details: dict[str, ExitRuleDiagnosticDetail] = Field(default_factory=dict)


    class ExitRulePreviewCandidate(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ruleId: str = Field(..., min_length=1, max_length=128)
        ruleType: ExitRuleType
        priority: int | None = Field(default=None, ge=0)
        triggered: bool = False
        action: ExitRuleAction = "exit_full"
        priceField: ExitRulePriceField | None = None
        observedValue: float | None = None
        thresholdValue: float | None = None
        message: str | None = Field(default=None, min_length=1, max_length=512)


    class ExitRulePreviewRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")

        config: dict[str, Any]
        sampleBar: dict[str, ExitRuleDiagnosticDetail] = Field(default_factory=dict)
        samplePosition: dict[str, ExitRuleDiagnosticDetail] = Field(default_factory=dict)


    class ExitRulePreviewResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        verdict: ExitRulePreviewVerdict
        normalizedConfig: ExitRuleSetConfig | None = None
        diagnostics: list[ExitRuleDiagnostic] = Field(default_factory=list)
        candidates: list[ExitRulePreviewCandidate] = Field(default_factory=list)
        selectedRuleId: str | None = Field(default=None, min_length=1, max_length=128)


    class ExitRulePinImpact(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ruleId: str = Field(..., min_length=1, max_length=128)
        changeType: ExitRulePinImpactChangeType
        ruleType: ExitRuleType | None = None
        visualKey: ExitRuleVisualKey | None = None
        previousPriority: int | None = Field(default=None, ge=0)
        proposedPriority: int | None = Field(default=None, ge=0)
        previousDescription: str | None = Field(default=None, max_length=2048)
        proposedDescription: str | None = Field(default=None, max_length=2048)


    class ExitPolicyPinImpactRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")

        strategyName: str = Field(..., min_length=1, max_length=128)
        strategyVersion: int | None = Field(default=None, ge=1)
        currentExitPolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        currentExitPolicyVersion: int | None = Field(default=None, ge=1)
        proposedExitPolicyName: str = Field(..., min_length=1, max_length=128)
        proposedExitPolicyVersion: int | None = Field(default=None, ge=1)
        currentConfig: ExitRuleSetConfig | None = None
        proposedConfig: ExitRuleSetConfig


    class ExitPolicyPinImpactResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        strategyName: str = Field(..., min_length=1, max_length=128)
        strategyVersion: int | None = Field(default=None, ge=1)
        currentExitPolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        currentExitPolicyVersion: int | None = Field(default=None, ge=1)
        proposedExitPolicyName: str = Field(..., min_length=1, max_length=128)
        proposedExitPolicyVersion: int | None = Field(default=None, ge=1)
        currentConfigHash: str | None = Field(default=None, min_length=1, max_length=128)
        proposedConfigHash: str | None = Field(default=None, min_length=1, max_length=128)
        diagnostics: list[ExitRuleDiagnostic] = Field(default_factory=list)
        ruleImpacts: list[ExitRulePinImpact] = Field(default_factory=list)
        changedRuleCount: int = Field(default=0, ge=0)


__all__ = [
    "ExitPolicyPinImpactRequest",
    "ExitPolicyPinImpactResponse",
    "ExitRuleDiagnostic",
    "ExitRulePinImpact",
    "ExitRulePreviewCandidate",
    "ExitRulePreviewRequest",
    "ExitRulePreviewResponse",
    "ExitRuleSetConfig",
]
