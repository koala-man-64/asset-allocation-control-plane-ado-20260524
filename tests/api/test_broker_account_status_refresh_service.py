from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from asset_allocation_contracts.trade_desk import (
    TradeAccountDetail,
    TradeAccountSummary,
    TradeCapabilityFlags,
    TradeDataFreshness,
)
from alpaca import AlpacaAuthError, AlpacaTimeoutError

from api.service.broker_account_status_refresh_service import BrokerAccountStatusRefreshService
from api.service.schwab_gateway import SchwabGatewaySessionExpiredError
from api.service.settings import BrokerAccountStatusRefreshSettings
from core.trade_desk_repository import TradeAccountRecord


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _account(
    account_id: str = "acct-paper",
    *,
    provider: str = "alpaca",
    environment: str = "paper",
    can_read: bool = False,
) -> TradeAccountSummary:
    return TradeAccountSummary(
        accountId=account_id,
        name=f"{account_id} account",
        provider=provider,
        environment=environment,
        readiness="review",
        readinessReason="Reconnect required.",
        capabilities=TradeCapabilityFlags(
            canReadAccount=can_read,
            canReadPositions=can_read,
            canReadOrders=can_read,
            readOnly=not can_read,
            unsupportedReason=None if can_read else "Reconnect required.",
        ),
        freshness=TradeDataFreshness(),
    )


def _record(account: TradeAccountSummary, *, provider_key: str | None = "provider-key") -> TradeAccountRecord:
    return TradeAccountRecord(
        account=account,
        detail=TradeAccountDetail(account=account),
        providerAccountKey=provider_key,
    )


class FakeRepo:
    def __init__(self, records: list[TradeAccountRecord], *, lock_acquired: bool = True) -> None:
        self.records = {record.account.accountId: record for record in records}
        self.lock_acquired = lock_acquired
        self.saved: list[dict[str, Any]] = []

    def get_account_record(self, account_id: str) -> TradeAccountRecord | None:
        return self.records.get(account_id)

    def list_account_records(self, *, limit: int | None = None) -> list[TradeAccountRecord]:
        records = list(self.records.values())
        return records[:limit] if limit is not None else records

    @contextmanager
    def account_refresh_lock(self, account_id: str):
        yield self.lock_acquired

    def save_account_snapshot(self, **kwargs: Any) -> None:
        self.saved.append(kwargs)
        account = kwargs["account"]
        self.records[account.accountId] = _record(account)


class FakeAlpacaGateway:
    def __init__(self, *, fail_environment: str | None = None, fail_error: Exception | None = None) -> None:
        self.fail_environment = fail_environment
        self.fail_error = fail_error
        self.account_calls: list[str] = []

    def get_account(self, *, environment: str, subject: str | None) -> dict[str, Any]:
        self.account_calls.append(environment)
        if environment == self.fail_environment:
            raise self.fail_error or RuntimeError("provider timeout")
        return {
            "account_number": "PA123456789",
            "currency": "USD",
            "cash": "100000",
            "buying_power": "125000",
            "equity": "150000",
        }

    def list_positions(self, *, environment: str, subject: str | None) -> list[dict[str, Any]]:
        return [
            {
                "symbol": "MSFT",
                "qty": "10",
                "market_value": "4200",
                "avg_entry_price": "390",
                "unrealized_pl": "300",
                "unrealized_intraday_pl": "25",
            }
        ]

    def list_orders(self, **kwargs: Any) -> list[dict[str, Any]]:
        if kwargs.get("status") == "all":
            return [
                {
                    "id": "alpaca-fill-1",
                    "symbol": "MSFT",
                    "side": "buy",
                    "type": "limit",
                    "qty": "2",
                    "limit_price": "420",
                    "status": "filled",
                    "updated_at": "2026-05-10T13:45:00Z",
                }
            ]
        return [
            {
                "id": "alpaca-order-1",
                "symbol": "MSFT",
                "side": "buy",
                "type": "limit",
                "time_in_force": "day",
                "qty": "2",
                "limit_price": "420",
                "status": "accepted",
            }
        ]

    def list_activities(self, **kwargs: Any) -> list[dict[str, Any]]:
        return [
            {
                "id": "alpaca-activity-1",
                "activity_type": "FILL",
                "transaction_time": _now().isoformat(),
                "order_id": "alpaca-order-1",
                "symbol": "MSFT",
                "side": "buy",
                "qty": "2",
                "price": "420",
                "net_amount": "-840",
            }
        ]


