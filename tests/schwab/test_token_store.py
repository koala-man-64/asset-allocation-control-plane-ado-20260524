from __future__ import annotations

from datetime import UTC, datetime

import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError

from schwab.client import SchwabOAuthTokens
from schwab.token_store import StoredTokens, TokenStore, TokenStoreConfigurationError, TokenStoreError, TokenStoreLeaseError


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


def _tokens(access: str = "access", refresh: str = "refresh") -> SchwabOAuthTokens:
    return SchwabOAuthTokens(
        access_token=access,
        refresh_token=refresh,
        id_token="id",
        token_type="Bearer",
        scope="api",
        expires_in=1800,
        raw={},
    )


def _store(blob: _Blob, monkeypatch: pytest.MonkeyPatch) -> TokenStore:
    monkeypatch.setattr("schwab.token_store.BlobLeaseClient", _Lease)
    return TokenStore(connection_string="UseDevelopmentStorage=true", client=_Client(blob))


def test_token_store_missing_blob_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)

    assert store.load() is None


def test_token_store_round_trip_and_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)
    now = datetime(2026, 5, 6, 22, 6, 30, tzinfo=UTC)

    store.save(_tokens(), obtained_at=now, refresh_token_obtained_at=now)

    loaded = store.load()
    assert loaded is not None
    assert loaded.access_token == "access"
    assert loaded.refresh_token == "refresh"
    assert loaded.obtained_at == now

    store.clear()
    assert store.load() is None


def test_token_store_rejects_malformed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    blob.data = b"not-json"
    store = _store(blob, monkeypatch)

    with pytest.raises(TokenStoreError, match="valid JSON"):
        store.load()


def test_token_store_requires_connection_string_or_account_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AZURE_STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("AZURE_STORAGE_ACCOUNT_NAME", raising=False)

    with pytest.raises(TokenStoreConfigurationError, match="AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_NAME"):
        TokenStore()


def test_token_store_accepts_managed_identity_account_name(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class _BlobStorageClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)
            self.container_client = object()

    monkeypatch.delenv("AZURE_STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_NAME", "storageacct")
    monkeypatch.setattr("schwab.token_store.BlobStorageClient", _BlobStorageClient)

    store = TokenStore()

    assert store.account_name == "storageacct"
    assert captured["account_name"] == "storageacct"
    assert captured["connection_string"] is None


def test_token_store_lease_contention_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    blob.lease_busy = True
    store = _store(blob, monkeypatch)

    with pytest.raises(TokenStoreLeaseError):
        with store.locked():
            raise AssertionError("unreachable")


def test_locked_session_supports_atomic_refresh_update(monkeypatch: pytest.MonkeyPatch) -> None:
    blob = _Blob()
    store = _store(blob, monkeypatch)
    first = datetime(2026, 5, 6, 22, 0, tzinfo=UTC)
    second = datetime(2026, 5, 6, 22, 31, tzinfo=UTC)
    store.save(_tokens(), obtained_at=first, refresh_token_obtained_at=first)

    with store.locked() as locked:
        stored = locked.load()
        assert stored is not None
        locked.save_stored(stored.with_oauth_tokens(_tokens(access="new-access"), obtained_at=second))

    loaded = store.load()
    assert isinstance(loaded, StoredTokens)
    assert loaded.access_token == "new-access"
    assert loaded.refresh_token_obtained_at == first
    assert loaded.obtained_at == second
