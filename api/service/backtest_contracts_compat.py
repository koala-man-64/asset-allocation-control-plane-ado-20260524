from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

try:  # pragma: no cover - exercised once the published shared package includes these types.
    from asset_allocation_contracts.backtest import (  # type: ignore[attr-defined]
        BacktestLookupRequest,
        BacktestLookupResponse,
        BacktestAttributionExposureResponse,
        BacktestBenchmarkAttribution,
        BacktestDataQualityEventListResponse,
        BacktestDataProvenance,
        BacktestExecutionAssumptions,
        BacktestPolicyEventListResponse,
        BacktestResultLinks,
        BacktestReplayTimelineResponse,
        BacktestRunComparisonRequest,
        BacktestRunComparisonResponse,
        BacktestRunDetailResponse,
        BacktestRunRequest,
        BacktestRunResponse,
        BacktestStreamEvent,
        BacktestSummary,
        BacktestValidationReport,
        ClosedPositionListResponse,
        ExitRuleAttributionResponse,
        RunListResponse,
        RunPinsResponse,
        RunRecordResponse,
        RunStatusResponse,
        StrategyReferenceInput,
        TradeRole,
    )
except Exception:  # pragma: no cover - default path while control-plane depends on unpublished backtest route models.
    from asset_allocation_contracts.backtest import (
        BacktestResultMetadata,
        BacktestSummary as SharedBacktestSummary,
        ClosedPositionListResponse,
        RunListResponse,
        RunRecordResponse,
        TradeRole,
    )
    from asset_allocation_contracts.strategy import StrategyConfig

    BacktestLookupState = Literal["not_run", "queued", "running", "completed", "failed"]
    BacktestStreamEventType = Literal["accepted", "status", "heartbeat", "completed", "failed"]
    BacktestValidationVerdict = Literal["pass", "warn", "block"]
    BacktestValidationSeverity = Literal["info", "warning", "critical"]
    BacktestProvenanceQuality = Literal["complete", "partial", "missing", "contradictory"]
    BacktestReplayEventType = Literal[
        "signal",
        "order_decision",
        "fill_assumption",
        "position_update",
        "risk_limit",
        "exit",
        "corporate_action",
        "data_event",
        "cash",
    ]
    BacktestReplayExecutionSource = Literal["simulated", "broker_fill", "portfolio_ledger", "unknown"]
    BacktestAttributionSliceKind = Literal[
        "selection",
        "sizing",
        "timing",
        "implementation",
        "sector",
        "factor",
        "regime",
        "symbol",
        "outlier",
    ]
    BacktestComparisonAlignment = Literal["aligned", "caveated", "blocked"]
    BacktestPolicyEventScope = Literal["strategy", "sleeve", "position", "symbol", "portfolio"]
    BacktestPolicyEventType = Literal["rebalance", "strategy_risk", "position_exit", "reentry", "regime"]
    BacktestPolicyDecision = Literal["applied", "skipped", "blocked"]
    BacktestDataQualityEventSeverity = Literal["warning", "error", "fatal"]
    BacktestBenchmarkAttributionMethod = Literal["simple_total_return"]
    BacktestBenchmarkAttributionDataQualityStatus = Literal["complete"]

    class StrategyReferenceInput(BaseModel):
        model_config = ConfigDict(extra="forbid")

        strategyName: str = Field(..., min_length=1, max_length=128)
        strategyVersion: int | None = Field(default=None, ge=1)


    class RunPinsResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        strategyName: str | None = Field(default=None, min_length=1, max_length=128)
        strategyVersion: int | None = Field(default=None, ge=1)
        rankingSchemaName: str | None = Field(default=None, min_length=1, max_length=128)
        rankingSchemaVersion: int | None = Field(default=None, ge=1)
        universeName: str | None = Field(default=None, min_length=1, max_length=128)
        universeVersion: int | None = Field(default=None, ge=1)
        regimeModelName: str | None = Field(default=None, min_length=1, max_length=128)
        regimeModelVersion: int | None = Field(default=None, ge=1)
        regimePolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        regimePolicyVersion: int | None = Field(default=None, ge=1)
        riskProfileName: str | None = Field(default=None, min_length=1, max_length=128)
        riskPolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        riskPolicyVersion: int | None = Field(default=None, ge=1)
        exitPolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        exitPolicyVersion: int | None = Field(default=None, ge=1)
        rebalancePolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        rebalancePolicyVersion: int | None = Field(default=None, ge=1)


    class RunStatusResponse(RunRecordResponse):
        model_config = ConfigDict(extra="forbid")

        results_ready_at: datetime | None = None
        results_schema_version: int | None = Field(default=None, ge=1)
        pins: RunPinsResponse | None = None
        executionSettings: BacktestExecutionAssumptions | None = None


    class BacktestResultLinks(BaseModel):
        model_config = ConfigDict(extra="forbid")

        summaryUrl: str = Field(..., min_length=1)
        metricsTimeseriesUrl: str = Field(..., min_length=1)
        metricsRollingUrl: str = Field(..., min_length=1)
        tradesUrl: str = Field(..., min_length=1)
        closedPositionsUrl: str = Field(..., min_length=1)
        policyEventsUrl: str | None = Field(default=None, min_length=1)
        dataQualityEventsUrl: str | None = Field(default=None, min_length=1)


    class BacktestBenchmarkAttribution(BaseModel):
        model_config = ConfigDict(extra="forbid")

        benchmarkSymbol: str = Field(..., min_length=1, max_length=32)
        attributionMethod: BacktestBenchmarkAttributionMethod = "simple_total_return"
        dataQualityStatus: BacktestBenchmarkAttributionDataQualityStatus = "complete"
        strategyTotalReturn: float
        benchmarkTotalReturn: float
        excessTotalReturn: float
        strategyAnnualizedReturn: float | None = None
        benchmarkAnnualizedReturn: float | None = None
        excessAnnualizedReturn: float | None = None
        startTs: datetime
        endTs: datetime
        observationCount: int = Field(..., ge=1)


    class BacktestSummary(SharedBacktestSummary):
        benchmarkAttribution: BacktestBenchmarkAttribution | None = None


    class BacktestPolicyEvent(BaseModel):
        model_config = ConfigDict(extra="forbid")

        run_id: str
        event_seq: int = Field(..., ge=0)
        bar_ts: datetime
        scope: BacktestPolicyEventScope
        policy_type: BacktestPolicyEventType
        decision: BacktestPolicyDecision
        reason_code: str = Field(..., min_length=1, max_length=128)
        symbol: str | None = Field(default=None, min_length=1, max_length=32)
        position_id: str | None = Field(default=None, min_length=1, max_length=128)
        policy_id: str | None = Field(default=None, min_length=1, max_length=128)
        observed_value: float | None = None
        threshold_value: float | None = None
        action: str | None = Field(default=None, min_length=1, max_length=128)
        requested_target_weight: float | None = Field(default=None, ge=0, le=1)
        executed_target_weight: float | None = Field(default=None, ge=0, le=1)
        requested_residual_cash_weight: float | None = Field(default=None, ge=0, le=1)
        executed_residual_cash_weight: float | None = Field(default=None, ge=0, le=1)
        details: dict[str, Any] = Field(default_factory=dict)


    class BacktestPolicyEventListResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        events: list[BacktestPolicyEvent]
        total: int
        limit: int
        offset: int


    class BacktestDataQualityEvent(BaseModel):
        model_config = ConfigDict(extra="forbid")

        run_id: str
        event_seq: int = Field(..., ge=0)
        bar_ts: datetime
        severity: BacktestDataQualityEventSeverity
        table_name: str = Field(..., min_length=1, max_length=128)
        symbol: str | None = Field(default=None, min_length=1, max_length=32)
        field_name: str | None = Field(default=None, min_length=1, max_length=128)
        reason_code: str = Field(..., min_length=1, max_length=128)
        action: str = Field(..., min_length=1, max_length=128)
        details: dict[str, Any] = Field(default_factory=dict)


    class BacktestDataQualityEventListResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        events: list[BacktestDataQualityEvent]
        total: int
        limit: int
        offset: int


    class BacktestExecutionAssumptions(BaseModel):
        model_config = ConfigDict(extra="forbid")

        initialCapital: float | None = Field(default=None, gt=0)
        benchmarkSymbol: str | None = Field(default=None, min_length=1, max_length=32)
        executionModel: Literal["simple_bps"] = "simple_bps"
        commissionBps: float | None = Field(default=None, ge=0)
        slippageBps: float | None = Field(default=None, ge=0)
        notes: str = Field(default="", max_length=2000)

        @model_validator(mode="before")
        @classmethod
        def normalize_legacy_cost_model(cls, value: object) -> object:
            if not isinstance(value, dict):
                return value
            payload = dict(value)
            if "executionModel" not in payload and "costModel" in payload:
                legacy_cost_model = str(payload.get("costModel") or "").strip().lower()
                if legacy_cost_model:
                    payload["executionModel"] = "simple_bps" if legacy_cost_model == "default" else legacy_cost_model
            payload.pop("costModel", None)
            return payload

        @model_validator(mode="after")
        def validate_supported_execution_model(self) -> "BacktestExecutionAssumptions":
            if self.executionModel != "simple_bps":
                raise ValueError(
                    "Backtests currently only support executionSettings.executionModel='simple_bps'."
                )
            return self


    class _BacktestRequestBase(BaseModel):
        model_config = ConfigDict(
            extra="forbid",
            json_schema_extra={
                "oneOf": [
                    {"required": ["strategyRef"]},
                    {"required": ["strategyConfig"]},
                ]
            },
        )

        strategyRef: StrategyReferenceInput | None = None
        strategyConfig: StrategyConfig | None = None
        startTs: datetime
        endTs: datetime
        barSize: str = Field(..., min_length=1, max_length=32)
        runName: str | None = Field(default=None, max_length=255)
        executionSettings: BacktestExecutionAssumptions | None = Field(
            default=None,
            validation_alias=AliasChoices("executionSettings", "assumptions"),
        )

        @property
        def assumptions(self) -> BacktestExecutionAssumptions | None:
            return self.executionSettings

        @model_validator(mode="after")
        def validate_strategy_input(self) -> "_BacktestRequestBase":
            has_strategy_ref = self.strategyRef is not None
            has_strategy_config = self.strategyConfig is not None
            if has_strategy_ref == has_strategy_config:
                raise ValueError("Exactly one of strategyRef or strategyConfig must be provided.")
            return self


    class BacktestLookupRequest(_BacktestRequestBase):
        pass


    class BacktestRunRequest(_BacktestRequestBase):
        pass


    class BacktestLookupResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        found: bool
        state: BacktestLookupState
        run: RunStatusResponse | None = None
        result: BacktestSummary | None = None
        links: BacktestResultLinks | None = None


    class BacktestRunResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        run: RunStatusResponse
        created: bool
        reusedInflight: bool
        streamUrl: str = Field(..., min_length=1)


    class BacktestValidationCheck(BaseModel):
        model_config = ConfigDict(extra="forbid")

        code: str = Field(..., min_length=1, max_length=128)
        label: str = Field(..., min_length=1, max_length=255)
        verdict: BacktestValidationVerdict
        severity: BacktestValidationSeverity = "info"
        message: str = Field(default="", max_length=2000)
        evidence: dict[str, Any] = Field(default_factory=dict)


    class BacktestValidationReport(BaseModel):
        model_config = ConfigDict(extra="forbid")

        verdict: BacktestValidationVerdict
        checks: list[BacktestValidationCheck] = Field(default_factory=list)
        blockedReasons: list[str] = Field(default_factory=list)
        warnings: list[str] = Field(default_factory=list)
        duplicateRun: RunStatusResponse | None = None
        reusedInflightRun: RunStatusResponse | None = None
        generatedAt: datetime | None = None


    class BacktestDataProvenance(BaseModel):
        model_config = ConfigDict(extra="forbid")

        quality: BacktestProvenanceQuality
        dataSnapshotId: str | None = Field(default=None, min_length=1, max_length=255)
        vendor: str | None = Field(default=None, min_length=1, max_length=128)
        source: str | None = Field(default=None, min_length=1, max_length=128)
        loadId: str | None = Field(default=None, min_length=1, max_length=255)
        schemaVersion: str | None = Field(default=None, min_length=1, max_length=64)
        adjustmentPolicy: str | None = Field(default=None, min_length=1, max_length=128)
        symbolMapVersion: str | None = Field(default=None, min_length=1, max_length=128)
        corporateActionState: str | None = Field(default=None, min_length=1, max_length=128)
        coveragePct: float | None = Field(default=None, ge=0, le=1)
        nullCount: int | None = Field(default=None, ge=0)
        gapCount: int | None = Field(default=None, ge=0)
        staleCount: int | None = Field(default=None, ge=0)
        quarantined: bool = False
        warnings: list[str] = Field(default_factory=list)


    class BacktestRunDetailResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        run: RunStatusResponse
        request: BacktestRunRequest | None = None
        effectiveConfig: dict[str, Any] = Field(default_factory=dict)
        configHash: str | None = Field(default=None, min_length=1, max_length=255)
        requestHash: str | None = Field(default=None, min_length=1, max_length=255)
        owner: str | None = Field(default=None, min_length=1, max_length=255)
        executionSettings: BacktestExecutionAssumptions | None = None
        validation: BacktestValidationReport | None = None
        provenance: BacktestDataProvenance | None = None
        links: BacktestResultLinks | None = None
        warnings: list[str] = Field(default_factory=list)

        @property
        def assumptions(self) -> BacktestExecutionAssumptions | None:
            return self.executionSettings


    class BacktestReplayPositionState(BaseModel):
        model_config = ConfigDict(extra="forbid")

        symbol: str = Field(..., min_length=1, max_length=32)
        quantity: float
        marketValue: float | None = None
        weight: float | None = None
        averageCost: float | None = None
        unrealizedPnl: float | None = None


    class BacktestReplayEvent(BaseModel):
        model_config = ConfigDict(extra="forbid")

        eventId: str = Field(..., min_length=1, max_length=255)
        sequence: int = Field(..., ge=0)
        timestamp: datetime
        eventType: BacktestReplayEventType
        symbol: str | None = Field(default=None, min_length=1, max_length=32)
        ruleId: str | None = Field(default=None, min_length=1, max_length=128)
        source: BacktestReplayExecutionSource = "simulated"
        summary: str = Field(default="", max_length=1000)
        beforeCash: float | None = None
        afterCash: float | None = None
        beforeGrossExposure: float | None = None
        afterGrossExposure: float | None = None
        beforeNetExposure: float | None = None
        afterNetExposure: float | None = None
        beforePositions: list[BacktestReplayPositionState] = Field(default_factory=list)
        afterPositions: list[BacktestReplayPositionState] = Field(default_factory=list)
        transactionCost: float | None = None
        benchmarkPrice: float | None = None
        evidence: dict[str, Any] = Field(default_factory=dict)
        warnings: list[str] = Field(default_factory=list)


    class BacktestReplayTimelineResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        runId: str = Field(..., min_length=1, max_length=128)
        events: list[BacktestReplayEvent]
        total: int = Field(..., ge=0)
        limit: int = Field(..., ge=1)
        offset: int = Field(..., ge=0)
        nextOffset: int | None = Field(default=None, ge=0)
        warnings: list[str] = Field(default_factory=list)


    class BacktestGrossToNetBridge(BaseModel):
        model_config = ConfigDict(extra="forbid")

        grossReturn: float | None = None
        commissionDrag: float | None = None
        slippageDrag: float | None = None
        spreadDrag: float | None = None
        marketImpactDrag: float | None = None
        borrowFinancingDrag: float | None = None
        netReturn: float | None = None
        costDragBps: float | None = None


    class BacktestAttributionSlice(BaseModel):
        model_config = ConfigDict(extra="forbid")

        kind: BacktestAttributionSliceKind
        name: str = Field(..., min_length=1, max_length=255)
        contributionReturn: float | None = None
        contributionPnl: float | None = None
        exposureAvg: float | None = None
        tradeCount: int | None = Field(default=None, ge=0)
        notes: list[str] = Field(default_factory=list)


    class BacktestAttributionExposureResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        runId: str = Field(..., min_length=1, max_length=128)
        asOf: datetime | None = None
        grossToNet: BacktestGrossToNetBridge | None = None
        slices: list[BacktestAttributionSlice] = Field(default_factory=list)
        concentration: list[BacktestAttributionSlice] = Field(default_factory=list)
        grossExposureAvg: float | None = None
        netExposureAvg: float | None = None
        turnover: float | None = None
        warnings: list[str] = Field(default_factory=list)


    class ExitRuleAttributionRow(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ruleId: str = Field(..., min_length=1, max_length=128)
        ruleType: str | None = Field(default=None, min_length=1, max_length=128)
        description: str = Field(default="", max_length=2048)
        visualKey: str | None = Field(default=None, min_length=1, max_length=128)
        priority: int | None = Field(default=None, ge=0)
        closedPositionCount: int = Field(default=0, ge=0)
        realizedPnl: float = 0.0
        averageRealizedReturn: float | None = None
        winRate: float | None = None
        averageHoldingPeriodBars: float | None = None
        totalTransactionCost: float = 0.0


    class ExitRuleAttributionResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        runId: str = Field(..., min_length=1, max_length=128)
        exitPolicyName: str | None = Field(default=None, min_length=1, max_length=128)
        exitPolicyVersion: int | None = Field(default=None, ge=1)
        exitPolicyConfigHash: str | None = Field(default=None, min_length=1, max_length=128)
        rules: list[ExitRuleAttributionRow] = Field(default_factory=list)
        unattributedExitCount: int = Field(default=0, ge=0)
        missingRuleIds: list[str] = Field(default_factory=list)


    class BacktestRunComparisonRequest(BaseModel):
        model_config = ConfigDict(extra="forbid")

        baselineRunId: str = Field(..., min_length=1, max_length=128)
        challengerRunIds: list[str] = Field(..., min_length=1, max_length=10)
        metricKeys: list[str] = Field(default_factory=list)

        @model_validator(mode="after")
        def validate_distinct_runs(self) -> "BacktestRunComparisonRequest":
            all_run_ids = [self.baselineRunId, *self.challengerRunIds]
            if len(set(all_run_ids)) != len(all_run_ids):
                raise ValueError("Backtest run comparison requires distinct run ids.")
            return self


    class BacktestRunComparisonMetric(BaseModel):
        model_config = ConfigDict(extra="forbid")

        metric: str = Field(..., min_length=1, max_length=128)
        label: str = Field(..., min_length=1, max_length=255)
        unit: str = Field(..., min_length=1, max_length=64)
        values: dict[str, float | None] = Field(default_factory=dict)
        winnerRunId: str | None = Field(default=None, min_length=1, max_length=128)
        notes: str = Field(default="", max_length=1000)


    class BacktestRunComparisonResponse(BaseModel):
        model_config = ConfigDict(extra="forbid")

        asOf: datetime
        alignment: BacktestComparisonAlignment
        baselineRunId: str = Field(..., min_length=1, max_length=128)
        runs: list[RunStatusResponse]
        metrics: list[BacktestRunComparisonMetric] = Field(default_factory=list)
        alignmentWarnings: list[str] = Field(default_factory=list)
        blockedReasons: list[str] = Field(default_factory=list)


    class BacktestStreamEvent(BaseModel):
        model_config = ConfigDict(extra="forbid")

        event: BacktestStreamEventType
        run: RunStatusResponse
        summary: BacktestSummary | None = None
        metadata: BacktestResultMetadata | None = None
        links: BacktestResultLinks | None = None


__all__ = [
    "BacktestLookupRequest",
    "BacktestLookupResponse",
    "BacktestAttributionExposureResponse",
    "BacktestBenchmarkAttribution",
    "BacktestDataQualityEventListResponse",
    "BacktestDataProvenance",
    "BacktestExecutionAssumptions",
    "BacktestPolicyEventListResponse",
    "BacktestResultLinks",
    "BacktestReplayTimelineResponse",
    "BacktestRunComparisonRequest",
    "BacktestRunComparisonResponse",
    "BacktestRunDetailResponse",
    "BacktestRunRequest",
    "BacktestRunResponse",
    "BacktestStreamEvent",
    "BacktestSummary",
    "BacktestValidationReport",
    "ClosedPositionListResponse",
    "ExitRuleAttributionResponse",
    "RunListResponse",
    "RunPinsResponse",
    "RunRecordResponse",
    "RunStatusResponse",
    "StrategyReferenceInput",
    "TradeRole",
]
