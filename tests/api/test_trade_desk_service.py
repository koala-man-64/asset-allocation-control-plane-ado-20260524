from __future__ import annotations

from datetime import datetime, timezone

import pytest
from asset_allocation_contracts.broker_accounts import BrokerAccountConfiguration, BrokerTradingPolicy
from asset_allocation_contracts.trade_desk import (
    TradeAccountDetail,
    TradeAccountSummary,
    TradeCapabilityFlags,
    TradeDataFreshness,
    TradeOrderCancelRequest,
    TradeOrderPlaceRequest,
    TradeOrderPreviewRequest,
)

from alpaca import AlpacaAmbiguousWriteError
from api.service.settings import TradeDeskSettings
from api.service.trade_desk_service import TradeDeskError, TradeDeskService
from core.trade_desk_repository import IdempotencyRecord, TradeAccountRecord, stable_hash


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _account(*, readiness: str = "ready", freshness: TradeDataFreshness | None = None) -> TradeAccountSummary:
    return TradeAccountSummary(
        accountId="acct-paper",
        name="Core Paper",
        provider="alpaca",
        environment="paper",
        readiness=readiness,
        capabilities=TradeCapabilityFlags(
            canReadAccount=True,
            canReadPositions=True,
            canReadOrders=True,
            canReadHistory=True,
            canPreview=True,
            canSubmitPaper=True,
            canCancel=True,
            supportsMarketOrders=True,
            supportsLimitOrders=True,
            supportsEquities=True,
            readOnly=False,
        ),
        cash=100_000,
        buyingPower=100_000,
        freshness=freshness
        or TradeDataFreshness(
            balancesState="fresh",
            positionsState="fresh",
            ordersState="fresh",
            balancesAsOf=_now(),
            positionsAsOf=_now(),
            ordersAsOf=_now(),
        ),
    )


def _live_account(*, freshness: TradeDataFreshness | None = None) -> TradeAccountSummary:
    account = _account(freshness=freshness)
    return account.model_copy(
        update={
            "environment": "live",
            "capabilities": account.capabilities.model_copy(
                update={
                    "canSubmitPaper": False,
                    "canSubmitLive": True,
                }
            ),
        }
    )


def _configuration(policy: BrokerTradingPolicy, *, version: int = 3) -> BrokerAccountConfiguration:
    return BrokerAccountConfiguration(
        accountId="acct-paper",
        configurationVersion=version,
        requestedPolicy=policy,
        effectivePolicy=policy,
        allocation={"allocatableCapital": 100000.0},
    )


def _risk_codes(checks) -> set[str]:
    return {check.code for check in checks}


class FakeTradeDeskRepository:
    def __init__(self, account: TradeAccountSummary) -> None:
        self.account = account
        self.saved_orders = []
        self.saved_audit_events = []
        self.idempotency: dict[tuple[str, str], IdempotencyRecord] = {}
        self.last_idempotency: IdempotencyRecord | None = None
        self.idempotency_by_key: dict[tuple[str, str, str], IdempotencyRecord] = {}

    def get_account_record(self, account_id: str):
        if account_id != self.account.accountId:
            return None
        return TradeAccountRecord(
            account=self.account,
            detail=TradeAccountDetail(account=self.account),
            providerAccountKey=None,
        )

    def list_audit_events(self, account_id: str, *, limit: int = 100):
        raise AssertionError("not used")

    def save_order(self, order, *, request_payload, response_payload, request_hash):
        self.saved_orders.append(
            {
                "order": order,
                "request_payload": request_payload,
                "response_payload": response_payload,
                "request_hash": request_hash,
            }
        )

    def get_idempotency(self, account_id: str, action: str, idempotency_key: str):
        return self.idempotency_by_key.get((account_id, action, idempotency_key))

    def save_idempotency(
        self,
        *,
        account_id: str,
        action: str,
        idempotency_key: str,
        request_hash: str,
        actor: str | None,
        response_payload,
        provider_order_id: str | None,
    ):
        record = IdempotencyRecord(requestHash=request_hash, responsePayload=response_payload)
        self.last_idempotency = record
        self.idempotency_by_key[(account_id, action, idempotency_key)] = record
        self.idempotency[(action, idempotency_key)] = record

    def save_audit_event(self, event):
        self.saved_audit_events.append(event)

    def get_order(self, account_id: str, order_id: str):
        for saved in reversed(self.saved_orders):
            if saved["order"].orderId == order_id:
                return saved["order"]
        return self.saved_orders[-1]["order"] if self.saved_orders else None

    def get_order_request_payload(self, account_id: str, order_id: str):
        for saved in reversed(self.saved_orders):
            if saved["order"].orderId == order_id:
                return saved["request_payload"]
        return {}


