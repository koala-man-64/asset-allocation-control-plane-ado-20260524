from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from asset_allocation_contracts.broker_accounts import (
    BrokerAccountConfigurationAuditRecord,
    BrokerAccountOnboardingRequest,
    BrokerAccountSummary,
    BrokerConnectionHealth,
)
from asset_allocation_contracts.trade_desk import TradeAccountSummary

from api.service.broker_account_onboarding_service import (
    BrokerAccountOnboardingError,
    BrokerAccountOnboardingService,
)
from api.service.settings import TradeDeskSettings
from core.trade_desk_repository import TradeAccountSeedState
from schwab.notify_email import EmailConfigurationError


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


class FakeTradeRepo:
    def __init__(self, states: dict[str, TradeAccountSeedState] | None = None) -> None:
        self.states = states or {}
        self.saved_account: TradeAccountSummary | None = None
        self.saved_provider_account_key: str | None = None
        self.saved_live_trading_allowed: bool | None = None

    def get_account_seed_state(self, account_id: str) -> TradeAccountSeedState | None:
        return self.states.get(account_id)

    def upsert_account_seed(self, *, account, detail, provider_account_key, live_trading_allowed, kill_switch_active):
        current = self.states.get(account.accountId)
        created = current is None
        reenabled = current is not None and not current.enabled
        self.saved_account = account
        self.saved_provider_account_key = provider_account_key
        self.saved_live_trading_allowed = live_trading_allowed
        self.states[account.accountId] = TradeAccountSeedState(
            accountId=account.accountId,
            enabled=True,
            provider=account.provider,
            environment=account.environment,
            providerAccountKey=provider_account_key,
        )
        return created, reenabled


class FakeConfigurationRepo:
    def __init__(self) -> None:
        self.audit_payload: dict[str, Any] | None = None

    def save_audit(self, **kwargs):
        self.audit_payload = kwargs
        return BrokerAccountConfigurationAuditRecord(
            auditId="audit-1",
            accountId=kwargs["account_id"],
            category=kwargs["category"],
            outcome=kwargs["outcome"],
            requestedAt=_now(),
            actor=kwargs["actor"],
            requestId=kwargs["request_id"],
            grantedRoles=kwargs["granted_roles"],
            summary=kwargs["summary"],
            before=kwargs["before"],
            after=kwargs["after"],
            denialReason=kwargs["denial_reason"],
        )


class FakeConfigurationService:
    def get_configuration(self, account_id: str):
        return None


class FakeOperationsService:
    def __init__(self, repo: FakeTradeRepo) -> None:
        self.repo = repo

    def get_account(self, account_id: str):
        account = self.repo.saved_account
        assert account is not None
        assert account.accountId == account_id
        return type(
            "Detail",
            (),
            {
                "account": BrokerAccountSummary(
                    accountId=account.accountId,
                    broker=account.provider,
                    name=account.name,
                    accountNumberMasked=account.accountNumberMasked,
                    baseCurrency=account.baseCurrency,
                    overallStatus="warning",
                    tradeReadiness=account.readiness,
                    connectionHealth=BrokerConnectionHealth(
                        overallStatus="warning",
                        authStatus="authenticated",
                        connectionState="degraded",
                        syncStatus="never_synced",
                        lastCheckedAt=_now(),
                    ),
                    equity=account.equity,
                    cash=account.cash,
                    buyingPower=account.buyingPower,
                    openPositionCount=account.positionCount,
                    openOrderCount=account.openOrderCount,
                ),
                "configuration": None,
            },
        )()


class FakeRefreshService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def action_response(self, *, account_id: str, action: str, trigger: str):
        self.calls.append((account_id, action, trigger))
        return None


class FakeAlpacaGateway:
    def get_account(self, *, environment: str, subject: str | None):
        return {
            "account_number": "PA123456789",
            "currency": "USD",
            "status": "ACTIVE",
        }


