from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from asset_allocation_contracts.trade_desk import (
    TradeAccountSummary,
    TradeEnvironment,
    TradeMetricCoverage,
    TradeMetricFeedResponse,
    TradeMetricSegmentValue,
    TradeMetricStatus,
    TradeMetricValue,
    TradeMetricValueType,
)

from core.trade_desk_repository import TradeAccountRecord

_ENVIRONMENT_ORDER: dict[TradeEnvironment, int] = {"paper": 0, "sandbox": 1, "live": 2}
_MAX_EXCLUSION_WARNINGS = 3


def _finite(value: float | int | None) -> float | None:
    if value is None:
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def _latest(values: Sequence[datetime | None]) -> datetime | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _ordered_environments(accounts: Sequence[TradeAccountSummary]) -> list[TradeEnvironment]:
    return sorted({account.environment for account in accounts}, key=lambda environment: _ENVIRONMENT_ORDER[environment])


def _ordered_currencies(accounts: Sequence[TradeAccountSummary]) -> list[str]:
    return sorted({account.baseCurrency.upper() for account in accounts if account.baseCurrency})


def _metric_status(total_accounts: int, included_count: int) -> TradeMetricStatus:
    if total_accounts == 0 or included_count == 0:
        return "unavailable"
    if included_count < total_accounts:
        return "partial"
    return "available"


def _account_label(account: TradeAccountSummary) -> str:
    name = account.name.strip() if account.name else account.accountId
    return f"{name} ({account.provider} {account.environment})"


def _account_positions_as_of(account: TradeAccountSummary) -> datetime | None:
    return account.freshness.positionsAsOf or account.snapshotAsOf or account.sourceObservedAt or account.lastSyncedAt


def _account_balances_as_of(account: TradeAccountSummary) -> datetime | None:
    return account.freshness.balancesAsOf or account.snapshotAsOf or account.sourceObservedAt or account.lastSyncedAt


def _account_pnl_as_of(account: TradeAccountSummary) -> datetime | None:
    if account.pnl is not None and account.pnl.asOf is not None:
        return account.pnl.asOf
    return account.snapshotAsOf or account.sourceObservedAt or account.lastSyncedAt


def _total_pnl(account: TradeAccountSummary) -> float | None:
    if account.pnl is None:
        return None
    realized = _finite(account.pnl.realizedPnl)
    unrealized = _finite(account.pnl.unrealizedPnl)
    if realized is None or unrealized is None:
        return None
    return realized + unrealized


def _pnl_field(field_name: str) -> Callable[[TradeAccountSummary], float | None]:
    def extract(account: TradeAccountSummary) -> float | None:
        if account.pnl is None:
            return None
        return _finite(getattr(account.pnl, field_name))

    return extract


def _unreadable_reason(account: TradeAccountSummary) -> str | None:
    if account.capabilities.canReadAccount:
        return None
    detail = account.readinessReason or account.capabilities.unsupportedReason or "Reconnect required."
    return f"{_account_label(account)}: account unreadable. {detail}"


def _freshness_reason(account: TradeAccountSummary, *, state: str, detail: str, fallback: str) -> str | None:
    freshness_state = getattr(account.freshness, state)
    if freshness_state == "fresh":
        return None
    stale_reason = account.freshness.staleReason or account.readinessReason or fallback
    return f"{_account_label(account)}: {detail} {freshness_state}. {stale_reason}"


def _buying_power_exclusion_reason(account: TradeAccountSummary) -> str:
    unreadable = _unreadable_reason(account)
    if unreadable is not None:
        return unreadable
    freshness = _freshness_reason(
        account,
        state="balancesState",
        detail="balances snapshot is",
        fallback="Buying power is not available in the latest broker snapshot.",
    )
    if freshness is not None:
        return freshness
    return f"{_account_label(account)}: buying power is missing from the latest broker snapshot."


def _pnl_exclusion_reason(account: TradeAccountSummary, *, field_name: str, label: str) -> str:
    unreadable = _unreadable_reason(account)
    if unreadable is not None:
        return unreadable
    freshness = _freshness_reason(
        account,
        state="positionsState",
        detail="positions snapshot is",
        fallback=f"{label} is not available in the latest broker snapshot.",
    )
    if freshness is not None:
        return freshness
    if account.pnl is None:
        return f"{_account_label(account)}: account P/L snapshot is missing."
    if getattr(account.pnl, field_name) is None:
        return f"{_account_label(account)}: {label} is not available in the latest broker snapshot."
    return f"{_account_label(account)}: {label} is not finite."


