from __future__ import annotations

import json
import re
from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping

from asset_allocation_contracts.trade_desk import (
    TradeAccountDetail,
    TradeAccountSummary,
    TradeCapabilityFlags,
    TradeDataFreshness,
)

from api.service.broker_connection_maintainer import (
    AuthRequest,
    BrokerAuthLandingService,
    BrokerConnectionAdapterRegistry,
    BrokerConnectionMaintainer,
    BrokerConnectionMaintainerSettings,
    ConnectionInspection,
    ConnectionScope,
    MaintenanceOutcome,
    MaintenanceState,
    StaticCredentialConnectionAdapter,
    broker_connection_maintainer_settings_from_env,
)
from core.trade_desk_repository import TradeAccountRecord


def _now() -> datetime:
    return datetime(2026, 5, 12, 14, 0, tzinfo=UTC)


def _account(account_id: str, *, provider: str, environment: str) -> TradeAccountRecord:
    summary = TradeAccountSummary(
        accountId=account_id,
        name=f"{account_id} account",
        provider=provider,
        environment=environment,
        readiness="ready",
        readinessReason=None,
        capabilities=TradeCapabilityFlags(readOnly=True),
        freshness=TradeDataFreshness(),
    )
    return TradeAccountRecord(
        account=summary,
        detail=TradeAccountDetail(account=summary),
        providerAccountKey=f"{account_id}-provider-key",
    )


class _Repo:
    def __init__(self, records: list[TradeAccountRecord]) -> None:
        self.records = records

    def list_account_records(self, *, limit: int | None = None) -> list[TradeAccountRecord]:
        return self.records[:limit]


class _Lock:
    def __init__(self, store: "_Store") -> None:
        self._store = store

    def __enter__(self) -> "_Lock":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def load(self) -> MaintenanceState:
        return self._store.state

    def save(self, state: MaintenanceState) -> None:
        self._store.state = state
        self._store.saved.append(state)


class _Store:
    def __init__(self) -> None:
        self.state = MaintenanceState.empty()
        self.saved: list[MaintenanceState] = []

    def locked(self) -> _Lock:
        return _Lock(self)


class _Notifier:
    def __init__(self) -> None:
        self.emails: list[dict[str, str]] = []

    def send_email(self, *, to: str, subject: str, body: str) -> object:
        self.emails.append({"to": to, "subject": subject, "body": body})
        return object()


class _HumanAuthAdapter:
    provider_slug = "etrade"
    supports_background_refresh = True
    requires_human_authorization = True

    def __init__(self) -> None:
        self.authorize_calls = 0

    def list_connection_scopes(self, accounts) -> list[ConnectionScope]:
        account_ids = tuple(sorted(record.account.accountId for record in accounts))
        return [ConnectionScope(provider="etrade", environment="sandbox", account_ids=account_ids)]

    def inspect_connection(self, scope: ConnectionScope) -> ConnectionInspection:
        return ConnectionInspection(scope=scope, configured=True, connected=False, auth_required=True)

    def maintain_connection(self, scope: ConnectionScope) -> MaintenanceOutcome:
        return MaintenanceOutcome(scope=scope, status="connected", message="connected")

    def start_auth(self, scope: ConnectionScope, *, callback_url: str | None, landing_url: str) -> AuthRequest:
        del callback_url, landing_url
        return AuthRequest(
            scope=scope,
            callback_url="https://callback.example/api/providers/etrade/connect/callback",
            expires_at=_now() + timedelta(minutes=5),
        )

    def authorize_url_for_scope(self, scope: ConnectionScope) -> str:
        del scope
        self.authorize_calls += 1
        return "https://broker.example/authorize?token=request-token"

    def complete_callback(self, callback_params: Mapping[str, Any]) -> Mapping[str, Any]:
        return dict(callback_params)

    def redacted_status(self, scope: ConnectionScope) -> Mapping[str, Any]:
        del scope
        return {"connected": False}