class FakeETradeGateway:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def get_session_state(self, *, environment: str):
        return {"configured": True, "connected": True}

    def list_accounts(self, *, environment: str, subject: str | None):
        return self.payload


class FakeSchwabGateway:
    def __init__(self, *, connected: bool = True, pending_connect: bool = False) -> None:
        self.connected = connected
        self.pending_connect = pending_connect
        self.start_connect_calls: list[str | None] = []
        self.account_number_calls: list[str | None] = []

    def get_session_state(self):
        return {
            "configured": True,
            "connected": self.connected,
            "pending_connect": self.pending_connect,
            "pending_connect_expires_at": "2026-05-07T12:05:00Z" if self.pending_connect else None,
        }

    def start_connect(self, *, subject: str | None):
        self.start_connect_calls.append(subject)
        self.pending_connect = True
        return {
            "authorize_url": "https://schwab.example/authorize",
            "state": "state-1",
            "state_expires_at": "2026-05-07T12:05:00Z",
        }

    def get_account_numbers(self, *, subject: str | None):
        self.account_number_calls.append(subject)
        return [{"accountNumber": "123456789", "hashValue": "hash-123"}]


class FakeAuthNotifier:
    def __init__(self) -> None:
        self.to_address = "desk@example.com"
        self.links: list[str] = []

    def send_account_operations_auth_link(self, authorize_url: str) -> None:
        self.links.append(authorize_url)


class FakeKalshiGateway:
    def __init__(self) -> None:
        self.balance_calls: list[dict[str, Any]] = []

    def get_balance(self, *, environment: str, subaccount: int, subject: str | None):
        self.balance_calls.append(
            {
                "environment": environment,
                "subaccount": subaccount,
                "subject": subject,
            }
        )
        return {"balance": 123_45, "portfolio_value": 234_56, "updated_ts": 1_700_000_000}


def _service(
    *,
    repo: FakeTradeRepo | None = None,
    settings: TradeDeskSettings | None = None,
    alpaca_gateway: FakeAlpacaGateway | None = None,
    etrade_gateway: FakeETradeGateway | None = None,
    schwab_gateway: FakeSchwabGateway | None = None,
    kalshi_gateway: FakeKalshiGateway | None = None,
    refresh_service: FakeRefreshService | None = None,
    schwab_auth_notifier_factory=None,
) -> BrokerAccountOnboardingService:
    trade_repo = repo or FakeTradeRepo()
    config_repo = FakeConfigurationRepo()
    return BrokerAccountOnboardingService(
        trade_repo,  # type: ignore[arg-type]
        config_repo,  # type: ignore[arg-type]
        FakeConfigurationService(),  # type: ignore[arg-type]
        FakeOperationsService(trade_repo),  # type: ignore[arg-type]
        settings or TradeDeskSettings(),
        refresh_service=refresh_service or FakeRefreshService(),  # type: ignore[arg-type]
        alpaca_gateway=alpaca_gateway,
        etrade_gateway=etrade_gateway,
        schwab_gateway=schwab_gateway,
        kalshi_gateway=kalshi_gateway,
        schwab_auth_notifier_factory=schwab_auth_notifier_factory,
    )


