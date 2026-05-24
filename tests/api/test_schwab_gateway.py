from __future__ import annotations

import httpx
import pytest
from datetime import UTC, datetime, timedelta

from api.service.schwab_gateway import (
    SchwabGateway,
    SchwabGatewayAmbiguousWriteError,
    SchwabGatewaySessionExpiredError,
    SchwabGatewayValidationError,
)
from api.service.settings import SchwabSettings
from schwab import SchwabHTTPResponse, SchwabOAuthTokens
from schwab.errors import SchwabAuthError, SchwabError
from schwab.pending_auth import InMemorySchwabPendingAuthorizationRepository
from schwab.token_store import StoredTokens


class _FakeSchwabClient:
    def __init__(self, *, fail_first_account_numbers: bool = True, refresh_error: Exception | None = None) -> None:
        self.calls: list[tuple[str, object]] = []
        self.account_number_attempts = 0
        self.fail_first_account_numbers = fail_first_account_numbers
        self.refresh_error = refresh_error
        self.place_error: Exception | None = None

    def close(self) -> None:
        self.calls.append(("close", None))

    def build_authorization_url(self, *, state: str | None = None) -> str:
        self.calls.append(("build_authorization_url", state))
        return "https://schwab.example/authorize?client_id=client-id&redirect_uri=https%3A%2F%2Fcallback.example"

    def exchange_authorization_code(self, authorization_code: str) -> SchwabOAuthTokens:
        self.calls.append(("exchange_authorization_code", authorization_code))
        return SchwabOAuthTokens(
            access_token="access-from-code",
            refresh_token="refresh-from-code",
            id_token="id-token",
            token_type="Bearer",
            scope="api",
            expires_in=1800,
            raw={},
        )

    def refresh_access_token(self, refresh_token: str | None = None) -> SchwabOAuthTokens:
        self.calls.append(("refresh_access_token", refresh_token))
        if self.refresh_error is not None:
            raise self.refresh_error
        return SchwabOAuthTokens(
            access_token="refreshed-access",
            refresh_token=refresh_token or "",
            id_token="id-token",
            token_type="Bearer",
            scope="api",
            expires_in=1800,
            raw={},
        )

    def get_account_numbers(self, *, access_token: str | None = None):
        self.account_number_attempts += 1
        self.calls.append(("get_account_numbers", access_token))
        if self.fail_first_account_numbers and self.account_number_attempts == 1:
            raise SchwabAuthError("expired")
        return [{"accountNumber": "123456789"}]

    def place_order(self, account_number: str, order, *, access_token: str | None = None) -> SchwabHTTPResponse:
        self.calls.append(("place_order", {"account": account_number, "order": order, "access_token": access_token}))
        if self.place_error is not None:
            raise self.place_error
        return SchwabHTTPResponse(
            status_code=201,
            url="https://api.schwabapi.com/trader/v1/accounts/123456789/orders",
            payload=None,
            headers=httpx.Headers({"Location": "/accounts/123456789/orders/456"}),
        )


def _settings(**overrides) -> SchwabSettings:
    values = {
        "callback_url": "https://api.example.com/api/providers/schwab/connect/callback",
        "client_id": "client-id",
        "client_secret": "client-secret",
    }
    values.update(overrides)
    return SchwabSettings(**values)


class _LockedStore:
    def __init__(self, store: "_FakeTokenStore") -> None:
        self._store = store

    def __enter__(self) -> "_LockedStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def load(self):
        return self._store.stored

    def save_stored(self, stored: StoredTokens) -> None:
        self._store.stored = stored
        self._store.saved.append(stored)


class _FakeTokenStore:
    def __init__(self, stored: StoredTokens | None = None) -> None:
        self.stored = stored
        self.saved: list[StoredTokens] = []
        self.cleared = False

    def load(self):
        return self.stored

    def save(self, tokens, *, obtained_at, refresh_token_obtained_at, last_warning_sent_at=None) -> None:
        stored = StoredTokens.from_oauth_tokens(
            tokens,
            obtained_at=obtained_at,
            refresh_token_obtained_at=refresh_token_obtained_at,
            last_warning_sent_at=last_warning_sent_at,
        )
        self.stored = stored
        self.saved.append(stored)

    def clear(self) -> None:
        self.stored = None
        self.cleared = True

    def locked(self):
        return _LockedStore(self)


class _ConsumeMissRepository(InMemorySchwabPendingAuthorizationRepository):
    def consume(self, *, state: str, now: datetime):
        del state, now
        return None