class FakeConfigurationRepository:
    def __init__(self, configuration: BrokerAccountConfiguration | None) -> None:
        self.configuration = configuration

    def get_configuration(self, account_id: str) -> BrokerAccountConfiguration | None:
        return self.configuration


class FakeAlpacaGateway:
    def __init__(self, *, ambiguous_submit: bool = False, ambiguous_cancel: bool = False) -> None:
        self.ambiguous_submit = ambiguous_submit
        self.ambiguous_cancel = ambiguous_cancel
        self.submit_calls: list[dict] = []
        self.cancel_calls: list[dict] = []

    def submit_order(self, *, environment: str, order: dict, subject: str | None):
        self.submit_calls.append({"environment": environment, "order": order, "subject": subject})
        if self.ambiguous_submit:
            raise AlpacaAmbiguousWriteError("submit timeout")
        return {
            "id": "alpaca-order-1",
            "client_order_id": order["client_order_id"],
            "status": "new",
            "symbol": order["symbol"],
        }

    def cancel_order(self, *, environment: str, order_id: str, subject: str | None):
        self.cancel_calls.append({"environment": environment, "order_id": order_id, "subject": subject})
        if self.ambiguous_cancel:
            raise AlpacaAmbiguousWriteError("cancel timeout")
        return {"canceled": True, "order_id": order_id}


def test_trade_desk_preview_returns_blocking_risk_checks_for_stale_data() -> None:
    stale_account = _account(
        freshness=TradeDataFreshness(
            balancesState="stale",
            positionsState="fresh",
            ordersState="fresh",
            staleReason="Balances are older than policy.",
        )
    )
    service = TradeDeskService(FakeTradeDeskRepository(stale_account), TradeDeskSettings())

    response = service.preview_order(
        "acct-paper",
        TradeOrderPreviewRequest(
            accountId="acct-paper",
            environment="paper",
            clientRequestId="client-1",
            symbol="MSFT",
            side="buy",
            orderType="market",
            quantity=1,
        ),
        actor="desk@example.com",
    )

    assert response.blocked is True
    assert response.blockReason == "Balances are older than policy."
    assert any(check.code == "balancesState" and check.blocking for check in response.riskChecks)


def test_trade_desk_preview_fails_closed_when_fresh_timestamp_exceeds_max_age() -> None:
    stale_time = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
    account = _account(
        freshness=TradeDataFreshness(
            balancesState="fresh",
            positionsState="fresh",
            ordersState="fresh",
            balancesAsOf=stale_time,
            positionsAsOf=stale_time,
            ordersAsOf=stale_time,
            maxAgeSeconds=1,
        )
    )
    service = TradeDeskService(FakeTradeDeskRepository(account), TradeDeskSettings())

    response = service.preview_order(
        "acct-paper",
        TradeOrderPreviewRequest(
            accountId="acct-paper",
            environment="paper",
            clientRequestId="client-stale-age",
            symbol="MSFT",
            side="buy",
            orderType="market",
            quantity=1,
        ),
        actor="desk@example.com",
    )

    assert response.blocked is True
    assert {"balancesAsOf", "positionsAsOf", "ordersAsOf"}.issubset(_risk_codes(response.riskChecks))


