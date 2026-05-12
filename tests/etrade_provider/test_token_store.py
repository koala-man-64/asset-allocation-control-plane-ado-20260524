from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError

from etrade_provider.token_store import (
    ETradeTokenStore,
    ETradeTokenStoreConfigurationError,
    ETradeTokenStoreError,
    ETradeTokenStoreLeaseError,
    StoredBrokerSession,
    StoredETradeOAuthState,
    StoredPendingAuth,
)


class _Download:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def readall(self) -> bytes:
        return self._data


class _Blob:
    def __init__(self) -> None:
        self.data: bytes | None = None
        self.lease_busy = False

    def upload_blob(self, data: bytes, *, overwrite: bool = False, lease=None) -> None:
        del lease
        if self.data is not None and not overwrite:
            raise ResourceExistsError("exists")
        self.data = data

    def download_blob(self) -> _Download:
        if self.data is None:
            raise ResourceNotFoundError("missing")
        return _Download(self.data)


class _Container:
    def __init__(self, blob: _Blob) -> None:
        self._blob = blob

    def get_blob_client(self, name: str) -> _Blob:
        assert name == "tokens.json"
        return self._blob


class _Client:
    def __init__(self, blob: _Blob) -> None:
        self.container_client = _Container(blob)


class _Lease:
    def __init__(self, blob: _Blob) -> None:
        self._blob = blob
        self.released = False

    def acquire(self, lease_duration: int) -> None:
        assert lease_duration == 30
        if self._blob.lease_busy:
            raise HttpResponseError("lease busy")

    def release(self) -> None:
        self.released = True


def _pending(now: datetime) -> StoredPendingAuth:
    return StoredPendingAuth(
        environment="sandbox",
        request_token="request-token",
        request_token_secret="request-secret",
        authorize_url="https://us.etrade.com/e/t/etws/authorize?token=request-token",
        callback_confirmed=True,
        created_at=now,
        expires_at=now + timedelta(minutes=5),
    )


def _session(now: datetime) -> StoredBrokerSession:
    return StoredBrokerSession(
        environment="sandbox",
        access_token="access-token",
        access_token_secret="access-secret",
        created_at=now,
        expires_at=now + timedelta(hours=3),
        last_activity_at=now,
    )


def _store(blob: _Blob, monkeypatch: pytest.MonkeyPatch) -> ETradeTokenStore:
    monkeypatch.setattr("etrade_provider.token_store.BlobLeaseClient", _Lease)
    return ETradeTokenStore(connection_string="UseDevelopmentStorage=true", client=_Client(blob))


def test_token_store_missing_blob_returns_empty_state(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)

    state = store.load()

    assert state.pending == {}
    assert state.sessions == {}


def test_token_store_round_trip_and_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)
    now = datetime(2026, 5, 8, 14, 30, tzinfo=UTC)

    store.save_state(
        StoredETradeOAuthState(
            pending={"sandbox": _pending(now)},
            sessions={"sandbox": _session(now)},
        )
    )

    loaded = store.load()
    assert loaded.pending["sandbox"].request_token == "request-token"
    assert loaded.sessions["sandbox"].access_token == "access-token"
    assert loaded.sessions["sandbox"].last_activity_at == now

    store.clear()
    assert store.load() == StoredETradeOAuthState.empty()


def test_token_store_round_trips_pending_email_authorization_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)
    now = datetime(2026, 5, 8, 14, 30, tzinfo=UTC)

    pending = StoredPendingAuth(
        environment="sandbox",
        request_token="request-token",
        request_token_secret="request-secret",
        authorize_url="https://us.etrade.com/e/t/etws/authorize?token=request-token",
        callback_confirmed=True,
        created_at=now,
        expires_at=now + timedelta(minutes=5),
        email_authorization_id_hash="hash",
        email_authorization_expires_at=now + timedelta(minutes=5),
        email_authorization_used_at=now + timedelta(seconds=30),
        email_sent_at=now + timedelta(seconds=1),
        email_to="operator@example.com",
        email_sent_count=1,
    )

    store.save_state(StoredETradeOAuthState(pending={"sandbox": pending}, sessions={}))

    loaded = store.load().pending["sandbox"]
    assert loaded.email_authorization_id_hash == "hash"
    assert loaded.email_authorization_expires_at == now + timedelta(minutes=5)
    assert loaded.email_authorization_used_at == now + timedelta(seconds=30)
    assert loaded.email_sent_at == now + timedelta(seconds=1)
    assert loaded.email_to == "operator@example.com"
    assert loaded.email_sent_count == 1


