from __future__ import annotations

from datetime import datetime, timezone

import pytest
from asset_allocation_contracts.broker_accounts import (
    BrokerAccountActionResponse,
    BrokerAccountConfiguration,
    BrokerCapabilityFlags,
    BrokerConnectionHealth,
    BrokerStrategyAllocationItem,
    BrokerStrategyAllocationSummary,
    RemoveBrokerAccountRequest,
)
from asset_allocation_contracts.trade_desk import (
    TradeAccountDetail,
    TradeAccountListResponse,
    TradeAccountSummary,
    TradeCapabilityFlags,
    TradeDataFreshness,
)

from api.service.broker_account_operations_service import (
    BrokerAccountOperationsError,
    BrokerAccountOperationsService,
)
from api.service.settings import TradeDeskSettings
from core.trade_desk_repository import TradeAccountRecord


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _trade_account() -> TradeAccountSummary:
    timestamp = _now()
    return TradeAccountSummary(
        accountId="acct-paper",
        name="Core Paper",
        provider="alpaca",
        environment="paper",
        accountNumberMasked="****1234",
        baseCurrency="USD",
        readiness="ready",
        capabilities=TradeCapabilityFlags(
            canReadAccount=True,
            canReadPositions=True,
            canReadOrders=True,
            canPreview=True,
            canSubmitPaper=True,
            supportsMarketOrders=True,
            supportsLimitOrders=True,
            supportsEquities=True,
            readOnly=False,
        ),
        cash=100_000,
        buyingPower=100_000,
        equity=125_000,
        openOrderCount=2,
        positionCount=4,
        lastSyncedAt=timestamp,
        snapshotAsOf=timestamp,
        freshness=TradeDataFreshness(
            balancesState="fresh",
            positionsState="fresh",
            ordersState="fresh",
            balancesAsOf=timestamp,
            positionsAsOf=timestamp,
            ordersAsOf=timestamp,
        ),
    )


def _configuration() -> BrokerAccountConfiguration:
    return BrokerAccountConfiguration(
        accountId="acct-paper",
        accountName="Core Paper",
        baseCurrency="USD",
        configurationVersion=5,
        capabilities=BrokerCapabilityFlags(
            canReadBalances=True,
            canReadPositions=True,
            canReadOrders=True,
            canTrade=True,
            canReconnect=True,
            canPauseSync=True,
            canRefresh=True,
            canAcknowledgeAlerts=True,
            canReadTradingPolicy=True,
            canWriteTradingPolicy=True,
            canReadAllocation=True,
            canWriteAllocation=True,
            canReleaseTradeConfirmation=True,
        ),
        allocation=BrokerStrategyAllocationSummary(
            portfolioName="core-balanced",
            portfolioVersion=2,
            allocationMode="percent",
            allocatableCapital=100_000,
            allocatedPercent=100,
            remainingPercent=0,
            items=[
                BrokerStrategyAllocationItem(
                    sleeveId="core",
                    sleeveName="Core",
                    strategy={"strategyName": "quality-trend", "strategyVersion": 4},
                    allocationMode="percent",
                    targetWeightPct=100,
                )
            ],
        ),
    )


class FakeTradeRepo:
    def __init__(self, account: TradeAccountSummary | None) -> None:
        self._account = account
        self.disabled_account_ids: list[str] = []

    def list_accounts(self) -> TradeAccountListResponse:
        return TradeAccountListResponse(accounts=[] if self._account is None else [self._account], generatedAt=_now())

    def get_account_record(self, account_id: str) -> TradeAccountRecord | None:
        if self._account is None or account_id != self._account.accountId:
            return None
        return TradeAccountRecord(
            account=self._account,
            detail=TradeAccountDetail(account=self._account),
            providerAccountKey="provider-key",
        )

    def disable_account(self, account_id: str) -> bool:
        if self._account is None or account_id != self._account.accountId:
            return False
        self.disabled_account_ids.append(account_id)
        self._account = None
        return True


class FakeConfigurationService:
    def __init__(self, configuration: BrokerAccountConfiguration | None) -> None:
        self._configuration = configuration

    def get_configuration(self, account_id: str) -> BrokerAccountConfiguration | None:
        return self._configuration


class FakeConfigurationRepository:
    def __init__(self) -> None:
        self.audits: list[dict[str, object]] = []

    def save_audit(self, **kwargs):
        self.audits.append(kwargs)
        return None