def test_trade_desk_preview_blocks_approval_links_when_global_kill_switch_is_active() -> None:
    service = TradeDeskService(
        FakeTradeDeskRepository(_account()),
        TradeDeskSettings(global_kill_switch=True),
    )

    response = service.preview_order(
        "acct-paper",
        TradeOrderPreviewRequest(
            accountId="acct-paper",
            environment="paper",
            clientRequestId="client-global-kill",
            symbol="MSFT",
            side="buy",
            orderType="market",
            quantity=1,
        ),
        actor="desk@example.com",
    )

    assert response.blocked is True
    assert "global_kill_switch" in _risk_codes(response.riskChecks)


def test_trade_desk_place_persists_and_replays_idempotent_response() -> None:
    repo = FakeTradeDeskRepository(_account())
    gateway = FakeAlpacaGateway()
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True),
        alpaca_gateway=gateway,  # type: ignore[arg-type]
    )
    payload = TradeOrderPlaceRequest(
        accountId="acct-paper",
        environment="paper",
        clientRequestId="client-1",
        idempotencyKey="idem-000000000001",
        previewId="preview-1",
        confirmedAt=_now(),
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
    )

    first = service.place_order("acct-paper", payload, actor="desk@example.com")
    second = service.place_order("acct-paper", payload, actor="desk@example.com")

    assert first.submitted is True
    assert first.message == "Order submitted to Alpaca provider."
    assert first.order.providerOrderId == "alpaca-order-1"
    assert second.replayed is True
    assert len(gateway.submit_calls) == 1
    assert gateway.submit_calls[0]["order"]["client_order_id"].startswith("aa-")
    assert repo.idempotency[("place", payload.idempotencyKey)].requestHash == stable_hash(payload.model_dump(mode="json"))

    conflicting_payload = payload.model_copy(update={"quantity": 2})
    with pytest.raises(TradeDeskError, match="Idempotency key"):
        service.place_order("acct-paper", conflicting_payload, actor="desk@example.com")


def test_trade_desk_cancel_submits_to_alpaca_provider() -> None:
    repo = FakeTradeDeskRepository(_account())
    gateway = FakeAlpacaGateway()
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True),
        alpaca_gateway=gateway,  # type: ignore[arg-type]
    )
    place_payload = TradeOrderPlaceRequest(
        accountId="acct-paper",
        environment="paper",
        clientRequestId="client-1",
        idempotencyKey="idem-000000000001",
        previewId="preview-1",
        confirmedAt=_now(),
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
    )
    placed = service.place_order("acct-paper", place_payload, actor="desk@example.com")

    response = service.cancel_order(
        "acct-paper",
        placed.order.orderId,
        TradeOrderCancelRequest(
            accountId="acct-paper",
            orderId=placed.order.orderId,
            clientRequestId="client-cancel",
            idempotencyKey="idem-000000000002",
        ),
        actor="desk@example.com",
    )

    assert response.cancelAccepted is True
    assert response.message == "Cancel submitted to Alpaca provider."
    assert response.order.status == "cancel_pending"
    assert gateway.cancel_calls == [
        {"environment": "paper", "order_id": "alpaca-order-1", "subject": "desk@example.com"}
    ]


def test_trade_desk_place_records_ambiguous_alpaca_write_for_reconciliation() -> None:
    repo = FakeTradeDeskRepository(_account())
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True),
        alpaca_gateway=FakeAlpacaGateway(ambiguous_submit=True),  # type: ignore[arg-type]
    )
    payload = TradeOrderPlaceRequest(
        accountId="acct-paper",
        environment="paper",
        clientRequestId="client-ambiguous",
        idempotencyKey="idem-000000000001",
        previewId="preview-1",
        confirmedAt=_now(),
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
    )

    response = service.place_order("acct-paper", payload, actor="desk@example.com")

    assert response.submitted is False
    assert response.reconciliationRequired is True
    assert response.order.status == "unknown_reconcile_required"
    assert response.order.reconciliationRequired is True
    assert repo.idempotency[("place", payload.idempotencyKey)].responsePayload["reconciliationRequired"] is True