class FakeSchwabGateway:
    def __init__(self, *, connected: bool = False, balance_error: Exception | None = None) -> None:
        self.connected = connected
        self.balance_error = balance_error
        self.calls: list[dict[str, Any]] = []

    def get_session_state(self) -> dict[str, Any]:
        return {"configured": True, "connected": self.connected}

    def get_balance(self, *, account_number: str, subject: str | None) -> dict[str, Any]:
        self.calls.append({"operation": "balance", "account_number": account_number, "subject": subject})
        if self.balance_error is not None:
            raise self.balance_error
        return {
            "account_number": account_number,
            "currentBalances": {
                "cashBalance": "100000",
                "buyingPower": "125000",
                "liquidationValue": "150000",
            },
        }

    def get_positions(self, *, account_number: str, subject: str | None) -> dict[str, Any]:
        self.calls.append({"operation": "positions", "account_number": account_number, "subject": subject})
        return {
            "securitiesAccount": {
                "positions": [
                    {
                        "instrument": {
                            "symbol": "MSFT",
                            "assetType": "EQUITY",
                            "description": "Microsoft Corp",
                        },
                    "longQuantity": "3",
                    "marketValue": "900",
                    "averagePrice": "250",
                    "longOpenProfitLoss": "150",
                    "currentDayProfitLoss": "12",
                }
            ]
        }
        }

    def list_orders(
        self,
        *,
        account_number: str,
        subject: str | None,
        max_results: int | None = None,
        from_entered_time: str | None = None,
        to_entered_time: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "operation": "orders",
                "account_number": account_number,
                "subject": subject,
                "max_results": max_results,
                "from_entered_time": from_entered_time,
                "to_entered_time": to_entered_time,
                "status": status,
            }
        )
        return {
            "orders": [
                {
                    "orderId": "schwab-order-1",
                    "status": "WORKING",
                    "orderType": "LIMIT",
                    "duration": "DAY",
                    "enteredTime": "2026-05-10T13:45:00Z",
                    "limitPrice": "300",
                    "orderLegCollection": [
                        {
                            "instruction": "BUY",
                            "quantity": "3",
                            "instrument": {
                                "symbol": "MSFT",
                                "assetType": "EQUITY",
                                "description": "Microsoft Corp",
                            },
                        }
                    ],
                }
            ]
        }

    def list_transactions(
        self,
        *,
        account_number: str,
        subject: str | None,
        start_date: str | None,
        end_date: str | None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "operation": "transactions",
                "account_number": account_number,
                "subject": subject,
                "start_date": start_date,
                "end_date": end_date,
            }
        )
        return {
            "transactions": [
                {
                    "activityId": "schwab-activity-1",
                    "activityType": "FILL",
                    "transactionDate": "2026-05-10T14:00:00Z",
                    "orderId": "schwab-order-1",
                    "netAmount": "-900",
                    "transferItems": [
                        {
                            "amount": "3",
                            "price": "300",
                            "instrument": {
                                "symbol": "MSFT",
                                "assetType": "EQUITY",
                                "description": "Microsoft Corp",
                            },
                        }
                    ],
                }
            ]
        }


class ExplodingSchwabGateway:
    def get_session_state(self) -> dict[str, Any]:
        raise AssertionError("Kalshi refresh must not fall through to Schwab.")