class FakeRefreshService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def action_response(self, *, account_id: str, action: str, trigger: str) -> BrokerAccountActionResponse:
        self.calls.append((account_id, action, trigger))
        return BrokerAccountActionResponse(
            actionId=f"{action}-1",
            accountId=account_id,
            action=action,
            status="completed",
            requestedAt=_now(),
            message="Broker account refreshed.",
            resultingConnectionHealth=BrokerConnectionHealth(
                overallStatus="healthy",
                authStatus="authenticated",
                connectionState="connected",
                syncStatus="fresh",
                lastCheckedAt=_now(),
            ),
            tradeReadiness="ready",
            syncPaused=False,
        )


def _service(
    account: TradeAccountSummary | None = None,
    configuration: BrokerAccountConfiguration | None = None,
    refresh_service: FakeRefreshService | None = None,
) -> BrokerAccountOperationsService:
    return BrokerAccountOperationsService(
        FakeTradeRepo(account or _trade_account()),
        TradeDeskSettings(),
        FakeConfigurationService(configuration or _configuration()),
        refresh_service or FakeRefreshService(),
    )


def test_broker_account_operations_maps_trade_account_summary_into_broker_contracts() -> None:
    response = _service().list_accounts()

    assert len(response.accounts) == 1
    account = response.accounts[0]
    assert account.accountId == "acct-paper"
    assert account.broker == "alpaca"
    assert account.tradeReadiness == "ready"
    assert account.connectionHealth.overallStatus == "healthy"
    assert account.connectionHealth.connectionState == "connected"
    assert account.connectionHealth.syncStatus == "fresh"
    assert account.openPositionCount == 4
    assert account.openOrderCount == 2
    assert account.configurationVersion == 5
    assert account.activePortfolioName == "core-balanced"
    assert account.allocationSummary is not None


def test_broker_account_operations_detail_enables_supported_refresh_actions() -> None:
    detail = _service().get_account("acct-paper")

    assert detail.account.accountId == "acct-paper"
    assert detail.configuration is not None
    assert detail.accountType == "paper"
    assert detail.alerts == []
    assert detail.syncRuns == []
    assert detail.recentActivity == []
    assert detail.capabilities.canReadBalances is True
    assert detail.capabilities.canReconnect is True
    assert detail.capabilities.canPauseSync is False
    assert detail.capabilities.canRefresh is True
    assert detail.capabilities.canAcknowledgeAlerts is False


def test_broker_account_operations_unknown_account_returns_404() -> None:
    service = _service(account=_trade_account())

    with pytest.raises(BrokerAccountOperationsError) as exc_info:
        service.get_account("missing")

    assert exc_info.value.status_code == 404


def test_broker_account_operations_refresh_invokes_refresh_service_after_account_lookup() -> None:
    refresh_service = FakeRefreshService()
    service = _service(refresh_service=refresh_service)

    response = service.refresh_account("acct-paper")

    assert response.status == "completed"
    assert refresh_service.calls == [("acct-paper", "refresh", "manual")]


def test_broker_account_operations_reconnect_invokes_refresh_service_with_reconnect_trigger() -> None:
    refresh_service = FakeRefreshService()
    service = _service(refresh_service=refresh_service)

    response = service.reconnect_account("acct-paper")

    assert response.action == "reconnect"
    assert refresh_service.calls == [("acct-paper", "reconnect", "reconnect")]


def test_broker_account_operations_remove_account_soft_disables_and_audits() -> None:
    trade_repo = FakeTradeRepo(_trade_account())
    configuration_repo = FakeConfigurationRepository()
    service = BrokerAccountOperationsService(
        trade_repo,
        TradeDeskSettings(),
        FakeConfigurationService(_configuration()),
        FakeRefreshService(),
        configuration_repo=configuration_repo,
    )

    response = service.remove_account(
        "acct-paper",
        RemoveBrokerAccountRequest(reason="Remove duplicate paper account."),
        actor="desk@example.com",
        request_id="request-1",
        granted_roles=["AssetAllocation.AccountPolicy.Write"],
    )

    assert response.accountId == "acct-paper"
    assert response.removed is True
    assert trade_repo.disabled_account_ids == ["acct-paper"]
    assert configuration_repo.audits[0]["category"] == "onboarding"
    assert configuration_repo.audits[0]["after"] == {
        "enabled": False,
        "operatorReason": "Remove duplicate paper account.",
    }


def test_broker_account_operations_pause_remains_unsupported_after_account_lookup() -> None:
    service = _service()

    with pytest.raises(BrokerAccountOperationsError) as exc_info:
        service.set_sync_paused("acct-paper", paused=True)

    assert exc_info.value.status_code == 501
    assert "not implemented" in exc_info.value.detail
