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
    def __init__(self, *, fail_environment: str | None = None) -> None:
        self.fail_environment = fail_environment
        self.account_calls: list[str] = []

    def get_account(self, *, environment: str, subject: str | None) -> dict[str, Any]:
        self.account_calls.append(environment)
        if environment == self.fail_environment:
            raise RuntimeError("provider timeout")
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
                        "currentDayProfitLoss": "12",
                    }
                ]
            }
        }

    def list_orders(self, *, account_number: str, subject: str | None, status: str | None) -> dict[str, Any]:
        self.calls.append(
            {"operation": "orders", "account_number": account_number, "subject": subject, "status": status}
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
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def get_balance(self, *, environment: str, subaccount: int, subject: str | None) -> dict[str, Any]:
        self.calls.append(
            {
                "environment": environment,
                "subaccount": subaccount,
                "subject": subject,
            }
        )
        return {"balance": 123_45, "portfolio_value": 234_56, "updated_ts": 1_700_000_000}

    def list_positions(self, *, environment: str, subaccount: int, subject: str | None) -> dict[str, Any]:
        self.calls.append(
            {
                "environment": environment,
                "subaccount": subaccount,
                "subject": subject,
                "operation": "positions",
            }
        )
        return {
            "market_positions": [
                {
                    "ticker": "KXNYC-26MAY10-T75",
                    "position_fp": "12",
                    "market_exposure_dollars": "720",
                    "last_updated_ts": 1_700_000_001,
                }
            ],
            "event_positions": [],
        }

    def list_orders(self, *, environment: str, subaccount: int, subject: str | None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(
            {
                "environment": environment,
                "subaccount": subaccount,
                "subject": subject,
                "operation": "orders",
            }
        )
        return {
            "orders": [
                {
                    "order_id": "kalshi-order-1",
                    "client_order_id": "client-1",
                    "ticker": "KXNYC-26MAY10-T75",
                    "side": "yes",
                    "action": "buy",
                    "type": "limit",
                    "status": "resting",
                    "initial_count_fp": "10",
                    "yes_price_dollars": "0.58",
                    "created_time": "2026-05-10T13:45:00Z",
                    "last_update_time": "2026-05-10T13:46:00Z",
                }
            ]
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
    assert saved["positions"][0].symbol == "MSFT"
    assert saved["orders"][0].providerOrderId == "alpaca-order-1"
    assert saved["activities"][0].providerEventId == "alpaca-activity-1"
    assert saved["activities"][0].providerActivityId == "alpaca-activity-1"
    assert saved["activities"][0].providerActivityType == "FILL"
    assert saved["activities"][0].providerOrderId == "alpaca-order-1"
    assert saved["activities"][0].eventType == "fill"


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
    assert gateway.calls[0] == {
        "environment": "live",
        "subaccount": 0,
        "subject": "broker-account-refresh",
    }
    saved = repo.saved[0]
    assert saved["positions"][0].assetClass == "prediction_market"
    assert saved["positions"][0].providerInstrumentId == "KXNYC-26MAY10-T75"
    assert saved["orders"][0].providerOrderId == "kalshi-order-1"
    assert saved["orders"][0].outcomeSide == "yes"
    assert saved["activity"][0].eventType == "order"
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
    assert saved_account.capabilities.canPreview is False
    assert saved_account.capabilities.supportsEquities is False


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
    assert gateway.calls[0] == {
        "environment": "demo",
        "subaccount": 0,
        "subject": "broker-account-refresh",
    }
    saved_account = repo.saved[0]["account"]
    assert saved_account.provider == "kalshi"
    assert saved_account.environment == "paper"
    assert saved_account.readiness == "ready"
    assert saved_account.cash == 123.45
    assert saved_account.capabilities.canSubmitPaper is False
    assert saved_account.capabilities.readOnly is True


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