def _total_pnl_exclusion_reason(account: TradeAccountSummary) -> str:
    unreadable = _unreadable_reason(account)
    if unreadable is not None:
        return unreadable
    freshness = _freshness_reason(
        account,
        state="positionsState",
        detail="positions snapshot is",
        fallback="Total P/L is not available in the latest broker snapshot.",
    )
    if freshness is not None:
        return freshness
    if account.pnl is None:
        return f"{_account_label(account)}: account P/L snapshot is missing."
    if _finite(account.pnl.realizedPnl) is None:
        return f"{_account_label(account)}: realized P/L is not available in the latest broker snapshot."
    if _finite(account.pnl.unrealizedPnl) is None:
        return f"{_account_label(account)}: unrealized P/L is not available in the latest broker snapshot."
    return f"{_account_label(account)}: total P/L is not finite."


@dataclass(frozen=True)
class TradeMetricBuilder:
    metric_id: str
    label: str
    value_type: TradeMetricValueType
    contribution: Callable[[TradeAccountSummary], float | None]
    as_of: Callable[[TradeAccountSummary], datetime | None]
    requires_single_currency: bool = False
    exclusion_reason: Callable[[TradeAccountSummary], str] | None = None

    def build(self, accounts: Sequence[TradeAccountSummary], coverage: TradeMetricCoverage) -> TradeMetricValue:
        account_values = [(account, self.contribution(account)) for account in accounts]
        contributing = [(account, value) for account, value in account_values if value is not None]
        included_count = len(contributing)
        warnings: list[str] = []
        mixed_currency = self.requires_single_currency and coverage.mixedCurrency

        if not accounts:
            warnings.append("No enabled trade accounts are available for global metric aggregation.")
        elif included_count < len(accounts):
            warnings.append(f"{self.label} excludes {len(accounts) - included_count} enabled account(s).")
            if self.exclusion_reason is not None:
                excluded = [account for account, value in account_values if value is None]
                for account in excluded[:_MAX_EXCLUSION_WARNINGS]:
                    warnings.append(self.exclusion_reason(account))
                if len(excluded) > _MAX_EXCLUSION_WARNINGS:
                    warnings.append(
                        f"{self.label} has {len(excluded) - _MAX_EXCLUSION_WARNINGS} additional excluded account(s)."
                    )
        if mixed_currency:
            warnings.append(f"{self.label} spans multiple account currencies; global total requires FX conversion.")

        status = _metric_status(len(accounts), included_count)
        value = sum(value for _, value in contributing) if contributing and not mixed_currency else None
        if mixed_currency and status == "available":
            status = "partial"

        return TradeMetricValue(
            metricId=self.metric_id,
            label=self.label,
            value=value,
            valueType=self.value_type,
            currency=self._global_currency(coverage),
            status=status,
            asOf=_latest([self.as_of(account) for account, _ in contributing]),
            segments=self._segments(accounts),
            warnings=warnings,
        )

    def _global_currency(self, coverage: TradeMetricCoverage) -> str | None:
        if self.value_type != "currency" or len(coverage.currencies) != 1:
            return None
        return coverage.currencies[0]

    def _segments(self, accounts: Sequence[TradeAccountSummary]) -> list[TradeMetricSegmentValue]:
        segments: list[TradeMetricSegmentValue] = []
        for environment in _ordered_environments(accounts):
            segment_accounts = [account for account in accounts if account.environment == environment]
            account_values = [(account, self.contribution(account)) for account in segment_accounts]
            contributing = [(account, value) for account, value in account_values if value is not None]
            currencies = _ordered_currencies(segment_accounts)
            mixed_currency = self.requires_single_currency and len(currencies) > 1
            status = _metric_status(len(segment_accounts), len(contributing))
            if mixed_currency and status == "available":
                status = "partial"
            value = sum(value for _, value in contributing) if contributing and not mixed_currency else None
            segments.append(
                TradeMetricSegmentValue(
                    segmentId=environment,
                    environment=environment,
                    accountCount=len(segment_accounts),
                    value=value,
                    status=status,
                    asOf=_latest([self.as_of(account) for account, _ in contributing]),
                    currency=currencies[0] if self.value_type == "currency" and len(currencies) == 1 else None,
                )
            )
        return segments