class FakeKalshiGateway:
    def __init__(self, *, fail_domains: set[str] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_domains = fail_domains or set()

    def _record(self, operation: str, **kwargs: Any) -> None:
        self.calls.append({"operation": operation, **kwargs})
        if operation in self.fail_domains:
            raise RuntimeError(f"{operation} timeout")

    def get_balance(self, *, environment: str, subaccount: int, subject: str | None) -> dict[str, Any]:
        self._record("balance", environment=environment, subaccount=subaccount, subject=subject)
        return {"balance": 123_45, "portfolio_value": 234_56, "updated_ts": 1_700_000_000}

    def list_positions(self, *, environment: str, cursor: str | None, limit: int, subaccount: int, subject: str | None):
        self._record(
            "positions", environment=environment, cursor=cursor, limit=limit, subaccount=subaccount, subject=subject
        )
        return {
            "market_positions": [
                {
                    "ticker": "KXTEST-1",
                    "total_traded_dollars": "56.00",
                    "position_fp": "10.00",
                    "market_exposure_dollars": "560.00",
                    "realized_pnl_dollars": "1.00",
                    "resting_orders_count": 1,
                    "fees_paid_dollars": "0.10",
                    "last_updated_ts": "2026-01-01T00:00:00Z",
                    "subaccount_number": subaccount,
                }
            ],
            "event_positions": [
                {
                    "event_ticker": "KXTEST",
                    "total_cost_dollars": "56.00",
                    "total_cost_shares_fp": "10.00",
                    "event_exposure_dollars": "560.00",
                    "realized_pnl_dollars": "1.00",
                    "fees_paid_dollars": "0.10",
                    "subaccount_number": subaccount,
                }
            ],
            "cursor": "",
        }

    def list_orders(self, *, environment: str, cursor: str | None, limit: int, subaccount: int, subject: str | None):
        self._record(
            "orders", environment=environment, cursor=cursor, limit=limit, subaccount=subaccount, subject=subject
        )
        return {
            "orders": [
                {
                    "order_id": "kalshi-order-1",
                    "client_order_id": "kalshi-client-1",
                    "ticker": "KXTEST-1",
                    "side": "yes",
                    "action": "buy",
                    "outcome_side": "yes",
                    "book_side": "bid",
                    "type": "limit",
                    "status": "resting",
                    "yes_price_dollars": "0.5600",
                    "fill_count_fp": "0.00",
                    "remaining_count_fp": "10.00",
                    "initial_count_fp": "10.00",
                    "created_time": "2026-01-01T00:00:00Z",
                    "last_update_time": "2026-01-01T00:00:00Z",
                    "subaccount_number": subaccount,
                }
            ],
            "cursor": "",
        }

    def list_fills(self, *, environment: str, cursor: str | None, limit: int, subaccount: int, subject: str | None):
        self._record(
            "fills", environment=environment, cursor=cursor, limit=limit, subaccount=subaccount, subject=subject
        )
        return {
            "fills": [
                {
                    "fill_id": "kalshi-fill-1",
                    "trade_id": "kalshi-trade-1",
                    "order_id": "kalshi-order-1",
                    "ticker": "KXTEST-1",
                    "market_ticker": "KXTEST-1",
                    "side": "yes",
                    "action": "buy",
                    "outcome_side": "yes",
                    "book_side": "bid",
                    "count_fp": "10.00",
                    "yes_price_dollars": "0.5600",
                    "fee_cost": "0.0100",
                    "created_time": "2026-01-01T00:00:00Z",
                    "subaccount_number": subaccount,
                    "ts": 1_767_225_600,
                }
            ],
            "cursor": "",
        }

    def get_account_limits(self, *, environment: str, subject: str | None) -> dict[str, Any]:
        self._record("account_limits", environment=environment, subject=subject)
        return {
            "usage_tier": "basic",
            "read": {"refill_rate": 200, "bucket_capacity": 200},
            "write": {"refill_rate": 100, "bucket_capacity": 100},
        }

    def get_historical_cutoff(self, *, environment: str, subject: str | None) -> dict[str, Any]:
        self._record("historical_cutoff", environment=environment, subject=subject)
        return {
            "market_settled_ts": "2026-01-01T00:00:00Z",
            "trades_created_ts": "2026-01-02T00:00:00Z",
            "orders_updated_ts": "2026-01-03T00:00:00Z",
        }


class FakeETradeGateway:
    def get_session_state(self, *, environment: str) -> dict[str, Any]:
        return {"configured": True, "connected": True}

    def get_balance(self, *, environment: str, account_key: str, subject: str | None) -> dict[str, Any]:
        return {
            "BalanceResponse": {
                "accountId": "1",
                "Computed": {
                    "cashAvailableForWithdrawal": "25000",
                    "netAccountValue": "50000",
                    "marginBuyingPower": "75000",
                },
            }
        }

    def get_portfolio(self, *, environment: str, account_key: str, subject: str | None) -> dict[str, Any] | None:
        return {"PortfolioResponse": {"AccountPortfolio": []}}

    def list_orders(
        self,
        *,
        environment: str,
        account_key: str,
        subject: str | None,
        status: str | None,
    ) -> dict[str, Any] | None:
        return None

    def list_transactions(
        self,
        *,
        environment: str,
        account_key: str,
        subject: str | None,
        start_date: str | None,
        end_date: str | None,
        count: int | None,
    ) -> dict[str, Any] | None:
        return {
            "TransactionListResponse": {
                "Transaction": [
                    {
                        "transactionId": "etrade-txn-1",
                        "transactionType": "DIVIDEND",
                        "transactionDate": "2026-05-10T13:45:00Z",
                        "amount": "12.34",
                        "description": "Dividend payment",
                    }
                ]
            }
        }


def _service(
    repo: FakeRepo,
    *,
    alpaca_gateway: FakeAlpacaGateway | None = None,
    etrade_gateway: FakeETradeGateway | None = None,
    schwab_gateway: FakeSchwabGateway | None = None,
    kalshi_gateway: FakeKalshiGateway | None = None,
) -> BrokerAccountStatusRefreshService:
    return BrokerAccountStatusRefreshService(
        repo,  # type: ignore[arg-type]
        BrokerAccountStatusRefreshSettings(batch_size=10),
        alpaca_gateway=alpaca_gateway,  # type: ignore[arg-type]
        etrade_gateway=etrade_gateway,  # type: ignore[arg-type]
        schwab_gateway=schwab_gateway,  # type: ignore[arg-type]
        kalshi_gateway=kalshi_gateway,  # type: ignore[arg-type]
    )


def test_alpaca_refresh_persists_connected_snapshot_positions_and_orders() -> None:
    repo = FakeRepo([_record(_account())])
    service = _service(repo, alpaca_gateway=FakeAlpacaGateway())

    outcome = service.refresh_account("acct-paper")

    assert outcome.status == "completed"
    assert len(repo.saved) == 1
    saved = repo.saved[0]
    saved_account = saved["account"]
    assert saved_account.capabilities.canReadAccount is True
    assert saved_account.freshness.balancesState == "fresh"
    assert saved_account.accountNumberMasked == "***6789"
    assert saved_account.cash == 100_000
    assert saved_account.buyingPower == 125_000
    assert saved_account.equity == 150_000
    assert saved_account.positionCount == 1
    assert saved_account.openOrderCount == 1
    assert saved_account.pnl is not None
    assert saved_account.pnl.asOf == saved_account.snapshotAsOf
    assert saved_account.pnl.dayPnl == 25
    assert saved_account.pnl.realizedPnl is None
    assert saved_account.pnl.unrealizedPnl == 300
    assert saved["positions"][0].symbol == "MSFT"
    assert saved["orders"][0].providerOrderId == "alpaca-order-1"
    assert saved["activities"][0].providerEventId == "alpaca-activity-1"
    assert saved["activities"][0].providerActivityId == "alpaca-activity-1"
    assert saved["activities"][0].providerActivityType == "FILL"
    assert saved["activities"][0].providerOrderId == "alpaca-order-1"
    assert saved["activities"][0].eventType == "fill"


def test_alpaca_refresh_clears_prior_transient_refresh_failure_reason() -> None:
    prior_reasons = [
        "status=502 Timed out while calling Alpaca GET /v2/account.",
        'relation "core.trade_blotter_activity" does not exist\nLINE 2: INSERT INTO core.trade_blotter_a...',
    ]

    for index, prior_reason in enumerate(prior_reasons):
        account_id = f"acct-paper-{index}"
        account = _account(account_id, can_read=True).model_copy(
            update={"readiness": "review", "readinessReason": prior_reason}
        )
        repo = FakeRepo([_record(account)])
        service = _service(repo, alpaca_gateway=FakeAlpacaGateway())

        outcome = service.refresh_account(account_id)

        assert outcome.status == "completed"
        saved_account = repo.saved[0]["account"]
        assert saved_account.readiness == "ready"
        assert saved_account.readinessReason is None


def test_alpaca_refresh_preserves_manual_review_reason_after_success() -> None:
    account = _account("acct-paper-review", can_read=True).model_copy(
        update={"readiness": "review", "readinessReason": "Manual trading approval required."}
    )
    repo = FakeRepo([_record(account)])
    service = _service(repo, alpaca_gateway=FakeAlpacaGateway())

    outcome = service.refresh_account("acct-paper-review")

    assert outcome.status == "completed"
    saved_account = repo.saved[0]["account"]
    assert saved_account.readiness == "review"
    assert saved_account.readinessReason == "Manual trading approval required."


def test_alpaca_refresh_timeout_after_prior_success_stays_readable_but_stale() -> None:
    prior = _now()
    account = _account("acct-paper-timeout", can_read=True).model_copy(
        update={
            "readiness": "ready",
            "readinessReason": None,
            "lastSyncedAt": prior,
            "snapshotAsOf": prior,
            "freshness": TradeDataFreshness(
                balancesState="fresh",
                positionsState="fresh",
                ordersState="fresh",
                balancesAsOf=prior,
                positionsAsOf=prior,
                ordersAsOf=prior,
            ),
        }
    )
    repo = FakeRepo([_record(account)])
    service = _service(
        repo,
        alpaca_gateway=FakeAlpacaGateway(
            fail_environment="paper",
            fail_error=AlpacaTimeoutError("status=502 Timed out while calling Alpaca GET /v2/account."),
        ),
    )

    outcome = service.refresh_account("acct-paper-timeout")

    assert outcome.status == "failed"
    saved = repo.saved[0]
    saved_account = saved["account"]
    assert "positions" not in saved
    assert "orders" not in saved
    assert "activities" not in saved
    assert saved_account.capabilities.canReadAccount is True
    assert saved_account.capabilities.canReadPositions is True
    assert saved_account.capabilities.canReadOrders is True
    assert saved_account.capabilities.canReadHistory is True
    assert saved_account.capabilities.readOnly is False
    assert saved_account.capabilities.unsupportedReason is None
    assert saved_account.readiness == "review"
    assert saved_account.readinessReason == "status=502 Timed out while calling Alpaca GET /v2/account."
    assert saved_account.lastSyncedAt == prior
    assert saved_account.snapshotAsOf == prior
    assert saved_account.freshness.balancesState == "stale"
    assert saved_account.freshness.positionsState == "stale"
    assert saved_account.freshness.ordersState == "stale"
    assert saved_account.freshness.balancesAsOf == prior
    assert saved_account.freshness.positionsAsOf == prior
    assert saved_account.freshness.ordersAsOf == prior
    assert saved_account.freshness.staleReason == "status=502 Timed out while calling Alpaca GET /v2/account."


def test_alpaca_refresh_timeout_without_prior_success_stays_unreadable() -> None:
    repo = FakeRepo([_record(_account("acct-paper-first"))])
    service = _service(
        repo,
        alpaca_gateway=FakeAlpacaGateway(
            fail_environment="paper",
            fail_error=AlpacaTimeoutError("status=502 Timed out while calling Alpaca GET /v2/account."),
        ),
    )

    outcome = service.refresh_account("acct-paper-first")

    assert outcome.status == "failed"
    saved_account = repo.saved[0]["account"]
    assert saved_account.capabilities.canReadAccount is False
    assert saved_account.capabilities.unsupportedReason == "status=502 Timed out while calling Alpaca GET /v2/account."
    assert saved_account.freshness.balancesState == "unknown"
    assert saved_account.freshness.staleReason == "status=502 Timed out while calling Alpaca GET /v2/account."


def test_alpaca_auth_error_after_prior_success_stays_unreadable() -> None:
    prior = _now()
    account = _account("acct-paper-auth", can_read=True).model_copy(
        update={
            "readiness": "ready",
            "readinessReason": None,
            "lastSyncedAt": prior,
            "snapshotAsOf": prior,
            "freshness": TradeDataFreshness(
                balancesState="fresh",
                positionsState="fresh",
                ordersState="fresh",
                balancesAsOf=prior,
                positionsAsOf=prior,
                ordersAsOf=prior,
            ),
        }
    )
    repo = FakeRepo([_record(account)])
    service = _service(
        repo,
        alpaca_gateway=FakeAlpacaGateway(
            fail_environment="paper",
            fail_error=AlpacaAuthError("Alpaca credentials are invalid."),
        ),
    )

    outcome = service.refresh_account("acct-paper-auth")

    assert outcome.status == "failed"
    saved_account = repo.saved[0]["account"]
    assert saved_account.capabilities.canReadAccount is False
    assert saved_account.capabilities.unsupportedReason == "status=401 Alpaca credentials are invalid."
    assert saved_account.freshness.balancesState == "stale"
    assert saved_account.readinessReason == "status=401 Alpaca credentials are invalid."


def test_oauth_missing_session_is_saved_as_reconnect_required() -> None:
    repo = FakeRepo([_record(_account("acct-live", provider="schwab", environment="live"))])
    service = _service(repo, schwab_gateway=FakeSchwabGateway())

    response = service.action_response(account_id="acct-live", action="reconnect", trigger="reconnect")

    assert response.status == "completed"
    assert response.resultingConnectionHealth is not None
    assert response.resultingConnectionHealth.connectionState == "reconnect_required"
    assert response.resultingConnectionHealth.authStatus == "reauth_required"
    saved_account = repo.saved[0]["account"]
    assert saved_account.capabilities.canReadAccount is False
    assert "Reconnect required" in str(saved_account.readinessReason)


def test_schwab_refresh_persists_connected_snapshot_positions_orders_and_activity() -> None:
    account = _account("schwab-live", provider="schwab", environment="live", can_read=False)
    repo = FakeRepo([_record(account, provider_key="123456789")])
    gateway = FakeSchwabGateway(connected=True)
    service = _service(repo, schwab_gateway=gateway)

    outcome = service.refresh_account("schwab-live")

    assert outcome.status == "completed"
    assert [call["operation"] for call in gateway.calls] == ["balance", "positions", "orders", "transactions"]
    orders_call = gateway.calls[2]
    assert orders_call["max_results"] == 3000
    assert orders_call["from_entered_time"].endswith("Z")
    assert orders_call["to_entered_time"].endswith("Z")
    assert "T" in orders_call["from_entered_time"]
    assert "T" in orders_call["to_entered_time"]
    transactions_call = gateway.calls[3]
    assert transactions_call["start_date"] == orders_call["from_entered_time"]
    assert transactions_call["end_date"] == orders_call["to_entered_time"]
    saved = repo.saved[0]
    saved_account = saved["account"]
    assert saved_account.readiness == "ready"
    assert saved_account.capabilities.canReadAccount is True
    assert saved_account.capabilities.canReadPositions is True
    assert saved_account.capabilities.canReadOrders is True
    assert saved_account.capabilities.canReadHistory is True
    assert saved_account.cash == 100_000
    assert saved_account.buyingPower == 125_000
    assert saved_account.equity == 150_000
    assert saved_account.positionCount == 1
    assert saved_account.openOrderCount == 1
    assert saved_account.pnl is not None
    assert saved_account.pnl.asOf == saved_account.snapshotAsOf
    assert saved_account.pnl.dayPnl == 12
    assert saved_account.pnl.realizedPnl is None
    assert saved_account.pnl.unrealizedPnl == 150
    assert saved_account.freshness.balancesState == "fresh"
    assert saved_account.freshness.positionsState == "fresh"
    assert saved_account.freshness.ordersState == "fresh"
    assert saved["positions"][0].symbol == "MSFT"
    assert saved["positions"][0].assetClass == "equity"
    assert saved["positions"][0].providerInstrumentId == "MSFT"
    assert saved["positions"][0].instrumentName == "Microsoft Corp"
    assert saved["positions"][0].quantity == 3
    assert saved["orders"][0].providerOrderId == "schwab-order-1"
    assert saved["orders"][0].symbol == "MSFT"
    assert saved["orders"][0].side == "buy"
    assert saved["orders"][0].assetClass == "equity"
    assert saved["orders"][0].providerInstrumentId == "MSFT"
    assert saved["orders"][0].quantity == 3
    assert saved["orders"][0].limitPrice == 300
    assert saved["activity"][0].providerActivityId == "schwab-activity-1"
    assert saved["activity"][0].providerOrderId == "schwab-order-1"
    assert saved["activity"][0].symbol == "MSFT"
    assert saved["activity"][0].eventType == "fill"
    assert saved["activity"][0].assetClass == "equity"
    assert saved["activity"][0].quantity == 3
    assert saved["activity"][0].price == 300
    assert saved["activity"][0].cashImpact == -900


def test_schwab_refresh_session_expiry_during_provider_call_is_reconnect_required() -> None:
    repo = FakeRepo([_record(_account("schwab-live", provider="schwab", environment="live"), provider_key="123456789")])
    gateway = FakeSchwabGateway(
        connected=True,
        balance_error=SchwabGatewaySessionExpiredError("Schwab rejected the broker session. Reconnect required."),
    )
    service = _service(repo, schwab_gateway=gateway)

    outcome = service.refresh_account("schwab-live")

    assert outcome.status == "completed"
    assert "Reconnect required" in outcome.message
    saved_account = repo.saved[0]["account"]
    assert saved_account.capabilities.canReadAccount is False
    assert saved_account.freshness.balancesState == "unknown"
    assert saved_account.freshness.staleReason == "Schwab rejected the broker session. Reconnect required."


def test_etrade_refresh_treats_no_open_orders_as_empty_order_set() -> None:
    account = _account("etrade-sandbox", provider="etrade", environment="sandbox", can_read=False)
    repo = FakeRepo([_record(account, provider_key="provider-key")])
    service = _service(repo, etrade_gateway=FakeETradeGateway())

    outcome = service.refresh_account("etrade-sandbox")

    assert outcome.status == "completed"
    saved = repo.saved[0]
    assert saved["orders"] == []
    saved_account = saved["account"]
    assert saved_account.capabilities.canReadAccount is True
    assert saved_account.openOrderCount == 0
    assert saved_account.cash == 25_000
    assert saved_account.buyingPower == 75_000
    assert saved_account.equity == 50_000
    assert saved_account.freshness.ordersState == "fresh"
    assert saved["activity"][0].eventType == "dividend"


def test_kalshi_refresh_uses_explicit_balance_path_without_schwab_fallthrough() -> None:
    account = _account(
        "kalshi-live-subaccount-0",
        provider="kalshi",
        environment="live",
        can_read=False,
    )
    repo = FakeRepo([_record(account, provider_key="0")])
    gateway = FakeKalshiGateway()
    service = _service(
        repo,
        kalshi_gateway=gateway,
        schwab_gateway=ExplodingSchwabGateway(),  # type: ignore[arg-type]
    )

    outcome = service.refresh_account("kalshi-live-subaccount-0")

    assert outcome.status == "completed"
    assert [call["operation"] for call in gateway.calls] == [
        "balance",
        "positions",
        "orders",
        "fills",
        "account_limits",
        "historical_cutoff",
    ]
    assert all(call["environment"] == "live" for call in gateway.calls)
    assert gateway.calls[0]["subaccount"] == 0
    saved = repo.saved[0]
    assert saved["positions"][0].symbol == "KXTEST-1"
    assert saved["orders"][0].providerOrderId == "kalshi-order-1"
    assert saved["activities"][0].providerActivityId == "kalshi-fill-1"
    assert saved["kalshi_snapshot"].account_id == "kalshi-live-subaccount-0"
    assert saved["kalshi_snapshot"].freshness.balance.state == "fresh"
    assert saved["kalshi_snapshot"].freshness.fills.row_count == 1
    saved_account = saved["account"]
    assert saved_account.provider == "kalshi"
    assert saved_account.readiness == "ready"
    assert saved_account.cash == 123.45
    assert saved_account.buyingPower == 123.45
    assert saved_account.equity == 234.56
    assert saved_account.freshness.balancesState == "fresh"
    assert saved_account.freshness.positionsState == "fresh"
    assert saved_account.freshness.ordersState == "fresh"
    assert saved_account.capabilities.canReadAccount is True
    assert saved_account.capabilities.canReadPositions is True
    assert saved_account.capabilities.canReadOrders is True
    assert saved_account.capabilities.canReadHistory is True
    assert saved_account.capabilities.canPreview is False
    assert saved_account.capabilities.canSubmitLive is True
    assert saved_account.capabilities.canCancel is True
    assert saved_account.capabilities.supportsLimitOrders is True
    assert saved_account.capabilities.supportsEquities is False
    assert saved_account.capabilities.readOnly is False
    assert saved_account.capabilities.unsupportedReason is None
    assert saved_account.pnl is not None
    assert saved_account.pnl.asOf is not None
    assert saved_account.pnl.dayPnl is None
    assert saved_account.pnl.realizedPnl == 1
    assert saved_account.pnl.unrealizedPnl is None


def test_kalshi_paper_refresh_uses_demo_balance_path() -> None:
    account = _account(
        "kalshi-paper-subaccount-0",
        provider="kalshi",
        environment="paper",
        can_read=False,
    )
    repo = FakeRepo([_record(account, provider_key="0")])
    gateway = FakeKalshiGateway()
    service = _service(repo, kalshi_gateway=gateway)

    outcome = service.refresh_account("kalshi-paper-subaccount-0")

    assert outcome.status == "completed"
    assert [call["operation"] for call in gateway.calls] == [
        "balance",
        "positions",
        "orders",
        "fills",
        "account_limits",
        "historical_cutoff",
    ]
    assert all(call["environment"] == "demo" for call in gateway.calls)
    saved_account = repo.saved[0]["account"]
    assert saved_account.provider == "kalshi"
    assert saved_account.environment == "paper"
    assert saved_account.readiness == "ready"
    assert saved_account.cash == 123.45
    assert saved_account.capabilities.canSubmitPaper is True
    assert saved_account.capabilities.canCancel is True
    assert saved_account.capabilities.readOnly is False
    assert saved_account.capabilities.unsupportedReason is None


def test_kalshi_optional_domain_failure_persists_successes_and_marks_degraded() -> None:
    account = _account(
        "kalshi-live-degraded",
        provider="kalshi",
        environment="live",
        can_read=False,
    )
    repo = FakeRepo([_record(account, provider_key="0")])
    gateway = FakeKalshiGateway(fail_domains={"orders"})
    service = _service(repo, kalshi_gateway=gateway)

    outcome = service.refresh_account("kalshi-live-degraded")

    assert outcome.status == "completed"
    assert "degraded domains: orders" in outcome.message
    saved = repo.saved[0]
    assert saved["positions"][0].symbol == "KXTEST-1"
    assert saved["orders"] is None
    assert saved["activities"][0].providerActivityId == "kalshi-fill-1"
    assert saved["kalshi_snapshot"].freshness.orders.state == "failed"
    saved_account = saved["account"]
    assert saved_account.readiness == "review"
    assert saved_account.freshness.balancesState == "fresh"
    assert saved_account.freshness.positionsState == "fresh"
    assert saved_account.freshness.ordersState == "stale"
    assert saved_account.capabilities.canReadAccount is True
    assert saved_account.capabilities.canReadOrders is False
    assert saved_account.capabilities.canSubmitLive is True
    assert saved_account.capabilities.readOnly is False
    assert saved_account.capabilities.unsupportedReason is None
    assert "orders=orders timeout" in str(saved_account.readinessReason)


def test_refresh_lock_reports_in_progress_without_provider_call() -> None:
    gateway = FakeAlpacaGateway()
    repo = FakeRepo([_record(_account())], lock_acquired=False)
    service = _service(repo, alpaca_gateway=gateway)

    outcome = service.refresh_account("acct-paper")

    assert outcome.status == "in_progress"
    assert repo.saved == []
    assert gateway.account_calls == []


def test_batch_refresh_persists_failed_account_and_continues_other_accounts() -> None:
    repo = FakeRepo(
        [
            _record(_account("acct-paper", environment="paper")),
            _record(_account("acct-live", environment="live")),
        ]
    )
    service = _service(repo, alpaca_gateway=FakeAlpacaGateway(fail_environment="live"))

    outcomes = service.refresh_due_accounts(force=True)

    assert [outcome.account.accountId for outcome in outcomes] == ["acct-paper", "acct-live"]
    assert [outcome.status for outcome in outcomes] == ["completed", "failed"]
    assert len(repo.saved) == 2
    failed = repo.saved[1]["account"]
    assert failed.accountId == "acct-live"
    assert failed.capabilities.canReadAccount is False
    assert "provider timeout" in str(failed.readinessReason)
