from __future__ import annotations

import logging
from typing import Any, Literal

from asset_allocation_contracts.regime import RegimeGate
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, model_validator

from api.service.dependencies import validate_auth
from api.service.exit_rule_contracts_compat import (
    ExitPolicyPinImpactRequest,
    ExitPolicyPinImpactResponse,
    ExitRuleDiagnostic,
    ExitRulePinImpact,
    ExitRulePreviewCandidate,
    ExitRulePreviewRequest,
    ExitRulePreviewResponse,
    ExitRuleSetConfig,
)
from core.config_library_repository import ConfigLibraryRepository, stable_config_hash
from core.strategy_engine.contracts import RebalancePolicy, StrategyRiskPolicy

logger = logging.getLogger(__name__)

risk_policy_router = APIRouter()
exit_rule_set_router = APIRouter()
rebalance_policy_router = APIRouter()


class ConfigUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default="", max_length=2048)
    status: Literal["draft", "active", "deprecated"] = "active"
    intendedUse: Literal["research", "validation", "production_candidate"] = "research"
    thesis: str = Field(default="", max_length=4096)
    whatToMonitor: list[str] = Field(default_factory=list)
    config: dict[str, Any]


class RiskPolicyConfigModel(BaseModel):
    regimeGate: RegimeGate | None = None
    policy: StrategyRiskPolicy

    @model_validator(mode="after")
    def validate_reusable_policy_controls(self) -> "RiskPolicyConfigModel":
        exposure_limits = self.policy.exposureLimits
        stop_loss = self.policy.stopLoss
        if exposure_limits is not None:
            drawdown_reduce = exposure_limits.drawdownReducePct
            drawdown_block = exposure_limits.drawdownBlockPct
            if drawdown_reduce is not None and drawdown_block is not None and drawdown_block < drawdown_reduce:
                raise ValueError("exposureLimits.drawdownBlockPct must be greater than or equal to drawdownReducePct.")
            daily_loss = exposure_limits.dailyLossLimitPct
            weekly_loss = exposure_limits.weeklyLossLimitPct
            if daily_loss is not None and weekly_loss is not None and weekly_loss < daily_loss:
                raise ValueError("exposureLimits.weeklyLossLimitPct must be greater than or equal to dailyLossLimitPct.")
            if (
                stop_loss is not None
                and stop_loss.enabled
                and drawdown_reduce is not None
                and abs(float(stop_loss.thresholdPct) - float(drawdown_reduce)) > 1e-9
            ):
                raise ValueError("stopLoss.thresholdPct must match exposureLimits.drawdownReducePct.")

        trading_permissions = self.policy.tradingPermissions
        if trading_permissions is not None:
            allowed_sides = set(trading_permissions.allowedSides or [])
            if "short" in allowed_sides and not trading_permissions.requireBorrowLocate:
                raise ValueError("tradingPermissions.requireBorrowLocate is required when short is an allowed side.")
            allowed_asset_classes = set(trading_permissions.allowedAssetClasses or [])
            if trading_permissions.optionsMode != "blocked" and "option" not in allowed_asset_classes:
                raise ValueError("tradingPermissions.allowedAssetClasses must include option when optionsMode is enabled.")

        overlays = self.policy.overlays
        if overlays is not None:
            seen_overlay_ids: set[str] = set()
            for rules in (
                overlays.regime,
                overlays.event,
                overlays.liquidityStress,
                overlays.correlationShock,
                overlays.dataQuality,
            ):
                for rule in rules or []:
                    if rule.id in seen_overlay_ids:
                        raise ValueError(f"Duplicate risk overlay id '{rule.id}'.")
                    seen_overlay_ids.add(rule.id)
        return self


class RebalancePolicyConfigModel(RebalancePolicy):
    @model_validator(mode="after")
    def validate_reusable_policy(self) -> "RebalancePolicyConfigModel":
        if self.cadence is None or self.dayRule is None or self.anchor is None:
            raise ValueError("Reusable rebalance policies require cadence, dayRule, and anchor.")
        return self