def test_alpaca_discovery_returns_onboardable_paper_candidate_with_posture() -> None:
    service = _service(
        settings=TradeDeskSettings(paper_execution_enabled=True),
        alpaca_gateway=FakeAlpacaGateway(),
    )

    response = service.list_candidates(
        provider="alpaca",
        environment="paper",
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.discoveryStatus == "completed"
    candidate = response.candidates[0]
    assert candidate.suggestedAccountId == "alpaca-paper"
    assert candidate.accountNumberMasked is not None
    assert candidate.accountNumberMasked.startswith("GEN-")
    assert candidate.canOnboard is True
    assert candidate.allowedExecutionPostures == ["monitor_only", "paper"]


def test_kalshi_live_discovery_returns_configured_subaccount_with_generated_identity() -> None:
    gateway = FakeKalshiGateway()
    service = _service(kalshi_gateway=gateway)

    response = service.list_candidates(
        provider="kalshi",
        environment="live",
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.discoveryStatus == "completed"
    assert gateway.balance_calls == [
        {
            "environment": "live",
            "subaccount": 0,
            "subject": "desk@example.com",
        }
    ]
    candidate = response.candidates[0]
    assert candidate.suggestedAccountId == "kalshi-live-subaccount-0"
    assert candidate.displayName == "Kalshi Live Subaccount 0"
    assert candidate.accountNumberMasked == "GEN-0001"
    assert candidate.canOnboard is True
    assert candidate.allowedExecutionPostures == ["monitor_only"]
    assert "does not support trade execution" in candidate.blockedExecutionPostureReasons["live"]


def test_kalshi_paper_discovery_uses_demo_provider_environment() -> None:
    gateway = FakeKalshiGateway()
    service = _service(kalshi_gateway=gateway)

    response = service.list_candidates(
        provider="kalshi",
        environment="paper",
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.discoveryStatus == "completed"
    assert gateway.balance_calls == [
        {
            "environment": "demo",
            "subaccount": 0,
            "subject": "desk@example.com",
        }
    ]
    candidate = response.candidates[0]
    assert candidate.suggestedAccountId == "kalshi-paper-subaccount-0"
    assert candidate.displayName == "Kalshi Paper Subaccount 0"
    assert candidate.allowedExecutionPostures == ["monitor_only"]
    assert "paper trade execution is not supported" in candidate.blockedExecutionPostureReasons["paper"]


def test_kalshi_discovery_rejects_sandbox_environment() -> None:
    service = _service(kalshi_gateway=FakeKalshiGateway())

    response = service.list_candidates(
        provider="kalshi",
        environment="sandbox",
        actor=None,
        granted_roles=[],
    )

    assert response.discoveryStatus == "failed"
    assert response.message is not None
    assert "paper and live environments" in response.message


def test_onboard_kalshi_live_seeds_ready_row_without_fake_fresh_balances() -> None:
    repo = FakeTradeRepo()
    service = _service(repo=repo, kalshi_gateway=FakeKalshiGateway())
    candidate = service.list_candidates(
        provider="kalshi",
        environment="live",
        actor=None,
        granted_roles=[],
    ).candidates[0]

    response = service.onboard_account(
        BrokerAccountOnboardingRequest(
            candidateId=candidate.candidateId,
            provider="kalshi",
            environment="live",
            displayName="Kalshi Live Subaccount 0",
            readiness="ready",
            executionPosture="monitor_only",
            initialRefresh=False,
            reason="Seed Kalshi account operations visibility.",
        ),
        actor="desk@example.com",
        request_id="request-1",
        granted_roles=[],
    )

    assert response.created is True
    assert repo.saved_provider_account_key == "0"
    assert repo.saved_live_trading_allowed is True
    assert repo.saved_account is not None
    assert repo.saved_account.provider == "kalshi"
    assert repo.saved_account.readiness == "ready"
    assert repo.saved_account.capabilities.canReadAccount is True
    assert repo.saved_account.capabilities.canReadPositions is False
    assert repo.saved_account.capabilities.canPreview is False
    assert repo.saved_account.capabilities.canSubmitLive is False
    assert repo.saved_account.capabilities.supportsEquities is False
    assert repo.saved_account.capabilities.readOnly is True
    assert repo.saved_account.cash == 0
    assert repo.saved_account.buyingPower == 0
    assert repo.saved_account.equity == 0
    assert repo.saved_account.freshness.balancesState == "unknown"
    assert repo.saved_account.freshness.positionsState == "unknown"
    assert repo.saved_account.freshness.ordersState == "unknown"


def test_onboard_kalshi_paper_seeds_demo_row_without_live_trading_guard() -> None:
    repo = FakeTradeRepo()
    service = _service(repo=repo, kalshi_gateway=FakeKalshiGateway())
    candidate = service.list_candidates(
        provider="kalshi",
        environment="paper",
        actor=None,
        granted_roles=[],
    ).candidates[0]

    response = service.onboard_account(
        BrokerAccountOnboardingRequest(
            candidateId=candidate.candidateId,
            provider="kalshi",
            environment="paper",
            displayName="Kalshi Paper Subaccount 0",
            readiness="ready",
            executionPosture="monitor_only",
            initialRefresh=False,
            reason="Seed Kalshi paper account operations visibility.",
        ),
        actor="desk@example.com",
        request_id="request-1",
        granted_roles=[],
    )

    assert response.created is True
    assert repo.saved_provider_account_key == "0"
    assert repo.saved_live_trading_allowed is False
    assert repo.saved_account is not None
    assert repo.saved_account.accountId == "kalshi-paper-subaccount-0"
    assert repo.saved_account.provider == "kalshi"
    assert repo.saved_account.environment == "paper"
    assert repo.saved_account.capabilities.canReadAccount is True
    assert repo.saved_account.capabilities.canSubmitPaper is False
    assert repo.saved_account.capabilities.readOnly is True


def test_existing_enabled_account_is_not_onboardable() -> None:
    repo = FakeTradeRepo(
        {
            "alpaca-paper": TradeAccountSeedState(
                accountId="alpaca-paper",
                enabled=True,
                provider="alpaca",
                environment="paper",
                providerAccountKey="provider-key",
            )
        }
    )
    service = _service(repo=repo, alpaca_gateway=FakeAlpacaGateway())

    response = service.list_candidates(
        provider="alpaca",
        environment="paper",
        actor=None,
        granted_roles=[],
    )

    assert response.candidates[0].state == "already_configured"
    assert response.candidates[0].canOnboard is False


def test_etrade_discovery_requires_provider_account_key() -> None:
    service = _service(
        etrade_gateway=FakeETradeGateway(
            {
                "AccountListResponse": {
                    "Accounts": {
                        "Account": [
                            {
                                "accountId": "12345678",
                                "accountName": "Taxable Brokerage",
                            }
                        ]
                    }
                }
            }
        )
    )

    response = service.list_candidates(
        provider="etrade",
        environment="sandbox",
        actor=None,
        granted_roles=[],
    )

    assert response.candidates[0].state == "unavailable"
    assert response.candidates[0].canOnboard is False
    assert "provider account key" in str(response.candidates[0].stateReason)


def test_schwab_discovery_returns_candidates_when_session_is_connected() -> None:
    gateway = FakeSchwabGateway(connected=True)
    service = _service(schwab_gateway=gateway)

    response = service.list_candidates(
        provider="schwab",
        environment="live",
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.discoveryStatus == "completed"
    assert gateway.account_number_calls == ["desk@example.com"]
    candidate = response.candidates[0]
    assert candidate.suggestedAccountId.startswith("schwab-live-")
    assert candidate.displayName == "Schwab Live Account 1"
    assert candidate.canOnboard is True


def test_schwab_discovery_starts_connect_and_emails_auth_link_when_session_is_missing() -> None:
    gateway = FakeSchwabGateway(connected=False)
    notifier = FakeAuthNotifier()
    service = _service(
        schwab_gateway=gateway,
        schwab_auth_notifier_factory=lambda: notifier,
    )

    response = service.list_candidates(
        provider="schwab",
        environment="live",
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.discoveryStatus == "not_connected"
    assert response.candidates == []
    assert response.message is not None
    assert "A Schwab OAuth link was sent to desk@example.com" in response.message
    assert gateway.start_connect_calls == ["desk@example.com"]
    assert notifier.links == ["https://schwab.example/authorize"]


def test_schwab_discovery_reports_email_configuration_failure() -> None:
    gateway = FakeSchwabGateway(connected=False)

    def missing_notifier():
        raise EmailConfigurationError("Missing email notification setting(s): GMAIL_APP_PASSWORD.")

    service = _service(
        schwab_gateway=gateway,
        schwab_auth_notifier_factory=missing_notifier,
    )

    response = service.list_candidates(
        provider="schwab",
        environment="live",
        actor=None,
        granted_roles=[],
    )

    assert response.discoveryStatus == "not_connected"
    assert response.message is not None
    assert "Email was not sent" in response.message
    assert "GMAIL_APP_PASSWORD" in response.message
    assert gateway.start_connect_calls == [None]


def test_schwab_discovery_does_not_create_second_pending_connect_request() -> None:
    gateway = FakeSchwabGateway(connected=False, pending_connect=True)
    notifier = FakeAuthNotifier()
    service = _service(
        schwab_gateway=gateway,
        schwab_auth_notifier_factory=lambda: notifier,
    )

    response = service.list_candidates(
        provider="schwab",
        environment="live",
        actor="desk@example.com",
        granted_roles=[],
    )

    assert response.discoveryStatus == "not_connected"
    assert response.message is not None
    assert "authorization request is already pending until 2026-05-07T12:05:00Z" in response.message
    assert gateway.start_connect_calls == []
    assert notifier.links == []


def test_onboard_disabled_account_reenables_and_audits_operator_reason() -> None:
    repo = FakeTradeRepo(
        {
            "alpaca-paper": TradeAccountSeedState(
                accountId="alpaca-paper",
                enabled=False,
                provider="alpaca",
                environment="paper",
                providerAccountKey="provider-key",
            )
        }
    )
    refresh_service = FakeRefreshService()
    service = _service(
        repo=repo,
        settings=TradeDeskSettings(paper_execution_enabled=True),
        alpaca_gateway=FakeAlpacaGateway(),
        refresh_service=refresh_service,
    )
    candidate = service.list_candidates(
        provider="alpaca",
        environment="paper",
        actor="desk@example.com",
        granted_roles=[],
    ).candidates[0]

    response = service.onboard_account(
        BrokerAccountOnboardingRequest(
            candidateId=candidate.candidateId,
            provider="alpaca",
            environment="paper",
            displayName="Core Paper",
            readiness="review",
            executionPosture="paper",
            initialRefresh=True,
            reason="Create monitored paper account for strategy dry runs.",
        ),
        actor="desk@example.com",
        request_id="request-1",
        granted_roles=["AssetAllocation.AccountPolicy.Write"],
    )

    assert response.created is False
    assert response.reenabled is True
    assert response.audit is not None
    assert response.audit.category == "onboarding"
    assert response.audit.after["operatorReason"] == "Create monitored paper account for strategy dry runs."
    assert repo.saved_account is not None
    assert repo.saved_account.capabilities.canSubmitPaper is True
    assert refresh_service.calls == [("alpaca-paper", "refresh", "manual")]


def test_live_posture_requires_live_role_and_live_allowlist() -> None:
    service = _service(
        settings=TradeDeskSettings(
            live_execution_enabled=True,
            live_kill_switch=False,
            live_account_allowlist=["alpaca-live"],
            live_required_roles=["AssetAllocation.TradeDesk.Live"],
        ),
        alpaca_gateway=FakeAlpacaGateway(),
    )
    candidate = service.list_candidates(
        provider="alpaca",
        environment="live",
        actor="desk@example.com",
        granted_roles=[],
    ).candidates[0]

    assert candidate.allowedExecutionPostures == ["monitor_only"]
    assert "Missing required live-trade roles" in candidate.blockedExecutionPostureReasons["live"]

    with pytest.raises(BrokerAccountOnboardingError) as exc_info:
        service.onboard_account(
            BrokerAccountOnboardingRequest(
                candidateId=candidate.candidateId,
                provider="alpaca",
                environment="live",
                displayName="Alpaca Live",
                readiness="review",
                executionPosture="live",
                initialRefresh=False,
                reason="Enable live account after approval.",
            ),
            actor="desk@example.com",
            request_id="request-1",
            granted_roles=[],
        )

    assert exc_info.value.status_code == 403