def _stored_tokens(
    access: str = "access-token",
    refresh: str = "refresh-token",
    *,
    obtained_at: datetime | None = None,
    expires_in: int = 1800,
) -> StoredTokens:
    now = obtained_at or datetime.now(UTC)
    return StoredTokens.from_oauth_tokens(
        SchwabOAuthTokens(
            access_token=access,
            refresh_token=refresh,
            id_token="id-token",
            token_type="Bearer",
            scope="api",
            expires_in=expires_in,
            raw={},
        ),
        obtained_at=now,
        refresh_token_obtained_at=now,
    )


def _gateway_with_tokens(client: _FakeSchwabClient) -> SchwabGateway:
    return SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=_FakeTokenStore(_stored_tokens()),
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )


def test_start_and_complete_connect_validates_pending_state() -> None:
    client = _FakeSchwabClient()
    token_store = _FakeTokenStore()
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=token_store,
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    start = gateway.start_connect(subject="user-123")
    pending = gateway.get_pending_connect()

    assert start["authorize_url"] == "https://schwab.example/authorize?client_id=client-id&redirect_uri=https%3A%2F%2Fcallback.example"
    assert pending is not None
    assert pending["authorize_url"] == start["authorize_url"]
    assert pending["state"] == start["state"]
    complete = gateway.complete_connect(code="auth-code", state=start["state"], subject="user-123")
    assert complete["connected"] is True
    assert complete["has_refresh_token"] is True
    assert ("build_authorization_url", start["state"]) in client.calls
    assert ("exchange_authorization_code", "auth-code") in client.calls
    assert token_store.stored is not None
    assert token_store.stored.refresh_token == "refresh-from-code"


def test_callback_completion_accepts_missing_state_when_single_request_is_pending() -> None:
    client = _FakeSchwabClient()
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=_FakeTokenStore(),
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )
    gateway.start_connect(subject="user-123")

    complete = gateway.complete_connect_from_callback(code="auth-code")

    assert complete["connected"] is True
    assert ("exchange_authorization_code", "auth-code") in client.calls
    assert gateway.get_session_state()["pending_connect"] is False


def test_start_connect_reuses_the_single_active_pending_request() -> None:
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=_FakeSchwabClient(),
        token_store=_FakeTokenStore(),
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )
    first = gateway.start_connect(subject="user-123")
    second = gateway.start_connect(subject="user-456")

    assert second["state"] == first["state"]


def test_complete_connect_rejects_missing_pending_state() -> None:
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=_FakeSchwabClient(),
        token_store=_FakeTokenStore(),
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    with pytest.raises(SchwabGatewayValidationError, match="active Schwab authorization request"):
        gateway.complete_connect(code="auth-code", state="missing-state", subject="user-123")


def test_complete_connect_does_not_exchange_code_when_pending_consume_loses_race() -> None:
    client = _FakeSchwabClient()
    token_store = _FakeTokenStore()
    pending_authorizations = _ConsumeMissRepository()
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=token_store,
        pending_authorizations=pending_authorizations,
    )
    start = gateway.start_connect(subject="user-123")

    with pytest.raises(SchwabGatewayValidationError, match="active Schwab authorization request"):
        gateway.complete_connect(code="auth-code", state=start["state"], subject="user-123")

    assert ("exchange_authorization_code", "auth-code") not in client.calls
    assert token_store.stored is None


def test_read_retries_once_after_auth_failure_when_refresh_token_exists() -> None:
    client = _FakeSchwabClient()
    gateway = _gateway_with_tokens(client)

    response = gateway.get_account_numbers(subject="user-123")

    assert response == [{"accountNumber": "123456789"}]
    assert client.calls == [
        ("get_account_numbers", "access-token"),
        ("refresh_access_token", "refresh-token"),
        ("get_account_numbers", "refreshed-access"),
    ]


def test_read_refreshes_near_expiry_before_calling_schwab() -> None:
    client = _FakeSchwabClient(fail_first_account_numbers=False)
    token_store = _FakeTokenStore(_stored_tokens(obtained_at=datetime.now(UTC) - timedelta(minutes=20)))
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=token_store,
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    response = gateway.get_account_numbers(subject="user-123")

    assert response == [{"accountNumber": "123456789"}]
    assert client.calls == [
        ("refresh_access_token", "refresh-token"),
        ("get_account_numbers", "refreshed-access"),
    ]
    assert token_store.stored is not None
    assert token_store.stored.access_token == "refreshed-access"