def test_token_store_rejects_malformed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    blob.data = b"not-json"
    store = _store(blob, monkeypatch)

    with pytest.raises(ETradeTokenStoreError, match="valid JSON"):
        store.load()


def test_token_store_parses_callback_confirmed_string_false(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    now = datetime(2026, 5, 8, 14, 30, tzinfo=UTC)
    blob.data = (
        b'{"schema_version":1,"pending":{"sandbox":{'
        b'"environment":"sandbox",'
        b'"request_token":"request-token",'
        b'"request_token_secret":"request-secret",'
        b'"authorize_url":"https://example.com/auth",'
        b'"callback_confirmed":"false",'
        b'"created_at":"' + now.isoformat().encode("utf-8") + b'",'
        b'"expires_at":"' + (now + timedelta(minutes=5)).isoformat().encode("utf-8") + b'"'
        b'}},"sessions":{}}'
    )
    store = _store(blob, monkeypatch)

    state = store.load()

    assert state.pending["sandbox"].callback_confirmed is False


def test_token_store_requires_connection_string_or_account_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AZURE_STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("AZURE_STORAGE_ACCOUNT_NAME", raising=False)

    with pytest.raises(
        ETradeTokenStoreConfigurationError,
        match="AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_NAME",
    ):
        ETradeTokenStore()


def test_token_store_accepts_managed_identity_account_name(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _BlobStorageClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)
            self.container_client = object()

    monkeypatch.delenv("AZURE_STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_NAME", "storageacct")
    monkeypatch.setattr("etrade_provider.token_store.BlobStorageClient", _BlobStorageClient)

    store = ETradeTokenStore()

    assert store.account_name == "storageacct"
    assert captured["account_name"] == "storageacct"
    assert captured["connection_string"] is None


def test_token_store_lease_contention_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    blob.lease_busy = True
    store = _store(blob, monkeypatch)

    with pytest.raises(ETradeTokenStoreLeaseError):
        with store.locked():
            raise AssertionError("unreachable")


def test_token_store_purges_expired_state(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)
    now = datetime(2026, 5, 8, 14, 30, tzinfo=UTC)
    expired = now - timedelta(minutes=1)
    active = now + timedelta(minutes=1)

    store.save_state(
        StoredETradeOAuthState(
            pending={
                "sandbox": StoredPendingAuth(
                    environment="sandbox",
                    request_token="expired-request-token",
                    request_token_secret="expired-request-secret",
                    authorize_url="https://example.com/expired",
                    callback_confirmed=True,
                    created_at=now - timedelta(minutes=10),
                    expires_at=expired,
                ),
                "live": StoredPendingAuth(
                    environment="live",
                    request_token="live-request-token",
                    request_token_secret="live-request-secret",
                    authorize_url="https://example.com/live",
                    callback_confirmed=True,
                    created_at=now,
                    expires_at=active,
                ),
            },
            sessions={
                "sandbox": StoredBrokerSession(
                    environment="sandbox",
                    access_token="expired-access-token",
                    access_token_secret="expired-access-secret",
                    created_at=now - timedelta(hours=4),
                    expires_at=expired,
                    last_activity_at=now - timedelta(hours=4),
                ),
                "live": StoredBrokerSession(
                    environment="live",
                    access_token="live-access-token",
                    access_token_secret="live-access-secret",
                    created_at=now,
                    expires_at=active,
                    last_activity_at=now,
                ),
            },
        )
    )

    purged = store.purge_expired(now=now)
    reloaded = store.load()

    assert set(purged.pending) == {"live"}
    assert set(purged.sessions) == {"live"}
    assert reloaded == purged