def test_live_place_requires_separate_oidc_release_actor_and_roles() -> None:
    repo = FakeTradeDeskRepository(_live_account())
    service = TradeDeskService(
        repo,
        TradeDeskSettings(
            live_kill_switch=False,
            live_execution_enabled=True,
            simulated_execution_enabled=True,
            live_account_allowlist=["acct-paper"],
        ),
        confirmation_release_required_roles=["AssetAllocation.TradeConfirmation.Release"],
        alpaca_gateway=FakeAlpacaGateway(),  # type: ignore[arg-type]
    )
    preview_payload = TradeOrderPreviewRequest(
        accountId="acct-paper",
        environment="live",
        clientRequestId="client-live-preview",
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
    )
    preview = service.preview_order("acct-paper", preview_payload, actor="previewer@example.com")

    blocked = service.place_order(
        "acct-paper",
        TradeOrderPlaceRequest(
            **preview_payload.model_dump(mode="python"),
            idempotencyKey="idem-000000000001",
            previewId=preview.previewId,
            confirmedAt=_now(),
            orderHash=preview.orderHash,
            confirmationToken=preview.confirmationToken,
        ),
        actor="previewer@example.com",
        granted_roles=["AssetAllocation.TradeDesk.Live", "AssetAllocation.TradeConfirmation.Release"],
    )
    released = service.place_order(
        "acct-paper",
        TradeOrderPlaceRequest(
            **preview_payload.model_dump(mode="python"),
            idempotencyKey="idem-000000000002",
            previewId=preview.previewId,
            confirmedAt=_now(),
            orderHash=preview.orderHash,
            confirmationToken=preview.confirmationToken,
        ),
        actor="releaser@example.com",
        granted_roles=["AssetAllocation.TradeDesk.Live", "AssetAllocation.TradeConfirmation.Release"],
    )

    assert preview.confirmationRequired is True
    assert preview.confirmationToken is not None
    assert blocked.submitted is False
    assert "live_self_approval" in _risk_codes(blocked.order.riskChecks)
    assert released.submitted is True


def test_live_place_blocks_magic_link_release_even_with_roles() -> None:
    repo = FakeTradeDeskRepository(_live_account())
    service = TradeDeskService(
        repo,
        TradeDeskSettings(
            live_kill_switch=False,
            live_execution_enabled=True,
            simulated_execution_enabled=True,
            live_account_allowlist=["acct-paper"],
        ),
        confirmation_release_required_roles=["AssetAllocation.TradeConfirmation.Release"],
        alpaca_gateway=FakeAlpacaGateway(),  # type: ignore[arg-type]
    )
    preview_payload = TradeOrderPreviewRequest(
        accountId="acct-paper",
        environment="live",
        clientRequestId="client-live-preview",
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
    )
    preview = service.preview_order("acct-paper", preview_payload, actor="previewer@example.com")

    response = service.place_order(
        "acct-paper",
        TradeOrderPlaceRequest(
            **preview_payload.model_dump(mode="python"),
            idempotencyKey="idem-000000000001",
            previewId=preview.previewId,
            confirmedAt=_now(),
            orderHash=preview.orderHash,
            confirmationToken=preview.confirmationToken,
        ),
        actor="magic-link:token-1",
        granted_roles=["AssetAllocation.TradeDesk.Live", "AssetAllocation.TradeConfirmation.Release"],
    )

    assert response.submitted is False
    assert "live_oidc_required" in _risk_codes(response.order.riskChecks)