GLOBAL_TRADE_METRIC_BUILDERS: tuple[TradeMetricBuilder, ...] = (
    TradeMetricBuilder(
        metric_id="open_positions",
        label="Open Positions",
        value_type="count",
        contribution=lambda account: float(account.positionCount),
        as_of=_account_positions_as_of,
    ),
    TradeMetricBuilder(
        metric_id="buying_power",
        label="Buying Power",
        value_type="currency",
        contribution=lambda account: _finite(account.buyingPower),
        as_of=_account_balances_as_of,
        requires_single_currency=True,
        exclusion_reason=_buying_power_exclusion_reason,
    ),
    TradeMetricBuilder(
        metric_id="total_pnl",
        label="Total P/L",
        value_type="currency",
        contribution=_total_pnl,
        as_of=_account_pnl_as_of,
        requires_single_currency=True,
        exclusion_reason=_total_pnl_exclusion_reason,
    ),
    TradeMetricBuilder(
        metric_id="day_pnl",
        label="Daily P/L",
        value_type="currency",
        contribution=_pnl_field("dayPnl"),
        as_of=_account_pnl_as_of,
        requires_single_currency=True,
        exclusion_reason=lambda account: _pnl_exclusion_reason(account, field_name="dayPnl", label="daily P/L"),
    ),
    TradeMetricBuilder(
        metric_id="realized_pnl",
        label="Realized P/L",
        value_type="currency",
        contribution=_pnl_field("realizedPnl"),
        as_of=_account_pnl_as_of,
        requires_single_currency=True,
        exclusion_reason=lambda account: _pnl_exclusion_reason(
            account, field_name="realizedPnl", label="realized P/L"
        ),
    ),
    TradeMetricBuilder(
        metric_id="unrealized_pnl",
        label="Unrealized P/L",
        value_type="currency",
        contribution=_pnl_field("unrealizedPnl"),
        as_of=_account_pnl_as_of,
        requires_single_currency=True,
        exclusion_reason=lambda account: _pnl_exclusion_reason(
            account, field_name="unrealizedPnl", label="unrealized P/L"
        ),
    ),
)


def build_global_trade_metric_feed(
    records: Sequence[TradeAccountRecord],
    *,
    generated_at: datetime,
) -> TradeMetricFeedResponse:
    accounts = [record.account for record in records]
    coverage = TradeMetricCoverage(
        accountCount=len(accounts),
        includedAccountCount=len(accounts),
        environments=_ordered_environments(accounts),
        currencies=_ordered_currencies(accounts),
        mixedEnvironment=len({account.environment for account in accounts}) > 1,
        mixedCurrency=len({account.baseCurrency.upper() for account in accounts if account.baseCurrency}) > 1,
    )
    warnings: list[str] = []
    if not accounts:
        warnings.append("No enabled trade accounts are available for global metric aggregation.")
    if coverage.mixedEnvironment:
        warnings.append("Global metrics cover multiple execution environments; use segments for environment-level review.")
    if coverage.mixedCurrency:
        warnings.append("Global currency totals are unavailable when enabled accounts use multiple base currencies.")
    unreadable_accounts = [account for account in accounts if not account.capabilities.canReadAccount]
    if unreadable_accounts:
        warnings.append(f"{len(unreadable_accounts)} enabled account(s) are currently unreadable or require reconnect.")
    stale_accounts = [
        account
        for account in accounts
        if account.capabilities.canReadAccount
        and (
            account.freshness.balancesState != "fresh"
            or account.freshness.positionsState != "fresh"
            or account.freshness.ordersState != "fresh"
        )
    ]
    if stale_accounts:
        warnings.append(f"{len(stale_accounts)} enabled account(s) are using stale broker snapshots.")

    return TradeMetricFeedResponse(
        scope="global",
        generatedAt=generated_at,
        metrics=[builder.build(accounts, coverage) for builder in GLOBAL_TRADE_METRIC_BUILDERS],
        coverage=coverage,
        warnings=warnings,
    )