class _ConnectedRefreshAdapter(_HumanAuthAdapter):
    def __init__(
        self,
        *,
        refresh_due: bool = False,
        token_expires_at: datetime | None = None,
        outcome_status: str = "refreshed",
    ) -> None:
        super().__init__()
        self.refresh_due = refresh_due
        self.token_expires_at = token_expires_at
        self.outcome_status = outcome_status
        self.maintain_calls = 0

    def inspect_connection(self, scope: ConnectionScope) -> ConnectionInspection:
        return ConnectionInspection(
            scope=scope,
            configured=True,
            connected=True,
            auth_required=False,
            refresh_due=self.refresh_due,
            token_expires_at=self.token_expires_at,
        )

    def maintain_connection(self, scope: ConnectionScope) -> MaintenanceOutcome:
        self.maintain_calls += 1
        if self.outcome_status == "auth_required":
            return MaintenanceOutcome(scope=scope, status="auth_required", message="Authorization is required.")
        return MaintenanceOutcome(scope=scope, status="refreshed", message="Session refreshed.")


def test_registry_dedupes_by_provider_scope_and_reports_unsupported_provider() -> None:
    registry = BrokerConnectionAdapterRegistry(
        [
            StaticCredentialConnectionAdapter(
                provider_slug="alpaca",
                configured_by_environment={"paper": True},
            )
        ]
    )

    scopes, outcomes = registry.connection_scopes(
        [
            _account("acct-1", provider="alpaca", environment="paper"),
            _account("acct-2", provider="alpaca", environment="paper"),
            SimpleNamespace(
                account=SimpleNamespace(
                    accountId="acct-3",
                    provider="futurebroker",
                    environment="live",
                )
            ),
        ]
    )

    assert [(scope.provider, scope.environment, scope.account_ids) for scope in scopes] == [
        ("alpaca", "paper", ("acct-1", "acct-2"))
    ]
    assert len(outcomes) == 1
    assert outcomes[0].status == "unsupported_provider"
    assert outcomes[0].scope.provider == "futurebroker"


def test_maintainer_emails_landing_link_and_persists_only_hashed_auth_request() -> None:
    store = _Store()
    notifier = _Notifier()
    maintainer = BrokerConnectionMaintainer(
        repository=_Repo([_account("acct-1", provider="etrade", environment="sandbox")]),  # type: ignore[arg-type]
        registry=BrokerConnectionAdapterRegistry([_HumanAuthAdapter()]),
        state_store=store,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        settings=BrokerConnectionMaintainerSettings(
            auth_link_base_url="https://callback.example",
            notify_to="ops@example.com",
            auth_email_throttle_seconds=900,
        ),
        now=_now,
    )

    outcomes = maintainer.run_once()

    assert [outcome.status for outcome in outcomes] == ["auth_email_sent"]
    assert len(notifier.emails) == 1
    body = notifier.emails[0]["body"]
    assert "https://callback.example/api/providers/etrade/connect/authorize/" in body
    assert "https://broker.example/authorize" not in body
    raw_auth_request_id = re.search(r"/authorize/([A-Za-z0-9_-]+)", body).group(1)  # type: ignore[union-attr]
    serialized_state = json.dumps(store.state.to_json(), sort_keys=True)
    assert raw_auth_request_id not in serialized_state
    assert "request-token" not in serialized_state
    assert "oauth" not in serialized_state.lower()
    assert list(store.state.auth_requests)


def test_maintainer_throttles_reauthorization_email_per_scope() -> None:
    store = _Store()
    notifier = _Notifier()
    maintainer = BrokerConnectionMaintainer(
        repository=_Repo([_account("acct-1", provider="etrade", environment="sandbox")]),  # type: ignore[arg-type]
        registry=BrokerConnectionAdapterRegistry([_HumanAuthAdapter()]),
        state_store=store,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        settings=BrokerConnectionMaintainerSettings(
            auth_link_base_url="https://callback.example",
            notify_to="ops@example.com",
            auth_email_throttle_seconds=900,
        ),
        now=_now,
    )

    first = maintainer.run_once()
    second = maintainer.run_once()

    assert first[0].status == "auth_email_sent"
    assert second[0].status == "auth_email_suppressed"
    assert len(notifier.emails) == 1