def _require_postgres_dsn(request: Request) -> str:
    dsn = str(request.app.state.settings.postgres_dsn or "").strip()
    if not dsn:
        raise HTTPException(status_code=503, detail="Postgres is required for strategy configuration libraries.")
    return dsn


def _shape_detail(repo: ConfigLibraryRepository, family_key: str, name: str, summary_key: str) -> dict[str, Any]:
    record = repo.get_config(family_key, name)
    if not record:
        raise HTTPException(status_code=404, detail=f"Configuration '{name}' not found.")
    return {
        summary_key: _shape_summary(family_key, record),
        "activeRevision": _shape_revision(repo.get_revision(family_key, name)),
        "revisions": [_shape_revision(revision) for revision in repo.list_revisions(family_key, name)],
    }


def _shape_regime_gate(config: dict[str, Any]) -> dict[str, Any] | None:
    regime_gate = config.get("regimeGate")
    if regime_gate is None:
        return None
    return RegimeGate.model_validate(regime_gate).model_dump(mode="json", exclude_none=True)


def _shape_summary(family_key: str, record: dict[str, Any]) -> dict[str, Any]:
    config = record.get("config") if isinstance(record.get("config"), dict) else {}
    summary = {
        "name": record.get("name"),
        "description": record.get("description") or "",
        "version": int(record.get("version") or 1),
        "archived": bool(record.get("archived") or False),
        "usageCount": int(record.get("usageCount") or 0),
        "status": record.get("status") or "active",
        "intendedUse": record.get("intendedUse") or "research",
        "thesis": record.get("thesis") or "",
        "whatToMonitor": [str(item).strip() for item in (record.get("whatToMonitor") or []) if str(item).strip()],
        "updatedAt": record.get("updatedAt"),
        "regimeGate": _shape_regime_gate(config),
    }
    if family_key == "exitRuleSet":
        summary["ruleCount"] = len(config.get("exits") or []) if isinstance(config.get("exits"), list) else 0
    return summary