def test_maintenance_refreshes_access_token_inside_configured_window() -> None:
    client = _FakeSchwabClient(fail_first_account_numbers=False)
    token_store = _FakeTokenStore(_stored_tokens(obtained_at=datetime.now(UTC), expires_in=3600))
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=token_store,
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    refreshed = gateway.refresh_access_token_for_maintenance(
        refresh_window_seconds=86_400,
        subject="broker-connection-maintainer",
    )

    assert refreshed is True
    assert client.calls == [("refresh_access_token", "refresh-token")]
    assert token_store.stored is not None
    assert token_store.stored.access_token == "refreshed-access"


def test_maintenance_skips_schwab_refresh_outside_configured_window() -> None:
    client = _FakeSchwabClient(fail_first_account_numbers=False)
    token_store = _FakeTokenStore(_stored_tokens(obtained_at=datetime.now(UTC), expires_in=172_800))
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=token_store,
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    refreshed = gateway.refresh_access_token_for_maintenance(
        refresh_window_seconds=86_400,
        subject="broker-connection-maintainer",
    )

    assert refreshed is False
    assert client.calls == []


def test_maintenance_maps_rejected_schwab_refresh_to_reconnect_required() -> None:
    client = _FakeSchwabClient(
        fail_first_account_numbers=False,
        refresh_error=SchwabAuthError("expired refresh"),
    )
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=_FakeTokenStore(_stored_tokens(obtained_at=datetime.now(UTC), expires_in=3600)),
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    with pytest.raises(SchwabGatewaySessionExpiredError, match="Reconnect required"):
        gateway.refresh_access_token_for_maintenance(
            refresh_window_seconds=86_400,
            subject="broker-connection-maintainer",
        )

    assert [call[0] for call in client.calls] == ["refresh_access_token", "build_authorization_url"]


def test_write_maps_network_unknowns_to_ambiguous_outcome() -> None:
    client = _FakeSchwabClient()
    client.place_error = SchwabError("Schwab timeout calling orders")
    gateway = _gateway_with_tokens(client)

    with pytest.raises(SchwabGatewayAmbiguousWriteError, match="outcome is unknown"):
        gateway.place_order(
            account_number="123456789",
            order={"orderType": "MARKET"},
            subject="user-123",
        )


def test_write_does_not_retry_broker_auth_failure() -> None:
    client = _FakeSchwabClient()
    client.place_error = SchwabAuthError("expired")
    gateway = _gateway_with_tokens(client)

    with pytest.raises(SchwabGatewaySessionExpiredError, match="Reconnect before previewing or trading"):
        gateway.place_order(
            account_number="123456789",
            order={"orderType": "MARKET"},
            subject="user-123",
        )

    assert [call[0] for call in client.calls] == ["place_order", "build_authorization_url"]


def test_place_order_returns_provider_write_metadata() -> None:
    client = _FakeSchwabClient()
    gateway = _gateway_with_tokens(client)

    response = gateway.place_order(
        account_number="123456789",
        order={"orderType": "MARKET"},
        subject="user-123",
    )

    assert response == {
        "status_code": 201,
        "location": "/accounts/123456789/orders/456",
        "response": None,
    }


def test_missing_session_builds_reconnect_payload() -> None:
    client = _FakeSchwabClient()
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=client,
        token_store=_FakeTokenStore(),
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    with pytest.raises(SchwabGatewaySessionExpiredError) as exc_info:
        gateway.get_account_numbers(subject="user-123")

    assert str(exc_info.value) == "No active Schwab broker session exists. Connect first."
    assert exc_info.value.payload["connect_required"] is True
    assert exc_info.value.payload["authorize_url"] == "https://schwab.example/authorize?client_id=client-id&redirect_uri=https%3A%2F%2Fcallback.example"
    assert exc_info.value.payload["callback_url"] == "https://api.example.com/api/providers/schwab/connect/callback"
    assert [call[0] for call in client.calls] == ["build_authorization_url"]


def test_disconnect_clears_shared_token_store() -> None:
    token_store = _FakeTokenStore(_stored_tokens())
    gateway = SchwabGateway(  # type: ignore[arg-type]
        _settings(),
        client=_FakeSchwabClient(),
        token_store=token_store,
        pending_authorizations=InMemorySchwabPendingAuthorizationRepository(),
    )

    assert gateway.disconnect() == {"disconnected": True}
    assert token_store.cleared is True
    assert token_store.stored is None