def test_maintainer_skips_connected_session_when_refresh_is_not_due() -> None:
    store = _Store()
    notifier = _Notifier()
    adapter = _ConnectedRefreshAdapter(token_expires_at=_now() + timedelta(days=2))
    maintainer = BrokerConnectionMaintainer(
        repository=_Repo([_account("acct-1", provider="etrade", environment="sandbox")]),  # type: ignore[arg-type]
        registry=BrokerConnectionAdapterRegistry([adapter]),
        state_store=store,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        settings=BrokerConnectionMaintainerSettings(refresh_window_seconds=86_400),
        now=_now,
    )

    outcomes = maintainer.run_once()

    assert [outcome.status for outcome in outcomes] == ["connected"]
    assert adapter.maintain_calls == 0
    assert notifier.emails == []


def test_maintainer_refreshes_connected_session_inside_refresh_window() -> None:
    store = _Store()
    notifier = _Notifier()
    adapter = _ConnectedRefreshAdapter(token_expires_at=_now() + timedelta(hours=23))
    maintainer = BrokerConnectionMaintainer(
        repository=_Repo([_account("acct-1", provider="etrade", environment="sandbox")]),  # type: ignore[arg-type]
        registry=BrokerConnectionAdapterRegistry([adapter]),
        state_store=store,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        settings=BrokerConnectionMaintainerSettings(refresh_window_seconds=86_400),
        now=_now,
    )

    outcomes = maintainer.run_once()

    assert [outcome.status for outcome in outcomes] == ["refreshed"]
    assert adapter.maintain_calls == 1
    assert notifier.emails == []


def test_maintainer_sends_auth_email_when_due_refresh_requires_human_authorization() -> None:
    store = _Store()
    notifier = _Notifier()
    adapter = _ConnectedRefreshAdapter(
        refresh_due=True,
        token_expires_at=_now() + timedelta(hours=23),
        outcome_status="auth_required",
    )
    maintainer = BrokerConnectionMaintainer(
        repository=_Repo([_account("acct-1", provider="etrade", environment="sandbox")]),  # type: ignore[arg-type]
        registry=BrokerConnectionAdapterRegistry([adapter]),
        state_store=store,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
        settings=BrokerConnectionMaintainerSettings(
            auth_link_base_url="https://callback.example",
            notify_to="ops@example.com",
            refresh_window_seconds=86_400,
        ),
        now=_now,
    )

    outcomes = maintainer.run_once()

    assert [outcome.status for outcome in outcomes] == ["auth_email_sent"]
    assert adapter.maintain_calls == 1
    assert len(notifier.emails) == 1
    assert "https://broker.example/authorize" not in notifier.emails[0]["body"]


def test_maintainer_settings_default_to_daily_loop_and_24_hour_refresh_window(
    monkeypatch,
) -> None:
    for name in (
        "BROKER_CONNECTION_MAINTAINER_INTERVAL_SECONDS",
        "BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = broker_connection_maintainer_settings_from_env(
        api_public_base_url="https://callback.example",
        notifications_app_base_url="https://callback.example",
    )

    assert settings.interval_seconds == 86_400
    assert settings.refresh_window_seconds == 86_400


def test_landing_service_does_not_resolve_broker_url_until_continue() -> None:
    store = _Store()
    adapter = _HumanAuthAdapter()
    scope = ConnectionScope(provider="etrade", environment="sandbox")
    auth_request_id = "opaque-request-id"
    auth_request_hash = "f315906c71e95858bfb29179bfffce0b039be1823c1b040345c8816711926273"
    store.state = MaintenanceState.from_json(
        {
            "schema_version": 1,
            "scopes": {},
            "auth_requests": {
                auth_request_hash: {
                    "provider": scope.provider,
                    "environment": scope.environment,
                    "callback_url": "https://callback.example/api/providers/etrade/connect/callback",
                    "created_at": _now().isoformat().replace("+00:00", "Z"),
                    "expires_at": (_now() + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
                }
            },
        }
    )
    service = BrokerAuthLandingService(
        registry=BrokerConnectionAdapterRegistry([adapter]),
        state_store=store,  # type: ignore[arg-type]
        now=_now,
    )

    resolution = service.resolve(provider="etrade", auth_request_id=auth_request_id)
    authorize_url = service.continue_to_provider(provider="etrade", auth_request_id=auth_request_id)

    assert resolution.provider_display_name == "E*TRADE"
    assert adapter.authorize_calls == 1
    assert authorize_url == "https://broker.example/authorize?token=request-token"