def _shape_revision(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if not record:
        return None
    return {
        "name": record.get("name"),
        "version": int(record.get("version") or 1),
        "description": record.get("description") or "",
        "config": record.get("config") or {},
        "status": record.get("status") or "active",
        "intendedUse": record.get("intendedUse") or "research",
        "thesis": record.get("thesis") or "",
        "whatToMonitor": [str(item).strip() for item in (record.get("whatToMonitor") or []) if str(item).strip()],
        "configHash": record.get("configHash"),
        "createdAt": record.get("publishedAt") or record.get("createdAt"),
    }


def _save_config(
    repo: ConfigLibraryRepository,
    family_key: str,
    payload: ConfigUpsertRequest,
    config: dict[str, Any],
) -> dict[str, Any]:
    saved = repo.save_config(
        family_key,
        name=payload.name.strip(),
        description=payload.description.strip(),
        config=config,
        status=payload.status,
        intended_use=payload.intendedUse,
        thesis=payload.thesis.strip(),
        what_to_monitor=[str(item).strip() for item in payload.whatToMonitor if str(item).strip()],
    )
    return {
        "status": "success",
        "message": f"Configuration '{payload.name}' saved successfully",
        "version": int(saved["version"]),
    }


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _exit_rule_diagnostic(
    *,
    code: str,
    severity: Literal["info", "warning", "error"],
    message: str,
    rule_id: str | None = None,
    field: str | None = None,
    details: dict[str, Any] | None = None,
) -> ExitRuleDiagnostic:
    return ExitRuleDiagnostic.model_validate(
        {
            "code": code,
            "severity": severity,
            "message": message,
            "ruleId": rule_id,
            "field": field,
            "details": details or {},
        }
    )


def _exit_rule_preview(
    request: ExitRulePreviewRequest,
) -> ExitRulePreviewResponse:
    raw_config = request.config if isinstance(request.config, dict) else {}
    raw_exits = raw_config.get("exits")
    raw_rules = raw_exits if isinstance(raw_exits, list) else []
    diagnostics: list[ExitRuleDiagnostic] = []

    if not isinstance(raw_exits, list):
        diagnostics.append(
            _exit_rule_diagnostic(
                code="invalid_rule",
                severity="error",
                message="Exit rule set config requires exits to be a list.",
                field="exits",
            )
        )

    ids_by_rule: dict[str, int] = {}
    priorities: list[int] = []
    has_stop = False
    has_take_profit = False
    for index, raw_rule in enumerate(raw_rules):
        if not isinstance(raw_rule, dict):
            diagnostics.append(
                _exit_rule_diagnostic(
                    code="invalid_rule",
                    severity="error",
                    message="Each exit rule must be an object.",
                    field=f"exits[{index}]",
                )
            )
            continue

        rule_id = str(raw_rule.get("id") or "").strip() or None
        rule_type = str(raw_rule.get("type") or "").strip()
        if rule_id:
            if rule_id in ids_by_rule:
                diagnostics.append(
                    _exit_rule_diagnostic(
                        code="duplicate_rule_id",
                        severity="error",
                        message=f"Duplicate exit rule id '{rule_id}'.",
                        rule_id=rule_id,
                        field="id",
                        details={"firstIndex": ids_by_rule[rule_id], "duplicateIndex": index},
                    )
                )
            ids_by_rule[rule_id] = index

        if raw_rule.get("priority") is None:
            diagnostics.append(
                _exit_rule_diagnostic(
                    code="missing_priority",
                    severity="warning",
                    message="Priority is not set; the API will normalize it from rule order.",
                    rule_id=rule_id,
                    field="priority",
                    details={"index": index},
                )
            )
        else:
            priority = _safe_float(raw_rule.get("priority"))
            if priority is not None:
                priorities.append(int(priority))

        if rule_type == "trailing_stop_atr" and not str(raw_rule.get("atrColumn") or "").strip():
            diagnostics.append(
                _exit_rule_diagnostic(
                    code="missing_atr_column",
                    severity="error",
                    message="trailing_stop_atr requires atrColumn.",
                    rule_id=rule_id,
                    field="atrColumn",
                )
            )

        has_stop = has_stop or rule_type in {"stop_loss_fixed", "trailing_stop_pct", "trailing_stop_atr"}
        has_take_profit = has_take_profit or rule_type == "take_profit_fixed"

    duplicate_priorities = sorted({priority for priority in priorities if priorities.count(priority) > 1})
    for priority in duplicate_priorities:
        diagnostics.append(
            _exit_rule_diagnostic(
                code="duplicate_priority",
                severity="warning",
                message=f"Multiple exit rules use priority {priority}.",
                field="priority",
                details={"priority": priority},
            )
        )
    if priorities and priorities != sorted(priorities):
        diagnostics.append(
            _exit_rule_diagnostic(
                code="non_monotonic_priority",
                severity="warning",
                message="Exit rule priorities do not follow display order.",
                field="priority",
            )
        )
    if has_stop and has_take_profit:
        diagnostics.append(
            _exit_rule_diagnostic(
                code="intrabar_conflict_candidate",
                severity="warning",
                message="Stop and take-profit rules can trigger on the same bar; review intrabarConflictPolicy.",
                field="intrabarConflictPolicy",
                details={"policy": raw_config.get("intrabarConflictPolicy") or "stop_first"},
            )
        )

    normalized_config: ExitRuleSetConfig | None = None
    candidates: list[ExitRulePreviewCandidate] = []
    try:
        normalized_config = ExitRuleSetConfig.model_validate(raw_config)
    except ValidationError as exc:
        for error in exc.errors():
            loc = ".".join(str(part) for part in error.get("loc", ()))
            diagnostics.append(
                _exit_rule_diagnostic(
                    code="invalid_rule",
                    severity="error",
                    message=str(error.get("msg") or "Invalid exit rule."),
                    field=loc or None,
                )
            )
    if normalized_config is not None:
        sample_bar = request.sampleBar
        sample_position = request.samplePosition
        entry_price = _safe_float(sample_position.get("entry_price") or sample_position.get("entryPrice"))
        high_water = _safe_float(sample_position.get("highest_since_entry") or sample_position.get("highestSinceEntry"))
        holding_bars = _safe_float(sample_position.get("holding_period_bars") or sample_position.get("holdingPeriodBars"))
        rank = _safe_float(sample_position.get("rank"))

        for rule in normalized_config.exits:
            observed_value: float | None = None
            threshold_value: float | None = None
            triggered = False
            message: str | None = None
            if rule.priceField:
                if rule.priceField not in sample_bar:
                    diagnostics.append(
                        _exit_rule_diagnostic(
                            code="missing_sample_price_field",
                            severity="warning",
                            message=f"Sample bar is missing price field '{rule.priceField}'.",
                            rule_id=rule.id,
                            field="sampleBar",
                            details={"priceField": rule.priceField},
                        )
                    )
                observed_value = _safe_float(sample_bar.get(rule.priceField))

            if rule.type == "stop_loss_fixed" and entry_price is not None and rule.value is not None:
                threshold_value = entry_price * (1 - float(rule.value))
                triggered = observed_value is not None and observed_value <= threshold_value
            elif rule.type == "take_profit_fixed" and entry_price is not None and rule.value is not None:
                threshold_value = entry_price * (1 + float(rule.value))
                triggered = observed_value is not None and observed_value >= threshold_value
            elif rule.type == "trailing_stop_pct" and high_water is not None and rule.value is not None:
                threshold_value = high_water * (1 - float(rule.value))
                triggered = observed_value is not None and observed_value <= threshold_value
            elif rule.type == "trailing_stop_atr" and high_water is not None and rule.value is not None:
                atr_value = _safe_float(sample_bar.get(rule.atrColumn or ""))
                if atr_value is not None:
                    threshold_value = high_water - (float(rule.value) * atr_value)
                    triggered = observed_value is not None and observed_value <= threshold_value
            elif rule.type == "time_stop" and rule.value is not None:
                observed_value = holding_bars
                threshold_value = float(rule.value)
                triggered = observed_value is not None and observed_value >= threshold_value
            elif rule.type == "rank_decay":
                observed_value = rank
                threshold_value = float(rule.rankThreshold) if rule.rankThreshold is not None else None
                message = "rank_decay is evaluated during rebalance planning from the ranked snapshot."

            candidates.append(
                ExitRulePreviewCandidate.model_validate(
                    {
                        "ruleId": rule.id,
                        "ruleType": rule.type,
                        "priority": rule.priority,
                        "triggered": triggered,
                        "action": rule.action,
                        "priceField": rule.priceField,
                        "observedValue": observed_value,
                        "thresholdValue": threshold_value,
                        "message": message,
                    }
                )
            )

    selected_rule_id = next((candidate.ruleId for candidate in sorted(candidates, key=lambda item: item.priority or 0) if candidate.triggered), None)
    verdict: Literal["pass", "warning", "block"] = "pass"
    if any(diagnostic.severity == "error" for diagnostic in diagnostics):
        verdict = "block"
    elif any(diagnostic.severity == "warning" for diagnostic in diagnostics):
        verdict = "warning"
    return ExitRulePreviewResponse.model_validate(
        {
            "verdict": verdict,
            "normalizedConfig": normalized_config,
            "diagnostics": diagnostics,
            "candidates": candidates,
            "selectedRuleId": selected_rule_id,
        }
    )


def _rule_lookup(config: ExitRuleSetConfig | None) -> dict[str, Any]:
    if config is None:
        return {}
    return {rule.id: rule for rule in config.exits}


def _exit_policy_pin_impact(
    request: ExitPolicyPinImpactRequest,
) -> ExitPolicyPinImpactResponse:
    current = _rule_lookup(request.currentConfig)
    proposed = _rule_lookup(request.proposedConfig)
    impacts: list[ExitRulePinImpact] = []
    for rule_id in sorted(set(current) | set(proposed)):
        current_rule = current.get(rule_id)
        proposed_rule = proposed.get(rule_id)
        if current_rule is None:
            change_type = "added"
        elif proposed_rule is None:
            change_type = "removed"
        elif (current_rule.priority or 0) != (proposed_rule.priority or 0):
            change_type = "reordered"
        elif current_rule.model_dump(mode="json") != proposed_rule.model_dump(mode="json"):
            change_type = "modified"
        else:
            change_type = "unchanged"

        visible_rule = proposed_rule or current_rule
        impacts.append(
            ExitRulePinImpact.model_validate(
                {
                    "ruleId": rule_id,
                    "changeType": change_type,
                    "ruleType": visible_rule.type if visible_rule is not None else None,
                    "visualKey": getattr(visible_rule, "visualKey", None) if visible_rule is not None else None,
                    "previousPriority": current_rule.priority if current_rule is not None else None,
                    "proposedPriority": proposed_rule.priority if proposed_rule is not None else None,
                    "previousDescription": getattr(current_rule, "description", None) if current_rule is not None else None,
                    "proposedDescription": getattr(proposed_rule, "description", None) if proposed_rule is not None else None,
                }
            )
        )

    changed = [impact for impact in impacts if impact.changeType != "unchanged"]
    diagnostics: list[ExitRuleDiagnostic] = []
    if request.currentExitPolicyVersion != request.proposedExitPolicyVersion:
        diagnostics.append(
            _exit_rule_diagnostic(
                code="pin_revision_changed",
                severity="info",
                message="Exit policy pin revision will change for the strategy.",
                details={
                    "currentVersion": request.currentExitPolicyVersion,
                    "proposedVersion": request.proposedExitPolicyVersion,
                },
            )
        )
    return ExitPolicyPinImpactResponse.model_validate(
        {
            "strategyName": request.strategyName,
            "strategyVersion": request.strategyVersion,
            "currentExitPolicyName": request.currentExitPolicyName,
            "currentExitPolicyVersion": request.currentExitPolicyVersion,
            "proposedExitPolicyName": request.proposedExitPolicyName,
            "proposedExitPolicyVersion": request.proposedExitPolicyVersion,
            "currentConfigHash": stable_config_hash(request.currentConfig.model_dump(mode="json")) if request.currentConfig else None,
            "proposedConfigHash": stable_config_hash(request.proposedConfig.model_dump(mode="json")),
            "diagnostics": diagnostics,
            "ruleImpacts": impacts,
            "changedRuleCount": len(changed),
        }
    )

@risk_policy_router.get("/")
async def list_risk_policies(request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return {"policies": [_shape_summary("riskPolicy", item) for item in repo.list_configs("riskPolicy")]}


@risk_policy_router.get("/{name}/detail")
async def get_risk_policy_detail(name: str, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return _shape_detail(repo, "riskPolicy", name, "policy")


@risk_policy_router.get("/{name}/revisions/{version}")
async def get_risk_policy_revision(name: str, version: int, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    revision = repo.get_revision("riskPolicy", name, version=version)
    if not revision:
        raise HTTPException(status_code=404, detail=f"Risk policy '{name}' version {version} not found.")
    return _shape_revision(revision) or {}


@risk_policy_router.post("/")
async def save_risk_policy(payload: ConfigUpsertRequest, request: Request) -> dict[str, Any]:
    validate_auth(request)
    try:
        config = RiskPolicyConfigModel.model_validate(payload.config).model_dump(mode="json", exclude_none=True)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return _save_config(repo, "riskPolicy", payload, config)


@risk_policy_router.delete("/{name}")
async def archive_risk_policy(name: str, request: Request) -> dict[str, str]:
    validate_auth(request)
    archived = ConfigLibraryRepository(_require_postgres_dsn(request)).archive_config("riskPolicy", name)
    if not archived:
        raise HTTPException(status_code=404, detail=f"Risk policy '{name}' not found.")
    return {"status": "success", "message": f"Risk policy '{name}' archived successfully"}


@rebalance_policy_router.get("/")
async def list_rebalance_policies(request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return {
        "policies": [_shape_summary("rebalancePolicy", item) for item in repo.list_configs("rebalancePolicy")]
    }


@rebalance_policy_router.get("/{name}/detail")
async def get_rebalance_policy_detail(name: str, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return _shape_detail(repo, "rebalancePolicy", name, "policy")


@rebalance_policy_router.get("/{name}/revisions/{version}")
async def get_rebalance_policy_revision(name: str, version: int, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    revision = repo.get_revision("rebalancePolicy", name, version=version)
    if not revision:
        raise HTTPException(status_code=404, detail=f"Rebalance policy '{name}' version {version} not found.")
    return _shape_revision(revision) or {}


@rebalance_policy_router.post("/")
async def save_rebalance_policy(payload: ConfigUpsertRequest, request: Request) -> dict[str, Any]:
    validate_auth(request)
    raw_config = payload.config.get("policy") if isinstance(payload.config.get("policy"), dict) else payload.config
    try:
        config = RebalancePolicyConfigModel.model_validate(raw_config).model_dump(mode="json", exclude_none=True)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return _save_config(repo, "rebalancePolicy", payload, config)


@rebalance_policy_router.delete("/{name}")
async def archive_rebalance_policy(name: str, request: Request) -> dict[str, str]:
    validate_auth(request)
    archived = ConfigLibraryRepository(_require_postgres_dsn(request)).archive_config("rebalancePolicy", name)
    if not archived:
        raise HTTPException(status_code=404, detail=f"Rebalance policy '{name}' not found.")
    return {"status": "success", "message": f"Rebalance policy '{name}' archived successfully"}


@exit_rule_set_router.get("/")
async def list_exit_rule_sets(request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return {"ruleSets": [_shape_summary("exitRuleSet", item) for item in repo.list_configs("exitRuleSet")]}


@exit_rule_set_router.post("/preview", response_model=ExitRulePreviewResponse)
async def preview_exit_rule_set(
    payload: ExitRulePreviewRequest,
    request: Request,
) -> ExitRulePreviewResponse:
    validate_auth(request)
    return _exit_rule_preview(payload)


@exit_rule_set_router.post("/pin-impact", response_model=ExitPolicyPinImpactResponse)
async def preview_exit_policy_pin_impact(
    payload: ExitPolicyPinImpactRequest,
    request: Request,
) -> ExitPolicyPinImpactResponse:
    validate_auth(request)
    return _exit_policy_pin_impact(payload)


@exit_rule_set_router.get("/{name}/detail")
async def get_exit_rule_set_detail(name: str, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return _shape_detail(repo, "exitRuleSet", name, "ruleSet")


@exit_rule_set_router.get("/{name}/revisions/{version}")
async def get_exit_rule_set_revision(name: str, version: int, request: Request) -> dict[str, Any]:
    validate_auth(request)
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    revision = repo.get_revision("exitRuleSet", name, version=version)
    if not revision:
        raise HTTPException(status_code=404, detail=f"Exit rule set '{name}' version {version} not found.")
    return _shape_revision(revision) or {}


@exit_rule_set_router.post("/")
async def save_exit_rule_set(payload: ConfigUpsertRequest, request: Request) -> dict[str, Any]:
    validate_auth(request)
    try:
        config = ExitRuleSetConfig.model_validate(payload.config).model_dump(mode="json", exclude_none=True)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    repo = ConfigLibraryRepository(_require_postgres_dsn(request))
    return _save_config(repo, "exitRuleSet", payload, config)


@exit_rule_set_router.delete("/{name}")
async def archive_exit_rule_set(name: str, request: Request) -> dict[str, str]:
    validate_auth(request)
    archived = ConfigLibraryRepository(_require_postgres_dsn(request)).archive_config("exitRuleSet", name)
    if not archived:
        raise HTTPException(status_code=404, detail=f"Exit rule set '{name}' not found.")
    return {"status": "success", "message": f"Exit rule set '{name}' archived successfully"}