def test_trade_desk_place_blocks_when_confirmation_policy_is_not_satisfied() -> None:
    repo = FakeTradeDeskRepository(_account())
    configuration = _configuration(BrokerTradingPolicy(requireOrderConfirmation=True, allowedSides=["long"]))
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True, simulated_execution_enabled=True),
        confirmation_release_required_roles=["AssetAllocation.TradeConfirmation.Release"],
        configuration_repository=FakeConfigurationRepository(configuration),
    )
    payload = TradeOrderPlaceRequest(
        accountId="acct-paper",
        environment="paper",
        clientRequestId="client-1",
        idempotencyKey="idem-000000000001",
        previewId="preview-1",
        confirmedAt=_now(),
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
        policyVersion=2,
        orderHash="stale-hash",
        confirmationToken="stale-token",
    )

    response = service.place_order(
        "acct-paper",
        payload,
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.submitted is False
    assert response.confirmationRequired is True
    assert response.policyVersion == 3
    assert response.message == "The account policy changed after preview; re-preview before submitting."


def test_trade_desk_preview_enforces_trading_policy_opening_order_limits() -> None:
    account = _account().model_copy(update={"positionCount": 1, "openOrderCount": 0})
    repo = FakeTradeDeskRepository(account)
    configuration = _configuration(
        BrokerTradingPolicy(
            maxOpenPositions=1,
            maxSinglePositionExposure={"mode": "notional_base_ccy", "value": 1000.0},
            allowedSides=["long"],
            allowedAssetClasses=["equity"],
        )
    )
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True, simulated_execution_enabled=True),
        configuration_repository=FakeConfigurationRepository(configuration),
    )

    response = service.preview_order(
        "acct-paper",
        TradeOrderPreviewRequest(
            accountId="acct-paper",
            environment="paper",
            clientRequestId="client-policy-limits",
            symbol="MSFT",
            side="sell",
            orderType="limit",
            assetClass="option",
            quantity=10,
            limitPrice=200,
        ),
        actor="desk@example.com",
    )

    assert response.blocked is True
    assert {
        "account_policy_side",
        "account_policy_asset_class",
        "account_policy_max_open_positions",
        "account_policy_max_single_position_exposure",
    }.issubset(_risk_codes(response.riskChecks))


def test_trade_desk_blocks_option_orders_even_when_account_policy_allows_options() -> None:
    repo = FakeTradeDeskRepository(_account())
    configuration = _configuration(BrokerTradingPolicy(allowedSides=["long"], allowedAssetClasses=["option"]))
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True, simulated_execution_enabled=True),
        configuration_repository=FakeConfigurationRepository(configuration),
    )

    response = service.preview_order(
        "acct-paper",
        TradeOrderPreviewRequest(
            accountId="acct-paper",
            environment="paper",
            clientRequestId="client-option-research-only",
            symbol="AAPL260117C00190000",
            side="buy",
            orderType="limit",
            assetClass="option",
            quantity=1,
            limitPrice=5.25,
        ),
        actor="desk@example.com",
    )

    assert response.blocked is True
    assert "option_research_only" in _risk_codes(response.riskChecks)


def test_trade_desk_place_blocks_stale_confirmation_token() -> None:
    repo = FakeTradeDeskRepository(_account())
    configuration = _configuration(BrokerTradingPolicy(requireOrderConfirmation=True, allowedSides=["long"]))
    service = TradeDeskService(
        repo,
        TradeDeskSettings(paper_execution_enabled=True, simulated_execution_enabled=True),
        confirmation_release_required_roles=["AssetAllocation.TradeConfirmation.Release"],
        configuration_repository=FakeConfigurationRepository(configuration),
    )
    preview_payload = TradeOrderPreviewRequest(
        accountId="acct-paper",
        environment="paper",
        clientRequestId="client-confirm-token",
        symbol="MSFT",
        side="buy",
        orderType="market",
        quantity=1,
    )
    preview = service.preview_order("acct-paper", preview_payload, actor="desk@example.com")

    response = service.place_order(
        "acct-paper",
        TradeOrderPlaceRequest(
            **preview_payload.model_dump(mode="python"),
            idempotencyKey="idem-000000000001",
            previewId=preview.previewId,
            confirmedAt=_now(),
            policyVersion=preview.policyVersion,
            orderHash=preview.orderHash,
            confirmationToken="stale-token",
        ),
        actor="desk@example.com",
        granted_roles=["AssetAllocation.TradeConfirmation.Release"],
    )

    assert response.submitted is False
    assert response.confirmationRequired is True
    assert response.message == "Order confirmation token is missing or stale; re-preview before submitting."
    assert "stale_confirmation_token" in _risk_codes(response.order.riskChecks)
